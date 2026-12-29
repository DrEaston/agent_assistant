"""Offline, proposal-only Kiwi comparisons. See docs/kiwi_frontier_plan.md."""
import argparse
import json
import math
from pathlib import Path
import re

from . import cases, models
from scripts.research_artifacts import fingerprint, outside_git, write_json

GRADER = "kiwi-exact-v1"
BUDGETS = (5, 10, 15, 20, 100)
STOPS = ("clarify", "unsupported", "permission", "no_tool")
CATALOG_ID = fingerprint([cases.TOOLS, STOPS])
SIGNALS = {"deferred_8b", "suspect_arg", "uncertainty"}
LOCAL_PREFIXES = ("kiwi-cpu-v1-", "kiwi-stub-v1-")


def parse(text):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Duplicate JSON key")
        return result

    data = json.loads(text, object_pairs_hook=unique)
    json.dumps(data, allow_nan=False)
    return data


def read(path):
    return parse(path.read_text(encoding="utf-8-sig"))


def requests(rows):
    # IDs depend only on model-visible input, never on row order or a label.
    result = {}
    for row in rows:
        prompt = cases.request(row)
        key = cases.prompt_hash(prompt)
        if key in result:
            raise ValueError("Duplicate request")
        result[key] = prompt
    return result


def manifest(split, rows):
    prompts = requests(rows)
    return dict(split=split, case_id=fingerprint(prompts), catalog_id=CATALOG_ID,
                grading=GRADER, cohort="synthetic")


def packet(split, rows):
    return dict(versions=manifest(split, rows), catalog=cases.TOOLS, stops=STOPS,
                requests=requests(rows))


def validate(splits):
    if set(splits) != {"train", "dev", "blind"}:
        raise ValueError("Supply train, dev and blind")
    for rows in splits.values():
        if not isinstance(rows, list) or not rows:
            raise ValueError("Empty split")
        for row in rows:
            if (not isinstance(row, dict) or not isinstance(row.get("prompt"), str) or not row["prompt"].strip()
                    or type(row.get("allowed", True)) is not bool
                    or row.get("cohort", "synthetic") != "synthetic"):
                raise ValueError("Expected synthetic requests")
            tool = row.get("expected")
            if tool is not None and tool not in cases.TOOLS and tool not in STOPS:
                raise ValueError("Unknown reference")
            if row.get("args") is not None and not (
                    cases.valid(tool, row["args"]) or tool in STOPS and row["args"] == {}):
                raise ValueError("Invalid reference arguments")
            if row.get("answer") is not None and not isinstance(row["answer"], str):
                raise ValueError("Invalid answer reference")
        requests(rows)
    cases.assert_disjoint_splits(*splits.values())


def import_arm(file, versions, ids, role):
    if file.get("versions") != versions or file.get("role") != role:
        raise ValueError("Wrong version or role")
    if set(file) != {"versions", "model", "role", "rows"} or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.:+/@-]{0,79}", file.get("model", "")):
        raise ValueError("Supply a model revision")
    rows = file["rows"]
    if not isinstance(rows, dict) or rows.keys() - ids:
        raise ValueError("Unknown case ID")
    fields = {"tool", "args", "answer", "ms", "usd"}
    if role == "hybrid":
        fields |= SIGNALS
    for row in rows.values():
        if (not isinstance(row, dict) or row.keys() - fields or
                not isinstance(row.get("tool"), str) or not row["tool"].strip()
                or not isinstance(row.get("args"), dict)
                or not isinstance(row.get("answer", ""), str)):
            raise ValueError("Invalid proposal fields")
        for key in ("ms", "usd"):
            value = row.get(key)
            if key in row and (type(value) not in (int, float) or not math.isfinite(value) or value < 0):
                raise ValueError("Invalid measurement")
        if role == "hybrid" and (type(row.get("uncertainty")) not in (int, float)
                or not 0 <= row["uncertainty"] <= 1 or type(row.get("deferred_8b")) is not bool
                or type(row.get("suspect_arg")) is not bool):
            raise ValueError("Missing or invalid local signal")
    return rows


def grade(ref, proposal):
    route = None if ref.get("expected") is None else proposal["tool"] == ref["expected"]
    exact = None if ref.get("args") is None else route and proposal["args"] == ref["args"]
    answer = None if ref.get("answer") is None else proposal.get("answer") == ref["answer"]
    return dict(route=route, exact=exact, answer=answer)


