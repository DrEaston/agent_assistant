"""Opt-in Studio sequence for a pre-provisioned, generation-checked object.

No bucket or authority is configured by default. Never create a missing object
on check-in: losing a launch record must not make a job eligible again.
"""

import json
import re
import secrets
from contextlib import contextmanager
from dataclasses import replace

from .research_clearance import ReservationStore, _scope, eligible, revoked_exit
from .research_jobs import OUTCOMES, STAGES


NAMES = tuple(stage[0] for stage in STAGES)
MAX_BYTES = 2048
IO = dict(timeout=2, retry=None)


def initial_record(spec):
    """For trusted provisioning only, once per build. The record grants no authority."""
    return dict(version=1, binding=_scope(spec, NAMES[0], ""), revoked=False,
                approved=False, dependencies_met=False, stages=[])


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Ambiguous research sequence")
    return fields


def _validate(record):
    if (type(record) is not dict
            or set(record) - {"edit"} != {"version", "binding", "revoked", "approved", "dependencies_met", "stages"}
            or ("edit" in record and (type(record["edit"]) is not str
                or not re.fullmatch("[0-9a-f]{32}", record["edit"])
                or record["dependencies_met"] or not record["approved"]))
            or type(record["approved"]) is not bool or type(record["dependencies_met"]) is not bool
            or (not record["approved"] and (record["dependencies_met"] or record["stages"]))
            or type(record["version"]) is not int or record["version"] != 1
            or type(record["binding"]) is not str or not re.fullmatch("[0-9a-f]{64}", record["binding"])
            or type(record["revoked"]) is not bool or type(record["stages"]) is not list
            or len(record["stages"]) > len(NAMES)):
        raise ValueError("Invalid research sequence")
    seen = set()
    for i, item in enumerate(record["stages"]):
        if (type(item) is not dict or set(item) != {"reference", "state"}
                or type(item["reference"]) is not str or not re.fullmatch("[0-9a-f]{64}", item["reference"])
                or item["reference"] in seen or item["state"] not in ("registered", "committed", *OUTCOMES)
                or (item["state"] == "checkpointed" and NAMES[i] != "train")
                or (i + 1 < len(record["stages"]) and item["state"] != "completed")):
            raise ValueError("Invalid research stage")
        seen.add(item["reference"])


