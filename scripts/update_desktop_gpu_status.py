"""Preview or install the Studio Now GPU wording fix on the local desktop."""

import argparse
import os
from pathlib import Path
import tempfile


# The tracker lives outside this checkout. Its alert and Update Lab controls
# match the displayed strings, so upgrade those references together.
LOAD = "High load at last GPU check"
LOCK = "Reservation check blocked"
APP = "deeter_desktop.py"
TEST = "test_desktop_lab.py"
EDITS = {
    APP: (
        ('"activity":"GPU in use"', f'"activity":"{LOAD}"'),
        ('"Waiting for GPU", "GPU in use"', f'"Waiting for GPU", "{LOAD}"'),
        ('"Checking GPU", "GPU in use"', f'"Checking GPU", "{LOAD}"'),
        ('"reserved":"Research reserved"', f'"reserved":"{LOCK}"'),
        ('"Research reserved", "On hold"', f'"{LOCK}", "On hold"'),
        ('f"{count} GPU clients"', '"Cause unknown"'),
    ),
    TEST: (
        ('("activity", "GPU in use")', f'("activity", "{LOAD}")'),
        ('"21 GPU clients"', '"Cause unknown"'),
    ),
}


def revised(name, original):
    text = original.decode("utf-8")
    for old, new in EDITS[name]:
        if text.count(old) + text.count(new) != 1:
            raise ValueError(f"Unrecognized {name}. Check the desktop version before updating.")
        text = text.replace(old, new)
    if "GPU in use" in text:
        raise ValueError(f"Unexpected GPU label in {name}.")
    result = text.encode("utf-8")
    compile(result, name, "exec")
    return result


def update(root, *, apply=False):
    pending = {}
    for name in EDITS:
        path = root / name
        if name == TEST and not path.exists():
            continue
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Expected a regular {name} file.")
        original = path.read_bytes()
        result = revised(name, original)
        if result != original:
            pending[path] = original, result
    if not pending:
        return "Desktop GPU messages are current."
    if not apply:
        return "Ready to update " + ", ".join(p.name for p in pending) + ". Use --apply to install."

    backup = Path(tempfile.mkdtemp(dir=root, prefix="backup-desktop-gpu-"))
    with tempfile.TemporaryDirectory(dir=root) as staging:
        for path, (original, result) in pending.items():
            (backup / path.name).write_bytes(original)
            (Path(staging) / path.name).write_bytes(result)
        for path, (original, _) in pending.items():
            if path.read_bytes() != original:
                raise ValueError(f"{path.name} changed during the update. Retry when stable.")
            os.replace(Path(staging) / path.name, path)
    return f"Updated desktop GPU messages. Reopen Studio Now. Backup in {backup.name}."


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Back up and update the local tracker")
    args = parser.parse_args()
    try:
        print(update(Path.home() / "Deeter", apply=args.apply))
    except (OSError, ValueError, SyntaxError) as exc:
        parser.error(str(exc))
