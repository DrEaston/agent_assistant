"""Admin-only, browser-local Calcium and Kiwi run comparators (Studio #422).

Serves the standalone viewers in scripts/calcium_review/ and scripts/kiwi_review/ unchanged
apart from a theme layer (dark/light). The pages read files with the browser File API only;
this module has no upload endpoint, and the pages' own Content-Security-Policy blocks network use.
"""

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

ROOT = Path(__file__).resolve().parents[2]
PAGES = {
    "calcium": ROOT / "scripts/calcium_review/index.html",
    "kiwi": ROOT / "scripts/kiwi_review/index.html",
}
router = APIRouter(prefix="/lab/compare", include_in_schema=False)
_state = {"is_admin": lambda request: False}

THEME = """<style id="deeter-theme">
body,main{font-family:system-ui}
.deeter-back{display:block;margin:0 0 12px;font-size:14px}
@media (prefers-color-scheme:dark){
:root{color-scheme:dark}
body{color:#e6edf0!important;background:#0e1517!important}
section,header{background:#162023!important;border-color:#2b3a3e!important;color:#e6edf0}
small,label,th{color:#9db8bb!important}
th{background:#1d2b2f!important}
td,th{border-color:#2b3a3e!important}
input,select,textarea{background:#0e1517!important;color:#e6edf0!important;border-color:#3a4d52!important}
canvas{background:#0e1517!important}
a{color:#7fd6cc}
}
</style>"""
BACK = '<a class="deeter-back" href="/lab">&larr; Lab</a>'


def configure(is_admin):
    _state["is_admin"] = is_admin


def _admin(request):
    try:
        ok = bool(_state["is_admin"](request))
    except Exception:
        ok = False
    if not ok:
        raise HTTPException(status_code=403, detail="Admin only")


def render(name):
    html = PAGES[name].read_text(encoding="utf-8")
    html = html.replace("</style>", "</style>" + THEME, 1)
    html = html.replace("<header", BACK + "<header", 1) if name == "calcium" else html.replace("<main>", "<main>" + BACK, 1)
    return html


@router.get("/{name}")
def compare(request: Request, name: str):
    _admin(request)
    if name not in PAGES:
        raise HTTPException(status_code=404, detail="Not found")
    return HTMLResponse(render(name), headers={"Cache-Control": "no-store"})
