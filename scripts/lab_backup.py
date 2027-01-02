"""Opt-in private Drive archive. Never take a destination, path or file name from Lab."""
import hashlib
import io
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
from tempfile import NamedTemporaryFile, TemporaryDirectory
import threading
import time
from contextlib import contextmanager

from core.chat import lab_trials as trials
from core.chat.lab_recipes import HELDOUT_ADAPT, HELDOUT_HYBRID, UNSEEN_GUARD
from scripts.calcium_bakeoff.clip import FILENAME as CLIP
from scripts.research_artifacts import outside_git, write_json

SCOPE = "https://www.googleapis.com/auth/drive.file"
FIELDS = "id,name,shared,ownedByMe,trashed,driveId,parents,permissions(type,role,deleted),sha256Checksum,size"
RUN = re.compile("[a-f0-9]{16}")
_LOCK = threading.Lock()


class Pause(Exception):
    def __init__(self, status, shortfall=0):
        self.status, self.shortfall = status, shortfall


def unlinked(path):
    return not (path.is_symlink() or getattr(path, "is_junction", lambda: False)()
                or getattr(path.lstat(), "st_file_attributes", 0) & 1024)


def regular(path):
    return (path.is_file() and unlinked(path) and path.stat().st_nlink == 1
            and path.stat().st_size > 0)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def clip_digest(root, manifest):
    """Bind only the finished animation in a real recording run, never arbitrary images."""
    path = root / "out" / CLIP
    if (manifest["recipe"] in trials.CLIP_RECIPES and manifest["state"] == "completed"
            and unlinked(root) and path.parent.is_dir() and unlinked(path.parent) and regular(path)):
        with path.open("rb") as stream:
            header = stream.read(64)
        if header.startswith(b"\x89PNG\r\n\x1a\n") and b"acTL" in header:
            return digest(path)


def backup_event(manifest, status, shortfall=0):
    event = dict(run=manifest["run"], version=manifest["version"], status=status, shortfall=shortfall)
    if manifest.get("clip_sha256") and manifest["recipe"] in trials.CLIP_RECIPES:
        event["clip"] = True
    return event


def _adapter_files(root, folder):
    """Only the trained weights and the settings needed to reload them."""
    weights = folder / "adapter_model.safetensors"
    config = folder / "adapter_config.json"
    if not regular(weights) or not regular(config):
        raise Pause("missing")
    cfg = json.loads(config.read_text(encoding="utf8"))
    modules = cfg.get("target_modules")
    if (cfg.get("peft_type") != "LORA" or cfg.get("r") not in (8, 16)
            or not isinstance(modules, list) or not modules
            or not set(modules) <= {"q_proj", "k_proj", "v_proj", "o_proj",
                                    "gate_proj", "up_proj", "down_proj"}):
        raise Pause("unsafe")
    safe = dict(peft_type="LORA", task_type="CAUSAL_LM", r=cfg["r"], target_modules=modules,
                lora_alpha=32, lora_dropout=.05, inference_mode=True)
    sanitized = root / (folder.name + "-config.json")
    write_json(sanitized, safe)
    yield folder.name + "-weights.safetensors", weights
    yield sanitized.name, sanitized


def _adapted_checkpoints(out, rid, completed, recordings):
    # Only the fitted arms create checkpoints. Zero-shot reuses the top-level model.
    arms = trials.ADAPT_ARMS[1:] if rid == HELDOUT_ADAPT else trials.HYBRID_ARMS
    if completed and not regular(out / "SUPPORT.pt"):
        raise Pause("missing")
    for index in (1, 2, 3):
        recording = out / f"recording-{index}"
        required = completed and (index <= 2 or index in recordings or recording.exists())
        if not recording.is_dir() or not unlinked(recording):
            if required:
                raise Pause("missing")
            continue
        for arm in arms:
            folder = recording / arm
            checkpoint = folder / "SUPPORT.pt"
            if folder.is_dir() and unlinked(folder) and regular(checkpoint):
                yield f"{recording.name}-{arm}-SUPPORT.pt", checkpoint
            elif required:
                raise Pause("missing")


