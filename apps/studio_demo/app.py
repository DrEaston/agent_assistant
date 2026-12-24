"""FastAPI composition root for the isolated local Studio demo."""

from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .adapters import RecordingAdapters
from .store import DemoStore, initialize, seed
from .policy import WorkspaceContext
from .auth import PilotAuth
from .provider import FakeProvider, Provider, compose_workspace_provider

PACKAGE = Path(__file__).parent
BASE_ROUTE_PATHS = (
    "/", "/assets", "/health", "/history", "/now", "/questions",
    "/reports/{report_id}",
)
PILOT_AUTH_ROUTE_PATHS = ("/login", "/logout", "/operator/health", "/operator/stop")


def create_app(database_path: str | Path, workspace_id: int = 1, seed_demo: bool = False,
               actor_id: str = "sample-owner", auth: PilotAuth | None = None,
               trusted_proxy_header: str | None = None,
               provider: Provider | None = None) -> FastAPI:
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
    app.state.provider = compose_workspace_provider(provider or FakeProvider(), store.emergency_stopped)
    app.state.auth = auth
    app.state.trusted_proxy_header = trusted_proxy_header
    app.mount("/assets", StaticFiles(directory=str(PACKAGE / "assets")), name="assets")

    if auth:
        auth.bind_state(str(database_path))
        @app.middleware("http")
        async def pilot_authentication(request: Request, call_next):
            public = request.url.path in {"/health", "/login"} or request.url.path.startswith("/assets/")
            operator = request.url.path.startswith("/operator/")
            if operator:
                token = request.headers.get("authorization", "").removeprefix("Bearer ")
                if not auth.operator_valid(token):
                    return HTMLResponse("Not found", status_code=404)
            elif not public and (store.emergency_stopped()
                                 or not auth.session_valid(request.cookies.get("studio_session"))):
                return RedirectResponse("/login", status_code=303)
            return await call_next(request)

        @app.get("/login", response_class=HTMLResponse)
        def login_page(request: Request):
            return templates.TemplateResponse(request=request, name="login.html", context={"error": False})

        @app.post("/login")
        def login(request: Request, password: str = Form(...)):
            # Only an explicitly configured trusted proxy may supply a client key.
            trusted_header = getattr(app.state, "trusted_proxy_header", None)
            client = request.headers.get(trusted_header, "global") if trusted_header else "global"
            if store.emergency_stopped():
                token = None
            else:
                token = auth.login(password, client)
            if not token:
                return templates.TemplateResponse(request=request, name="login.html",
                                                  context={"error": True}, status_code=401)
            response = RedirectResponse("/now", status_code=303)
            response.set_cookie("studio_session", token, httponly=True, secure=True,
                                samesite="strict", max_age=auth.session_seconds)
            return response

        @app.post("/logout")
        def logout(request: Request):
            if auth.session_valid(request.cookies.get("studio_session")):
                auth.revoke_sessions()
            response = RedirectResponse("/login", status_code=303)
            response.delete_cookie("studio_session")
            return response

        @app.get("/operator/health")
        def operator_health():
            return {"status": "stopped" if store.emergency_stopped() else "ready",
                    "profile": "studio-pilot", "external_actions": "disabled"}

        @app.post("/operator/stop")
        def operator_stop():
            store.set_emergency_stop(True)
            auth.revoke_sessions()
            return {"status": "stopped"}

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
