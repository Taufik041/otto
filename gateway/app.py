"""Otto's HTTP API: accounts, GitHub, models, and chats (sessions): create, follow up, watch
events (also live, over a WebSocket), rename, stop.

    uvicorn gateway.app:app --port 8000

A chat with a repo ("owner/name", one of GET /repos) runs the agent in a sandbox; without one it
is a plain chat: no sandbox, and the model answers without tools. The gateway owns sandboxes (via
the orchestrator) and the session queues (via the bus); brain workers run the sessions it
enqueues on otto.sessions.
"""
import asyncio
import json
import re
import uuid
from contextlib import asynccontextmanager, suppress
from datetime import timedelta
from importlib import metadata

import anyio
from aio_pika import DeliveryMode, Message, connect_robust
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from kubernetes.client.exceptions import ApiException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.exc import IntegrityError
from starlette.websockets import WebSocketDisconnect

from brain.bus import bus_call, start_consumer, stop_consumer
from gateway import (
    auth,
    errors,
    github_app,
    issues,
    limits,
    live,
    reviews,
    tokens,
    workers,
)
from gateway import ci as gci
from orchestrator import sandbox
from shared import ci, config, email, health, review, usage
from shared.accounts import deactivate, prune_unconfirmed, purge_deleted
from shared.bus import (
    CI_QUEUE,
    REVIEWS_QUEUE,
    SESSIONS_QUEUE,
    actions_queue,
    chat_job,
    connect_with_backoff,
    results_queue,
    resume_job,
    retry_job,
    review_job,
    reviewed_job,
    start_job,
)
from shared.db import get_db, get_engine, init_db
from shared.events import append_event, client_message_seq, load_events, redact
from shared.models import User, as_utc, utcnow
from shared.observability import init_sentry, report
from shared.sessions import (
    ACTIVE,
    attach_repo,
    attention,
    count_active_agents,
    create_session,
    delete_session,
    end_seqs,
    get_session,
    list_sessions,
    mark_seen,
    record_pr,
    repo_sessions_since,
    session_for_client_message,
    set_model,
    set_status,
    set_title,
    sweep_stale_sessions,
    transition,
    work_branch,
)

PING_TIMEOUT = 5  # seconds to wait for a warm runner to answer control.ping / control.shutdown
PING_INTERVAL = 20  # seconds between WebSocket heartbeats
IDLE = ("pending", "done", "failed", "interrupted", "stopped", "limited")  # statuses that may take a follow-up
RETRYABLE = ("failed", "interrupted")  # a turn that ended in an error, which POST .../retry runs again
REPO_NAME = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+")
NEW_REPO = "Start a new chat for a different repo."
REVIEW_ONLY = "A review chat can't change code yet. Start a new chat and mention the repo with @."
UNAVAILABLE = "Unavailable right now. Try again later."  # the picker's hint for a model without a key
DAY = 24 * 3600  # seconds between sweeps of unconfirmed sign-ups and deleted accounts
BUS_STARTUP_WAIT = 5  # seconds the gateway waits for RabbitMQ before it serves without it


def check_production():
    """Refuse to start in production with settings that only make sense locally."""
    if not config.PRODUCTION:
        return
    if not config.FRONTEND_URL.startswith("https://"):
        raise RuntimeError(f"OTTO_ENV=production needs an https:// FRONTEND_URL; got {config.FRONTEND_URL!r}")
    if bad := [o for o in config.CORS_ORIGINS if not o.startswith("https://")]:
        raise RuntimeError(f"OTTO_ENV=production needs https:// CORS_ORIGINS; got {', '.join(bad)}")


def docs_urls() -> dict:
    """/docs, /redoc and /openapi.json while OTTO_DOCS is on (by default, everywhere but production)."""
    if config.DOCS:
        return {"docs_url": "/docs", "redoc_url": "/redoc", "openapi_url": "/openapi.json"}
    return {"docs_url": None, "redoc_url": None, "openapi_url": None}


def version() -> str:
    if config.VERSION:
        return config.VERSION
    try:
        return metadata.version("otto")
    except metadata.PackageNotFoundError:
        return "dev"


def _prune_unconfirmed():
    if pruned := prune_unconfirmed():
        print(f"[gateway] deleted {len(pruned)} email sign-up(s) left unconfirmed for a week", flush=True)


def _purge_deleted():
    if purged := purge_deleted():
        print(f"[gateway] purged {len(purged)} deleted account(s): {', '.join(purged)}", flush=True)


def _prune_deliveries():
    if pruned := ci.prune_deliveries():
        print(f"[gateway] forgot {pruned} webhook delivery id(s) older than a week", flush=True)


async def daily(fn):
    """fn (blocking) once a day, until cancelled; an error is logged and the next day tries again."""
    while True:
        await asyncio.sleep(DAY)
        try:
            await asyncio.to_thread(fn)
        except Exception as e:
            print(f"[gateway] daily {fn.__name__} failed: {e}", flush=True)
            report(e)


@asynccontextmanager
async def lifespan(app):
    auth.check_secret()
    check_production()
    init_db()
    health.clear()  # what a worker found unusable counts until the gateway restarts
    if pruned := tokens.prune_refresh():
        print(f"[gateway] deleted {pruned} refresh token(s) that expired over a week ago", flush=True)
    _prune_unconfirmed()
    _purge_deleted()
    _prune_deliveries()
    swept = sweep_stale_sessions()
    if swept:
        print(f"[gateway] marked {len(swept)} stale session(s) interrupted: {', '.join(swept)}", flush=True)
    # RabbitMQ is waited for only briefly: without it the gateway still serves (GET /health says
    # "bus": "down"), and whatever needs it answers 503 bus_unavailable until it connects
    app.state.conn = app.state.ch = app.state.ci_consumer = app.state.review_consumer = None
    bus = asyncio.create_task(_connect_bus(app))
    await asyncio.wait({bus}, timeout=BUS_STARTUP_WAIT)
    listener = None
    sweepers = [asyncio.create_task(daily(fn)) for fn in (_prune_unconfirmed, _purge_deleted, _prune_deliveries)]
    try:
        engine = get_engine()
        if engine.dialect.name == "postgresql":
            listener = live.start(live.pg_url(engine.url))
        else:
            print("[gateway] not on Postgres: WebSockets replay events but get no live ones", flush=True)
        app.state.create_lock = asyncio.Lock()
        yield
    finally:
        consumers = [t for t in (app.state.ci_consumer, app.state.review_consumer) if t]
        for task in (bus, *sweepers, *consumers):
            task.cancel()
        gci.stop_watching()
        if listener:
            await live.stop(listener)
        if app.state.conn:
            await app.state.conn.close()