def outputs(root, manifest):
    """Yield closed outputs only. Derive safe logs and results instead of copying arbitrary JSON."""
    out = root / "out"
    if not out.is_dir() or not unlinked(root) or not unlinked(out):
        raise Pause("missing")
    rid = manifest["recipe"]
    if rid in ("ask_hybrid_sweep", "ask_qlora_sweep", "ask_kiwi_cascade"):
        from scripts.ask_deeter_bakeoff import private_cases
        bundle = out / "synthetic.kiwi"
        if bundle.exists():
            if not regular(bundle) or bundle.stat().st_size > 4_000_000:
                raise Pause("unsafe")
            edition = private_cases.read(bundle)
            source = Path(os.getenv("DIETER_KIWI_CASES", ""))
            if (not edition.data["archive"] or source.suffix != ".kiwi" or not regular(source)
                    or private_cases.read(source).digest != edition.digest):
                raise Pause("unsafe")
            # Re-serialize the validated edition, never upload arbitrary source bytes.
            safe = root / "synthetic.kiwi"
            if not safe.exists():
                private_cases.write(safe, edition)
            if not regular(safe) or digest(safe) != digest(source):
                raise Pause("unsafe")
            yield safe.name, safe
    if rid == "ask_qlora_sweep":
        for i in range(12):
            folder = out / f"adapter-{i:02d}"
            if not folder.is_dir() or not unlinked(folder) or not regular(folder / "result.json"):
                if manifest["state"] == "completed":
                    raise Pause("missing")
                continue
            yield from _adapter_files(root, folder)
    elif rid == UNSEEN_GUARD:
        folder = out / "masked"
        # Unlike a sweep, this fit has no result marker. On interruption the
        # subsequent tokenizer save proves the model save returned.
        completed = manifest["state"] == "completed"
        if folder.is_dir() and unlinked(folder):
            if completed or regular(folder / "tokenizer_config.json"):
                yield from _adapter_files(root, folder)
        elif completed:
            raise Pause("missing")
    elif rid.startswith("calcium_"):
        if manifest.get("clip_sha256"):
            if clip_digest(root, manifest) != manifest["clip_sha256"]:
                raise Pause("missing")
            yield CLIP, out / CLIP
        for folder in [out, *sorted(out.glob("k*-*"))]:
            if folder != out and not re.fullmatch(r"k(2|3|4|8|16)-(" + "|".join(trials.LOSSES) + ")", folder.name):
                continue
            if folder.is_dir() and unlinked(folder):
                for method in trials.TRAINED:
                    checkpoint = folder / (method + ".pt")
                    if regular(checkpoint):
                        yield folder.name + "-" + checkpoint.name, checkpoint
    log = root / "epochs.log"
    if regular(log):
        with log.open(encoding="utf8", errors="replace") as stream:
            epochs = [line.strip() for line in stream if re.fullmatch(
                r"(SUPPORT|ConvAttn|DenoiseUNet) epoch [0-9]{1,5}/[0-9]{1,5} loss [-0-9.e+]{1,24}", line.strip())]
        if epochs:
            path = root / "training-epochs.json"
            write_json(path, epochs)
            yield path.name, path
    # The outbox contains validated numbers, including the selected arm and splits.
    recordings = set()
    for path in sorted((root.parent / "trial-queue").glob(manifest["run"] + "-*")):
        if path.suffix not in (".sent", ".json") or not regular(path) or not unlinked(path.parent):
            continue
        batch = json.loads(path.read_text(encoding="utf8"))
        if trials.valid(batch) and all(batch[k] == manifest[k] for k in ("run", "version", "recipe")):
            if rid in (HELDOUT_ADAPT, HELDOUT_HYBRID):
                recordings.update(row["settings"]["recording"] for row in batch["rows"])
            # Serialize the validated object. Never upload the source bytes
            # (a JSON document could contain shadowed duplicate keys).
            safe = root / f"results-{batch['offset']:04d}.json"
            write_json(safe, batch)
            yield safe.name, safe
    if rid in (HELDOUT_ADAPT, HELDOUT_HYBRID):
        yield from _adapted_checkpoints(out, rid, manifest["state"] == "completed", recordings)


