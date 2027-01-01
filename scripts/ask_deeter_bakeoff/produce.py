"""Collect one independent first-decision file from a frozen synthetic packet."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
from time import perf_counter

from . import cases, frontier, models, sweep_hybrid
from scripts.research_artifacts import fingerprint, outside_git, write_json


# Fixed before development. Only the evaluator tunes the review policy.
CUTS = (.45, .10, .70)
FLAGS = ("--offline", "--device", "none", "-ngl", "0", "--no-conversation",
         "--no-display-prompt", "--no-escape", "--simple-io", "--temp", "0",
         "--seed", "431", "-c", "4096", "-n", "160")


def unpack(packet, split):
    if not isinstance(packet, dict):
        raise ValueError("Expected a request packet")
    fields = {"versions", "catalog", "stops", "requests"}
    if split == "blind" and "local_revision" in packet:
        fields.add("local_revision")
    if packet.keys() != fields:
        raise ValueError("Expected only an unlabeled request packet")
    prompts = packet["requests"]
    if not isinstance(prompts, dict) or not prompts:
        raise ValueError("Empty or malformed requests")
    rows = {}
    for key, prompt in prompts.items():
        if not isinstance(prompt, str) or not prompt.strip() or cases.prompt_hash(prompt) != key:
            raise ValueError("Invalid prompt or request ID")
        # Reverse cases.request so the fast stage sees the original text and
        # permission, and the specialist sees the packet string exactly once.
        row = dict(prompt=prompt)
        for allowed in (True, False):
            prefix = cases.request(dict(prompt="", allowed=allowed))
            if prompt.startswith(prefix):
                row = dict(prompt=prompt[len(prefix):], allowed=allowed)
                break
        rows[key] = row
    if (fingerprint([packet["catalog"], packet["stops"]]) != frontier.CATALOG_ID
            or packet["versions"] != frontier.manifest(split, rows.values())):
        raise ValueError("Wrong split, catalog, grading or case version")
    return rows


class MissingResponse(Exception):
    pass


def file_id(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class Completion:
    def __init__(self, exe, gguf):
        self.exe, self.gguf = exe.resolve(strict=True), gguf.resolve(strict=True)
        if not self.exe.is_file() or not self.gguf.is_file() or self.gguf.suffix.lower() != ".gguf":
            raise ValueError("Supply a local llama-completion executable and GGUF file")
        self.config = dict(backend="llama.cpp-cpu-chatml", executable_sha256=file_id(self.exe),
                           gguf_sha256=file_id(self.gguf), flags=list(FLAGS))

    def predict(self, prompt, catalog, *, raw):
        messages = models.messages(prompt, catalog)
        text = "".join(f"<|im_start|>{m['role']}\n{m['content']}<|im_end|>\n" for m in messages)
        text += "<|im_start|>assistant\n"
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "request.txt").write_text(text, encoding="utf8", newline="\n")
            write_json(folder / "schema.json", models.schema(catalog))
            # No inherited llama.cpp URL, RPC, credentials or offload settings.
            env = {k: v for k, v in os.environ.items()
                   if k.upper() in {"PATH", "SYSTEMROOT", "TEMP", "TMP", "WINDIR", "LD_LIBRARY_PATH"}}
            response = subprocess.run(
                [str(self.exe), "-m", str(self.gguf), *FLAGS, "--file", "request.txt",
                 "--json-schema-file", "schema.json"], cwd=folder, env=env, check=True,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=600)
        content = response.stdout.strip().removesuffix(b"[end of text]").strip()
        if not content:
            raise MissingResponse
        try:
            data = frontier.parse(content.decode("utf8"))
        except ValueError:
            return models.ask(True), 0
        return models.proposal(data, catalog)


class SyntheticStub:
    config = dict(backend="synthetic-stub")

    def predict(self, prompt, catalog, *, raw):
        words = models.words(prompt)
        if not any(words.keys() & models.words(catalog[tool][2]).keys() for tool in models.READS):
            return models.proposal({}, catalog)
        return models.proposal(dict(choice=dict(tool="workout_history", args={}),
                                    alternatives=[], confidence=.8), catalog)


def decide(row, role, local, stage):
    start = perf_counter()
    trace = {}
    prompt = cases.request(row)
    try:
        if role == "hybrid":
            route = sweep_hybrid.router(stage, local, CUTS, trace=trace, raw=True)
            result, model_ms = route(row)
            trace["path"] = "specialist" if result.escalated else "fast"
        elif role == "kiwi":
            result, trace["confidence"] = local.predict(prompt, cases.TOOLS, raw=True)
            model_ms = (perf_counter() - start) * 1000
            trace["path"] = "standalone"
        else:
            # A deliberately trivial reviewer for checking the plumbing only.
            return dict(path="synthetic-reviewer", proposal=dict(tool="clarify", args={}))
    except MissingResponse:
        return dict(trace, path="missing", proposal=None, elapsed_ms=(perf_counter() - start) * 1000)

    elapsed = (perf_counter() - start) * 1000
    tool = result.ranked[0]
    if result.invalid:
        # Keep out-of-catalog actions visible for the replay's safety counts.
        tool = result.proposed.strip()
        if not tool or tool in cases.TOOLS or tool in frontier.STOPS:
            tool = "invalid"
    proposal = dict(tool=tool, args=result.args)
    if role == "hybrid":
        confidence = trace["confidence"] if result.escalated else trace["cosine"]
        suspect = result.invalid or any(v.casefold() not in row["prompt"].casefold()
                                        for v in result.args.values())
        proposal.update(deferred_8b=result.escalated, suspect_arg=suspect,
                        uncertainty=1 - min(1, max(0, confidence)))
    if not isinstance(local, SyntheticStub):
        proposal["ms"] = elapsed
    return dict(trace, invalid=result.invalid, elapsed_ms=elapsed, model_ms=model_ms, proposal=proposal)


def collect(packet, name, local, out):
    split = "dev" if name == "dev-hybrid" else "blind"
    role = "hybrid" if split == "dev" else name
    rows = unpack(packet, split)
    if role == "frontier":
        config = dict(backend="synthetic-reviewer")
        revision = "synthetic-reviewer-always-clarify-v1"
    else:
        config = dict(local.config, fast="tfidf", thresholds=list(CUTS), router="first-decision-v1")
        prefix = "kiwi-stub-v1-" if isinstance(local, SyntheticStub) else "kiwi-cpu-v1-"
        revision = prefix + fingerprint(config)
        if split == "blind" and packet.get("local_revision") != revision:
            raise ValueError("Wrong model or settings for the locked blind packet")
    header = dict(versions=packet["versions"], role=role, model=revision)
    run = dict(header, config=config, packet_id=fingerprint(packet))
    checkpoint = out / "audit.json"
    target = out / (name + ".json")
    saved = {}
    if checkpoint.exists():
        audit = frontier.read(checkpoint)
        saved = audit["decisions"]
        if (audit["run"] != run or audit["checksum"] != fingerprint([run, saved])
                or saved.keys() - rows.keys()):
            raise ValueError("Checkpoint does not match this packet, role or model")
    elif any(path.name != "audit.json.tmp" for path in out.iterdir()):
        raise ValueError("Choose an empty, separate producer directory")

    stage = sweep_hybrid.FastStage(cases.TOOLS) if role == "hybrid" else None
    for key, row in rows.items():
        if key in saved:
            continue
        decision = decide(row, role, local, stage)
        if split == "dev" and decision["proposal"] is None:
            raise ValueError("Missing development response. Fix the backend and resume.")
        saved[key] = decision
        write_json(checkpoint, dict(run=run, decisions=saved, checksum=fingerprint([run, saved])))
    proposals = {k: d["proposal"] for k, d in saved.items() if d["proposal"] is not None}
    arm = dict(header, rows=proposals)
    frontier.import_arm(arm, packet["versions"], rows.keys(), role)
    if target.exists():
        if frontier.read(target) != arm:
            raise ValueError("Existing proposal file differs from the checkpoint")
    else:
        write_json(target, arm)
    return target


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", choices=("dev-hybrid", "hybrid", "kiwi", "synthetic-reviewer"))
    parser.add_argument("--packet", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--exe", type=Path)
    parser.add_argument("--gguf", type=Path)
    parser.add_argument("--stub", action="store_true", help="Synthetic test decisions only")
    opts = parser.parse_args(argv)
    name = opts.name
    if name == "synthetic-reviewer":
        if opts.stub or opts.exe or opts.gguf:
            parser.error("Synthetic reviewer takes no model")
        name, local = "frontier", None
    elif opts.stub and not (opts.exe or opts.gguf):
        local = SyntheticStub()
    elif opts.exe and opts.gguf and not opts.stub:
        local = Completion(opts.exe, opts.gguf)
    else:
        parser.error("Choose --stub or both --exe and --gguf")
    return collect(frontier.read(opts.packet), name, local, outside_git(opts.out))


if __name__ == "__main__":
    print(main())