async def _connect_bus(app):
    """Connect to RabbitMQ (retrying with backoff until it answers) and declare the sessions queue.
    The connection is robust: once made, it reconnects by itself."""
    conn = await connect_with_backoff(connect_robust, config.BUS_URL, "gateway")
    app.state.conn = conn
    ch = await conn.channel()
    await ch.declare_queue(SESSIONS_QUEUE, durable=True)
    # CI news (pushes the brain announces, GitHub's webhooks), applied by this gateway: gateway/ci.py
    app.state.ci_consumer = asyncio.create_task(gci.consume(await ch.declare_queue(CI_QUEUE, durable=True)))
    # review requests from GitHub, and the brain's reviews to post: gateway/reviews.py
    app.state.review_consumer = asyncio.create_task(
        reviews.consume(await ch.declare_queue(REVIEWS_QUEUE, durable=True), ch))
    app.state.ch = ch


def _bus_up() -> bool:
    """Connected now: a robust connection clears `connected` while it's down, between reconnects."""
    conn = app.state.conn
    return app.state.ch is not None and conn is not None and conn.connected.is_set()


def _channel():
    """The bus channel; 503 bus_unavailable (nothing stored yet) while RabbitMQ is unreachable."""
    if not _bus_up():
        raise errors.Refused(503, "bus_unavailable", "Otto can't reach its message queue right now. "
                                                     "Try again in a minute.")
    return app.state.ch


init_sentry("gateway")  # before the app exists, so its request handling is instrumented
app = FastAPI(title="Otto", lifespan=lifespan, **docs_urls())
app.include_router(auth.router)
app.include_router(github_app.router)
app.include_router(gci.router)
app.include_router(issues.router)
app.include_router(reviews.router)
app.add_exception_handler(errors.Refused, errors.handle)


class DailyLimit(Exception):
    def __init__(self, info):
        self.info = info


@app.exception_handler(DailyLimit)
async def daily_limit(request: Request, e: DailyLimit):
    return JSONResponse({"code": "daily_limit", **e.info}, 429)


# added last, so it wraps everything above: refusals still carry CORS headers
app.add_middleware(CORSMiddleware, allow_origins=config.CORS_ORIGINS, allow_credentials=True,
                   allow_methods=["*"], allow_headers=["*"])


def unavailable_model(model, hint=UNAVAILABLE) -> HTTPException:
    """400 for a model that can't be used, in FastAPI's validation-detail shape, with the hint
    GET /models shows beside it."""
    msg = (f"Value error, unknown or unavailable model {model!r}; see GET /models" if hint == UNAVAILABLE
           else f"Value error, model {model!r} is unavailable: {hint}")
    return HTTPException(400, [{"type": "value_error", "loc": ["body", "model"], "input": model, "msg": msg,
                                "hint": hint}])


def _usable(model):
    """400 unless `model` (one asked for) has a key and isn't marked unusable (see _healthy)."""
    if not config.is_available(model):
        raise unavailable_model(model)
    _healthy(model)


def _healthy(model):
    """400 if a worker found `model` (or its provider) unusable since the gateway started
    (provider_health: out of credit, a bad key, an unknown model)."""
    if reason := health.reason_for(model):
        raise unavailable_model(model, health.HINTS.get(reason, UNAVAILABLE))


def repo_name(v):
    """"owner/name" (a leading @ is fine); ValueError (422) for anything else."""
    if v is None:
        return None
    v = v.strip().removeprefix("@")
    if not REPO_NAME.fullmatch(v):
        raise ValueError('repo must be "owner/name", as GET /repos lists it')
    return v


# the client's id for a message: posting it again (a retry, a double click) stores nothing
CLIENT_MESSAGE_ID = r"^[A-Za-z0-9_-]{8,64}$"


class NewSession(BaseModel):
    message: str = Field(min_length=1)
    repo: str | None = None  # "owner/name" from GET /repos; None: a plain chat
    model: str | None = None  # a catalog id (GET /models); None: the user's default, else the server's
    # posting it again returns the chat the first post made
    client_message_id: str | None = Field(default=None, pattern=CLIENT_MESSAGE_ID)
    issue: int | None = Field(default=None, ge=1, le=10**9)  # an issue of the repo to work on (# in the composer)

    _repo = field_validator("repo")(repo_name)

    @field_validator("model")
    @classmethod
    def available_model(cls, v):
        if v is not None and not config.is_available(v):
            raise ValueError(f"unknown or unavailable model {v!r}; see GET /models")
        return v


class FollowUp(BaseModel):
    text: str = Field(min_length=1)
    repo: str | None = None  # attaches a repo to a plain chat; the chat's own repo is fine too
    model: str | None = None  # a catalog id: the chat continues on it from this message on
    client_message_id: str | None = Field(default=None, pattern=CLIENT_MESSAGE_ID)
    issue: int | None = Field(default=None, ge=1, le=10**9)  # an issue of the chat's repo to work on

    _repo = field_validator("repo")(repo_name)


class Rename(BaseModel):
    title: str = Field(max_length=200)

    @field_validator("title")
    @classmethod
    def not_blank(cls, v):
        if not v.strip():
            raise ValueError("a title is required")
        return " ".join(v.split())


def new_session_id() -> str:
    return uuid.uuid4().hex[:10]  # lowercase alphanumerics: a valid k8s name


def _owned(row, user) -> bool:
    return row is not None and row.user_id is not None and row.user_id == user.id


def _row(sid, user):
    """The user's session; someone else's is 404 too, so ids reveal nothing."""
    row = get_session(sid)
    if not _owned(row, user):
        raise HTTPException(404, f"no session {sid!r}")
    return row


