"""Read-only access to the text files of the GitHub repos his projects live in (Studio #71, step 1).

Only a repo named in some project's `lives_in` (github:owner/repo) can be read. Text files up to about 200 KB; never
`data/`, `runs/` or weights and other binary files. File contents and private paths are never logged.
"""

import base64
import os
import re
from datetime import UTC, datetime

import httpx

MAX_BYTES = 200_000
BLOCKED_FOLDERS = ("data", "runs")
BLOCKED_PRIVATE_FOLDERS = (".git", ".ssh", ".aws", ".azure", ".config", ".docker", ".kube", "config", "secrets")
ALLOWED_SOURCE_ROOTS = ("apps", "core", "docs", "helper", "scripts", "tests")
ALLOWED_TEXT_SUFFIXES = (".py", ".md", ".html", ".css", ".js", ".ts", ".tsx", ".toml")
SAFE_CREDENTIAL_DOC_STEMS = ("credentials-guide", "credentials-overview", "credentials-reference")
BLOCKED_CREDENTIAL_COMPOUNDS = ("apikey", "privatekey", "clientsecret", "serviceaccount", "githubtoken",
                                "accesstoken", "accesskey", "authtoken", "oauth", "sshkey", "jwt", "auth",
                                "secret", "token", "password", "credential", "passphrase", "passwd", "keystore")
BLOCKED_SUFFIXES = (".pt", ".pth", ".ckpt", ".safetensors", ".onnx", ".h5", ".npy", ".npz", ".pkl", ".pickle", ".bin",
                    ".tif", ".tiff", ".png", ".jpg", ".jpeg", ".gif", ".zip", ".gz", ".tar", ".mp4", ".avi", ".mov",
                    ".pdf", ".parquet", ".mat", ".nwb", ".czi", ".lif")


class Refused(ValueError):
    """The message is safe to show: it never contains file contents."""


def _private_folder(name):
    return name.lower() in BLOCKED_FOLDERS or name.lower() in BLOCKED_PRIVATE_FOLDERS


def _allowed_file_path(parts):
    """Allow only code/docs in known source roots; arbitrary repo text remains unavailable."""
    if not parts or parts[-1].startswith(".") or not parts[-1].lower().endswith(ALLOWED_TEXT_SUFFIXES):
        return False
    stem = parts[-1].rsplit(".", 1)[0].lower()
    normalized = stem.replace("-", "_")
    compact = re.sub(r"[^a-z0-9]", "", normalized)
    credential_name = any(term in compact for term in BLOCKED_CREDENTIAL_COMPOUNDS)
    safe_explanation = parts[0].lower() == "docs" and stem in SAFE_CREDENTIAL_DOC_STEMS
    if credential_name and not safe_explanation:
        return False
    return len(parts) == 1 or parts[0].lower() in ALLOWED_SOURCE_ROOTS


def allowed_repos(repo_store, projects):
    """The lower-cased owner/repo of every project that lives on GitHub."""
    out = {}
    for project in projects:
        lives_in = repo_store.lives_in(project["id"])
        if lives_in.startswith("github:"):
            out[lives_in.partition(":")[2].lower()] = lives_in.partition(":")[2]
    return out


def _clean_path(path):
    path = (path or "").strip().strip("/")
    parts = path.split("/") if path else []
    if any(p in ("", ".", "..") for p in parts) or "\\" in path:
        raise Refused("That isn't a path inside the repo.")
    if any(_private_folder(part) for part in parts):
        raise Refused("Dieter doesn't read data, configuration, or private credential folders.")
    return "/".join(parts)


def _get(repo, path):
    token = os.getenv("DIETER_GITHUB_TOKEN", "").strip()
    if not token:
        raise Refused("Dieter has no GitHub token set.")
    try:
        r = httpx.get(f"https://api.github.com/repos/{repo}/contents/{path}", timeout=15,
                      headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                               "X-GitHub-Api-Version": "2022-11-28"})
    except httpx.HTTPError:
        raise Refused("GitHub didn't answer.") from None
    if r.status_code in (401, 403, 404):
        raise Refused("GitHub can't see that repo or file. The token may not include this repo yet.")
    if r.status_code != 200:
        raise Refused(f"GitHub said {r.status_code}.")
    return r.json()


