"""Private, durable Lab evidence outbox. Only validated trial batches go on the wire."""
import json
from pathlib import Path
import re

from core.chat import lab_trials as trials
from core.chat.lab_recipes import HELDOUT_ADAPT, HELDOUT_HYBRID
from core.chat.lab_scoring import HELDOUT_GROUPS, RADII, METRICS, sections
from scripts.research_artifacts import write_json
from scripts import lab_backup

ROOT = Path(__file__).resolve().parents[1]
ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError)


def read(path):
    if not lab_backup.regular(path) or path.stat().st_size > 4_000_000:
        raise ValueError("Unsafe evidence file")
    return json.loads(path.read_text(encoding="utf8"))


def collect(out, rid, card):
    rows = []
    complete = True

    def add(index, group, settings, metrics, selected=False):
        nonlocal complete
        row = dict(ordinal=index, evaluation=group, settings=settings, selected=selected,
                   metrics={k: v for k, v in metrics.items() if k in METRICS})
        if trials.valid_row(rid, row) and len(rows) < trials.MAX_ROWS:
            rows.append(row)
        else:
            complete = False

    if rid == "ask_qlora_sweep":
        try:
            best = read(out / "champion.json")
        except ERRORS:
            best, complete = {}, False
        for i in range(12):
            folder = f"adapter-{i:02d}"
            try:
                result = read(out / folder / "result.json")
                if result["checkpoint"] != folder or (best and best["run_id"] != result["run_id"]):
                    raise ValueError("Mismatched sweep")
                config = result["config"]
                settings = {k: config[k] for k in ("rank", "clarify_weight", "examples")}
                settings["arm"] = trials.ARMS.index(config["arm"])
                for group in trials.SPLITS:
                    if group in result["scores"]:
                        add(i, group, settings, result["scores"][group], folder == best.get("checkpoint"))
            except ERRORS:
                complete = False
        complete &= len(rows) == 36 and any(r["selected"] for r in rows)
    elif rid == "ask_hybrid_sweep":
        grid = read(out / "trials.json")
        try:
            best = read(out / "champion.json")
        except ERRORS:
            best, complete = {}, False
        for i, trial in enumerate(grid[:120]):
            try:
                selected = best.get("backend") == trial["backend"] and best.get("thresholds") == trial["cuts"]
                cosine, margin, clarify = trial["cuts"]
                settings = dict(backend=trials.BACKENDS.index(trial["backend"]), cosine=cosine,
                                margin=margin, clarify=clarify)
                add(i, "dev", settings, trial["dev"], selected)
                if selected:
                    for group in ("blind", "unseen"):
                        if group in card:
                            add(i, group, settings, card[group], True)
            except ERRORS:
                complete = False
        complete &= len(grid) in (60, 120) and len(rows) == len(grid) + 2
    elif rid == "calcium_eval_calibrate":
        for i, radius in enumerate(RADII):
            try:
                data = read(out / f"radius-{radius}" / "scorecard.json")
                for j, method in enumerate(trials.METHODS[:3]):
                    add(i*3+j, "calibration", dict(radius=radius, method=j), data[method])
            except ERRORS:
                complete = False
    elif rid in HELDOUT_GROUPS:
        for name, metrics in card.items():
            number, method = name.split("-")
            loss = "anscombe_l1" if rid == HELDOUT_ADAPT else "default"
            if rid == HELDOUT_HYBRID and method in HELDOUT_GROUPS[rid][:-2]:
                loss = "jump_l1" if method == "JumpL1Target" else "hybrid_l1"
            add(len(rows), "recording", dict(window=8, loss=trials.LOSSES.index(loss),
                                              recording=int(number[1:]), method=trials.METHODS.index(method)), metrics)
    elif rid.startswith("calcium_"):
        groups = sorted({name.rsplit("-", 1)[0] for name in sections(rid) if name.startswith("k")})
        for label in groups or ["k2-charbonnier_jump" if rid == "calcium_v2_bakeoff" else "k2-default"]:
            window, loss = label.split("-")
            folder = out / label if groups else out
            recordings = [(0, folder)] + sorted(
                (int(p.name[10:]), p) for p in folder.glob("recording-*")
                if re.fullmatch(r"recording-[1-9][0-9]{0,2}", p.name))
            for number, recording in recordings:
                try:
                    data = read(recording / "scorecard.json")
                    for j, name in enumerate(trials.METHODS):
                        if name in data:
                            add(len(rows), "recording", dict(window=int(window[1:]), loss=trials.LOSSES.index(loss),
                                                             recording=number, method=j), data[name])
                except ERRORS:
                    complete = False
    else:
        for i, name in enumerate(sections(rid)):
            if name in card:
                add(0 if rid == "ask_kiwi_cascade" else i, name, {}, card[name])
    return rows, complete