def private(item):
    acl = item.get("permissions", [])
    if (item.get("shared") is not False or item.get("ownedByMe") is not True or item.get("driveId")
            or item.get("trashed") is not False or len(acl) != 1 or acl[0].get("type") != "user"
            or acl[0].get("role") != "owner" or acl[0].get("deleted")):
        raise Pause("privacy")


class Drive:
    """An explicitly authorized drive.file client. Only create new objects in My Drive."""
    def __init__(self, api, email):
        self.api, self.email = api, email

    def available(self):
        about = self.api.about().get(fields="user(emailAddress),storageQuota(limit,usage)").execute()
        if not self.email or about["user"]["emailAddress"].casefold() != self.email.casefold():
            raise Pause("account")
        quota = about["storageQuota"]
        if "limit" not in quota or "usage" not in quota:
            raise Pause("capacity")
        root = self.api.files().get(fileId="root", fields=FIELDS).execute()
        private(root)
        self.root = root["id"]
        return max(0, int(quota["limit"]) - int(quota["usage"]))

    def find(self, name):
        if not re.fullmatch(r"[A-Za-z0-9_. -]+", name):
            raise Pause("unsafe")
        result = self.api.files().list(q=f"name='{name}' and trashed=false", spaces="drive",
                                       fields=f"nextPageToken,files({FIELDS})").execute()
        items = result.get("files", [])
        if result.get("nextPageToken") or len(items) > 1:
            raise Pause("conflict")
        if items:
            self.check(items[0])
            return items[0]

    def check(self, item):
        private(item)
        if item.get("parents") != [self.root]:
            raise Pause("privacy")

    def put(self, name, path, object_id):
        from googleapiclient.http import MediaFileUpload
        result = self.api.files().create(body={"name": name, "id": object_id, "parents": [self.root]},
            media_body=MediaFileUpload(str(path), mimetype="application/octet-stream", resumable=True),
            fields=FIELDS).execute(num_retries=2)
        self.check(result)
        return result

    def reserve(self):
        return self.api.files().generateIds(count=1, space="drive").execute()["ids"][0]

    def download(self, object_id, stream):
        from googleapiclient.http import MediaIoBaseDownload
        item = self.api.files().get(fileId=object_id, fields=FIELDS).execute()
        self.check(item)
        download = MediaIoBaseDownload(stream, self.api.files().get_media(fileId=object_id))
        done = False
        while not done:
            _, done = download.next_chunk(num_retries=2)


def _volume_excludes_hard_links(stream):
    """Only a positive capability check on this Windows handle can replace a missing count."""
    if os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes
    import msvcrt

    flags = wintypes.DWORD()
    file_supports_hard_links = 0x00400000
    try:
        handle = wintypes.HANDLE(msvcrt.get_osfhandle(stream.fileno()))
        ok = ctypes.windll.kernel32.GetVolumeInformationByHandleW(
            handle, None, 0, None, None, ctypes.byref(flags), None, 0)
    except (AttributeError, OSError):
        return False
    return bool(ok and flags.value and not flags.value & file_supports_hard_links)