def _fail(sid, stage, e):
    """Record a provisioning error, mark the session failed, and answer 502."""
    msg = redact(f"{type(e).__name__}: {e}")[:2000]
    append_event(sid, "error", {"stage": stage, "message": msg})
    transition(sid, "failed", ACTIVE)
    raise HTTPException(502, f"{stage} failed: {msg}")


async def _facts(row) -> dict:
    """What a plain chat's model is told is true right now: whether the workers are up (as /health
    says) and the names of the user's repos (left out if GitHub can't say)."""
    facts = {"workers": "online" if await workers.online() else "offline"}
    if row.kind == "review" and (req := review.latest(row.id, review.EVENT_REQUESTED)):
        facts["review"] = {"repo": req["repo"], "number": req["number"]}
    try:
        facts["repos"] = [r["full_name"] for r in await asyncio.to_thread(github_app.user_repos, row.user_id)]
    except github_app.GitHubError as e:
        print(f"[gateway] no repo names for chat {row.id}'s prompt: {e}", flush=True)
    return facts


async def _enqueue(ch, sid, job):
    row = get_session(sid)
    if row is not None and row.repo is None:  # a plain chat: the brain can't ask the cluster or GitHub
        job = {**job, "facts": await _facts(row)}
    # queued BEFORE publishing, so a fast worker never sees a stale status
    transition(sid, "queued", {"provisioning"})
    try:
        await ch.default_exchange.publish(
            Message(json.dumps(job).encode(), delivery_mode=DeliveryMode.PERSISTENT),
            routing_key=SESSIONS_QUEUE)
    except Exception as e:
        _fail(sid, "enqueue", e)


async def _control(ch, sid, kind) -> dict:
    """Send a control action to the session's runner and wait briefly for its answer."""
    await ch.declare_queue(actions_queue(sid), durable=True)
    results = await ch.declare_queue(results_queue(sid), durable=True)
    pending, consumer = start_consumer(results)
    try:
        return await bus_call(ch, pending, sid, kind, {}, timeout=PING_TIMEOUT)
    finally:
        await stop_consumer(pending, consumer)


async def _queues(ch, sid):
    return [await ch.declare_queue(q, durable=True) for q in (actions_queue(sid), results_queue(sid))]


async def _status(sid) -> str:
    if not await workers.online():  # don't wait on a cluster that doesn't answer
        return "unknown"
    try:
        return await asyncio.to_thread(sandbox.sandbox_status, sid)
    except Exception as e:  # k8s unreachable: say so rather than fail the request
        print(f"[gateway] sandbox_status({sid}) failed: {e}", flush=True)
        return "unknown"


def _summary(row, ends=None, cis=None) -> dict:
    """A chat for the sidebar; ends, cis: end_seqs and ci.states of the listed sessions (one query
    each for the list). ci: the state of its pushed head's CI (None: nothing pushed)."""
    ends = end_seqs([row.id]) if ends is None else ends
    cis = ci.states([row.id]) if cis is None else cis
    found = cis.get(row.id)
    return {"id": row.id, "title": row.title, "status": row.status, "repo": row.repo, "model": row.model,
            "kind": row.kind, "pr_url": row.pr_url, "updated_at": as_utc(row.updated_at),
            "attention": attention(row, ends.get(row.id), found), "ci": found[1] if found else None}


def _within_limit(user):
    """429 {"code": "daily_limit", "resets_at", "used", "limit"} once the user used today's tokens."""
    if info := usage.limit_status(user.id):
        raise DailyLimit(info)


def _model_for(user, asked) -> str:
    """The model a new session runs on: the one asked for, else the user's default (while it's
    available), else the server's."""
    mine = user.default_model if user.default_model and config.is_available(user.default_model) else None
    model = asked or mine or config.DEFAULT_MODEL
    if not config.is_available(model):
        raise HTTPException(503, f"default model {model!r} is not available: set OPENROUTER_API_KEY, "
                                 "or OPENAI_API_KEY with OTTO_OPENAI_MODELS (see GET /models)")
    return model


async def _repo_for(user, name) -> dict:
    """The user's repo called name, with its installation; 403 unless one of their installations
    can reach it."""
    found = await asyncio.to_thread(github_app.repo_access, user.id, name)
    if found is None:
        raise HTTPException(403, f"{name} isn't one of your repos: connect it on GitHub (GET /repos lists yours)")
    return found


async def _issue_for(repo, number) -> dict | None:
    """Issue #number of repo, read from GitHub (gateway/issues.py), or None with no number. Refused,
    with nothing stored, for an issue without a repo, a pull request, a number that doesn't exist,
    or the App without the Issues permission."""
    if number is None:
        return None
    if repo is None:
        raise errors.Refused(422, "issue_needs_repo", "Mention a repo with @ to work on one of its issues.")
    return await asyncio.to_thread(issues.fetch, repo["installation_id"], repo["full_name"], number)


def _issue_message(text, issue) -> dict:
    """The llm.message payload of a user message that links an issue: the agent gets the issue
    (framed as untrusted data), the thread shows the user's words and the issue's card."""
    return {"message": {"role": "user", "content": issues.agent_message(text, issue)}, "display": text,
            "issue": issues.card(issue)}


def _room_for_an_agent(user):
    """429 unless the user, and the cluster, can take one more agent session at work. Plain chats
    have no sandbox and don't count. Call it under app.state.create_lock, with the claim."""
    if count_active_agents(user.id) >= config.MAX_ACTIVE_SESSIONS:
        raise HTTPException(429, f"you have {config.MAX_ACTIVE_SESSIONS} agent sessions at work already; "
                                 "wait for one to finish, or stop one")
    if count_active_agents() >= config.MAX_ACTIVE_SANDBOXES:
        raise HTTPException(429, f"all {config.MAX_ACTIVE_SANDBOXES} sandboxes are busy; try again in a few minutes")


async def _create_sandbox(sid, repo):
    try:
        await asyncio.to_thread(sandbox.create_sandbox, sid, f"https://github.com/{repo['full_name']}",
                                installation_id=repo["installation_id"])
    except Exception:
        workers.forget()  # the cluster may have gone away since the last check: look again next time
        raise


