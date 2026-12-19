"""Sanitize model-authored Markdown before a browser sees it."""
import re

_IMAGE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+[^)]*)?\)")
_IMAGE_REF = re.compile(r"!\[([^\]]*)\]\s*\[[^\]]*\]")
_HTML_LOAD = re.compile(r"<\s*/?\s*(?:img|source|picture|style)\b[^>]*>", re.IGNORECASE | re.DOTALL)
_CSS_URL = re.compile(r"url\s*\([^)]*\)", re.IGNORECASE)

def _allowed_image(url):
    return url.startswith("/media/file/") and not url.startswith("//")

def sanitize(text):
    """Remove browser-loadable model output while preserving text and normal links."""
    value = str(text or "")
    value = _HTML_LOAD.sub("", value)
    value = _CSS_URL.sub("", value)
    value = _IMAGE_REF.sub(lambda match: match.group(1), value)
    return _IMAGE.sub(lambda match: match.group(0) if _allowed_image(match.group(2)) else match.group(1), value)
