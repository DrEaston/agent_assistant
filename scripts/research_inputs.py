"""Read-only Windows input adapter for the restricted Studio journal."""

import hashlib
import os
import re
import shutil
import stat
import subprocess
import time
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from apps.issues.research_files import _identity, _open_local, local_root
from apps.issues.research_jobs import Checkout, MAX_FIXTURE_BYTES, STAGES, positive
from scripts.codex_build_worker import local_repos


def _git(root, deadline, *args):
    # Do not inherit another build's Git directory, index, tracing or credentials.
    # Only read metadata. Avoid status/diff, which can run configured clean filters.
    env = {key: os.environ[key] for key in ("SystemRoot", "PATH") if key in os.environ}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="")
    git = shutil.which("git")
    remaining = deadline - time.monotonic()
    if not git or remaining <= 0:
        raise ValueError
    return subprocess.check_output(
        [git, "--no-optional-locks", "--no-replace-objects", "--no-lazy-fetch",
         "--git-dir=.git", "--work-tree=.", "-c", "core.fsmonitor=false", *args],
        cwd=root, env=env, timeout=remaining, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _manifest(root, revision, deadline):
    # Request exactly the stage-zero index representation. A conflict, a
    # skip-worktree bit or an assume-unchanged bit must also block admission.
    tree = _git(root, deadline, "ls-tree", "-rz",
                "--format=H %(objectmode) %(objectname) 0%x09%(path)", revision)
    if not tree.endswith(b"\0") or tree != _git(root, deadline, "ls-files", "-vz", "--stage"):
        raise ValueError
    files = {}
    for record in tree.removesuffix(b"\0").split(b"\0"):
        metadata, name = record.split(b"\t", 1)
        match = re.fullmatch(rb"H 100(?:644|755) ([a-f0-9]{40}) 0", metadata)
        if not match or len(files) >= 256:
            raise ValueError
        files[name.decode("utf-8")] = match[1].decode("ascii")
    return files, tree


def _snapshot(root, files, wanted, deadline, handles):
    # Walk from the trusted root, never opening a path supplied by Git or an event.
    # This small fixture rejects even ignored extras and line-ending conversions.
    pending = [root]
    folders = {parent.as_posix() for name in files for parent in Path(name).parents}
    captured = {}
    remaining = 16 * MAX_FIXTURE_BYTES
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                if time.monotonic() >= deadline:
                    raise ValueError
                path = Path(entry.path)
                name = path.relative_to(root).as_posix()
                if name == ".git":
                    continue
                info = entry.stat(follow_symlinks=False)
                if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    raise ValueError
                if stat.S_ISDIR(info.st_mode) and name in folders:
                    pending.append(path)
                    continue
                if name not in files or not stat.S_ISREG(info.st_mode):
                    raise ValueError
                stream = handles.enter_context(_open_local(root, name))
                before = _identity(stream)
                size = before[-1]
                if size > min(remaining, MAX_FIXTURE_BYTES):
                    raise ValueError
                data = stream.read(size + 1)
                if len(data) != size or before != _identity(stream):
                    raise ValueError
                remaining -= size
                # Git blob identity checks cleanliness. Journal separately checks
                # the approved SHA-256 digests on the exact captured bytes.
                blob = hashlib.sha1(f"blob {size}\0".encode() + data).hexdigest()
                if files.pop(name) != blob:
                    raise ValueError
                if name in wanted:
                    captured[name] = data
    if files or captured.keys() != wanted:
        raise ValueError
    return captured


@dataclass(frozen=True, repr=False)
class LocalInputs:
    """Trusted local binding for one approved build. No wire representation."""
    build: int
    slug: str
    root: Path
    revision: str
    recipes: tuple
    source: str

    def __call__(self, build, stage):
        """Journal inspect_checkout callback. Take a new snapshot for every check."""
        try:
            if (not positive(build) or not positive(self.build) or build != self.build
                    or not re.fullmatch("[0-9a-f]{40}", self.revision)
                    or type(self.recipes) is not tuple or len(self.recipes) != len(STAGES)):
                return None
            if local_repos().get(self.slug) != self.root or not isinstance(self.root, Path):
                return None
            stages = [item[0] for item in STAGES]
            recipe = self.recipes[stages.index(stage)]
            wanted = {recipe, self.source} if stage == "prepare" else {recipe}
            root = local_root(self.root)
            metadata = root / ".git"
            if not metadata.is_dir() or metadata.resolve(strict=True) != metadata:
                return None
            deadline = time.monotonic() + 5
            expected = self.revision.encode() + b"\n"
            if _git(root, deadline, "rev-parse", "--verify", "HEAD") != expected:
                return None
            files, tree = _manifest(root, self.revision, deadline)
            with ExitStack() as handles:
                data = _snapshot(root, files, wanted, deadline, handles)
                if (_git(root, deadline, "ls-files", "-vz", "--stage") != tree
                        or _git(root, deadline, "rev-parse", "--verify", "HEAD") != expected
                        or time.monotonic() >= deadline or local_repos().get(self.slug) != root):
                    return None
            return Checkout(self.revision, True, stage, data[recipe],
                            data[self.source] if stage == "prepare" else None)
        except (OSError, ValueError, TypeError, RuntimeError, subprocess.SubprocessError):
            return None