@app.get("/health")
async def health_status(request: Request, response: Response):
    """No sign-in needed: the landing page's status pill and the app's offline states. status:
    "paused" while OTTO_ACCEPTING is false (no new accounts), else "up"; workers: whether the
    sandbox cluster is reachable (checked at most every WORKERS_CHECK_SECONDS); bus: whether RabbitMQ
    is connected. It never waits on RabbitMQ, so it answers while the broker is down."""
    origin = request.headers.get("origin")
    if origin and origin in config.LANDING_ORIGINS:  # the app's origins get CORS from the middleware
        response.headers["Access-Control-Allow-Origin"] = origin
    response.headers["Cache-Control"] = "no-store"
    return {"status": "up" if config.ACCEPTING else "paused",
            "workers": "online" if await workers.online() else "offline",
            # whether RabbitMQ is connected: without it, no chat can start or go on
            "bus": "up" if _bus_up() else "down", "version": version(),
            # whether "Forgot password?" can email a link (a key, or development)
            "password_reset": email.available()}


class WakeRequest(BaseModel):
    message: str = Field(default="", max_length=1000)


@app.post("/wake-requests", status_code=202)
def wake_request(body: WakeRequest, request: Request, user: User = Depends(auth.current_user)):
    """Ask Taufik to bring the workers back up: one email to OTTO_NOTIFY_TO (never to the user),
    with the user's email as reply_to. Once per user per hour (429 rate_limited)."""
    if not email.available():
        raise errors.Refused(503, "email_unavailable", "Otto can't send that right now. Email hello@taufi.dev.")
    limits.hit("wake", f"user:{user.id}")
    who = user.email or f"@{user.github_login} (GitHub, no email)"
    reply_to = email.single_address(user.email) if user.email else None
    to = config.OTTO_NOTIFY_TO or "(OTTO_NOTIFY_TO unset)"
    try:
        email.send([to], *email.wake_email(f"{user.name} <{who}>" if user.email else f"{user.name}, {who}",
                                           body.message.strip(), "the app (workers offline)",
                                           request.headers.get("user-agent", "")[:300]), reply_to=reply_to)
    except email.EmailError as e:
        print(f"[wake] the email for user {user.id} didn't go: {e}", flush=True)
        limits.refund("wake", f"user:{user.id}")  # it didn't go: they may try again
        raise errors.Refused(502, "email_failed", "That didn't send. Try again in a minute.") from None
    return {"ok": True}


@app.get("/models")
def models():
    """The model catalog for the frontend's picker; available: its provider has an API key, and no
    worker found it unusable (out of credit, a bad key, an unknown model) since the gateway started.
    An unavailable model comes with a hint to show beside it."""
    out = []
    bad = health.unusable()  # providers or models a worker found unusable since the gateway started
    for m in config.MODELS:
        reason = bad.get(m["provider"]) or bad.get(m["id"])
        available = config.is_available(m["id"]) and reason is None
        hint = health.HINTS.get(reason, UNAVAILABLE) if reason else None if available else UNAVAILABLE
        out.append({"id": m["id"], "label": m["label"], "provider": m["provider"],
                    "description": m.get("description"), "available": available, "hint": hint})
    return {"default_model": config.DEFAULT_MODEL, "models": out}


@app.post("/sessions", status_code=201)
async def create(body: NewSession, response: Response, user: User = Depends(auth.verified_user)):
    """A new chat. With a repo, Otto works on it in a sandbox; without one, it just answers. A
    client_message_id the user made a chat with already is that chat posted again: 200 with the
    chat as it is, and nothing else."""
    if again := _created_already(user, body):
        response.status_code = 200
        return again
    ch = _channel()
    _within_limit(user)
    model = _model_for(user, body.model)
    _usable(model)
    if body.repo:
        await workers.require()  # 503 workers_offline before anything is created
    repo = await _repo_for(user, body.repo) if body.repo else None
    issue = await _issue_for(repo, body.issue)
    async with app.state.create_lock:  # count + insert as one step within this gateway
        if again := _created_already(user, body):  # the same chat, posted while its first post was at work
            response.status_code = 200
            return again
        if repo:
            _room_for_an_agent(user)
        sid = new_session_id()
        try:
            row = create_session(sid, task=body.message, repo=repo["full_name"] if repo else None, model=model,
                                 status="provisioning", user_id=user.id, client_message_id=body.client_message_id)
        except IntegrityError:
            if again := _created_already(user, body):  # another gateway made it first
                response.status_code = 200
                return again
            raise
    if issue:  # the first message, as the agent gets it (brain.loop.start_session uses it)
        append_event(sid, "llm.message", _issue_message(row.task, issue))
    if repo:
        try:
            await _create_sandbox(sid, repo)
        except Exception as e:
            _fail(sid, "create_sandbox", e)
    # the runner needn't be up yet: its actions wait in the durable queue
    await _enqueue(ch, sid, start_job(sid) if repo else chat_job(sid))
    return {"id": sid, "status": "queued", "title": row.title, "repo": row.repo}


def _created_already(user, body: NewSession) -> dict | None:
    """The chat this user made with body's client_message_id, as POST /sessions answers it."""
    row = body.client_message_id and session_for_client_message(user.id, body.client_message_id)
    return {"id": row.id, "status": row.status, "title": row.title, "repo": row.repo} if row else None


@app.get("/sessions")
def sessions(user: User = Depends(auth.verified_user)):
    """The user's chats for the sidebar, most recently active first, each with its `attention`."""
    rows = list_sessions(user.id)
    ids = [r.id for r in rows]
    ends, cis = end_seqs(ids), ci.states(ids)
    return [_summary(r, ends, cis) for r in rows]


class Seen(BaseModel):
    seq: int = Field(ge=0)


@app.post("/sessions/{sid}/seen")
def seen(sid: str, body: Seen, user: User = Depends(auth.verified_user)):
    """The user saw the chat up to event `seq` (never backwards): its finished turn stops wanting
    attention in the sidebar."""
    _row(sid, user)
    return {"last_seen_seq": mark_seen(sid, body.seq)}


