"""Exact-head builder and contributor evidence for independent PR review (Studio #267)."""

from dataclasses import dataclass, field


KNOWN_AUTHORS = {"claude": "anthropic", "chatgpt-codex-connector[bot]": "openai"}
ALLOWED_WORKFLOWS = {"anthropic": {".github/workflows/claude-chat.yml"}, "openai": set()}
ALLOWED_ACTORS = {"DrEaston"}


@dataclass
class Resolution:
    providers: set = field(default_factory=set)
    evidence: list = field(default_factory=list)
    refusal: str = ""

    @property
    def ok(self):
        return not self.refusal


def verify_workflow_run(run, provider, head_sha, pr, authenticated_build=False):
    """Return normalized evidence only for a configured, authenticated run tied to this head."""
    path = str(run.get("path") or "").split("@", 1)[0]
    actor = str((run.get("triggering_actor") or {}).get("login") or "")
    pulls = run.get("pull_requests") or []
    linked = str(run.get("head_sha") or "").lower() == head_sha.lower()
    linked = linked or any(int(item.get("number") or 0) == int(pr) and
                           str((item.get("head") or {}).get("sha") or "").lower() == head_sha.lower()
                           for item in pulls)
    if path not in ALLOWED_WORKFLOWS.get(provider, set()):
        return None, "workflow_not_provider_owned"
    if actor not in ALLOWED_ACTORS:
        return None, "workflow_actor_not_allowed"
    if not linked and not authenticated_build:
        return None, "workflow_not_exact_head"
    return {"workflow_id": run.get("workflow_id"), "run_id": run.get("id"), "workflow_path": path,
            "actor": actor, "kind": "authenticated_workflow", "url": run.get("html_url") or ""}, ""


def resolve(commits, evidence_rows, head_sha, risk_lookup, trusted_main_lookup=lambda _sha: False):
    """Resolve every commit once for queue, claim and submit; unknown/ambiguous bots fail closed."""
    exact = [row for row in evidence_rows if str(row.get("head_sha") or "").lower() == head_sha.lower()
             and not row.get("rejection_code")]
    exact_providers = {row.get("provider") for row in exact if row.get("provider")}
    if len(exact_providers) > 1:
        return Resolution(refusal="conflicting_provider_evidence", evidence=exact)
    providers, used = set(exact_providers), list(exact)
    exact_risk = risk_lookup(head_sha)
    exact_fingerprint = (exact_risk or {}).get("diff_fingerprint") or ""
    previous_sha = ""
    provider_fingerprint = ""
    for commit in commits:
        sha = str(commit.get("sha") or "").lower()
        login = str((commit.get("author") or {}).get("login") or "").lower()
        provider = KNOWN_AUTHORS.get(login)
        if provider:
            providers.add(provider)
            used.append({"kind": "linked_author", "sha": sha, "provider": provider})
            provider_fingerprint = ((risk_lookup(sha) or {}).get("diff_fingerprint") or "") if sha else ""
            previous_sha = sha
            continue
        if not login.endswith("[bot]"):
            previous_sha = sha
            continue
        parents = [str(p.get("sha") or "").lower() for p in commit.get("parents") or []]
        current = risk_lookup(sha)
        parent = risk_lookup(parents[0]) if len(parents) == 2 else None
        if (login == "github-actions[bot]" and current and parent and
                current.get("diff_fingerprint") and
                current.get("diff_fingerprint") == parent.get("diff_fingerprint")):
            used.append({"kind": "unchanged_refresh_merge", "sha": sha, "parent": parents[0]})
            previous_sha = sha
            continue
        # Refreshes made before exact-head metadata was recorded have empty historical rows. They are still neutral
        # when GitHub's first-parent chain is intact and the authenticated final head has exactly the same PR diff as
        # the last provider-authored head. This reconciles old refresh history without trusting the bot globally.
        if (login == "github-actions[bot]" and len(parents) == 2 and parents[0] == previous_sha and
                trusted_main_lookup(parents[1]) and
                exact_fingerprint and provider_fingerprint and exact_fingerprint == provider_fingerprint):
            used.append({"kind": "historical_unchanged_refresh_merge", "sha": sha, "parent": parents[0]})
            previous_sha = sha
            continue
        if sha == head_sha.lower() and exact_providers:
            previous_sha = sha
            continue
        return Resolution(refusal="unknown_workflow_bot", evidence=used)
    return Resolution(providers=providers, evidence=used)
