"""Small, data-free Python crash reports. Apply the same limits at both ends of the check-in."""

import re


_FRAME = re.compile(r'  File "([^"]+)", line ([1-9][0-9]{0,6})(?:, in .*)?')
_SOURCE = re.compile(r"[A-Za-z_][A-Za-z_0-9]{0,62}\.py")
_ERROR = re.compile(r"(?:[A-Za-z_]\w*\.)*((?:[A-Za-z_]\w{0,55})?(?:Error|Exception)"
                    r"|KeyboardInterrupt|SystemExit|StopIteration)(?:: (.*))?")
_TAIL = 32768

# Exception messages can contain entire examples, paths or credentials, even
# without quotes. Emit only known diagnostics. Never copy an arbitrary value.
_MESSAGES = (
    "CUDA out of memory", "CUDA error: device-side assert triggered", "CUDA driver version is insufficient",
    "Torch not compiled with CUDA enabled", "No module named 'torch'", "No module named 'transformers'",
    "No module named 'peft'", "No module named 'bitsandbytes'", "No module named 'numpy'",
    "No such file or directory", "Permission denied", "Access is denied", "No space left on device",
    "cannot import name", "unexpected keyword argument", "missing required positional argument",
    "list index out of range", "tuple index out of range", "division by zero", "invalid literal for int",
    "not enough values to unpack", "too many values to unpack", "could not convert string to float",
    "mat1 and mat2 shapes cannot be multiplied", "Expected all tensors to be on the same device",
    "No cases supplied", "Invalid or duplicate id at case", "Invalid case", "Invalid reference arguments",
    "Normalized prompt overlap between splits", "Incompatible or missing checkpoint", "Incomplete permission pair",
    "Local model server did not start", "Configured local model server is unavailable",
    "No candidate cells", "Non-finite training loss", "Checkpoint belongs to a different experiment",
    "Unknown loss", "movie too short for a train/test split", "Recording is too small for background controls",
)


def _message(text):
    lower = text.lower()
    if "kernels-community/rotary" in lower:
        revision = " v2" if re.search(r"\bv2\b", lower) else ""
        return "kernels-community/rotary" + revision + (" unavailable offline" if "offline" in lower else " unavailable")
    for phrase in _MESSAGES:
        if phrase.lower() in lower:
            return phrase
    return "[message redacted]"


def clean_crash(data):
    """Accept only bounded, structured fields, even from a stale or malformed client."""
    if not isinstance(data, dict):
        return {}
    result = {}
    code = data.get("exit")
    if type(code) is int and -(2**31) <= code < 2**32:
        result["exit"] = code
    kind = data.get("exception")
    if isinstance(kind, str) and kind.isascii() and len(kind) <= 70 and kind.isidentifier() and _ERROR.fullmatch(kind):
        result["exception"] = kind
        msg = data.get("message")
        result["message"] = _message(msg[:2048] if isinstance(msg, str) else "")
    frames = data.get("frames")
    if isinstance(frames, list):
        safe = []
        for item in frames[:5]:
            if not isinstance(item, dict):
                continue
            name, line = item.get("file"), item.get("line")
            if isinstance(name, str) and _SOURCE.fullmatch(name) and type(line) is int and 0 < line < 10**7:
                safe.append(dict(file=name, line=line))
        if safe:
            result["frames"] = safe
    return result


def read_crash(log, code):
    """Read only the log tail locally. Keep a recipe call site and the innermost frames."""
    data = {"exit": code}
    try:
        with log.open("rb") as stream:
            stream.seek(max(0, stream.seek(0, 2) - _TAIL))
            text = stream.read(_TAIL).decode("utf-8", errors="replace")
    except OSError:
        return clean_crash(data)
    frames = []
    caller = None
    _, traceback, tail = text.rpartition("Traceback (most recent call last):")
    for line in tail.splitlines():
        frame = _FRAME.fullmatch(line)
        if frame:
            path = frame[1].replace("\\", "/")
            name = path.rsplit("/", 1)[-1]
            if _SOURCE.fullmatch(name):
                frames.append(dict(file=name, line=int(frame[2])))
                if "ask_deeter_bakeoff/" in path or "calcium_bakeoff/" in path:
                    caller = frames[-1]
        elif (traceback or frames) and (error := _ERROR.fullmatch(line[:2048])):
            data.update(exception=error[1], message=error[2])
            break
    if frames:
        caller = caller or frames[0]
        data["frames"] = frames[-5:] if caller in frames[-5:] else [caller, *frames[-4:]]
    return clean_crash(data)


def describe_crash(data):
    clean = clean_crash(data)
    parts = []
    if "exit" in clean:
        parts.append(f"Exit code {clean['exit']}")
    if "exception" in clean:
        parts.append(f"{clean['exception']}: {clean['message']}")
    if "frames" in clean:
        parts.append("Traceback: " + " -> ".join(f"{f['file']}:{f['line']}" for f in clean["frames"]))
    return ". ".join(parts)