@app.get("/sessions/{sid}")
async def session(sid: str, user: User = Depends(auth.verified_user)):
    """The chat. Opening it reads its CI from GitHub again while that isn't final (in the
    background: new results arrive as ci.updated events)."""
    row = _row(sid, user)
    if row.head_sha and (ci.latest(sid) or {}).get("state") not in ci.FINAL:
        gci.watch(sid)
    branch = row.work_branch or (work_branch(sid) if row.repo else None)
    return {**_summary(row), "task": row.task, "repo_url": row.repo_url, "work_branch": branch,
            "created_at": as_utc(row.created_at), "sandbox_status": await _status(sid) if row.repo else None}


@app.patch("/sessions/{sid}")
def rename(sid: str, body: Rename, user: User = Depends(auth.verified_user)):
    _row(sid, user)
    set_title(sid, body.title)
    return _summary(get_session(sid))


@app.get("/sessions/{sid}/events")
def events(sid: str, after_seq: int = Query(0, ge=0), user: User = Depends(auth.verified_user)):
    _row(sid, user)
    return [{"seq": e.seq, "ts": e.ts, "type": e.type, "payload": e.payload}
            for e in load_events(sid, after_seq=after_seq)]


def _event_json(e) -> dict:
    return {"seq": e.seq, "ts": e.ts.isoformat(), "type": e.type, "payload": e.payload}


async def _send_after(websocket, sid, last) -> int:
    """Send every stored event with seq > last, in order. Returns the last seq sent."""
    for e in await asyncio.to_thread(load_events, sid, last):
        await websocket.send_text(json.dumps(_event_json(e)))
        last = e.seq
    return last


# user id -> a function per open WebSocket of theirs that ends it (deleting the account does)
_sockets: dict[str, set] = {}
ACCOUNT_DELETED = 4401, "this account was deleted"


def _end_sockets(user_id):
    """End the user's open WebSockets on this gateway: they close with 4401."""
    for end in list(_sockets.get(user_id, ())):
        end()


def _account_gone(user_id) -> bool:
    with get_db() as s:
        user = s.get(User, user_id)
    return user is None or user.deleted_at is not None


class AccountGone(Exception):
    pass


async def _stream(websocket, sid, after_seq, q, user_id):
    """Replay events after after_seq, then send new ones as notifications arrive on q. Each
    heartbeat checks the account is still there (one deleted by another process, e.g. the support
    CLI, can't reach _sockets): AccountGone if not."""
    last = await _send_after(websocket, sid, after_seq)
    loop = asyncio.get_running_loop()
    next_ping = loop.time() + PING_INTERVAL
    while True:
        try:
            seq = await asyncio.wait_for(q.get(), max(next_ping - loop.time(), 0))
        except TimeoutError:
            if await asyncio.to_thread(_account_gone, user_id):
                raise AccountGone(user_id) from None
            await websocket.send_text(json.dumps({"type": "ping"}))
            next_ping = loop.time() + PING_INTERVAL
            continue
        # seqs up to `last` were sent already (dedupe). Reading everything after `last` also fills
        # gaps: notified of 5 when 4 never was sends 4, then 5. None: notifications may be lost
        if seq is None or seq > last:
            last = await _send_after(websocket, sid, last)


async def _read_until_closed(websocket):
    """The socket is read-only: drop whatever the client sends, and return once it disconnects."""
    while (await websocket.receive())["type"] != "websocket.disconnect":
        pass


@app.post("/sessions/{sid}/ws-ticket")
def ws_ticket(sid: str, user: User = Depends(auth.verified_user)):
    """A single-use ticket, good for TICKET_TTL seconds, to open this session's WebSocket."""
    _row(sid, user)
    return {"ticket": tokens.issue_ticket(user.id, sid)}


@app.websocket("/sessions/{sid}/ws")
async def watch(websocket: WebSocket, sid: str, ticket: str | None = None, after_seq: int = Query(0, ge=0)):
    """Events with seq > after_seq, then new ones live, as JSON {seq, ts, type, payload}.

    A {"type": "ping"} goes out every PING_INTERVAL seconds. To resume after a drop, get a new
    ticket and reconnect with after_seq=<last seq received>. Follow-ups go through
    POST /sessions/{sid}/messages.

    Needs a ticket from POST /sessions/{sid}/ws-ticket (browsers can't send an Authorization
    header on a WebSocket, and access tokens don't belong in URLs) and an Origin in CORS_ORIGINS.
    Refusals close with 4403 (origin), 4401 (no valid ticket) or 4404 (no such session).
    Deleting the account closes it with 4401 ("this account was deleted").
    """
    await websocket.accept()  # then close, so the client sees the code (a refused handshake is a bare 403)
    if websocket.headers.get("origin") not in config.CORS_ORIGINS:
        await websocket.close(code=4403, reason="origin not allowed")
        return
    user_id = tokens.take_ticket(ticket, sid)
    if user_id is None:
        await websocket.close(code=4401, reason="get a ticket from POST /sessions/{id}/ws-ticket")
        return
    row = await asyncio.to_thread(get_session, sid)
    if row is None or row.user_id != user_id:
        await websocket.close(code=4404, reason=f"no session {sid!r}")
        return
    q = live.subscribe(sid)  # before the replay, so nothing committed in between is missed
    deleted = False

    def end():
        nonlocal deleted
        deleted = True
        tg.cancel_scope.cancel()

    try:
        async with anyio.create_task_group() as tg:
            async def read():
                await _read_until_closed(websocket)
                tg.cancel_scope.cancel()  # the client went away: stop streaming

            _sockets.setdefault(user_id, set()).add(end)
            tg.start_soon(read)
            await _stream(websocket, sid, after_seq, q, user_id)  # only ends on an error
    except* WebSocketDisconnect:
        pass
    except* AccountGone:
        deleted = True
    except* Exception as eg:
        e = eg.exceptions[0]
        print(f"[gateway] event stream for {sid} failed: {type(e).__name__}: {e}", flush=True)
        with suppress(Exception):
            await websocket.close(code=1011)
    finally:
        live.unsubscribe(sid, q)
        if (mine := _sockets.get(user_id)) is not None:
            mine.discard(end)
            if not mine:
                del _sockets[user_id]
    if deleted:
        with suppress(Exception):
            await websocket.close(code=ACCOUNT_DELETED[0], reason=ACCOUNT_DELETED[1])