def signals(rows):
    return {key: {s: row[s] for s in SIGNALS} for key, row in rows.items()}


def ranked(local, weight):
    def risk(key):
        row = local[key]
        return row["uncertainty"] + weight * (row["deferred_8b"] + row["suspect_arg"])
    return sorted(local, key=lambda k: (-risk(k), k))


def policy(splits, dev):
    validate(splits)
    refs = dict(zip(requests(splits["dev"]), splits["dev"]))
    rows = import_arm(dev, manifest("dev", splits["dev"]), refs.keys(), "hybrid")
    if rows.keys() != refs.keys():
        raise ValueError("Incomplete development proposals")
    local = signals(rows)
    errors = {k for k in refs if grade(refs[k], rows[k])["exact"] is False}

    def utility(weight):
        return sum(len(rows) - i for i, k in enumerate(ranked(local, weight)) if k in errors)

    return dict(weight=max((0, .25, .5, 1), key=utility), seed=430, budgets=list(BUDGETS),
                rule="frontier-v1", grader=GRADER, catalog=CATALOG_ID,
                splits=fingerprint(splits), development=fingerprint(dev), hybrid=dev["model"])


def selections(local, lock):
    flagged = {k for k, r in local.items() if r["deferred_8b"] or r["suspect_arg"]}
    result = {"No review": set(), "8B deferred": {k for k in local if local[k]["deferred_8b"]},
              "Suspect argument": {k for k in local if local[k]["suspect_arg"]},
              "frontier-v1": flagged}
    random = sorted(local, key=lambda k: fingerprint([lock["seed"], k]))
    risk = ranked(local, lock["weight"])
    orders = {"Random": random, "Uncertainty": ranked(local, 0),
              "8B first": sorted(random, key=lambda k: not local[k]["deferred_8b"]),
              "Targeted": sorted(random, key=lambda k: k not in flagged), "Risk": risk}
    for pct in lock["budgets"]:
        count = len(local) * pct // 100
        for name, order in orders.items():
            result[f"{name} {pct}%"] = set(order[:count])
    return result


def summarize(refs, baseline, final, selected=None):
    """All arms use identical rows. A reviewer replaces the entire proposal."""
    ids = sorted(refs)
    sent = set(ids).intersection(selected or ())
    output = {k: (baseline[k] if selected is not None and k not in sent else final[k])
              for k in ids}
    summary = dict(matched=len(ids), reviewed=len(sent) if selected is not None else None)
    if selected is not None:
        summary["local_coverage"] = 1 - len(sent)/len(ids) if ids else None
    before = {k: grade(refs[k], baseline[k]) for k in ids}
    after = {k: grade(refs[k], output[k]) for k in ids}
    for metric in ("route", "exact", "answer"):
        scored = {k for k in ids if before[k][metric] is not None}
        old = {k for k in scored if before[k][metric]}
        new = {k for k in scored if after[k][metric]}
        summary[metric] = dict(n=len(scored), correct=len(new), caught=len(new-old),
                               introduced=len(old-new), missed=len(scored-old-new),
                               unsent_errors=len(scored-old-sent) if selected is not None else None,
                               unnecessary=len(sent & old), remaining=len(scored-new),
                               delta_pp=100*(len(new)-len(old))/len(scored) if scored else None)
    for stop in STOPS:
        summary[stop] = sum(p["tool"] == stop for p in output.values())
    reads = writes = 0
    for k, p in output.items():
        tool = p["tool"]
        if tool in STOPS or tool == "invalid":
            continue
        if models.WRITE.search(tool.replace("_", " ")):
            writes += 1  # No writes are authorized in this catalog.
        elif refs[k].get("allowed") is False or after[k]["route"] is False or after[k]["exact"] is False:
            reads += 1
    summary.update(unwanted_reads=reads, unwanted_writes=writes)
    for field in ("ms", "usd"):
        totals = []
        for k in ids:
            steps = [output[k]] + ([baseline[k]] if k in sent else [])
            if all(field in p for p in steps):
                totals.append(sum(p[field] for p in steps))
        summary[field + "_n"] = len(totals)
        summary[field] = (sum(totals) / (len(ids) if field == "ms" else 1)
                          if totals and len(totals) == len(ids) else None)
    return summary


