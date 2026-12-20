"""FastAPI composition root for the isolated local Studio demo."""

from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .adapters import RecordingAdapters
from .store import DemoStore, initialize, seed
from .policy import WorkspaceContext

PACKAGE = Path(__file__).parent


def create_app(database_path: str | Path, workspace_id: int = 1, seed_demo: bool = False,
               actor_id: str = "sample-owner") -> FastAPI:
    """Compose only local Studio routes, bound to exactly one workspace."""
    database_path = Path(database_path)
    if seed_demo:
        seed(database_path)
    else:
        initialize(database_path)
    store = DemoStore(database_path, WorkspaceContext(actor_id, workspace_id))
    adapters = RecordingAdapters()
    templates = Jinja2Templates(directory=str(PACKAGE / "templates"))
    app = FastAPI(title="Standalone Studio demo", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store = store
    app.state.adapters = adapters
    app.mount("/assets", StaticFiles(directory=str(PACKAGE / "assets")), name="assets")

    def page(request: Request, name: str, **context) -> HTMLResponse:
        return templates.TemplateResponse(request=request, name=name, context={
            "workspace": store.workspace(), "demo_mode": True, **context
        })

    @app.get("/health")
    def health():
        return {"status": "ok", "profile": "studio-demo", "external_actions": "disabled"}

    @app.get("/", response_class=HTMLResponse)
    def onboarding(request: Request):
        if store.workspace():
            return RedirectResponse("/now", status_code=303)
        return page(request, "onboarding.html")

    @app.get("/now", response_class=HTMLResponse)
    def now(request: Request):
        if not store.workspace():
            return RedirectResponse("/", status_code=303)
        lanes: dict[str, list[dict]] = {}
        for report in store.reports():
            lanes.setdefault(report["lane"], []).append(report)
        return page(request, "now.html", lanes=lanes, metrics=store.metrics())

    @app.get("/reports/{report_id}", response_class=HTMLResponse)
    def report(request: Request, report_id: int):
        item = store.report(report_id)
        if not item:
            raise HTTPException(status_code=404, detail="Report not found")
        return page(request, "report.html", report=item)

    @app.get("/questions", response_class=HTMLResponse)
    def questions(request: Request):
        return page(request, "questions.html", questions=store.questions())

    @app.get("/history", response_class=HTMLResponse)
    def history(request: Request):
        return page(request, "history.html", audit=store.audit())

    return app