@app.post("/sessions/{sid}/messages", status_code=202)
async def follow_up(sid: str, body: FollowUp, user: User = Depends(auth.verified_user)):
    """The next message. A repo given to a plain chat attaches it: the chat gets a sandbox and
    the agent takes over. A chat keeps its first repo: another one is 409. A client_message_id
    stored already is this message posted again: 202 with the chat as it is, and nothing else."""
    row = _row(sid, user)
    if _posted_already(sid, body):
        return {"id": sid, "status": row.status, "repo": row.repo}
    ch = _channel()
    # the model this message would run on: one asked for, else the chat's own
    _usable(body.model) if body.model is not None else _healthy(row.model)
    _within_limit(user)
    if row.kind == "review" and (body.repo or body.issue):
        raise errors.Refused(409, "review_chat", REVIEW_ONLY)
    if body.repo and row.repo and body.repo.lower() != row.repo.lower():
        raise HTTPException(409, NEW_REPO)
    if row.repo or body.repo:
        await workers.require()  # 503 workers_offline, with nothing stored
    repo = await _repo_for(user, row.repo or body.repo) if row.repo or body.repo else None
    issue = await _issue_for(repo, body.issue)
    async with app.state.create_lock:  # count + claim as one step within this gateway
        if repo and row.status in IDLE:
            _room_for_an_agent(user)
        # claim the session atomically; a busy one (or a concurrent follow-up) gets 409
        if not transition(sid, "provisioning", IDLE):
            now = _row(sid, user)
            if _posted_already(sid, body):  # the same message, posted while its first post was at work
                return {"id": sid, "status": now.status, "repo": now.repo}
            raise HTTPException(409, f"session {sid} is {now.status}; wait until it finishes")
    if repo is None:
        _switch_model(sid, body.model)
        _store_follow_up(sid, body)
        await _enqueue(ch, sid, chat_job(sid, body.text))
        return {"id": sid, "status": "queued", "repo": None}
    attaching = row.repo is None
    # another follow-up may have attached a repo between our read and our claim
    if (attaching and not attach_repo(sid, repo["full_name"])
            and get_session(sid).repo.lower() != repo["full_name"].lower()):
        transition(sid, row.status, {"provisioning"})
        raise HTTPException(409, NEW_REPO)
    _switch_model(sid, body.model)
    text = _store_follow_up(sid, body, issue)  # after repo.attached, so the message belongs to the agent's turn
    try:
        if attaching:
            await _create_sandbox(sid, repo)
        else:
            await _wake_sandbox(ch, sid, repo)
    except HTTPException:
        raise
    except Exception as e:
        _fail(sid, "sandbox", e)
    await _enqueue(ch, sid, resume_job(sid, text))
    return {"id": sid, "status": "queued", "repo": repo["full_name"]}


class Retry(BaseModel):
    model: str | None = None  # a catalog id: retry on another model (the chat stays on it)


class OpenPr(BaseModel):
    title: str | None = Field(default=None, max_length=256)  # instead of the proposal's


def _proposal(sid) -> dict | None:
    """The chat's latest pull-request proposal (pr.proposed: a newer one replaces older ones)."""
    return next((e.payload for e in reversed(load_events(sid)) if e.type == "pr.proposed"), None)


def _pr_lock(sid) -> asyncio.Lock:
    locks = app.state.__dict__.setdefault("pr_locks", {})
    return locks.setdefault(sid, asyncio.Lock())


def _pr_json(sid, row, title, created) -> dict:
    opened = next((e.payload for e in reversed(load_events(sid))
                   if e.type == "pr.opened" and e.payload.get("html_url") == row.pr_url), {})
    return {"number": opened.get("number"), "url": row.pr_url, "title": title, "created": created}


@app.post("/sessions/{sid}/pr", status_code=201)
async def open_pull_request(sid: str, response: Response, body: OpenPr | None = None,
                            user: User = Depends(auth.verified_user)):
    """Open the chat's proposed pull request on GitHub, as the user decided (Otto never opens one
    itself). Idempotent: a PR already open for otto/<id> is returned (200), not duplicated. 409
    while Otto works or with nothing proposed; 502 if GitHub refuses."""
    _row(sid, user)
    async with _pr_lock(sid):  # double clicks and two tabs: one PR
        row = get_session(sid)
        proposal = _proposal(sid)
        if row.pr_url:
            response.status_code = 200
            return _pr_json(sid, row, proposal.get("title") if proposal else None, False)
        if row.status in ACTIVE:
            raise HTTPException(409, "Otto is still working on this chat; open the pull request when it finishes")
        if proposal is None or not row.repo:
            raise HTTPException(409, "nothing to open yet: Otto hasn't proposed a pull request in this chat")
        repo = await _repo_for(user, row.repo)
        title = (body.title.strip() if body and body.title and body.title.strip() else None) or proposal.get("title")
        try:
            pr = await asyncio.to_thread(github_app.open_pull, repo["installation_id"], repo["full_name"], title,
                                         proposal.get("body") or "", proposal.get("head") or work_branch(sid),
                                         proposal.get("base") or repo.get("default_branch") or "main")
        except github_app.GitHubError as e:
            raise HTTPException(502, f"GitHub didn't open the pull request: {e}") from None
        record_pr(sid, pr["number"], pr["html_url"])
        return {"number": pr["number"], "url": pr["html_url"], "title": pr.get("title") or title, "created": True}


@app.post("/sessions/{sid}/pr/decline")
def decline_pull_request(sid: str, user: User = Depends(auth.verified_user)):
    """Not now: the chat notes it (pr.declined). The proposal stays: POST .../pr still opens it."""
    row = _row(sid, user)
    if _proposal(sid) is None or row.pr_url:
        raise HTTPException(409, "there's no proposed pull request to decline")
    append_event(sid, "pr.declined", {})
    return {"ok": True}