class SharedSequence(ReservationStore):
    """Only a successful conditional write can grant a launch across instances.

    lookup(owner, device, build, stage) consults the current independent
    approval and dependencies for the stage selected by the stored sequence.
    A revocation must fence this same object. Storage errors, including
    conflicts and ambiguous writes, propagate to the route's denial handler.
    """

    def __init__(self, bucket, lookup):
        self.bucket = bucket
        self.lookup = lookup

    def _read(self, owner, build):
        blob = self.bucket.get_blob(f"research-sequences/v1/{owner}/{build}.json", **IO)
        if (blob is None or type(blob.generation) is not int or blob.generation <= 0
                or type(blob.size) is not int or not 0 < blob.size <= MAX_BYTES):
            raise ValueError("Missing research sequence")
        # The storage SDK refreshes mutable Blob metadata from download headers.
        # A missing generation header must never turn a write into an unconditional one.
        generation, size = blob.generation, blob.size
        data = blob.download_as_bytes(if_generation_match=generation, raw_download=True, **IO)
        if len(data) != size or blob.generation not in (None, generation):
            raise ValueError("Incomplete research sequence")
        record = json.loads(data, object_pairs_hook=_unique_fields)
        _validate(record)
        return blob, generation, record

    @staticmethod
    def _write(blob, generation, record):
        _validate(record)
        blob.upload_from_string(json.dumps(record, sort_keys=True), content_type="application/json",
                                if_generation_match=generation, **IO)

    def _bound(self, spec):
        binding = _scope(spec, NAMES[0], "")
        blob, generation, record = self._read(spec.owner, spec.build)
        if record["binding"] != binding:
            raise ValueError("Different research sequence")
        return blob, generation, record

    def authority_snapshot(self, spec):
        """Trusted Studio writer only. Read before evaluating the owner's decision."""
        _, generation, record = self._bound(spec)
        return generation, record["approved"], record["dependencies_met"], record["revoked"]

    def progress(self, spec):
        """One validated snapshot for display. Never expose reservation references."""
        _, _, record = self._bound(spec)
        return (record["approved"], record["dependencies_met"], record["revoked"],
                tuple(item["state"] for item in record["stages"]))

    def record_approval(self, spec, generation):
        """Mirror an existing owner approval. Dependencies remain blocked.

        Never expose this to companion requests. On conflict reread and reevaluate
        the source. Withdrawal of approval must use irreversible revoke instead.
        """
        blob, current, record = self._bound(spec)
        if type(generation) is not int or current != generation or record["revoked"] or record["approved"]:
            raise ValueError("Research authority changed")
        record["approved"] = True
        self._write(blob, generation, record)

    def record_dependencies(self, spec, generation, *, met):
        """Trusted writer only. Return whether launch already committed without an exit."""
        blob, current, record = self._bound(spec)
        if (type(generation) is not int or current != generation or type(met) is not bool
                or record["revoked"] or not record["approved"] or "edit" in record):
            raise ValueError("Research authority changed")
        record["dependencies_met"] = met
        self._write(blob, generation, record)
        return any(item["state"] == "committed" for item in record["stages"])

    @contextmanager
    def dependency_edit(self, spec):
        """Hold admission closed across a trusted, single-job Studio mutation."""
        blob, generation, record = self._bound(spec)
        if (not record["approved"] or record["revoked"] or "edit" in record
                or any(item["state"] == "committed" for item in record["stages"])):
            raise ValueError("Cannot edit research prerequisites")
        token = secrets.token_hex(16)
        record.update(edit=token, dependencies_met=False)
        self._write(blob, generation, record)
        # An uncertain mutation must stay fenced, even after a restart.
        yield
        blob, generation, record = self._bound(spec)
        if record.get("edit") != token or record["revoked"]:
            raise ValueError("Research authority changed")
        del record["edit"]
        self._write(blob, generation, record)

    def _check(self, record, owner, device, build, stage, reference, verify, *, outcome=None):
        if record["revoked"]:
            if outcome not in ("cancelled", "failed"):
                return False
            decision = self.lookup(owner, device, build, stage)
            if not revoked_exit(decision, outcome):
                return False
        elif record["approved"] and record["dependencies_met"]:
            decision = self.lookup(owner, device, build, stage)
            if not eligible(decision) or decision.allow_registration is not True:
                return False
        else:
            return False
        return (decision.stage == stage
                and decision.reservation_ref == ""
                and _scope(decision.directive, NAMES[0], "") == record["binding"]
                and verify(replace(decision, reservation_ref=reference)))

    def admit(self, owner, device, build, verify, *, register=None):
        blob, generation, record = self._read(owner, build)
        stages = record["stages"]
        pending = stages[-1] if stages and stages[-1]["state"] != "completed" else None
        index = len(stages) - int(pending is not None)
        if index >= len(NAMES) or (pending and pending["state"] != "registered"):
            return False
        reference = pending["reference"] if pending else register or ""
        if register is not None and register != reference:
            return False
        if not self._check(record, owner, device, build, NAMES[index], reference, verify):
            return False
        if register is not None:
            if pending:
                return True  # Only the same registration, never a launch grant.
            stages.append(dict(reference=reference, state="registered"))
        elif pending:
            pending["state"] = "committed"
        else:
            return True  # An empty reference checks local claim eligibility only.
        self._write(blob, generation, record)
        return True

    def reconcile(self, owner, device, build, verify, stage, outcome):
        blob, generation, record = self._read(owner, build)
        index = NAMES.index(stage)
        if index >= len(record["stages"]):
            return False
        entry = record["stages"][index]
        if (entry["state"] not in ("committed", outcome)
                or not self._check(record, owner, device, build, stage, entry["reference"], verify,
                                   outcome=outcome)):
            return False
        if entry["state"] == "committed":
            entry["state"] = outcome
            self._write(blob, generation, record)
        return True

    def revoke(self, spec):
        """Fence the entire sequence. Exceptions mean revocation is unconfirmed."""
        blob, generation, record = self._bound(spec)
        if not record["revoked"]:
            record["revoked"] = True
            self._write(blob, generation, record)
        return any(item["state"] == "committed" for item in record["stages"])