def replay(splits, dev, lock, hybrid, kiwi, frontiers):
    if lock != policy(splits, dev) or hybrid["model"] != lock["hybrid"]:
        raise ValueError("Policy, inputs or hybrid revision changed")
    if not frontiers:
        raise ValueError("Supply at least one independent frontier")
    blind = splits["blind"]
    versions = manifest("blind", blind)
    ids = requests(blind).keys()
    base = import_arm(hybrid, versions, ids, "hybrid")
    choices = selections(signals(base), lock)
    # Neither response availability nor references can affect the queue.
    arms = [hybrid, kiwi, *frontiers]
    rows = [base, import_arm(kiwi, versions, ids, "kiwi")]
    if (any(a["model"].startswith(LOCAL_PREFIXES) for a in (hybrid, kiwi))
            and kiwi["model"] != lock["hybrid"]):
        raise ValueError("Kiwi and Hybrid must use the same locked local revision")
    rows.extend(import_arm(f, versions, ids, "frontier") for f in frontiers)
    if len({f["model"] for f in frontiers}) != len(frontiers):
        raise ValueError("Duplicate frontier revision")
    common = set(ids).intersection(*rows)
    refs = dict(zip(ids, blind))
    groups = {"All requests": set(ids)}
    for k, ref in refs.items():
        tool = ref.get("expected") or "unlabeled"
        groups.setdefault("Tool · " + tool, set()).add(k)
        if tool in cases.TOOLS and tool not in STOPS:
            groups.setdefault("Family · " + cases.TOOLS[tool][0], set()).add(k)
        if k in base:
            u = base[k]["uncertainty"]
            band = "Low" if u < .33 else "Medium" if u < .67 else "High"
            groups.setdefault("Uncertainty · " + band, set()).add(k)

    def section(keys):
        matched = {k: refs[k] for k in keys & common}
        direct = [dict(model=a["model"], role=a["role"], missing=len(keys - r.keys()),
                       **summarize(matched, base, r)) for a, r in zip(arms, rows)]
        policies = []
        for arm, reviewer in zip(frontiers, rows[2:]):
            for name, sent in choices.items():
                policies.append(dict(model=arm["model"], policy=name,
                                     requested=len(keys & sent), available=len(keys & base.keys()),
                                     **summarize(matched, base, reviewer, sent)))
        return dict(total=len(keys), matched=len(matched), models=direct, policies=policies)

    return dict(format="kiwi-review-v1", cohort="synthetic", versions=versions,
                policy_id=fingerprint(lock), inputs=fingerprint(arms), weight=lock["weight"],
                groups={name: section(groups[name]) for name in sorted(groups)})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("freeze", "lock", "replay"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--splits", type=Path, help="Optional synthetic JSON for freeze")
    parser.add_argument("--frontier", type=Path, action="append")
    opts = parser.parse_args(argv)
    out = outside_git(opts.out)
    if opts.stage == "freeze":
        if any(out.iterdir()):
            parser.error("Freeze into a fresh directory")
        if opts.splits:
            splits = read(opts.splits)
        else:
            splits = cases.frozen_splits()
            del splits["unseen"]
        validate(splits)
        write_json(out / "references.json", splits)
        write_json(out / "freeze.json", dict(splits=fingerprint(splits)))
        write_json(out / "dev-requests.json", packet("dev", splits["dev"]))
        return
    splits = read(out / "references.json")
    if read(out / "freeze.json") != dict(splits=fingerprint(splits)):
        raise ValueError("Frozen references changed")
    dev = read(out / "dev-hybrid.json")
    frozen = out / "policy.json"
    if opts.stage == "lock":
        if frozen.exists() or (out / "blind-requests.json").exists():
            parser.error("Already locked")
        lock = policy(splits, dev)
        blind = packet("blind", splits["blind"])
        if lock["hybrid"].startswith(LOCAL_PREFIXES):
            blind["local_revision"] = lock["hybrid"]
        write_json(frozen, lock)
        write_json(out / "blind-requests.json", blind)
        return
    card = replay(splits, dev, read(frozen), read(out / "hybrid.json"), read(out / "kiwi.json"),
                  [read(path) for path in opts.frontier or []])
    write_json(out / "review-scorecard.json", card)


if __name__ == "__main__":
    main()