def _api_get(repo, suffix, accept="application/vnd.github+json"):
    """Read one allowlisted GitHub API resource without ever returning the credential."""
    token = os.getenv("DIETER_GITHUB_TOKEN", "").strip()
    if not token:
        raise Refused("Dieter has no GitHub token set.")
    try:
        response = httpx.get(f"https://api.github.com/repos/{repo}/{suffix}", timeout=15,
                             headers={"Authorization": f"Bearer {token}", "Accept": accept,
                                      "X-GitHub-Api-Version": "2022-11-28"})
    except httpx.HTTPError:
        raise Refused("GitHub didn't answer.") from None
    if response.status_code in (401, 403, 404):
        raise Refused("GitHub can't see that repository evidence.")
    if response.status_code != 200:
        raise Refused(f"GitHub said {response.status_code}.")
    return response.json()


def _repo(allowed, repo):
    wanted = re.sub(r"^github:", "", (repo or "").strip(), flags=re.I).lower()
    if wanted not in allowed:
        raise Refused("That repo isn't named in any project's lives_in, so Dieter won't read it.")
    return allowed[wanted]


def list_folder(allowed, repo, path=""):
    repo, path = _repo(allowed, repo), _clean_path(path)
    data = _get(repo, path)
    if not isinstance(data, list):
        raise Refused("That's a file, not a folder. Use repo_read.")
    parent = path.split("/") if path else []
    return [{"name": e["name"], "type": "folder" if e["type"] == "dir" else "file", "size": e.get("size", 0)}
            for e in data if not _private_folder(e["name"]) and not e["name"].startswith(".") and
            ((e["type"] == "dir" and (parent or e["name"].lower() in ALLOWED_SOURCE_ROOTS)) or
             (e["type"] != "dir" and _allowed_file_path(parent + [e["name"]])))]


def read_file(allowed, repo, path):
    repo, path = _repo(allowed, repo), _clean_path(path)
    if not path:
        raise Refused("Give a file path.")
    if not _allowed_file_path(path.split("/")):
        raise Refused("Dieter reads only allowlisted source and documentation files.")
    if path.lower().endswith(BLOCKED_SUFFIXES):
        raise Refused("That kind of file isn't text.")
    data = _get(repo, path)
    if not isinstance(data, dict) or data.get("type") != "file":
        raise Refused("That's a folder. Use repo_files.")
    if data.get("size", 0) > MAX_BYTES:
        raise Refused(f"That file is over {MAX_BYTES // 1000} KB.")
    try:
        raw = base64.b64decode(data.get("content") or "")
        text = raw.decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        raise Refused("That file isn't text.") from None
    if "\x00" in text:
        raise Refused("That file isn't text.")
    return {"repo": repo, "path": path, "bytes": len(raw), "text": text,
            "sha": str(data.get("sha") or ""), "url": str(data.get("html_url") or "")}


def pull_request_evidence(allowed, repo, number):
    """Return bounded PR and check metadata, never patches, logs, comments, or credentials."""
    repo = _repo(allowed, repo)
    try:
        number = int(number)
    except (TypeError, ValueError):
        raise Refused("Give a valid pull request number.") from None
    if number < 1:
        raise Refused("Give a valid pull request number.")
    pull = _api_get(repo, f"pulls/{number}")
    sha = str((pull.get("head") or {}).get("sha") or "")
    files = _api_get(repo, f"pulls/{number}/files?per_page=100")
    checks = _api_get(repo, f"commits/{sha}/check-runs?per_page=100") if sha else {"check_runs": []}
    return {
        "repo": repo,
        "number": number,
        "title": str(pull.get("title") or "")[:300],
        "state": str(pull.get("state") or ""),
        "draft": bool(pull.get("draft")),
        "head_sha": sha,
        "url": str(pull.get("html_url") or ""),
        "files": [{"path": str(item.get("filename") or "")[:500],
                   "status": str(item.get("status") or ""),
                   "additions": int(item.get("additions") or 0),
                   "deletions": int(item.get("deletions") or 0)} for item in (files or [])[:100]],
        "checks": [{"name": str(item.get("name") or "")[:200],
                    "status": str(item.get("status") or ""),
                    "conclusion": str(item.get("conclusion") or ""),
                    "url": str(item.get("html_url") or "")} for item in (checks.get("check_runs") or [])[:100]],
        "fresh_at": datetime.now(UTC).isoformat(),
    }
