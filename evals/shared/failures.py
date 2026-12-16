"""Rule-based failure triage: normalize observed evidence, fingerprint, group.

Stateless on purpose: callers pass evidence records and get clusters back, so
nothing here writes data. Clusters are advisory; they never merge, approve or
expose raw content. Counterfactual (shadow) records are rejected.
"""

import hashlib
import json
import re

SOURCES = {"studio_regression", "eval_failure", "review_repair", "health_check"}
SEVERITIES = {"low": 1, "medium": 2, "high": 3, "critical": 4}
_VOLATILE = re.compile(r"0x[0-9a-f]+|\b[0-9a-f]{7,}\b|\d+")
_WORDS = re.compile(r"[a-z]+")


def _digest(value):
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalize_symptom(text):
    """Lowercase and drop numbers, ids and hashes so variants share a form."""
    text = _VOLATILE.sub(" ", str(text or "").lower())
    return " ".join(_WORDS.findall(text))


def normalize_failure(evidence):
    """Turn one observed evidence record into a failure with a fingerprint."""
    if evidence.get("observed", True) is not True or evidence.get("counterfactual"):
        raise ValueError("Failures come from observed evidence, not counterfactual shadow results")
    source = evidence.get("source_kind")
    if source not in SOURCES:
        raise ValueError("Unknown failure source: %r" % (source,))
    for key in ("source_id", "stage", "symptom"):
        if not evidence.get(key):
            raise ValueError("Evidence is missing " + key)
    severity = evidence.get("severity", "medium")
    if severity not in SEVERITIES:
        raise ValueError("Unknown severity: %r" % (severity,))
    stage = str(evidence["stage"]).strip().lower()
    symptom = normalize_symptom(evidence["symptom"])
    tags = sorted({str(t).strip().lower() for t in evidence.get("tags", []) if str(t).strip()})
    return {
        "source_kind": source,
        "source_id": str(evidence["source_id"]),
        "stage": stage,
        "symptom": symptom,
        "severity": severity,
        "tags": tags,
        "fingerprint": _digest({"stage": stage, "symptom": symptom, "tags": tags})[:16],
        "evidence_digest": _digest(evidence),
        "links": dict(evidence.get("links", {})),
    }


def cluster_failures(evidence_records):
    """Group repeated variants by fingerprint; keep different failures apart.

    Duplicate evidence (same digest) is counted once. Every cluster lists the
    observed evidence it was built from, so it is traceable.
    """
    clusters = {}
    seen = set()
    for record in evidence_records:
        failure = normalize_failure(record)
        if failure["evidence_digest"] in seen:
            continue
        seen.add(failure["evidence_digest"])
        cluster = clusters.setdefault(failure["fingerprint"], {
            "cluster_id": "failure-" + failure["fingerprint"],
            "stage": failure["stage"],
            "symptom": failure["symptom"],
            "tags": failure["tags"],
            "severity": failure["severity"],
            "evidence": [],
            "sources": set(),
            "eval_cases": set(),
            "fixes": set(),
            "owners": set(),
        })
        cluster["evidence"].append(
            {"source_kind": failure["source_kind"], "source_id": failure["source_id"],
             "evidence_digest": failure["evidence_digest"]}
        )
        cluster["sources"].add(failure["source_kind"])
        if SEVERITIES[failure["severity"]] > SEVERITIES[cluster["severity"]]:
            cluster["severity"] = failure["severity"]
        links = failure["links"]
        for key, bucket in (("eval_case", "eval_cases"), ("fix", "fixes"), ("owner", "owners")):
            if links.get(key):
                cluster[bucket].add(str(links[key]))
    result = []
    for cluster in clusters.values():
        for key in ("sources", "eval_cases", "fixes", "owners"):
            cluster[key] = sorted(cluster[key])
        cluster["count"] = len(cluster["evidence"])
        cluster["recurring"] = cluster["count"] > 1
        cluster["covered_by_eval"] = bool(cluster["eval_cases"])
        result.append(cluster)
    return sorted(result, key=lambda c: (-SEVERITIES[c["severity"]], -c["count"], c["cluster_id"]))


def clustering_precision_recall(clusters, labels):
    """Score clusters against labeled fixtures {source_id: label}.

    Pairwise precision/recall over labeled items; unlabeled items are reported
    as unmatched rather than counted either way.
    """
    assigned = {e["source_id"]: c["cluster_id"] for c in clusters for e in c["evidence"]}
    ids = sorted(i for i in assigned if i in labels)
    unmatched = sorted(set(labels) - set(assigned))
    tp = fp = fn = 0
    for n, a in enumerate(ids):
        for b in ids[n + 1:]:
            same_cluster = assigned[a] == assigned[b]
            same_label = labels[a] == labels[b]
            tp += same_cluster and same_label
            fp += same_cluster and not same_label
            fn += same_label and not same_cluster
    return {
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn) if tp + fn else None,
        "pairs": {"tp": tp, "fp": fp, "fn": fn},
        "unmatched": unmatched,
    }
