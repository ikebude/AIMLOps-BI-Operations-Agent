"""FastAPI service exposing NL-to-SQL, KPI Anomaly Monitor, and Weekly Digest endpoints."""

from __future__ import annotations

import csv
import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import zipfile
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from dataclasses import dataclass
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from src.bi_agent.accounts import (
    API_KEY_PREFIX,
    MAX_NAME_LEN,
    MAX_PASSWORD_LEN,
    ROLES,
    AccountError,
    User,
)
from src.bi_agent import billing, datasets, holidays, legal, mail, own_monitor, ratelimit, reqctx, sheets
from src.bi_agent.bodylimit import BodySizeLimit
from src.bi_agent.datasets import DatasetError
from src.bi_agent.engine import BIOperationsEngine
from src.bi_agent.monitor import KPIAnomalyMonitor
from src.bi_agent.seed import RetailDatabase, seed_all
from src.bi_agent.sql_guard import MAX_SQL_CHARS
from src.bi_agent.workspaces import get_control_plane, get_runtime, workspace_data_dir

# The interactive API pages are for developers; on a live server they only show attackers the map.
_PRODUCTION = os.getenv("BI_AGENT_ENV", "").strip().lower() == "production"
app = FastAPI(
    title="BI Operations Agent API",
    description="Plain-English questions over your business data, unusual-day alerts and weekly summaries.",
    version="1.1.0",
    docs_url=None if _PRODUCTION else "/docs",
    redoc_url=None if _PRODUCTION else "/redoc",
    openapi_url=None if _PRODUCTION else "/openapi.json",
)

LEGAL = legal.Legal(
    prefix="BI_AGENT",
    product="BI Operations Agent",
    what_it_does=(
        "BI Operations Agent reads the sales and operations data you upload or link (CSV, Excel or a Google Sheet), "
        "answers questions about it in plain English, flags unusual days and sends a weekly summary."
    ),
    data_kept=[
        "Account details: your email address, a one-way hash of your password, and when and where you signed in.",
        "Your business data: the files and sheets you upload or link, the column meanings you confirm and the "
        "questions you ask.",
        "Billing: your plan, payments and Paystack references. Card details go to Paystack and never reach us.",
        "Feedback you send, with the question or page it was about.",
        "An activity log of important actions (sign-ins, uploads, changes to people and keys), with the address "
        "and browser they came from.",
    ],
    processors=[
        "Paystack (Nigeria) takes payments.",
        "Our email provider delivers sign-in, invitation and summary emails.",
        "If this server is set to use an AI model for questions it can't answer by itself, the question and your "
        "column names, with a few of the names in each category (such as your branches), are sent to that model's "
        "provider. Your rows are not. The answer page says when this happened.",
        "Our hosting provider runs the server and stores the backups.",
    ],
    public_url_env="BI_AGENT_PUBLIC_URL",
)

# JSON requests are small; only dataset uploads may be large, and they have their own 20 MB cap.
app.add_middleware(BodySizeLimit, max_bytes=1_000_000)

_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)
_bearer = HTTPBearer(auto_error=False)

# ---- Web app and security headers --------------------------------------------------------
WEB_DIR = Path(__file__).resolve().parents[2] / "web"
APP_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'"
)


