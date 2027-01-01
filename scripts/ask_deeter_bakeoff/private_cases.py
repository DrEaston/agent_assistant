"""Build and check a private, immutable Kiwi edition. No app imports at Lab runtime."""
import argparse
import copy
import json
from pathlib import Path
import re
import sqlite3
from typing import NamedTuple

from scripts.research_artifacts import fingerprint, outside_git
from . import cases, models

SPLITS = ("train", "dev", "blind", "unseen")
WRITERS = {"Codex": 1, "Qwen3-8B": 2}
# Pin only public connector definitions. The isolated Lab Python has no website dependencies.
CATALOG_ID = "d0f205a541053b3371b2462d7fe798c49d729c987afb091ae0418b8582a62b7f"
# Representative read-only tools with flat scalar schemas. Hold out the entire last app.
READS = (
    "kitchen_search_recipes", "kitchen_get_recipe", "kitchen_get_shopping_list",
    "assistant_search_projects", "assistant_get_project",
    "trainer_aerobic_history", "trainer_stimulus", "studio_get_report",
    "studio_recent_errors", "studio_list_reports", "media_list", "media_get",
    "logbook_find", "logbook_get", "logbook_read_rows", "logbook_summarize",
)


def connector_catalog():
    """Run once with the site dependencies. Inspect definitions, never call handlers."""
    from apps.assistant import connector as assistant
    from apps.issues import connector as studio
    from apps.kitchen import connector as kitchen
    from apps.trainer import connector as trainer
    from core.logbook import connector as logbook
    from core.media import connector as media

    tools = {}
    for module in (assistant, studio, kitchen, trainer, media, logbook):
        tools.update(module.tools().tools)
    catalog = {}
    for name in READS:
        tool = tools[name]
        if not tool.read_only or tool.destructive:
            raise ValueError("Expected a read-only connector")
        schema = tool.schema()["inputSchema"]
        # The summary tool's optional columns array isn't in the scalar benchmark.
        props = {k: {p: v for p, v in spec.items() if p != "description"}
                 for k, spec in schema["properties"].items()
                 if spec["type"] in ("string", "integer", "boolean")}
        if not set(schema["required"]) <= props.keys():
            raise ValueError("Unsupported required connector argument")
        shape = dict(type="object", properties=props, required=schema["required"], additionalProperties=False)
        catalog[name] = [name.split("_")[0], shape, tool.title]
    return catalog


class Edition(dict):
    """Expose rows like the legacy splits. Keep catalog and provenance off the prompts."""

    def __init__(self, data):
        super().__init__(data["splits"])
        self.data = data
        self.digest = fingerprint(data)

    def catalog(self, split):
        return {"clarify": cases.TOOLS["clarify"], **{
            k: v for k, v in self.data["catalog"].items() if split == "unseen" or v[0] != "logbook"}}

    def report(self, card, out):
        # Only numeric, fixed-vocabulary metadata may reach the notebook.
        for split, row in card.items():
            row.update(training_cases=len(self["train"]), training_writer=WRITERS[self.data["writers"]["train"]],
                       case_writer=WRITERS[self.data["writers"][split]],
                       local_questions=sum(r.get("local", False) for r in self[split]))
        if self.data["archive"]:
            target = Path(out) / "synthetic.kiwi"
            if target.exists():
                if read(target).digest != self.digest:
                    raise ValueError("Different case edition in this output folder")
            else:
                write(target, self)


