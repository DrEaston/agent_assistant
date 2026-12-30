"""User-scoped bridge between Ask Deeter and a local subscription companion.

The bridge carries bounded text and operational metadata only. Authentication is
supplied by the host app; consumer subscription credentials never cross it.
"""

from __future__ import annotations

import secrets
import threading
import time


class CompanionError(RuntimeError):
    pass


class CompanionBroker:
    def __init__(self, *, clock=time.time, wait_seconds=90, evidence_ttl=300):
        self.clock = clock
        self.wait_seconds = wait_seconds
        self.evidence_ttl = evidence_ttl
        self._workers = {}
        self._jobs = {}
        self._condition = threading.Condition()

    def heartbeat(self, user_id, worker_id, models, evidence, *, provider="chatgpt"):
        models = tuple(m for m in models if isinstance(m, str) and m.strip())
        if not user_id or not worker_id or not models or not evidence:
            raise CompanionError("Incomplete companion eligibility evidence.")
        with self._condition:
            self._workers[(str(user_id), provider, str(worker_id))] = {
                "worker_id": worker_id, "models": models, "evidence": evidence,
                "checked_at": self.clock(),
            }
            self._condition.notify_all()

    def last_seen(self, user_id, provider="chatgpt", worker_id=None):
        """Return the latest heartbeat even after its eligibility expires."""
        with self._condition:
            matches = (w for (u, p, wid), w in self._workers.items()
                       if u == str(user_id) and p == provider and (worker_id is None or wid == str(worker_id)))
            last = max(matches, key=lambda w: w["checked_at"], default=None)
            if last is not None:
                return dict(last, fresh=self.clock() - last["checked_at"] <= self.evidence_ttl)

    def capability(self, user_id, provider="chatgpt", worker_id=None):
        """Fresh eligibility for one named device, or (automatic) the newest fresh device."""
        last = self.last_seen(user_id, provider, worker_id)
        if last and last.pop("fresh"):
            return last

    def busy(self, user_id, worker_id=None):
        """True while a turn is queued or claimed (for one device, or any of the user's)."""
        with self._condition:
            return any(j["user_id"] == str(user_id) and j["state"] in ("queued", "claimed")
                       and (worker_id is None or j["worker_id"] == str(worker_id))
                       for j in self._jobs.values())

    def submit(self, user_id, provider, model, messages, *, thread_id=None, worker_id=None,
               heartbeat_provider=None):
        """Queue one turn. A pinned worker_id is the only device that may ever claim it."""
        capability = self.capability(user_id, heartbeat_provider or provider, worker_id)
        if not capability or model not in capability["models"]:
            raise CompanionError("The selected subscription route is unavailable or stale.")
        if sum(len(str(item.get("text", ""))) for item in messages) > 12_000:
            raise CompanionError("The bounded conversation input is too large.")
        job_id = secrets.token_urlsafe(18)
        job = {"id": job_id, "user_id": str(user_id), "provider": provider, "model": model,
               "messages": messages, "state": "queued", "result": None,
               "worker_id": capability["worker_id"], "thread_id": thread_id, "preview": "",
               "queued_at": self.clock()}
        with self._condition:
            if any(j["user_id"] == str(user_id) and j["state"] in ("queued", "claimed")
                   for j in self._jobs.values()):
                raise CompanionError("A subscription response is already in progress.")
            self._jobs[job_id] = job
            self._condition.notify_all()
            deadline = self.clock() + self.wait_seconds
            while job["state"] in ("queued", "claimed") and self.clock() < deadline:
                self._condition.wait(min(0.25, max(0, deadline - self.clock())))
            try:
                if job["state"] == "failed":
                    raise CompanionError(job.get("error", "The subscription companion returned an invalid response."))
                if job["state"] != "completed":
                    if job["state"] == "queued":
                        raise CompanionError("The laptop companion did not claim the question in time.")
                    raise CompanionError("The laptop claimed the question but did not return a result in time.")
                return dict(job["result"])
            finally:
                self._jobs.pop(job_id, None)

    def claim(self, user_id, worker_id, *, wait_seconds=0):
        """Claim this worker's next job, waiting without polling when requested."""
        deadline = time.monotonic() + max(0, min(float(wait_seconds), 30))
        with self._condition:
            while True:
                for job in self._jobs.values():
                    if (job["state"] == "queued" and job["user_id"] == str(user_id)
                            and job["worker_id"] == worker_id):
                        job["state"] = "claimed"
                        return {**{key: job[key] for key in ("id", "provider", "model", "messages")},
                                "stream": bool(job.get("thread_id")),
                                "stage_ms": {
                                    "claim_wait": max(0, round((self.clock() - job["queued_at"]) * 1000)),
                                    "context_chars": sum(len(str(m.get("text", ""))) for m in job["messages"]),
                                }}
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._condition.wait(remaining)

    def preview(self, user_id, thread_id):
        with self._condition:
            return next((job["preview"] for job in self._jobs.values()
                         if job["user_id"] == str(user_id) and job.get("thread_id") == thread_id
                         and job["state"] == "claimed"), "")

    def complete(self, user_id, worker_id, job_id, result):
        with self._condition:
            job = self._jobs.get(job_id)
            if (not job or job["state"] != "claimed" or job["user_id"] != str(user_id)
                    or job["worker_id"] != worker_id):
                raise CompanionError("That companion lease is unavailable.")
            if result.get("provider") != job["provider"] or result.get("model") != job["model"]:
                job["state"] = "failed"
                self._condition.notify_all()
                raise CompanionError("The companion returned a different provider or model.")
            if "preview" in result:
                preview = result["preview"]
                if not job.get("thread_id") or not isinstance(preview, str) or len(preview) > 12_000:
                    raise CompanionError("The companion preview was invalid.")
                if preview.startswith(job["preview"]):
                    job["preview"] = preview
                return
            failure = result.get("failure")
            if failure in ("codex_timeout", "codex_failed"):
                job["error"] = ("Codex on the laptop did not finish in time." if failure == "codex_timeout"
                                else "Codex on the laptop could not complete the subscription turn.")
                job["state"] = "failed"
                self._condition.notify_all()
                return
            text = str(result.get("text") or "").strip()
            if not text or len(text) > 12_000 or result.get("tools_used"):
                job["state"] = "failed"
                self._condition.notify_all()
                raise CompanionError("The companion response violated the read-only contract.")
            job["result"] = {**result, "text": text}
            job["state"] = "completed"
            self._condition.notify_all()