@app.middleware("http")
async def _security_headers(request: Request, call_next):  # type: ignore[no-untyped-def]
    request_id = reqctx.new_request_id(request.headers.get("x-request-id"))
    token = reqctx.set_meta(request_id, ratelimit.client_ip(request), request.headers.get("user-agent"))
    try:
        response = await call_next(request)
    finally:
        reqctx.reset(token)
    # Quote this id when something goes wrong; the server's logs and the audit log carry it too.
    response.headers["X-Request-Id"] = request_id
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    # Browsers ignore this over plain http, so it is safe to send everywhere.
    response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    if request.url.path == "/" or request.url.path.startswith("/app"):
        response.headers["Content-Security-Policy"] = APP_CSP
    elif request.url.path.startswith("/legal/"):
        response.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'"
    if request.url.path.startswith("/v1/"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


@app.get("/", include_in_schema=False)
def _root() -> RedirectResponse:
    return RedirectResponse(url="/app/", status_code=307)


@app.get("/legal/{page}", include_in_schema=False)
def _legal_page(page: str) -> HTMLResponse:
    render = {"terms": LEGAL.terms, "privacy": LEGAL.privacy, "refunds": LEGAL.refunds}.get(page)
    if render is None:
        raise HTTPException(status_code=404, detail="Not found")
    return HTMLResponse(render())


@app.get("/.well-known/security.txt", include_in_schema=False)
def _security_txt() -> PlainTextResponse:
    return PlainTextResponse(LEGAL.security_txt())


if WEB_DIR.is_dir():
    app.mount("/app", StaticFiles(directory=str(WEB_DIR), html=True), name="web")


@app.exception_handler(AccountError)
def _account_error_handler(_: Request, exc: AccountError) -> JSONResponse:
    return JSONResponse(status_code=exc.status, content={"detail": exc.message})


@app.exception_handler(DatasetError)
def _dataset_error_handler(_: Request, exc: DatasetError) -> JSONResponse:
    return JSONResponse(status_code=exc.status, content={"detail": exc.message})


def require_api_key(provided: Optional[str] = Depends(_api_key_header)) -> None:
    """Legacy single-tenant key: fail closed unless BI_AGENT_API_KEY is set and matches X-API-Key."""
    expected = os.getenv("BI_AGENT_API_KEY", "")
    if not expected:
        raise HTTPException(status_code=503, detail="API key not configured on server")
    if not provided or not secrets.compare_digest(provided.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Invalid or missing API key")


def require_user(creds: Optional[HTTPAuthorizationCredentials] = Depends(_bearer)) -> User:
    """A signed-in person: Authorization: Bearer <session token>."""
    if creds is None or creds.scheme.lower() != "bearer":
        raise HTTPException(status_code=401, detail="Sign in first")
    user = get_control_plane().user_for_session(creds.credentials)
    if user is None:
        raise HTTPException(status_code=401, detail="Session expired or invalid")
    return user


def require_admin(user: User = Depends(require_user)) -> User:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Platform admins only")
    return user


@dataclass(frozen=True)
class DataContext:
    """Which data a request may read: one workspace's, or the legacy shared demo data."""

    workspace_id: Optional[str]
    user: Optional[User] = None


def require_data_access(
    api_key: Optional[str] = Depends(_api_key_header),
    creds: Optional[HTTPAuthorizationCredentials] = Depends(_bearer),
    workspace_header: Optional[str] = Header(default=None, alias="X-Workspace-Id"),
) -> DataContext:
    """Resolve who is asking and which workspace's data they may read.

    1. A workspace API key (X-API-Key starting with "bia_") reads that workspace.
    2. A session (Authorization: Bearer) plus X-Workspace-Id reads that workspace if the
       person is a member.
    3. Otherwise the legacy BI_AGENT_API_KEY reads the shared demo data (fails closed).
    """
    if creds is not None:
        control = get_control_plane()
        user = require_user(creds)
        if not workspace_header:
            raise HTTPException(status_code=400, detail="Send X-Workspace-Id with a session")
        workspace = control.get_workspace(workspace_header)
        # Same answer for "no such workspace" and "not yours", so ids can't be probed.
        if workspace is None or control.role_in(user, workspace.id) is None:
            raise HTTPException(status_code=404, detail="Workspace not found")
        if workspace.suspended:
            raise HTTPException(status_code=403, detail="Workspace suspended")
        return DataContext(workspace_id=workspace.id, user=user)
    if api_key and api_key.startswith(API_KEY_PREFIX):
        control = get_control_plane()
        workspace_id = control.workspace_for_api_key(api_key)
        if workspace_id is None:
            raise HTTPException(status_code=401, detail="Invalid or missing API key")
        workspace = control.get_workspace(workspace_id)
        if workspace is None:
            raise HTTPException(status_code=401, detail="Invalid or missing API key")
        if workspace.suspended:
            raise HTTPException(status_code=403, detail="Workspace suspended")
        return DataContext(workspace_id=workspace_id)
    require_api_key(api_key)
    return DataContext(workspace_id=None)


def _member_role(user: User, workspace_id: str) -> str:
    control = get_control_plane()
    role = control.role_in(user, workspace_id) if control.get_workspace(workspace_id) else None
    if role is None:
        raise HTTPException(status_code=404, detail="Workspace not found")
    return role


def require_owner(workspace_id: str, user: User) -> None:
    if _member_role(user, workspace_id) != "owner":
        raise HTTPException(status_code=403, detail="Only a workspace owner can do this")


_db: Optional[RetailDatabase] = None
_engine: Optional[BIOperationsEngine] = None
_monitor: Optional[KPIAnomalyMonitor] = None


def _get_components() -> tuple[RetailDatabase, BIOperationsEngine, KPIAnomalyMonitor]:
    global _db, _engine, _monitor
    if _db is None:
        seed_all()
        _db = RetailDatabase()
        _engine = BIOperationsEngine(db=_db)
        _monitor = KPIAnomalyMonitor(db=_db)
    return _db, _engine, _monitor  # type: ignore[return-value]


def _require_retail_data(ctx: DataContext) -> None:
    """The retail monitor needs the demo tables; workspaces with confirmed meanings use their own."""
    if ctx.workspace_id is None:
        return
    db_file = workspace_data_dir(ctx.workspace_id) / "retail_ops.db"
    if not datasets.has_demo_data(db_file):
        raise HTTPException(
            status_code=409,
            detail="Confirm what your columns mean on the Column meanings page to get alerts and the weekly summary.",
        )


def _own_definitions(ctx: DataContext) -> Optional[Dict[str, Any]]:
    """A workspace's confirmed meanings, when it has them: alerts then run on its own data."""
    if ctx.workspace_id is None:
        return None
    defs = datasets.load_definitions(workspace_data_dir(ctx.workspace_id))
    return defs if defs.get("status") == "confirmed" else None


def _components_for(ctx: DataContext) -> tuple[RetailDatabase, BIOperationsEngine, KPIAnomalyMonitor]:
    if ctx.workspace_id is None:
        return _get_components()
    return get_runtime().components(ctx.workspace_id)


class AskRequest(BaseModel):
    question: str = Field(
        ..., min_length=2, max_length=MAX_SQL_CHARS, description="Plain-English business question"
    )


class AskResponse(BaseModel):
    question: str
    sql: Optional[str] = None  # None when the question was not understood
    rows: List[Dict[str, Any]]
    columns: List[str]
    summary_text: str
    # The question in words, as the agent read it, and a likely fix for a misspelt name.
    reading: Optional[str] = None
    suggestion: Optional[str] = None
    chart_spec: Dict[str, Any]
    latency_ms: float
    safe: bool
    # "ok", "blocked" (SQL guard refused), "error" (guard accepted, database or a
    # resource limit stopped it) or "not_understood".
    status: str = "ok"
    understood: bool = True
    guard_reason: Optional[str] = None
    provider: str
    cost_usd: Optional[float] = None  # None: LLM provider, cost not metered
    # The newest date in the data the answer used, and one plain line on how it was worked out,
    # so nobody reads "this month" as today's figures when the last upload was weeks ago.
    data_through: Optional[str] = None
    method: Optional[str] = None


@app.get("/health")
def health_check() -> Dict[str, Any]:
    db, _, _ = _get_components()
    _, rows = db.execute_query("SELECT COUNT(*) AS cnt FROM daily_sales")
    return {
        "status": "ok",
        "service": "bi-operations-agent",
        "backend": db.backend_name,
        "daily_sales_rows": rows[0]["cnt"] if rows else 0,
    }


@app.post("/v1/ask", response_model=AskResponse)
def ask_question(
    payload: AskRequest, request: Request, ctx: DataContext = Depends(require_data_access)
) -> Dict[str, Any]:
    ratelimit.enforce(ratelimit.ASK_IP_LIMIT, ratelimit.client_ip(request))
    ratelimit.enforce(ratelimit.ASK_WORKSPACE_LIMIT, ctx.workspace_id or "shared-demo")
    if not payload.question or not payload.question.strip():
        raise HTTPException(status_code=400, detail="Question must not be empty.")
    if ctx.workspace_id:
        billing.count_question(get_control_plane(), ctx.workspace_id)
    db, engine, _ = _components_for(ctx)
    result = engine.ask(payload.question)
    if result.get("sql"):
        result.update(_answer_context(ctx, db, result))
    return result


_DEMO_DATES = {"daily_sales": "sale_date"}


def _answer_context(ctx: DataContext, db: RetailDatabase, result: Dict[str, Any]) -> Dict[str, Any]:
    own = _own_definitions(ctx)
    dated = ({t: d["date_column"] for t, d in own["tables"].items() if d.get("date_column")} if own else _DEMO_DATES)
    sql = str(result["sql"])
    used = [t for t in dated if re.search(rf"\b{re.escape(t)}\b", sql)]
    latest: Optional[str] = None
    for table in used:
        try:
            _, rows = db.execute_query(f"SELECT MAX({dated[table]}) AS d FROM {table}")
        except Exception:  # noqa: BLE001 - a missing date never blocks the answer
            continue
        value = rows[0].get("d") if rows else None
        if value and (latest is None or str(value) > latest):
            latest = str(value)[:10]
    names = ", ".join(used) or "your data"
    if result.get("provider") == "semantic_compiler":
        method = f"Worked out from {names} with a fixed set of rules, not by an AI model."
    else:
        method = (f"The query was written by an AI model ({result.get('provider')}) from your question and column names, "
                  f"then checked by the safety guard before it ran on {names}.")
    return {"data_through": latest, "method": method}


@app.get("/v1/kpis/anomalies")
def get_kpi_anomalies(
    z_threshold: float = Query(2.5, ge=1.5, le=10.0),
    lookback_days: int = Query(10, ge=1, le=28),
    ctx: DataContext = Depends(require_data_access),
) -> Dict[str, Any]:
    own = _own_definitions(ctx)
    if own is not None:
        db_file = workspace_data_dir(ctx.workspace_id) / "retail_ops.db"  # type: ignore[arg-type]
        alerts = own_monitor.detect(own, db_file)
        return {"source": "your_data", "anomalies_count": len(alerts), "anomalies": alerts}
    _require_retail_data(ctx)
    db, _, _ = _components_for(ctx)
    mon = KPIAnomalyMonitor(db=db, window_days=28, z_threshold=z_threshold)
    anomalies = mon.detect_anomalies(lookback_alert_days=lookback_days)
    return {
        "window_days": 28,
        "z_threshold": z_threshold,
        "lookback_days": lookback_days,
        "anomalies_count": len(anomalies),
        "anomalies": [a.to_dict() for a in anomalies],
    }


@app.get("/v1/digest/weekly")
def get_weekly_digest(ctx: DataContext = Depends(require_data_access)) -> Dict[str, Any]:
    own = _own_definitions(ctx)
    if own is not None:
        workspace = get_control_plane().get_workspace(ctx.workspace_id)  # type: ignore[arg-type]
        db_file = workspace_data_dir(ctx.workspace_id) / "retail_ops.db"  # type: ignore[arg-type]
        return {"source": "your_data", **own_monitor.weekly_digest(own, db_file, workspace.name if workspace else "")}
    _require_retail_data(ctx)
    _, _, monitor = _components_for(ctx)
    return monitor.generate_weekly_digest()


# ---- Accounts, workspaces, members, API keys -------------------------------------------


class SignupRequest(BaseModel):
    email: str = Field(..., max_length=254)
    password: str = Field(..., max_length=MAX_PASSWORD_LEN)
    workspace_name: str = Field(..., max_length=MAX_NAME_LEN * 2)


class LoginRequest(BaseModel):
    email: str = Field(..., max_length=254)
    password: str = Field(..., max_length=MAX_PASSWORD_LEN)


class WorkspaceCreate(BaseModel):
    name: str = Field(..., max_length=MAX_NAME_LEN * 2)


class MemberAdd(BaseModel):
    email: str = Field(..., max_length=254)
    role: str = Field(..., description="owner or analyst")


class ApiKeyCreate(BaseModel):
    name: str = Field(..., max_length=MAX_NAME_LEN * 2)


class SuspendRequest(BaseModel):
    suspended: bool


def _user_out(user: User) -> Dict[str, Any]:
    return {
        "id": user.id,
        "email": user.email,
        "is_admin": user.is_admin,
        "email_verified": user.email_verified,
        "weekly_digest": get_control_plane().wants_digest(user.id),
    }


class Preferences(BaseModel):
    weekly_digest: bool


@app.put("/v1/me/preferences")
def set_preferences(payload: Preferences, user: User = Depends(require_user)) -> Dict[str, Any]:
    get_control_plane().set_digest(user, payload.weekly_digest)
    return {"weekly_digest": payload.weekly_digest}


def _signup_open() -> bool:
    return os.getenv("BI_AGENT_ALLOW_SIGNUP", "1").strip().lower() not in {"0", "false", "no"}


@app.post("/v1/auth/signup", status_code=201)
def signup(payload: SignupRequest, request: Request) -> Dict[str, Any]:
    ratelimit.enforce(ratelimit.AUTH_LIMIT, ratelimit.client_ip(request))
    if not _signup_open():
        raise HTTPException(status_code=403, detail="Sign-up is closed on this server")
    control = get_control_plane()
    user, workspace = control.signup(payload.email, payload.password, payload.workspace_name)
    mail.send_email_check(control, user.email, control.request_email_check(user))
    token = control.create_session(user)
    return {
        "token": token,
        "user": _user_out(user),
        "workspace": {"id": workspace.id, "name": workspace.name, "role": "owner"},
    }


@app.post("/v1/auth/login")
def login(payload: LoginRequest, request: Request) -> Dict[str, Any]:
    ratelimit.enforce(ratelimit.AUTH_LIMIT, ratelimit.client_ip(request))
    control = get_control_plane()
    user = control.authenticate(payload.email, payload.password)
    token = control.create_session(user)
    return {"token": token, "user": _user_out(user), "workspaces": control.workspaces_for(user)}


@app.post("/v1/auth/logout", status_code=204)
def logout(creds: Optional[HTTPAuthorizationCredentials] = Depends(_bearer)) -> None:
    require_user(creds)
    get_control_plane().revoke_session(creds.credentials)  # type: ignore[union-attr]


class ResetRequest(BaseModel):
    email: str = Field(..., max_length=254)


class TokenOnly(BaseModel):
    token: str = Field(..., max_length=200)


class ResetConfirm(BaseModel):
    token: str = Field(..., max_length=200)
    password: str = Field(..., max_length=MAX_PASSWORD_LEN)


class PasswordChange(BaseModel):
    current_password: str = Field(..., max_length=MAX_PASSWORD_LEN)
    new_password: str = Field(..., max_length=MAX_PASSWORD_LEN)


class InviteAccept(BaseModel):
    token: str = Field(..., max_length=200)
    password: Optional[str] = Field(default=None, max_length=MAX_PASSWORD_LEN)


RESET_SENT = "If an account uses that email, a link to reset the password is on its way."


@app.post("/v1/auth/password-reset", status_code=202)
def password_reset_request(payload: ResetRequest, request: Request) -> Dict[str, Any]:
    ratelimit.enforce(ratelimit.AUTH_LIMIT, ratelimit.client_ip(request))
    control = get_control_plane()
    found = control.request_password_reset(payload.email)
    if found:
        mail.send_password_reset(control, *found)
    # Same answer whether or not the account exists.
    return {"detail": RESET_SENT}


@app.post("/v1/auth/password-reset/confirm")
def password_reset_confirm(payload: ResetConfirm, request: Request) -> Dict[str, Any]:
    ratelimit.enforce(ratelimit.AUTH_LIMIT, ratelimit.client_ip(request))
    control = get_control_plane()
    user = control.reset_password(payload.token, payload.password)
    mail.send_password_changed(control, user.email)
    return {"detail": "Your password is changed. Sign in with the new one."}


@app.post("/v1/auth/verify-email", status_code=202)
def verify_email_request(request: Request, user: User = Depends(require_user)) -> Dict[str, Any]:
    ratelimit.enforce(ratelimit.AUTH_LIMIT, ratelimit.client_ip(request))
    if user.email_verified:
        return {"detail": "Your email is already confirmed."}
    control = get_control_plane()
    mail.send_email_check(control, user.email, control.request_email_check(user))
    return {"detail": f"A confirmation link is on its way to {user.email}."}


@app.post("/v1/auth/verify-email/confirm")
def verify_email_confirm(payload: TokenOnly, request: Request) -> Dict[str, Any]:
    ratelimit.enforce(ratelimit.AUTH_LIMIT, ratelimit.client_ip(request))
    email = get_control_plane().confirm_email(payload.token)
    return {"detail": f"Thanks, {email} is confirmed."}


@app.post("/v1/me/password")
def change_password(
    payload: PasswordChange,
    request: Request,
    creds: Optional[HTTPAuthorizationCredentials] = Depends(_bearer),
) -> Dict[str, Any]:
    ratelimit.enforce(ratelimit.AUTH_LIMIT, ratelimit.client_ip(request))
    user = require_user(creds)
    control = get_control_plane()
    control.change_password(user, payload.current_password, payload.new_password, creds.credentials)  # type: ignore[union-attr]
    mail.send_password_changed(control, user.email)
    return {"detail": "Your password is changed. You were signed out on other devices."}


class FeedbackIn(BaseModel):
    kind: str = Field(..., max_length=20)
    message: str = Field("", max_length=4000)
    page: str = Field("", max_length=80)
    question: str = Field("", max_length=2000)
    workspace_id: Optional[str] = Field(None, max_length=40)


@app.post("/v1/feedback", status_code=201)
def send_feedback(payload: FeedbackIn, user: User = Depends(require_user)) -> Dict[str, Any]:
    ratelimit.enforce(ratelimit.FEEDBACK_LIMIT, str(user.id))
    if payload.workspace_id:
        _member_role(user, payload.workspace_id)
    get_control_plane().add_feedback(
        user, payload.workspace_id, payload.kind, payload.message, payload.page, payload.question
    )
    return {"detail": "Thank you. Your message has been saved and will be read."}


@app.post("/v1/invites/accept")
def accept_invite(payload: InviteAccept, request: Request) -> Dict[str, Any]:
    ratelimit.enforce(ratelimit.AUTH_LIMIT, ratelimit.client_ip(request))
    control = get_control_plane()
    user, workspace_id, created = control.accept_invite(payload.token, payload.password)
    workspace = control.get_workspace(workspace_id)
    out: Dict[str, Any] = {
        "user": _user_out(user),
        "workspace": {"id": workspace_id, "name": workspace.name if workspace else ""},
        "new_account": created,
    }
    if created:
        out["token"] = control.create_session(user)
    else:
        out["detail"] = "You've joined. Sign in to see the workspace."
    return out


@app.get("/v1/me")
def me(user: User = Depends(require_user)) -> Dict[str, Any]:
    return {"user": _user_out(user), "workspaces": get_control_plane().workspaces_for(user)}


@app.post("/v1/workspaces", status_code=201)
def create_workspace(payload: WorkspaceCreate, user: User = Depends(require_user)) -> Dict[str, Any]:
    ws = get_control_plane().create_workspace(user, payload.name)
    return {"id": ws.id, "name": ws.name, "role": "owner"}


@app.get("/v1/workspaces/{workspace_id}/members")
def list_members(workspace_id: str, user: User = Depends(require_user)) -> Dict[str, Any]:
    _member_role(user, workspace_id)
    return {"members": get_control_plane().members(workspace_id)}


@app.post("/v1/workspaces/{workspace_id}/members", status_code=201)
def add_member(workspace_id: str, payload: MemberAdd, user: User = Depends(require_user)) -> Dict[str, Any]:
    require_owner(workspace_id, user)
    if payload.role not in ROLES:
        raise HTTPException(status_code=422, detail=f"Role must be one of: {', '.join(ROLES)}")
    control = get_control_plane()
    if payload.email.strip().lower() not in {m["email"] for m in control.members(workspace_id)}:
        billing.check_members(control, workspace_id)
    try:
        added = control.add_member(user, workspace_id, payload.email, payload.role)
        return {"status": "added", **added}
    except AccountError as exc:
        if exc.status != 404:
            raise
    # No account yet: send an invitation instead.
    token = control.invite(user, workspace_id, payload.email, payload.role)
    workspace = control.get_workspace(workspace_id)
    email = payload.email.strip().lower()
    mail.send_invite(control, email, token, workspace.name if workspace else "a workspace", user.email, payload.role)
    return {"status": "invited", "email": email, "role": payload.role}


@app.get("/v1/workspaces/{workspace_id}/invites")
def list_invites(workspace_id: str, user: User = Depends(require_user)) -> Dict[str, Any]:
    require_owner(workspace_id, user)
    return {"invites": get_control_plane().pending_invites(workspace_id)}


@app.delete("/v1/workspaces/{workspace_id}/invites/{invite_id}", status_code=204)
def cancel_invite(workspace_id: str, invite_id: int, user: User = Depends(require_user)) -> None:
    require_owner(workspace_id, user)
    get_control_plane().cancel_invite(user, workspace_id, invite_id)


@app.delete("/v1/workspaces/{workspace_id}/members/{member_id}", status_code=204)
def remove_member(workspace_id: str, member_id: int, user: User = Depends(require_user)) -> None:
    # Owners remove anyone; anyone may remove themselves (leave the workspace).
    if member_id != user.id:
        require_owner(workspace_id, user)
    else:
        _member_role(user, workspace_id)
    get_control_plane().remove_member(user, workspace_id, member_id)


@app.get("/v1/workspaces/{workspace_id}/api-keys")
def list_api_keys(workspace_id: str, user: User = Depends(require_user)) -> Dict[str, Any]:
    require_owner(workspace_id, user)
    return {"api_keys": get_control_plane().list_api_keys(workspace_id)}


@app.post("/v1/workspaces/{workspace_id}/api-keys", status_code=201)
def create_api_key(workspace_id: str, payload: ApiKeyCreate, user: User = Depends(require_user)) -> Dict[str, Any]:
    require_owner(workspace_id, user)
    created = get_control_plane().create_api_key(user, workspace_id, payload.name)
    created["note"] = "Copy this key now. It is stored only as a hash and cannot be shown again."
    return created


@app.delete("/v1/workspaces/{workspace_id}/api-keys/{key_id}", status_code=204)
def revoke_api_key(workspace_id: str, key_id: int, user: User = Depends(require_user)) -> None:
    require_owner(workspace_id, user)
    get_control_plane().revoke_api_key(user, workspace_id, key_id)


@app.get("/v1/workspaces/{workspace_id}/audit")
def workspace_audit(
    workspace_id: str, format: str = Query("json", pattern="^(json|csv)$"), user: User = Depends(require_user)
) -> Any:
    require_owner(workspace_id, user)
    entries = get_control_plane().audit_entries(workspace_id=workspace_id, limit=5000 if format == "csv" else 200)
    if format == "json":
        return {"entries": entries}
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["time_utc", "user_id", "action", "detail", "ip", "browser", "request_id"])
    for e in entries:
        when = datetime.fromtimestamp(e["at"], tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        writer.writerow([when, e["actor_user_id"], e["action"], _csv_safe(e["detail"]), e["ip"],
                         _csv_safe(e["user_agent"]), e["request_id"]])
    return Response(out.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="activity-{workspace_id}.csv"'})


def _csv_safe(value: Any) -> Any:
    """Spreadsheets run cells that start with = + - @; a leading quote keeps them as text."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


# ---- Where you're signed in, leaving, and taking your data --------------------------------


@app.get("/v1/me/sessions")
def my_sessions(creds: Optional[HTTPAuthorizationCredentials] = Depends(_bearer)) -> Dict[str, Any]:
    user = require_user(creds)
    return {"sessions": get_control_plane().list_sessions(user, creds.credentials)}  # type: ignore[union-attr]


@app.delete("/v1/me/sessions/{session_id}", status_code=204)
def end_my_session(session_id: str, user: User = Depends(require_user)) -> None:
    get_control_plane().end_session(user, session_id)


@app.post("/v1/me/sessions/end-others")
def end_other_sessions(creds: Optional[HTTPAuthorizationCredentials] = Depends(_bearer)) -> Dict[str, Any]:
    user = require_user(creds)
    return {"ended": get_control_plane().end_other_sessions(user, creds.credentials)}  # type: ignore[union-attr]


class DeleteAccount(BaseModel):
    password: str = Field(..., max_length=MAX_PASSWORD_LEN)
    confirm: str = Field(..., max_length=20, description="Type DELETE")


class CloseWorkspace(BaseModel):
    confirm_name: str = Field(..., max_length=MAX_NAME_LEN * 2)


def _delete_workspace_data(workspace_id: str) -> None:
    get_runtime().invalidate(workspace_id)
    shutil.rmtree(workspace_data_dir(workspace_id), ignore_errors=True)


@app.post("/v1/me/delete")
def delete_account(payload: DeleteAccount, request: Request, user: User = Depends(require_user)) -> Dict[str, Any]:
    """Delete the account and every workspace only this person is in. Asks for the password."""
    ratelimit.enforce(ratelimit.AUTH_LIMIT, ratelimit.client_ip(request))
    control = get_control_plane()
    if payload.confirm != "DELETE":
        raise HTTPException(status_code=422, detail="Type DELETE to confirm")
    if not control.check_password(user, payload.password):
        raise HTTPException(status_code=403, detail="Your password is wrong")
    to_delete, blocked = control.deletion_plan(user)
    if blocked:
        raise HTTPException(status_code=409, detail="Make someone else an owner of these workspaces first: " + ", ".join(blocked))
    for ws_id in to_delete:
        _delete_workspace_data(ws_id)
        control.delete_workspace(user, ws_id)
    control.delete_user(user)
    return {"detail": "Your account is deleted.", "workspaces_deleted": len(to_delete)}


@app.post("/v1/workspaces/{workspace_id}/close")
def close_workspace(workspace_id: str, payload: CloseWorkspace, user: User = Depends(require_user)) -> Dict[str, Any]:
    """Delete the workspace and everything in it. The owner types its name to confirm."""
    require_owner(workspace_id, user)
    control = get_control_plane()
    workspace = control.get_workspace(workspace_id)
    if workspace is None or payload.confirm_name.strip() != workspace.name:
        raise HTTPException(status_code=422, detail="Type the workspace's name exactly to close it")
    _delete_workspace_data(workspace_id)
    control.delete_workspace(user, workspace_id)
    return {"detail": f"Closed {workspace.name} and deleted its data."}


@app.get("/v1/workspaces/{workspace_id}/export")
def export_workspace(workspace_id: str, user: User = Depends(require_user)) -> Response:
    """Everything this workspace holds, as a zip: each of your tables as CSV, meanings, people and activity."""
    require_owner(workspace_id, user)
    control = get_control_plane()
    workspace = control.get_workspace(workspace_id)
    data_dir, db_file = _workspace_files(workspace_id)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        if db_file.exists():
            with sqlite3.connect(f"file:{db_file.as_posix()}?mode=ro", uri=True) as conn:
                for table in datasets.list_tables(db_file):
                    if table in datasets.DEMO_TABLES:
                        continue
                    cur = conn.execute(f"SELECT * FROM {table}")  # table names come from list_tables
                    out = io.StringIO()
                    writer = csv.writer(out)
                    writer.writerow([d[0] for d in cur.description])
                    for row in cur:
                        writer.writerow([_csv_safe(v) for v in row])
                    zf.writestr(f"tables/{table}.csv", out.getvalue())
        zf.writestr("column_meanings.json", json.dumps(datasets.load_definitions(data_dir), indent=2))
        zf.writestr("closed_days.json", json.dumps(holidays.load_extra(data_dir), indent=2))
        zf.writestr("workspace.json", json.dumps({
            "workspace": {"id": workspace_id, "name": workspace.name if workspace else ""},
            "members": [{"email": m["email"], "role": m["role"]} for m in control.members(workspace_id)],
            "plan": billing.subscription(control, workspace_id),
            "activity": control.audit_entries(workspace_id=workspace_id, limit=5000),
        }, indent=2, default=str))
    control.log(user, workspace_id, "workspace.export", None)
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="bi-agent-{workspace_id}.zip"'})


# ---- Platform admin ---------------------------------------------------------------------


@app.get("/v1/admin/workspaces")
def admin_workspaces(_: User = Depends(require_admin)) -> Dict[str, Any]:
    control = get_control_plane()
    rows = control.admin_list_workspaces()
    for row in rows:
        sub = billing.subscription(control, row["id"])
        row["plan"], row["plan_ends"] = sub["plan"], sub["current_period_end"]
    return {"workspaces": rows}


class PlanGrant(BaseModel):
    plan: str = Field(..., max_length=20)
    days: int = Field(30, ge=0, le=3660)


@app.post("/v1/admin/workspaces/{workspace_id}/plan")
def admin_set_plan(workspace_id: str, payload: PlanGrant, admin: User = Depends(require_admin)) -> Dict[str, Any]:
    """Give a plan by hand (pilots, bank transfers). Recorded in the audit log."""
    return billing.admin_set_plan(get_control_plane(), admin, workspace_id, payload.plan, payload.days)


@app.get("/v1/admin/users")
def admin_users(_: User = Depends(require_admin)) -> Dict[str, Any]:
    return {"users": get_control_plane().admin_list_users()}


@app.post("/v1/admin/workspaces/{workspace_id}/suspend")
def admin_suspend(workspace_id: str, payload: SuspendRequest, admin: User = Depends(require_admin)) -> Dict[str, Any]:
    get_control_plane().set_suspended(admin, workspace_id, payload.suspended)
    return {"id": workspace_id, "suspended": payload.suspended}


@app.get("/v1/admin/outbox")
def admin_outbox(_: User = Depends(require_admin)) -> Dict[str, Any]:
    """Who was emailed and whether it went out. Bodies are never shown: they hold one-time links."""
    return {"smtp_configured": mail.smtp_configured(), "emails": mail.outbox_status(get_control_plane())}


class FeedbackDone(BaseModel):
    done: bool


@app.get("/v1/admin/feedback")
def admin_feedback(_: User = Depends(require_admin)) -> Dict[str, Any]:
    return {"feedback": get_control_plane().list_feedback()}


@app.post("/v1/admin/feedback/{feedback_id}")
def admin_close_feedback(feedback_id: int, payload: FeedbackDone, admin: User = Depends(require_admin)) -> Dict[str, Any]:
    get_control_plane().close_feedback(admin, feedback_id, payload.done)
    return {"id": feedback_id, "done": payload.done}


@app.get("/v1/admin/audit")
def admin_audit(_: User = Depends(require_admin)) -> Dict[str, Any]:
    return {"entries": get_control_plane().audit_entries()}


# ---- Your own data: uploads and definitions ---------------------------------------------

from starlette.concurrency import run_in_threadpool  # noqa: E402


def _workspace_files(workspace_id: str) -> tuple:
    data_dir = workspace_data_dir(workspace_id)
    return data_dir, data_dir / "retail_ops.db"


async def _read_limited(request: Request) -> bytes:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > datasets.MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Files can be up to 20 MB.")
    chunks: List[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > datasets.MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="Files can be up to 20 MB.")
        chunks.append(chunk)
    return b"".join(chunks)


def _ingest(
    workspace_id: str, name: str, content: bytes, content_type: str, source: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    data_dir, db_file = _workspace_files(workspace_id)
    own_tables = [t for t in datasets.list_tables(db_file) if t not in datasets.DEMO_TABLES]
    billing.check_dataset(
        get_control_plane(), workspace_id, own_tables, datasets.clean_identifier(name, fallback="data"), len(content)
    )
    frame = datasets.parse_upload(content, content_type)
    typed, types = datasets.infer_types(frame)
    stored = datasets.store_table(db_file, name, typed, types)
    # An upload replaces any earlier Google Sheets link for this name; an import records it.
    sheets.record_source(data_dir, stored["table"], source)
    defs = datasets.update_definitions_after_load(data_dir, db_file, stored["table"], types)
    get_runtime().invalidate(workspace_id)
    stored["definitions_status"] = defs["status"]
    notes = list(typed.attrs.get("notes") or [])
    header_row = int(frame.attrs.get("header_row") or 0)
    if header_row:
        notes.insert(0, f"The table starts on line {header_row + 1}; the lines above it (account details) were skipped.")
    stored["notes"] = notes
    return stored


@app.put("/v1/workspaces/{workspace_id}/datasets/{name}", status_code=201)
async def upload_dataset(
    workspace_id: str, name: str, request: Request, user: User = Depends(require_user)
) -> Dict[str, Any]:
    """Upload a CSV (Content-Type: text/csv) or .xlsx file as the request body."""
    require_owner(workspace_id, user)
    ratelimit.enforce(ratelimit.UPLOAD_LIMIT, workspace_id)
    content = await _read_limited(request)
    content_type = request.headers.get("content-type", "")
    result = await run_in_threadpool(_ingest, workspace_id, name, content, content_type)
    get_control_plane().log(user, workspace_id, "dataset.upload", f"{result['table']} ({result['rows']} rows)")
    return result


@app.get("/v1/workspaces/{workspace_id}/datasets")
def list_datasets(workspace_id: str, user: User = Depends(require_user)) -> Dict[str, Any]:
    _member_role(user, workspace_id)
    data_dir, db_file = _workspace_files(workspace_id)
    sources = sheets.load_sources(data_dir)
    out = []
    for table in datasets.list_tables(db_file):
        cols = datasets.table_columns(db_file, table)
        out.append(
            {
                "table": table,
                "rows": cols[0]["rows"] if cols else 0,
                "columns": [c["name"] for c in cols],
                "demo": table in datasets.DEMO_TABLES,
                "source": sources.get(table, {"type": "demo" if table in datasets.DEMO_TABLES else "upload"}),
            }
        )
    return {"datasets": out}


@app.delete("/v1/workspaces/{workspace_id}/datasets/{name}", status_code=204)
def delete_dataset(workspace_id: str, name: str, user: User = Depends(require_user)) -> None:
    require_owner(workspace_id, user)
    data_dir, db_file = _workspace_files(workspace_id)
    datasets.drop_table(db_file, name)
    datasets.forget_table(data_dir, name)
    sheets.record_source(data_dir, name, None)
    get_runtime().invalidate(workspace_id)
    get_control_plane().log(user, workspace_id, "dataset.delete", name)


@app.delete("/v1/workspaces/{workspace_id}/demo-data")
def delete_demo_data(workspace_id: str, user: User = Depends(require_user)) -> Dict[str, Any]:
    require_owner(workspace_id, user)
    _, db_file = _workspace_files(workspace_id)
    removed = datasets.remove_demo_data(db_file)
    get_runtime().invalidate(workspace_id)
    get_control_plane().log(user, workspace_id, "dataset.remove_demo", ", ".join(removed))
    return {"removed": removed}


@app.get("/v1/workspaces/{workspace_id}/definitions")
def get_definitions(workspace_id: str, user: User = Depends(require_user)) -> Dict[str, Any]:
    _member_role(user, workspace_id)
    data_dir, db_file = _workspace_files(workspace_id)
    defs = datasets.load_definitions(data_dir)
    for table, t in (defs.get("tables") or {}).items():
        try:  # the column list lets the page offer an order-number column
            t["columns"] = [c["name"] for c in datasets.table_columns(db_file, table)]
        except (DatasetError, sqlite3.Error):
            t["columns"] = []
    return defs


@app.put("/v1/workspaces/{workspace_id}/definitions")
def put_definitions(workspace_id: str, payload: Dict[str, Any], user: User = Depends(require_user)) -> Dict[str, Any]:
    """Save an edited draft. It is checked against the real columns and stays a draft until confirmed."""
    require_owner(workspace_id, user)
    data_dir, db_file = _workspace_files(workspace_id)
    clean = datasets.validate_definitions(db_file, payload)
    datasets.save_definitions(data_dir, clean)
    get_runtime().invalidate(workspace_id)
    get_control_plane().log(user, workspace_id, "definitions.edit", None)
    return clean


@app.post("/v1/workspaces/{workspace_id}/definitions/confirm")
def confirm_definitions(workspace_id: str, user: User = Depends(require_user)) -> Dict[str, Any]:
    require_owner(workspace_id, user)
    data_dir, _ = _workspace_files(workspace_id)
    defs = datasets.confirm_definitions(data_dir)
    get_runtime().invalidate(workspace_id)
    get_control_plane().log(user, workspace_id, "definitions.confirm", None)
    return defs


class HolidayDay(BaseModel):
    date: str = Field(..., max_length=10, description="YYYY-MM-DD")
    name: str = Field("Closed", max_length=60)


class HolidayList(BaseModel):
    days: List[HolidayDay] = Field(default_factory=list, max_length=holidays.MAX_EXTRA)


@app.get("/v1/workspaces/{workspace_id}/holidays")
def get_holidays(workspace_id: str, user: User = Depends(require_user)) -> Dict[str, Any]:
    """Days alerts leave alone: Nigerian public holidays plus the days this workspace added."""
    _member_role(user, workspace_id)
    data_dir, _ = _workspace_files(workspace_id)
    year = datetime.now(timezone.utc).year
    national = holidays.national([year, year + 1])
    return {
        "yours": holidays.load_extra(data_dir),
        "national": [{"date": d.isoformat(), "name": n} for d, n in sorted(national.items())],
        "note": "Muslim holiday dates are the expected ones; add any day the Government declares.",
    }


@app.put("/v1/workspaces/{workspace_id}/holidays")
def put_holidays(workspace_id: str, payload: HolidayList, user: User = Depends(require_user)) -> Dict[str, Any]:
    require_owner(workspace_id, user)
    data_dir, _ = _workspace_files(workspace_id)
    try:
        saved = holidays.save_extra(data_dir, [d.model_dump() for d in payload.days])
    except ValueError:
        raise HTTPException(status_code=400, detail="Write each date as YYYY-MM-DD, for example 2027-03-10.")
    get_control_plane().log(user, workspace_id, "holidays.edit", f"{len(saved)} days")
    return {"yours": saved}


class SheetImport(BaseModel):
    url: str = Field(..., max_length=2000, description="Google Sheets link shared as 'Anyone with the link can view'")


def _import_sheet(workspace_id: str, name: str, sheet_id: str, gid: str) -> Dict[str, Any]:
    content = sheets.download_sheet_csv(sheet_id, gid)
    source = {"type": "google_sheet", "sheet_id": sheet_id, "gid": gid}
    return _ingest(workspace_id, name, content, "text/csv", source=source)


@app.post("/v1/workspaces/{workspace_id}/datasets/{name}/google-sheet", status_code=201)
async def import_google_sheet(
    workspace_id: str, name: str, payload: SheetImport, user: User = Depends(require_user)
) -> Dict[str, Any]:
    """Import one tab of a Google Sheet (the tab in the link, or the first tab)."""
    require_owner(workspace_id, user)
    ratelimit.enforce(ratelimit.UPLOAD_LIMIT, workspace_id)
    sheet_id, gid = sheets.parse_sheet_link(payload.url)
    result = await run_in_threadpool(_import_sheet, workspace_id, name, sheet_id, gid)
    get_control_plane().log(user, workspace_id, "dataset.import_sheet", f"{result['table']} ({result['rows']} rows)")
    return result


@app.post("/v1/workspaces/{workspace_id}/datasets/{name}/refresh")
async def refresh_dataset(workspace_id: str, name: str, user: User = Depends(require_user)) -> Dict[str, Any]:
    """Fetch a Google Sheets dataset again. Confirmed meanings stay if the columns still match."""
    require_owner(workspace_id, user)
    ratelimit.enforce(ratelimit.UPLOAD_LIMIT, workspace_id)
    data_dir, _ = _workspace_files(workspace_id)
    name = datasets.clean_identifier(name, fallback="data")
    source = sheets.load_sources(data_dir).get(name)
    if not source or source.get("type") != "google_sheet":
        raise HTTPException(status_code=409, detail="Only datasets imported from Google Sheets can be refreshed.")
    result = await run_in_threadpool(_import_sheet, workspace_id, name, source["sheet_id"], source["gid"])
    get_control_plane().log(user, workspace_id, "dataset.refresh", f"{result['table']} ({result['rows']} rows)")
    return result


# ---- Plans and payments ------------------------------------------------------------------


class CheckoutRequest(BaseModel):
    plan: str = Field(..., max_length=20)
    months: int = Field(1, description="1, 3 or 12; a year costs ten months")


class VerifyRequest(BaseModel):
    reference: str = Field(..., max_length=60)


@app.get("/v1/workspaces/{workspace_id}/billing")
def billing_status(workspace_id: str, user: User = Depends(require_user)) -> Dict[str, Any]:
    role = _member_role(user, workspace_id)
    return billing.status(get_control_plane(), workspace_id, include_payments=role == "owner")


@app.post("/v1/workspaces/{workspace_id}/billing/checkout")
async def billing_checkout(workspace_id: str, payload: CheckoutRequest, user: User = Depends(require_user)) -> Dict[str, Any]:
    """Start a Paystack payment. The browser is sent to Paystack's checkout page to pay."""
    require_owner(workspace_id, user)
    callback = f"{mail.public_url()}/app/#/billing"
    return await run_in_threadpool(
        billing.start_checkout, get_control_plane(), user, workspace_id, payload.plan, callback, payload.months
    )


@app.post("/v1/workspaces/{workspace_id}/billing/verify")
async def billing_verify(workspace_id: str, payload: VerifyRequest, user: User = Depends(require_user)) -> Dict[str, Any]:
    require_owner(workspace_id, user)
    return await run_in_threadpool(billing.verify_payment, get_control_plane(), workspace_id, payload.reference)


@app.post("/v1/billing/paystack/webhook", include_in_schema=False)
async def paystack_webhook(request: Request) -> Dict[str, Any]:
    """Paystack calls this after a payment. The signature proves the call came from Paystack."""
    raw = await request.body()
    ok = await run_in_threadpool(
        billing.handle_webhook, get_control_plane(), raw, request.headers.get("x-paystack-signature", ""),
        request.headers.get("paystack-signature", ""),
    )
    if not ok:
        raise HTTPException(status_code=401, detail="Bad signature")
    return {"received": True}