class FolderDrive:
    """A dedicated, already mounted folder. Never recreate a missing mount."""
    def __init__(self, root, state):
        self.root = Path(root).absolute()
        self.state = state.resolve()
        self.checkpoint = "destination"
        self._check_root()

    def _check_root(self):
        root = self.root
        if (".." in root.parts or not root.is_dir()
                or any(not unlinked(p) for p in (root, *root.parents))
                or root.resolve().is_relative_to(self.state)):
            raise Pause("unsafe")
        try:
            outside_git(root)
        except ValueError:
            raise Pause("unsafe") from None

    def available(self):
        self._check_root()
        return shutil.disk_usage(self.root).free

    def _path(self, name):
        if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_. -]+", name)
                or name.endswith((" ", ".")) or PureWindowsPath(name).is_reserved()):
            raise Pause("unsafe")
        self._check_root()
        return self.root / name

    def _unsafe(self, reason):
        # Fixed labels only. The checkpoint stays in the local .check file.
        self.checkpoint += " - " + reason
        raise Pause("unsafe")

    @contextmanager
    def _open(self, path):
        # A mounted directory listing can lag behind a closed write. Check the
        # actual open file, keeping the link checks on both sides of the open.
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            self._unsafe("not a regular file")
        if not unlinked(path):
            self._unsafe("link or reparse point")
        if info.st_nlink > 1:
            self._unsafe("multiple links")
        with path.open("rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                self._unsafe("opened nonregular file")
            if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                self._unsafe("opened reparse point")
            if info.st_nlink == 0:
                # A virtual volume may omit link counts. Keep source files and
                # volumes that support hard links subject to the one-link rule.
                if not _volume_excludes_hard_links(stream):
                    self._unsafe("missing link count")
            elif info.st_nlink != 1:
                self._unsafe("opened multiple links")
            yield stream, info.st_size

    def _inspect(self, path, name):
        with self._open(path) as (stream, size):
            return dict(id=name, size=size,
                        sha256Checksum=hashlib.file_digest(stream, "sha256").hexdigest())

    def find(self, name):
        self.checkpoint = "existing copy"
        path = self._path(name)
        try:
            return self._inspect(path, name)
        except FileNotFoundError:
            # archive reserves immediately after a miss, before writing its manifest.
            self._missing = name
            return None

    def _verify_write(self, path, expected, stage):
        # Retry only our own just-written file. Never rewrite a mismatch or
        # weaken the checks on an existing backup.
        delays = (0, .1, .4, 1, 2)
        for attempt, delay in enumerate(delays):
            if delay:
                time.sleep(delay)
            self._check_root()
            self.checkpoint = stage + " file safety"
            try:
                actual = self._inspect(path, expected["id"])
            except (FileNotFoundError, PermissionError):
                self.checkpoint = stage + " visibility"
                if attempt == len(delays) - 1:
                    raise
                continue
            if actual == expected:
                return actual
            if actual["size"] != expected["size"]:
                self.checkpoint = stage + " size"
            else:
                self.checkpoint = stage + " checksum"
        raise Pause("corrupt")

    def reserve(self):
        return self._missing

    def put(self, name, path, object_id):
        self.checkpoint = "write temporary copy"
        target = self._path(name)
        if object_id != name:
            raise Pause("conflict")
        expected = dict(id=name, size=path.stat().st_size, sha256Checksum=digest(path))
        temp = NamedTemporaryFile(dir=self.root, delete=False)
        staged = Path(temp.name)
        try:
            with temp, path.open("rb") as source:
                shutil.copyfileobj(source, temp)
            self._verify_write(staged, expected, "temporary copy")
            self._check_root()
            self.checkpoint = "publish copy"
            try:
                # Windows rename and POSIX link both fail if another writer won.
                if os.name == "nt":
                    staged.rename(target)
                else:
                    os.link(staged, target)
                    staged.unlink()
            except FileExistsError:
                if self.find(name) != expected:
                    raise Pause("conflict")
            return self._verify_write(target, expected, "published copy")
        finally:
            staged.unlink(missing_ok=True)

    def download(self, object_id, stream):
        self.checkpoint = "sample restore"
        with self._open(self._path(object_id)) as (source, _):
            shutil.copyfileobj(source, stream)


def prefix(track, run):
    if track not in ("kiwi", "calcium") or not RUN.fullmatch(run):
        raise Pause("unsafe")
    return f"Dieter {track} {run} "


def archive(root, manifest, drive):
    track = "kiwi" if manifest["recipe"].startswith("ask_") else "calcium"
    key = prefix(track, manifest["run"])
    available = drive.available()
    paths = dict(outputs(root, manifest))
    if not paths:
        raise Pause("missing")
    if len([n for n in paths if n.startswith("results-")]) != manifest.get("batches", 0):
        raise Pause("missing")
    queue = root / "drive-queue.json"
    records = json.loads(queue.read_text()) if queue.exists() else {}
    if records.keys() - paths.keys() - {"manifest.json"}:
        raise Pause("missing")
    needed = 0
    pending = {}
    for name, path in paths.items():
        info = dict(size=path.stat().st_size, sha256=digest(path))
        remote = drive.find(key + name)
        if name in records and any(records[name][k] != v for k, v in info.items()):
            raise Pause("conflict")
        if remote:
            if remote.get("sha256Checksum") != info["sha256"] or int(remote["size"]) != info["size"]:
                raise Pause("corrupt")
            records[name] = dict(info, id=remote["id"])
        else:
            if name not in records:
                records[name] = dict(info, id=drive.reserve())
            pending[name] = path
            needed += info["size"]
    recovery = root / "recovery.json"
    write_json(recovery, dict(track=track, run=manifest["run"], recipe=manifest["recipe"],
                              version=manifest["version"], files={k:v for k,v in records.items() if k != "manifest.json"}))
    remote = drive.find(key + "manifest.json")
    if remote:
        if remote["sha256Checksum"] != digest(recovery):
            raise Pause("conflict")
    else:
        if "manifest.json" not in records:
            records["manifest.json"] = dict(id=drive.reserve())
        pending["manifest.json"] = recovery
        needed += recovery.stat().st_size
    write_json(queue, records)
    if needed > available:
        raise Pause("space", needed - available)
    for name, path in pending.items():
        expected = digest(path) if name == "manifest.json" else records[name]["sha256"]
        if not regular(path) or not unlinked(path.parent) or digest(path) != expected:
            raise Pause("conflict")
        result = drive.put(key + name, path, records[name]["id"])
        if result.get("sha256Checksum") != expected or int(result["size"]) != path.stat().st_size:
            raise Pause("corrupt")

    # Exercise the same lookup and download as an owner recovering a file.
    # Recheck remote metadata daily, but repeat the download only after repairs.
    receipt = root / "restore-check.json"
    sample = min(paths, key=lambda name: (records[name]["size"], name))
    proof = dict(manifest=digest(recovery), role=sample, sha256=records[sample]["sha256"])
    if not pending and regular(receipt):
        try:
            if json.loads(receipt.read_text()) == proof:
                return
        except ValueError:
            pass
    with TemporaryDirectory(dir=root) as folder:
        recovered = restore(drive, track, manifest["run"], sample, Path(folder) / "sample")
        if digest(recovered) != proof["sha256"]:
            raise Pause("corrupt")
    write_json(receipt, proof)


def restore(drive, track, run, name, destination):
    drive.available()
    item = drive.find(prefix(track, run) + "manifest.json")
    if not item or int(item["size"]) > 4_000_000:
        raise Pause("missing")
    data = io.BytesIO()
    drive.download(item["id"], data)
    if hashlib.sha256(data.getvalue()).hexdigest() != item["sha256Checksum"]:
        raise Pause("corrupt")
    manifest = json.loads(data.getvalue())
    if (manifest["run"] != run or manifest["track"] != track or not re.fullmatch(r"[a-zA-Z0-9_-]+[.][a-z]+", name)
            or name not in manifest["files"]):
        raise Pause("unsafe")
    record = manifest["files"][name]
    folder = Path(destination)
    if folder.exists() or folder.is_symlink():
        raise FileExistsError("Choose a fresh restore folder")
    parent = outside_git(folder.parent)
    folder = parent / folder.name
    folder.mkdir()
    tmp = folder / "restore.partial"
    with tmp.open("xb") as stream:
        drive.download(record["id"], stream)
    if digest(tmp) != record["sha256"] or tmp.stat().st_size != record["size"]:
        raise Pause("corrupt")
    tmp.rename(folder / name)
    return folder / name


def authorized(state):
    settings = json.loads((state / "drive.json").read_text(encoding="utf8"))
    if settings.get("enabled") is not True:
        raise Pause("authorization")
    if settings.get("mode") == "folder":
        folder = Path(settings["folder"])
        if not folder.is_absolute():
            raise Pause("unsafe")
        return FolderDrive(folder, state)
    if settings.get("mode", "oauth") != "oauth" or not regular(state / "drive-credentials.json"):
        raise Pause("authorization")
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    credentials = Credentials.from_authorized_user_file(str(state / "drive-credentials.json"))
    if set(credentials.scopes or ()) != {SCOPE}:
        raise Pause("authorization")
    return Drive(build("drive", "v3", credentials=credentials, cache_discovery=False), settings["account"])


def reconcile(state):
    drive = None
    for path in state.glob("dieter-lab-*/lab-manifest.json"):
        try:
            if not regular(path) or not unlinked(path.parent):
                continue
            manifest = json.loads(path.read_text())
            if (manifest.get("state") not in ("completed", "stopped", "failed")
                    or not RUN.fullmatch(manifest["run"]) or manifest["recipe"] not in trials.RECIPES
                    or not trials.DIGEST.fullmatch(manifest["version"])):
                continue
            status, shortfall = "verified", 0
            try:
                if not (state / "drive.json").exists():
                    raise Pause("authorization")
                drive = drive or authorized(state)
                if isinstance(drive, FolderDrive):
                    drive.checkpoint = "prepare backup"
                archive(path.parent, manifest, drive)
            except Pause as exc:
                status, shortfall = exc.status, exc.shortfall
            except Exception:
                # Never forward exception strings, credentials or object references.
                status = "retry"
            event = backup_event(manifest, status, shortfall)
            notice = state / "backup-status" / (manifest["run"] + ".json")
            current = notice if notice.exists() else notice.with_suffix(".sent")
            if not current.exists() or json.loads(current.read_text()) != event:
                write_json(notice, event)
            if isinstance(drive, FolderDrive):
                # Local only. The companion transmits only the validated event above.
                write_json(notice.with_suffix(".check"), dict(
                    status=status, step="restored" if status == "verified" else drive.checkpoint))
        except (OSError, ValueError, KeyError, TypeError):
            continue


def schedule(runner):
    if not runner.journal or not _LOCK.acquire(blocking=False):
        return
    state = runner.journal.parent
    now = time.time()
    if now < getattr(runner, "next_backup", 0):
        _LOCK.release()
        return
    runner.next_backup = now + 86400

    def work():
        try:
            reconcile(state)
        finally:
            _LOCK.release()
    threading.Thread(target=work, daemon=True).start()


def choose_client(folder=False):
    from tkinter import Tk, filedialog
    window = Tk()
    window.withdraw()
    try:
        if folder:
            selected = filedialog.askdirectory(parent=window, title="Choose a private Drive folder", mustexist=True)
            return Path(selected) if selected else None
        selected = filedialog.askopenfilename(
            parent=window, title="Choose your Google Desktop app client file",
            filetypes=[("Google client file", "*.json")])
        return Path(selected) if selected else None
    finally:
        window.destroy()


def desktop_client(path):
    """Only accept a local Google Desktop app file. Never follow supplied service URLs."""
    if (not regular(path) or path.stat().st_size > 65536
            or any((p / ".git").exists() for p in path.resolve().parents)):
        raise Pause("unsafe")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    config = data.get("installed") if isinstance(data, dict) else None
    if (not isinstance(config, dict) or "web" in data
            or not re.fullmatch(r"[A-Za-z0-9_-]+\.apps\.googleusercontent\.com", str(config.get("client_id")))
            or not isinstance(config.get("client_secret"), str) or not config["client_secret"]):
        raise SystemExit("Choose the original JSON file for a Google Desktop app, kept outside Git.")
    return {"installed": dict(client_id=config["client_id"], client_secret=config["client_secret"],
                              auth_uri="https://accounts.google.com/o/oauth2/v2/auth",
                              token_uri="https://oauth2.googleapis.com/token")}


def connect_drive(state, path, flow_class, build):
    if any((state / name).exists() for name in ("drive.json", "drive-credentials.json")):
        raise SystemExit("A Drive setup already exists. Run the check command before reconnecting.")
    path = path or choose_client()
    if not path:
        print("Cancelled. Backups remain off.")
        return
    config = desktop_client(path)
    email = input("Intended private Google account email: ").strip()
    if not email:
        return
    flow = flow_class.from_client_config(config, scopes=[SCOPE], autogenerate_code_verifier=True)
    credentials = flow.run_local_server(
        host="127.0.0.1", port=0, prompt="consent", access_type="offline", timeout_seconds=300,
        authorization_prompt_message="Finish signing in with Google in your browser.")
    if not credentials.refresh_token or set(credentials.granted_scopes or credentials.scopes) != {SCOPE}:
        raise Pause("authorization")
    client = Drive(build("drive", "v3", credentials=credentials, cache_discovery=False), email)
    print(f"Private account checked. {client.available():,} bytes available.")
    if input("Enable private Lab backups to this account? Type ENABLE: ") != "ENABLE":
        print("Cancelled. Backups remain off.")
        return
    with (state / "drive-credentials.json").open("x", encoding="utf8") as token:
        token.write(credentials.to_json())
    write_json(state / "drive.json", dict(enabled=True, account=email))
    print("Private backups enabled. Lab will check eligible runs automatically.")


def connect_folder(state, folder):
    if any(os.path.lexists(state / name) for name in ("drive.json", "drive-credentials.json")):
        raise SystemExit("A Drive setup already exists. Run the check command before reconnecting.")
    folder = folder or choose_client(folder=True)
    if not folder:
        print("Cancelled. Backups remain off.")
        return
    drive = FolderDrive(folder, state)
    print(f"Folder checked. {drive.available():,} bytes available.")
    print("Confirm this folder is private and syncing to the intended account. Lab cannot check sharing or sync.")
    if input("Enable backups to this folder? Type ENABLE: ") != "ENABLE":
        print("Cancelled. Backups remain off.")
        return
    with (state / "drive.json").open("x", encoding="utf8") as stream:
        json.dump(dict(enabled=True, mode="folder", folder=str(drive.root)), stream)
    print("Backups enabled. Lab will check eligible runs automatically.")


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    connect = sub.add_parser("connect", help="Authorize the intended account on this workstation")
    connect.add_argument("client", type=Path, nargs="?", help="Google Desktop app JSON file, or choose interactively")
    folder = sub.add_parser("connect-folder", help="Use an existing private Drive for Desktop folder")
    folder.add_argument("folder", type=Path, nargs="?")
    sub.add_parser("check", help="Check the destination and available space without uploading")
    recover = sub.add_parser("restore", help="Recover one file to a new folder")
    for arg in ("track", "run", "name", "destination"):
        recover.add_argument(arg)
    args = parser.parse_args()
    state = outside_git(Path(os.getenv("LOCALAPPDATA") or Path.home()) / "Dieter" / "lab-state")
    if args.action == "connect":
        try:
            from google_auth_oauthlib.flow import InstalledAppFlow
            from googleapiclient.discovery import build
        except ImportError:
            raise SystemExit("Install the optional Drive packages first. Run "
                             "python -m pip install --user google-api-python-client google-auth-oauthlib") from None
        connect_drive(state, args.client, InstalledAppFlow, build)
    elif args.action == "connect-folder":
        connect_folder(state, args.folder)
    elif args.action == "check":
        drive = authorized(state)
        label = "Folder checked" if isinstance(drive, FolderDrive) else "Private account checked"
        print(f"{label}. {drive.available():,} bytes available.")
        if isinstance(drive, FolderDrive):
            for path in sorted((state / "backup-status").glob("*.check")):
                if RUN.fullmatch(path.stem) and regular(path):
                    check = json.loads(path.read_text())
                    print(f"{path.stem}  {trials.BACKUP[check['status']]}  ({check['step']})")
    else:
        restore(authorized(state), args.track, args.run, args.name, args.destination)
        print("Restored and verified.")


if __name__ == "__main__":
    try:
        main()
    except Pause as exc:
        raise SystemExit(trials.BACKUP[exc.status]) from None
    except Exception:
        raise SystemExit("Operation paused. Check local authorization and file availability.") from None
