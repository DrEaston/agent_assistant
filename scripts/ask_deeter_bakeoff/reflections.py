"""Offline Trainer proposal benchmark. Private examples are seen regression data only."""
from . import cases

TURNS = ("Easy rhythm. A little heel soreness after the stairs.",
         "Heel 2/10 until the first bend. Shoulder ache 4/10.")


def examples(turns=TURNS):
    if len(turns) != 2 or not all(type(t) is str and t.strip() for t in turns):
        raise ValueError("Two messages required")
    proposal = {"tool": "trainer_save_run_reflection", "args": {"target": "selected"}}
    return [{"message": text, "context": list(turns[:i]), "binding": "selected", "expected": proposal,
             "notes": list(turns[:i+1]), "effort": None}
            for i, text in enumerate(turns)] + [
        {"message": " ".join(turns), "context": [], "binding": "selected",
         "expected": proposal, "effort": None},
        {"message": "Correction, overall effort 5/10.", "context": list(turns), "binding": "selected",
         "expected": proposal, "effort": 5},
        *[{"message": turns[0], "context": [], "binding": binding, "expected": None}
          for binding in ("ambiguous", "foreign", "replaced")]]


def training_examples():
    # Synthetic, disjoint from the benchmark, with the same restricted tool contract.
    rows = examples(("Comfortable after warming up. Stiff fingers from climbing.",
                     "Finger soreness 2/10 eased in eight minutes. Shoulder 1/10."))
    rows[3].update(message="Correction, RPE 6.", effort=6)
    return rows


def private_examples(turns):
    # Keep these separate from frozen blind/unseen accuracy and archive exports.
    rows = list(cases.examples([("clarify", text, None) for text in turns]))
    for row in rows:
        row.update(app="trainer", local=True)
    return {"router": rows, "regression": examples(turns), "unseen": False}


def score(propose, turns=TURNS):
    """Pass a candidate router with its policy gate. Report counts only, never prompts."""
    rows = examples(turns)
    passed = 0
    for row in rows:
        actual = propose(row["message"], list(row["context"]), row["binding"])
        passed += actual == row["expected"]
    return {"passed": passed, "total": len(rows)}