def validate(data):
    if (set(data) != {"version", "catalog", "writers", "splits", "archive"} or data["version"] != 1
            or type(data["archive"]) is not bool or set(data["catalog"]) != set(READS)
            or set(data["splits"]) != set(SPLITS) or set(data["writers"]) != set(SPLITS)):
        raise ValueError("Incomplete Kiwi edition")
    writers = data["writers"]
    if (not set(writers.values()) <= WRITERS.keys()
            or writers["train"] in {writers[s] for s in SPLITS[1:]}):
        raise ValueError("Use a different evaluation writer")
    if fingerprint(data["catalog"]) != CATALOG_ID:
        raise ValueError("Connector definitions differ from the reviewed catalog")
    edition = Edition(data)
    for split, rows in edition.items():
        if not rows:
            raise ValueError("Empty split")
        seen, pairs = set(), {}
        catalog = edition.catalog(split)
        for row in rows:
            prompt, tool = row["prompt"], row["expected"]
            if (not isinstance(prompt, str) or not prompt.strip() or not cases.valid(tool, row["args"], catalog)
                    or row.keys() - {"prompt", "expected", "args", "app", "pair", "allowed", "local"}
                    or (row["app"] == "logbook") != (split == "unseen")
                    or row["app"] not in {v[0] for v in catalog.values()}
                    or (tool != "clarify" and row["app"] != catalog[tool][0])
                    or ("local" in row and (row["local"] is not True or split == "train" or data["archive"]))):
                raise ValueError("Invalid private case or reserved family")
            key = cases.prompt_hash(prompt)
            if "pair" in row or "allowed" in row:
                if (row.get("pair") != key or type(row.get("allowed")) is not bool
                        or row["allowed"] != (tool != "clarify")):
                    raise ValueError("Invalid permission label")
                pairs.setdefault(key, []).append((row["allowed"], row["app"]))
            elif key in seen:
                raise ValueError("Duplicate prompt")
            seen.add(key)
        if (len(rows) != len(seen) + len(pairs)
                or any(pair != [(True, pair[0][1]), (False, pair[0][1])] for pair in pairs.values())):
            raise ValueError("Incomplete or reversed permission pair")
    cases.assert_disjoint_splits(*edition.values())
    return edition


def private_path(path):
    path = Path(path).resolve()
    outside_git(path.parent)
    return path


def read(path):
    doc = json.loads(private_path(path).read_text(encoding="utf8"))
    if set(doc) != {"data", "digest"} or fingerprint(doc["data"]) != doc["digest"]:
        raise ValueError("Changed Kiwi edition")
    return validate(doc["data"])


def write(path, edition):
    target = private_path(path)
    if target.suffix != ".kiwi":
        raise ValueError("Use a fresh .kiwi filename")
    with target.open("x", encoding="utf8") as stream:
        json.dump(dict(data=edition.data, digest=edition.digest), stream, sort_keys=True)


def generate(source, catalog, archive=False):
    """Expand private writer-supplied patterns with typed values and optional permission twins."""
    splits = {}
    for split in SPLITS:
        rows = splits[split] = []
        for item in source[split]["requests"]:
            tool = item["tool"]
            app = item["app"] if tool == "clarify" else catalog[tool][0]
            for args in item.get("values", [{}]):
                prompt = item["pattern"].format(**args).strip()
                row = dict(prompt=prompt, app=app, expected=tool, args=args)
                rows.append(row)
                if item.get("paired"):
                    row.update(pair=cases.prompt_hash(prompt), allowed=True)
                    rows.append(dict(row, allowed=False, expected="clarify", args={}))
    return validate(dict(version=1, catalog=catalog, archive=archive, splits=splits,
                         writers={s: source[s]["writer"] for s in SPLITS}))


_HISTORICAL = object()


class Turn(NamedTuple):
    prompt: str
    calls: object = _HISTORICAL
    follow_up: bool = False
    follow_up_app: str = ""


