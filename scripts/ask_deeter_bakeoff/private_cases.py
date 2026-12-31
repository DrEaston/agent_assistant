"""Build and check a private, immutable Kiwi edition. No app imports at Lab runtime."""
import argparse
import copy
import json
from pathlib import Path
import re
import sqlite3

from scripts.research_artifacts import fingerprint, outside_git
from . import cases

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


def questions(database, owner):
    """Only the specified person's user turns, from a local read-only snapshot."""
    db = sqlite3.connect(private_path(database).as_uri() + "?mode=ro", uri=True)
    try:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table, sql in (
            ("dieter_conversations", "SELECT said FROM dieter_conversations WHERE user_id=? AND error=''"),
            ("ask_thread_messages", "SELECT text FROM ask_thread_messages WHERE user_id=? AND role='user'"),
        ):
            if table in tables:
                for (text,) in db.execute(sql, (owner,)):
                    if text and len(text) <= 220:
                        yield text.strip()
    finally:
        db.close()


def extend(edition, texts):
    """Use only development wording and explicit ID lookups. Skip uncertain turns."""
    data = copy.deepcopy(edition.data)
    data["archive"] = False
    seen = {cases.prompt_hash(r["prompt"]) for rows in edition.values() for r in rows}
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
    rules = [(re.compile(p, re.I), tool, key) for p, tool, key in patterns]
    for text in texts:
        h = cases.prompt_hash(text)
        if h in seen:
            continue
        matches = {(tool, key, int(m[1])) for pattern, tool, key in rules if (m := pattern.fullmatch(text))}
        if len(matches) != 1:
            continue
        tool, key, value = matches.pop()
        args = {key: value}
        app = data["catalog"][tool][0]
        split = "dev" if int(h[0], 16) < 8 else "blind"
        if cases.valid(tool, args, edition.catalog(split)):
            data["splits"][split].append(dict(prompt=text, app=app, expected=tool, args=args, local=True))
            seen.add(h)
    return validate(data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--archive-synthetic", action="store_true")
    parser.add_argument("--database", type=Path)
    parser.add_argument("--owner", type=int)
    opts = parser.parse_args()
    if opts.database:
        if not opts.owner or opts.archive_synthetic:
            parser.error("Local additions require an owner and cannot be archived")
        edition = extend(read(opts.source), questions(opts.database, opts.owner))
    else:
        source = json.loads(private_path(opts.source).read_text(encoding="utf8"))
        edition = generate(source, connector_catalog(), opts.archive_synthetic)
    for split, rows in edition.items():
        if len({cases.prompt_hash(r["prompt"]) for r in rows}) < (300 if split == "train" else 100):
            raise ValueError("Not enough distinct requests in " + split)
    write(opts.output, edition)
    print({s: len(rows) for s, rows in edition.items()})


if __name__ == "__main__":
    main()