@app.post("/sessions/{sid}/retry", status_code=202)
async def retry(sid: str, body: Retry | None = None, user: User = Depends(auth.verified_user)):
    """Run a failed (or interrupted) turn again from where it stopped, with no new message: the
    error card's Retry, optionally on another model. Other statuses are 409."""
    ch = _channel()
    row = _row(sid, user)
    if row.kind == "review" and row.status in RETRYABLE and review.latest(sid, review.EVENT_DRAFTED):
        return await _retry_review(ch, sid)
    model = body.model if body else None
    _usable(model) if model is not None else _healthy(row.model)  # the model the retry would run on
    _within_limit(user)
    if row.repo:
        await workers.require()
    repo = await _repo_for(user, row.repo) if row.repo else None
    async with app.state.create_lock:  # count + claim as one step within this gateway
        if row.status not in RETRYABLE:
            raise HTTPException(409, f"session {sid} is {row.status}; only a failed session can be retried")
        if repo:
            _room_for_an_agent(user)
        if not transition(sid, "provisioning", RETRYABLE):
            raise HTTPException(409, f"session {sid} is {_row(sid, user).status}; only a failed session can be retried")
    _switch_model(sid, model)
    if repo:
        try:
            await _wake_sandbox(ch, sid, repo)
        except HTTPException:
            raise
        except Exception as e:
            _fail(sid, "sandbox", e)
    # a review chat whose review was never written: write it (it's posted when it is)
    unwritten = row.kind == "review" and review.latest(sid, review.EVENT_DRAFTED) is None
    await _enqueue(ch, sid, review_job(sid) if unwritten else retry_job(sid))
    return {"id": sid, "status": "queued"}


async def _retry_review(ch, sid) -> dict:
    """Retry in a review chat whose review is written: never a model call, never a second review
    on GitHub. Posted already: the chat is rebuilt from what's stored. Not posted yet: it's
    queued for posting (gateway/reviews.post looks on GitHub first)."""
    if not await asyncio.to_thread(reviews.rebuild, sid):
        await ch.default_exchange.publish(Message(json.dumps(reviewed_job(sid, "drafted")).encode(),
                                                  delivery_mode=DeliveryMode.PERSISTENT), routing_key=REVIEWS_QUEUE)
    return {"id": sid, "status": get_session(sid).status}


@app.post("/sessions/{sid}/ci/fix", status_code=202)
async def fix_ci(sid: str, user: User = Depends(auth.verified_user)):
    """Fix CI: a follow-up turn on the failed CI of the chat's pushed head. The failing jobs' logs
    (gateway/ci.py: trimmed, framed as untrusted data) go to the agent, which fixes the problem and
    pushes to the same branch, so the PR updates and CI runs again. Like any turn: 503
    workers_offline, 429 at the daily limit, 409 while the chat works (one turn at a time). Only
    the user starts it: a failure after a fix starts nothing by itself."""
    row = _row(sid, user)
    snap = ci.latest(sid) if row.repo and row.head_sha else None
    if snap is None or snap.get("sha") != row.head_sha or snap.get("state") != "failed":
        raise HTTPException(409, "CI hasn't failed on Otto's latest push in this chat")
    ch = _channel()
    _healthy(row.model)
    _within_limit(user)
    await workers.require()
    repo = await _repo_for(user, row.repo)
    if row.status not in IDLE:
        raise HTTPException(409, f"session {sid} is {row.status}; wait until it finishes")
    logs = await asyncio.to_thread(gci.failing_logs, row, snap)
    text = gci.fix_prompt(snap, logs, work_branch(sid))
    async with app.state.create_lock:  # count + claim as one step within this gateway
        _room_for_an_agent(user)
        if not transition(sid, "provisioning", IDLE):
            raise HTTPException(409, f"session {sid} is {_row(sid, user).status}; wait until it finishes")
    # shown as the short request; the model gets the whole message
    append_event(sid, "llm.message", {"message": {"role": "user", "content": text}, "display": gci.fix_display(logs),
                                      "ci_fix": {"sha": snap["sha"], "checks": [l["name"] for l in logs]}})
    try:
        await _wake_sandbox(ch, sid, repo)
    except HTTPException:
        raise
    except Exception as e:
        _fail(sid, "sandbox", e)
    await _enqueue(ch, sid, resume_job(sid, text))
    return {"id": sid, "status": "queued"}


@app.post("/sessions/{sid}/ci/check")
async def check_ci(sid: str, user: User = Depends(auth.verified_user)):
    """Check again: read the CI of the chat's latest push from GitHub once (the "CI status unknown"
    row's link). {ci: the state now}; still "unknown" if GitHub had nothing new."""
    row = _row(sid, user)
    if not (row.repo and row.head_sha):
        raise HTTPException(409, "Otto hasn't pushed anything in this chat")
    await asyncio.to_thread(gci.reconcile, sid)
    found = ci.states([sid]).get(sid)
    return {"ci": found[1] if found else None}


def _switch_model(sid, model):
    """A follow-up that names another model moves the chat to it (session.model_changed, before
    the message it applies to). Its history goes to the new model as it is."""
    if model is not None:
        set_model(sid, model)


def _posted_already(sid, body: FollowUp) -> bool:
    return body.client_message_id is not None and client_message_seq(sid, body.client_message_id) is not None


def _store_follow_up(sid, body: FollowUp, issue=None) -> str:
    """Store the follow-up as the conversation's next user message now, so every client sees it at
    once (live, via NOTIFY); the worker continues from it without adding it again. Its
    client_message_id goes with the event, so the client that sent it can tell it's that one. With
    an issue, the agent gets it too (_issue_message). The message's text, as the model gets it."""
    cid = body.client_message_id
    payload = _issue_message(body.text, issue) if issue else {"message": {"role": "user", "content": body.text}}
    append_event(sid, "llm.message", {**payload, **({"client_message_id": cid} if cid else {})}, client_message_id=cid)
    return payload["message"]["content"]


async def _wake_sandbox(ch, sid, repo):
    """Reuse the session's sandbox if its runner answers; otherwise start a new one."""
    state = await asyncio.to_thread(sandbox.sandbox_status, sid)
    warm = state == "running" and (await _control(ch, sid, "control.ping")).get("pong") is True
    if warm:
        append_event(sid, "sandbox.reused", {})
        return
    # clear the old Job (its name is reused) before the queues, so nothing requeues stale work
    await asyncio.to_thread(sandbox.remove_sandbox, sid)
    for q in await _queues(ch, sid):
        await q.purge()
    # the entrypoint checks out otto/<sid>, so pushed work carries over
    await _create_sandbox(sid, repo)
    append_event(sid, "sandbox.recreated", {"previous": state})