def journal_change(runner, data):
    """Bind before launch and persist evidence before terminal acknowledgement."""
    saved = runner.saved if "event" in data else data
    run = saved.get("id", "")
    if not re.fullmatch("[a-f0-9]{16}", run) or not trials.DIGEST.fullmatch(saved.get("version", "")):
        return
    root = runner.journal.parent / saved["checkpoint"]
    if root.parent != runner.journal.parent or not root.name.startswith("dieter-lab-") or root.is_symlink():
        return
    path = root / "lab-manifest.json"
    if "event" not in data:
        if path.exists() or (runner.saved and runner.saved.get("checkpoint") == root.name):
            return
        revision = ""
        try:
            release = (ROOT / "lab-revision.txt").read_text().strip()
            if trials.REVISION.fullmatch(release):
                revision = release
        except OSError:
            pass
        write_json(path, dict(schema=1, run=run, recipe=data["recipe"], version=data["version"],
                              revision=revision, output="out"))
        return
    event = data["event"]
    manifest = read(path)
    if (event["run"] != run or manifest["run"] != run or saved["recipe"] != manifest["recipe"]
            or event["version"] != manifest["version"]):
        return
    try:
        rows, complete = collect(root / "out", saved["recipe"], event["scorecard"])
    except ERRORS:
        rows, complete = [], False
    metadata = {k: manifest[k] for k in ("schema", "run", "recipe", "version", "revision")}
    for start in range(0, len(rows), trials.BATCH):
        batch = dict(metadata, offset=start, total=len(rows), complete=complete and event["state"] == "completed",
                     rows=rows[start:start + trials.BATCH])
        if trials.valid(batch):
            write_json(runner.journal.parent / "trial-queue" / f"{run}-{start:04d}.json", batch)
    manifest["batches"] = len(range(0, len(rows), trials.BATCH))
    manifest["state"] = event["state"]
    clip = lab_backup.clip_digest(root, manifest)
    if clip:
        manifest["clip_sha256"] = clip
    write_json(path, manifest)
    if not (runner.journal.parent / "drive.json").exists():
        write_json(runner.journal.parent / "backup-status" / (run + ".json"),
                   lab_backup.backup_event(manifest, "authorization"))
    runner.next_backup = 0


def save(runner, data):
    if runner.journal:
        try:
            journal_change(runner, data)
        except ERRORS:
            # A missing companion file must never convert a scored run to a failure.
            pass


def outgoing(runner):
    if not runner.journal:
        return []
    if (runner.journal.parent / "drive.json").is_file():
        lab_backup.schedule(runner)
    for path in sorted((runner.journal.parent / "trial-queue").glob("*.json")):
        try:
            batch = read(path)
            if trials.valid(batch):
                runner.pending_trial = (path, trials.receipt(batch))
                return [{"trials": batch}]
        except ERRORS:
            continue
    for path in sorted((runner.journal.parent / "backup-status").glob("*.json")):
        try:
            data = read(path)
            if trials.valid_backup(data):
                runner.pending_backup = (path, trials.receipt(data))
                return [{"backup": data}]
        except ERRORS:
            continue
    return []


def acknowledge(runner, directive):
    backup = getattr(runner, "pending_backup", None)
    if backup and directive.get("backup_ack") == backup[1]:
        try:
            if trials.receipt(read(backup[0])) == backup[1]:
                backup[0].replace(backup[0].with_suffix(".sent"))
            runner.pending_backup = None
        except ERRORS:
            pass
    pending = getattr(runner, "pending_trial", None)
    if pending:
        path, expected = pending
        ack = directive.get("trial_ack")
        if ack in (expected, "conflict-" + expected):
            try:
                path.replace(path.with_suffix(".sent" if ack == expected else ".conflict"))
                runner.pending_trial = None
            except OSError:
                pass