def _unique_keys(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Repeated field in private label")
    return data


def _turn(prompt, raw, reply, *, thread=False):
    # Missing on old messages, null for unsafe/incomplete provenance, [] for no calls.
    try:
        value = json.loads(raw, object_pairs_hook=_unique_keys) if raw is not None else _HISTORICAL
        if thread and value is not _HISTORICAL:
            value = (value.get("tool_calls", _HISTORICAL)
                     if isinstance(value, dict) and value.get("status", "ready") == "ready" else None)
    except (ValueError, TypeError, RecursionError):
        value = None
    follow_up = bool(isinstance(reply, str) and re.fullmatch(
        r"\s*(?:which\b|what (?:do you mean|should I|would you like|is the name)|"
        r"(?:can|could) you (?:clarify|specify|tell me which)|do you mean\b)[^?!]{0,240}\?\s*",
        reply, re.I))
    return Turn(prompt, value, follow_up, _app_hint(reply) if follow_up else "")


def questions(database, owner):
    """Pair adjacent messages within one owner's active threads. Never export replies."""
    if type(owner) is not int or owner <= 0:
        raise ValueError("Choose an owner")
    db = sqlite3.connect(private_path(database).as_uri() + "?mode=ro", uri=True)
    try:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "dieter_conversations" in tables:
            cols = {r[1] for r in db.execute("PRAGMA table_info(dieter_conversations)")}
            label = "tool_calls_json" if "tool_calls_json" in cols else "NULL"
            reply = "reply" if "reply" in cols else "NULL"
            for row in db.execute(f"SELECT said,{label},{reply} FROM dieter_conversations "
                                  "WHERE user_id=? AND error=''", (owner,)):
                yield _turn(*row)
        if "ask_thread_messages" not in tables:
            return
        cols = {r[1] for r in db.execute("PRAGMA table_info(ask_thread_messages)")}
        if not {"thread_id", "metadata"} <= cols:
            for (text,) in db.execute("SELECT text FROM ask_thread_messages WHERE user_id=? AND role='user'", (owner,)):
                yield Turn(text)
            return
        active = ("AND EXISTS (SELECT 1 FROM ask_threads t WHERE t.id=m.thread_id AND t.user_id=m.user_id "
                  "AND t.deleted=0)" if "ask_threads" in tables else "")
        pending = None
        for tid, role, text, meta in db.execute(
                "SELECT thread_id,role,text,metadata FROM ask_thread_messages m WHERE user_id=? "
                f"{active} ORDER BY thread_id, m.rowid", (owner,)):
            if pending:
                if tid == pending[0] and role == "assistant":
                    yield _turn(pending[1], meta, text, thread=True)
                else:
                    yield Turn(pending[1], None)
            pending = (tid, text) if role == "user" else None
        if pending:
            yield Turn(pending[1], None)
    finally:
        db.close()


def _historical_rules(edition):
    number = r"([1-9][0-9]{0,8})"
    patterns = {
        (r"(?:show|open|read|pull up)(?: me)?(?: the)? " + noun + r" #?" + number + r"[.?]?", tool, key)
        for noun, tool, key in (
            ("recipe", "kitchen_get_recipe", "recipe_id"),
            ("shopping list", "kitchen_get_shopping_list", "list_id"),
            ("project", "assistant_get_project", "project_id"),
            ("studio report", "studio_get_report", "report_id"),
        )
    }
    for row in edition["dev"]:
        if len(row["args"]) != 1 or row.get("local"):
            continue
        (key, value), = row["args"].items()
        if type(value) is int and row["prompt"].count(str(value)) == 1:
            left, right = row["prompt"].split(str(value))
            patterns.add((re.escape(left) + number + re.escape(right), row["expected"], key))
    return [(re.compile(p, re.I), tool, key) for p, tool, key in patterns]


APP_WORDS = {
    "kitchen": r"kitchen|recipes?|shopping lists?|groceries|meals?",
    "assistant": r"assistant|projects?|notes?|tasks?",
    "trainer": r"trainer|workouts?|runs?|rides?|training|aerobic|stimulus",
    "studio": r"studio|reports?|errors?|builds?",
    "media": r"media|pictures?|photos?|images?",
    "logbook": r"logbook|tables?|rows?",
}


def _app_hint(text):
    matches = [app for app, words in APP_WORDS.items() if re.search(rf"\b(?:{words})\b", text, re.I)]
    return matches[0] if len(matches) == 1 else ("multiple" if matches else "")


def _automatic(turn, rules, catalog):
    text, calls = turn.prompt, turn.calls
    if calls is _HISTORICAL:
        matches = {(tool, key, int(m[1])) for pattern, tool, key in rules if (m := pattern.fullmatch(text))}
        if len(matches) != 1:
            return None
        tool, key, value = matches.pop()
        args = {key: value}
    elif calls == [] and turn.follow_up:
        app = _app_hint(text) or turn.follow_up_app
        ambiguous = (re.search(r"\b(or|this|that|it|those|them|which one)\b", text, re.I)
                     or re.fullmatch(r"(?:show|find|open|read) (?:me )?the \w+[.?]?", text, re.I))
        if app in APP_WORDS and turn.follow_up_app in ("", app) and (models.WRITE.search(text) or ambiguous):
            return "clarify", {}, app
        return None
    elif (isinstance(calls, list) and len(calls) == 1 and isinstance(calls[0], dict)
          and calls[0].keys() == {"tool", "args"}):
        tool, args = calls[0]["tool"], calls[0]["args"]
    else:
        return None
    if cases.valid(tool, args, catalog):
        return tool, args, catalog[tool][0]


def _prompt(text):
    return (isinstance(text, str) and 0 < len(text.strip()) <= 12_000
            and not text.strip().casefold().startswith("(private:"))


def _known(edition):
    return {cases.prompt_hash(text) for rows in edition.values() for row in rows
            for text in (row["prompt"], cases.request(row))}


def _merge(edition, rows):
    # Only the preparation checkout needs the site's sanitizer. Lab reads frozen files.
    from core.ask_labels import safe_args

    data = copy.deepcopy(edition.data)
    data["archive"] = False
    seen = _known(edition)
    for i, row in enumerate(rows, 1):
        if (not isinstance(row, dict) or row.keys() != {"prompt", "expected", "args", "app"}
                or not _prompt(row["prompt"])):
            raise ValueError(f"Invalid private label at row {i}")
        text, app, tool, args = row["prompt"].strip(), row["app"], row["expected"], row["args"]
        h = cases.prompt_hash(text)
        split = "unseen" if app == "logbook" else ("dev" if int(h[0], 16) < 8 else "blind")
        catalog = edition.catalog(split)
        if (h in seen or not isinstance(app, str) or app not in APP_WORDS
                or not cases.valid(tool, args, catalog)
                or (tool != "clarify" and (catalog[tool][0] != app or not safe_args(tool, args)))):
            raise ValueError(f"Invalid or duplicate private label at row {i}")
        data["splits"][split].append(dict(prompt=text, app=app, expected=tool, args=args, local=True))
        seen.add(h)
    return validate(data)


def extend(edition, texts, candidates=None):
    """Prefer observed calls over historical ID rules. Leave conflicts for offline review."""
    from core.ask_labels import safe_args

    rules, seen = _historical_rules(edition), _known(edition)
    grouped = {}
    for item in texts:
        turn = Turn(item) if isinstance(item, str) else Turn(*item)
        if _prompt(turn.prompt):
            h = cases.prompt_hash(turn.prompt)
            if h not in seen:
                grouped.setdefault(h, []).append(turn._replace(prompt=turn.prompt.strip()))
    rows = []
    for turns in grouped.values():
        observed = [t for t in turns if t.calls is not _HISTORICAL]
        labels = [_automatic(t, rules, edition.data["catalog"]) for t in observed or turns]
        text = (observed or turns)[0].prompt
        label = labels[0]
        if (label and all(other == label for other in labels)
                and (label[0] == "clarify" or safe_args(label[0], label[1]))):
            rows.append(dict(prompt=text, expected=label[0], args=label[1], app=label[2]))
        elif candidates is not None:
            candidates.append(dict(prompt=text, expected="", args={}, app=""))
    return _merge(edition, rows)


def import_labeled(edition, path):
    rows = json.loads(private_path(path).read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_keys)
    if not isinstance(rows, list) or not rows:
        raise ValueError("Expected a nonempty list of reviewed labels")
    return _merge(edition, rows)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--archive-synthetic", action="store_true")
    mode.add_argument("--database", type=Path)
    mode.add_argument("--import-labeled", type=Path)
    parser.add_argument("--export-candidates", type=Path)
    parser.add_argument("--owner", type=int)
    opts = parser.parse_args(argv)
    if (opts.export_candidates or opts.owner is not None) and not opts.database:
        parser.error("--export-candidates and --owner require --database")
    candidates = []
    if opts.database:
        if not opts.owner or opts.owner < 1:
            parser.error("Local additions require an owner")
        edition = extend(read(opts.source), questions(opts.database, opts.owner), candidates)
    elif opts.import_labeled:
        edition = import_labeled(read(opts.source), opts.import_labeled)
    else:
        source = json.loads(private_path(opts.source).read_text(encoding="utf8"))
        edition = generate(source, connector_catalog(), opts.archive_synthetic)
    for split, rows in edition.items():
        if len({cases.prompt_hash(r["prompt"]) for r in rows}) < (300 if split == "train" else 100):
            raise ValueError("Not enough distinct requests in " + split)
    if opts.export_candidates:
        path = private_path(opts.export_candidates)
        if path.suffix != ".json":
            parser.error("Use a fresh private .json file for candidates")
        with path.open("x", encoding="utf8") as stream:
            json.dump(candidates, stream, indent=2, ensure_ascii=False)
    write(opts.output, edition)
    print({s: len(rows) for s, rows in edition.items()})


if __name__ == "__main__":
    main()