@app.post("/sessions/{sid}/stop")
async def stop(sid: str, user: User = Depends(auth.verified_user)):
    """Stop the session and its sandbox; it stays in the list, and a follow-up starts it again."""
    row = _row(sid, user)
    ch = _channel() if row.repo else None  # a plain chat has no sandbox
    # stopped first: a worker still running this session ends after its current step
    set_status(sid, "stopped")
    if row.repo:
        await _destroy_sandbox(ch, sid)
    return {"id": sid, "status": "stopped"}


@app.delete("/sessions/{sid}")
async def delete_chat(sid: str, user: User = Depends(auth.verified_user)):
    """Delete the chat: stop its sandbox (and its queues), then delete its events and the session.
    Its token usage stays on the user's account."""
    row = _row(sid, user)
    ch = _channel() if row.repo else None  # a plain chat has no sandbox or queues
    if row.status in ACTIVE:
        set_status(sid, "stopped")  # a worker on it ends after its current step
    if row.repo:
        await _destroy_sandbox(ch, sid)
    await asyncio.to_thread(delete_session, sid)
    return {"id": sid, "deleted": True}


@app.post("/sessions/{sid}/sandbox/stop")
async def stop_sandbox(sid: str, user: User = Depends(auth.verified_user)):
    """Stop just the sandbox. A session between turns keeps its status (a follow-up starts a new
    sandbox); one that is working can't go on without it, so it is stopped too."""
    row = _row(sid, user)
    ch = _channel() if row.repo else None
    if row.status in ACTIVE:
        set_status(sid, "stopped")
    if row.repo:
        await _destroy_sandbox(ch, sid)
    return {"id": sid, "status": get_session(sid).status, "sandbox_status": "missing"}


class DeleteMe(BaseModel):
    confirm: str = Field(max_length=20)  # "DELETE", typed
    password: str | None = Field(default=None, max_length=1024)  # needed if the account has one

    @field_validator("confirm")
    @classmethod
    def typed(cls, v):
        if v != "DELETE":
            raise ValueError('type DELETE to confirm')
        return v


async def close_account(ch, user_id) -> bool:
    """Delete the account (shared.accounts.deactivate), close its WebSockets, stop its sandboxes,
    and email "Your Otto account has been deleted". False if there was no such account. DELETE /me, and the support
    path (python -m scripts.accounts delete)."""
    gone = await asyncio.to_thread(deactivate, user_id)
    if gone is None:
        return False
    _end_sockets(user_id)  # an open tab stops getting events now
    for sid in gone.sandboxes:
        try:
            await _destroy_sandbox(ch, sid)
        except Exception as e:  # best effort: a sandbox ends by itself within SANDBOX_MAX_AGE_SECONDS
            print(f"[gateway] deleting user {user_id}: sandbox of {sid}: {e}", flush=True)
    github_app.forget(user_id)
    for iid, _ in gone.installations:
        github_app.forget(installation_id=iid)
    if gone.email:
        urls = [github_app.uninstall_url(iid, account, gone.github_login) for iid, account in gone.installations]
        try:
            await asyncio.to_thread(email.send, [gone.email], *email.deleted_email(urls))
        except email.EmailError as e:
            print(f"[gateway] the deletion email to user {user_id} didn't go: {e}", flush=True)
    return True


@app.delete("/me")
async def delete_me(body: DeleteMe, response: Response, user: User = Depends(auth.current_user)):
    """Delete the account, as the Privacy Policy says: it is deactivated at once (every device
    signed out, its sessions and sandboxes stopped, GitHub dropped, its email and GitHub login
    free to sign up again) and its data purged within 30 days. Body {confirm: "DELETE", password}
    (403 without the right password, for an account that has one)."""
    if user.password_hash is not None and not auth.password_ok(user, body.password or ""):
        raise HTTPException(403, "the password is wrong")
    await close_account(_channel(), user.id)
    auth.clear_refresh(response)
    return {"ok": True}


@app.get("/usage")
async def usage_summary(user: User = Depends(auth.current_user)):
    """Tokens today (against the daily limit), this month, per day and per model; live sandboxes."""
    out = await asyncio.to_thread(usage.summary, user.id)
    # a sandbox lives at most SANDBOX_MAX_AGE_SECONDS, and creating one updates its session
    since = utcnow() - timedelta(seconds=config.SANDBOX_MAX_AGE_SECONDS + 60)
    live = []
    for row in await asyncio.to_thread(repo_sessions_since, user.id, since):
        if (state := await _status(row.id)) == "running":
            live.append({"session_id": row.id, "title": row.title, "repo": row.repo, "sandbox_status": state})
    return {**out, "active_sandboxes": live}


async def _destroy_sandbox(ch, sid):
    """Shut the session's runner down (best effort), delete its Job and its queues. With the
    workers offline only the queues go: a sandbox on an unreachable cluster ends by itself
    (SANDBOX_IDLE_MINUTES, SANDBOX_MAX_AGE_SECONDS)."""
    if not await workers.online():
        return await _delete_queues(ch, sid)
    if await _status(sid) == "running":
        try:
            await _control(ch, sid, "control.shutdown")  # best effort
        except Exception as e:
            print(f"[gateway] shutdown of {sid} failed: {e}", flush=True)
    try:
        await asyncio.to_thread(sandbox.destroy_sandbox, sid)
    except ApiException as e:
        if e.status != 404:  # no Job is fine
            append_event(sid, "error", {"stage": "destroy_sandbox", "message": redact(str(e))[:2000]})
            raise HTTPException(502, f"destroy_sandbox failed: {redact(str(e))[:500]}")
    except Exception as e:
        append_event(sid, "error", {"stage": "destroy_sandbox", "message": redact(str(e))[:2000]})
        raise HTTPException(502, f"destroy_sandbox failed: {redact(str(e))[:500]}")
    await _delete_queues(ch, sid)


async def _delete_queues(ch, sid):
    for q in await _queues(ch, sid):
        await q.delete(if_unused=False, if_empty=False)
