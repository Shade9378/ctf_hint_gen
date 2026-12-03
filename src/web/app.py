import asyncio
import contextlib
import logging
import os
import secrets
import shlex
import threading
import time
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from src.demo.catalog import ROOT, challenge_dir, challenges, check_answer, hint_context, select
from src.demo.runtime import launch_instance, start, start_student, stop, stop_instance
from src.demo.runtime import rule_model
from src.common.logger import MemoryLogger
from src.components.retrieval import KnowledgeRetriever
from src.systems.llm import LLMSystem
from src.systems.rule_based import RuleBasedSystem
from src.student_shell import StudentShell
from src.web.analytics import Visits
from src.web.inspection import SessionModel, append_event, generate_hybrid, panel_data

logger = logging.getLogger(__name__)
FRONTEND = ROOT / "frontend"


@dataclass
class Workspace:
    session: dict
    shell: StudentShell
    max_output_tokens: int = 8192
    touched: float = field(default_factory=time.monotonic)
    lock: threading.Lock = field(default_factory=threading.Lock)
    solved: bool = False
    transcript: list = field(default_factory=list)
    last_seen: float = field(default_factory=time.monotonic)
    hint_usage: dict = field(default_factory=dict)
    activity_revision: int = 0
    panel_logs: dict = field(default_factory=lambda: {"llm": [], "hybrid": []})
    panel_lock: threading.RLock = field(default_factory=threading.RLock)
    resource_lock: threading.RLock = field(default_factory=threading.RLock)
    cancelled: threading.Event = field(default_factory=threading.Event)
    solvers: list = field(default_factory=list)
    hybrid_status: str = "idle"
    hybrid_error: str | None = None
    hybrid_steps: int | None = None
    hybrid_loops: int | None = None
    hybrid_time_seconds: int | None = None
    hybrid_paths: int | None = 1
    verified_solutions: list = field(default_factory=list)
    llm_cancel: threading.Event = field(default_factory=threading.Event)
    hybrid_cancel: threading.Event = field(default_factory=threading.Event)
    llm_running: bool = False


class Workspaces:
    def __init__(self, *, model=None, limit=4, idle_seconds=1800):
        self.model = model
        self.limit = limit
        self.idle_seconds = idle_seconds
        self.items = {}
        self.lock = threading.Lock()
        self.pending = 0
        self.closing = False
        self.provision_lock = threading.Lock()
        self.cleanup_pending = []

    def create(self, cid, *, open_workspace=True, max_output_tokens=8192):
        try:
            select(cid)
        except ValueError:
            raise HTTPException(404, "Unknown challenge.") from None
        directory = challenge_dir(cid)
        if not (directory / "checker.json").exists():
            raise HTTPException(503, "This challenge needs reference verification. Run demo.py reference " + cid + ".")
        with self.lock:
            if self.closing or len(self.items) + self.pending >= self.limit:
                raise HTTPException(503, "All demo workspaces are busy. End a session or try again later.")
            self.pending += 1
        session = None
        try:
            with self.provision_lock:
                session = start(cid, role="web", with_target=False, with_student=open_workspace, persistent=False)
            shell = StudentShell(
                model_client=self.model, challenge_context=hint_context(cid),
                container_name=session["container"], prewarm_solution=False,
                flag_checker=lambda candidate: check_answer(cid, candidate),
                logger=MemoryLogger(),
                retriever=KnowledgeRetriever(allow_web=os.getenv("WEB_ALLOW_WEB", "1") == "1"),
            )
            token = secrets.token_urlsafe(32)
            workspace = Workspace(session, shell, max_output_tokens=max_output_tokens)
            shell.rulebased_system = RuleBasedSystem(progress_model=rule_model(cid))
            if self.model is not None:
                session_model = SessionModel(self.model, workspace, observe=False)
                shell.llm_system = LLMSystem(model_client=session_model,
                    observer=lambda event: append_event(workspace, "llm", event))
            with self.lock:
                if self.closing:
                    raise HTTPException(503, "Server is shutting down. Please retry.")
                self.items[token] = workspace
            return token, workspace
        except Exception:
            if session:
                self.stop_resources([session])
            raise
        finally:
            with self.lock:
                self.pending -= 1

    @contextmanager
    def acquire(self, token):
        with self.lock:
            workspace = self.items.get(token)
            if workspace is None:
                raise HTTPException(401, "Your workspace has expired. Start a new session.")
            if not workspace.lock.acquire(blocking=False):
                raise HTTPException(409, "A command or hint is still running in this workspace.")
        try:
            workspace.touched = time.monotonic()
            yield workspace
        finally:
            workspace.touched = time.monotonic()
            workspace.lock.release()

    def remove(self, token):
        with self.lock:
            workspace = self.items.pop(token, None)
        if workspace is None:
            raise HTTPException(401, "Your workspace has expired.")
        workspace.cancelled.set()
        workspace.shell.logger.close()
        if workspace.shell.llm_system is not None:
            workspace.shell.llm_system.close()
        with workspace.panel_lock:
            for events in workspace.panel_logs.values():
                events.clear()
            workspace.transcript.clear()
            workspace.hint_usage.clear()
            workspace.verified_solutions.clear()
            workspace.shell.hybrid_system = None
        with workspace.resource_lock:
            sessions = [dict(workspace.session), *workspace.solvers]
        self.stop_resources(sessions)

    def stop_resources(self, sessions):
        for session in sessions:
            try:
                stop(session)
            except Exception:
                logger.exception("Could not stop demo resources; cleanup will retry")
                with self.lock:
                    self.cleanup_pending.append(session)

    def lookup(self, token):
        with self.lock:
            workspace = self.items.get(token)
        if workspace is None:
            raise HTTPException(401, "Your workspace has expired.")
        return workspace

    def reap(self, *, all_sessions=False):
        with self.lock:
            candidates = list(self.items.items())
            pending, self.cleanup_pending = self.cleanup_pending, []
            if all_sessions:
                self.closing = True
        self.stop_resources(pending)
        for token, workspace in candidates:
            if not all_sessions and time.monotonic() - workspace.touched < self.idle_seconds:
                continue
            try:
                self.remove(token)
            except HTTPException:
                continue
            except Exception:
                logger.exception("Could not clean up a web workspace")

    def heartbeat(self, token):
        with self.lock:
            workspace = self.items.get(token)
            if workspace is None:
                raise HTTPException(401, "Your workspace has expired. Start a new session.")
            workspace.last_seen = time.monotonic()

    def active_count(self):
        with self.lock:
            return sum(time.monotonic() - item.last_seen < 60 for item in self.items.values())


class SessionInput(BaseModel):
    challenge_id: str = Field(min_length=1, max_length=80)
    open_workspace: bool = True
    max_output_tokens: int = Field(default=8192, ge=1, strict=True)


class SettingsInput(BaseModel):
    max_output_tokens: int = Field(ge=1, strict=True)


class CommandInput(BaseModel):
    command: str = Field(min_length=1, max_length=16000)


class FlagInput(BaseModel):
    flag: str = Field(min_length=1, max_length=512)


class HintSystemInput(BaseModel):
    system: str = Field(default="hybrid", pattern="^(hybrid|rulebased|llm)$")


class HintInput(HintSystemInput):
    level: int | None = Field(default=None, ge=1, le=4)


class VisitInput(BaseModel):
    event_id: str = Field(min_length=16, max_length=80, pattern="^[a-zA-Z0-9-]+$")


class GenerationInput(BaseModel):
    max_loops: int | None = Field(default=None, ge=1)
    max_steps: int | None = Field(default=None, ge=1)
    max_time_seconds: int | None = Field(default=None, ge=1)
    solution_paths: int | None = Field(default=1, ge=1)


class CancelInput(BaseModel):
    system: str = Field(pattern="^(llm|hybrid)$")


def public_challenge(spec, model):
    directory = challenge_dir(spec["id"])
    systems = ["rulebased"]
    if model is not None:
        systems.insert(0, "hybrid")
        systems.append("llm")
    return {**{key: spec[key] for key in ("id", "title", "category", "difficulty", "context", "source_url")},
            "files": ["capture.pcap" if name == "webnet1-capture.pcap" else name for name in spec["files"]],
            "ready": (directory / "checker.json").exists(), "hint_systems": systems,
            "has_instance": spec["id"] == "operation_oni"}


def instance_status(workspace):
    available = workspace.session["challenge_id"] == "operation_oni"
    running = available and bool(workspace.session.get("target"))
    return {"available": available, "running": running,
            **({"host": "oni-target", "port": 22, "username": "ctf-player"} if running else {})}


def public_entry(entry):
    return {key: entry[key] for key in ("action_type", "cmd", "output", "exit_code", "cwd", "accepted",
                                        "system_selected", "hint_level", "cancelled") if key in entry}


def run_hint_entry(workspace, command):
    try:
        parts = shlex.split(command)
    except ValueError:
        return workspace.shell.handle_hint_request(command)
    system = workspace.shell.select_system(workspace.shell.parse_requested_system(parts))
    if system != "llm":
        return workspace.shell.handle_hint_request(command)
    with workspace.panel_lock:
        workspace.llm_cancel.clear()
        workspace.llm_running = True
    try:
        entry = workspace.shell.handle_hint_request(command)
        if workspace.llm_cancel.is_set():
            workspace.shell.llm_system.clear_cache()
            entry.update(output="Generation cancelled.", exit_code=130, cancelled=True, hint_result=None)
        return entry
    finally:
        with workspace.panel_lock:
            workspace.llm_running = False


def hint_position(workspace, system):
    if system == "llm":
        target = str(workspace.activity_revision)
        solved = workspace.solved
    else:
        result = workspace.shell.run_hint_system(system_type=system, hint_level=1)
        target = result.get("hint_result", {}).get("target_milestone")
        solved = workspace.solved or result.get("status") == "solved"
    key = (system, target)
    used = workspace.hint_usage.get(key, 0)
    return key, {"remaining": 0 if solved else 4 - used, "next_level": min(used + 1, 4)}


def guidance(workspace):
    systems = ["rulebased"]
    if workspace.shell.hybrid_system is not None:
        systems.append("hybrid")
    if workspace.shell.model_client is not None:
        systems.append("llm")
    return {system: hint_position(workspace, system)[1] for system in systems}


def record(workspace, entry):
    with workspace.panel_lock:
        if workspace.cancelled.is_set():
            raise HTTPException(401, "Your workspace has expired.")
        item = public_entry(entry)
        item["output"] = item.get("output", "")[:100000]
        workspace.transcript.append(item)
        workspace.transcript = workspace.transcript[-100:]
        if entry["action_type"] == "shell_command":
            workspace.activity_revision += 1
        if entry.get("accepted"):
            workspace.solved = True
        if entry["action_type"] == "hint_request" and not entry.get("exit_code"):
            key, _ = hint_position(workspace, entry["system_selected"])
            workspace.hint_usage[key] = max(workspace.hint_usage.get(key, 0), entry["hint_level"])
        return {**item, "solved": workspace.solved, "guidance": guidance(workspace)}


def create_app(*, manager=None, visits=None):
    visits = visits or Visits()
    if manager is None:
        from src.model_provider import configured_model
        model = configured_model()
        manager = Workspaces(model=model, limit=int(os.getenv("WEB_MAX_SESSIONS", "4")),
                             idle_seconds=int(os.getenv("WEB_IDLE_SECONDS", "1800")))

    @asynccontextmanager
    async def lifespan(app):
        async def cleanup():
            while True:
                await asyncio.sleep(30)
                await asyncio.to_thread(manager.reap)
        task = asyncio.create_task(cleanup())
        try:
            yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            await asyncio.to_thread(manager.reap, all_sessions=True)

    app = FastAPI(title="Progress-aware CTF webshell", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.workspaces = manager
    origins = [value.strip().rstrip("/") for value in os.getenv("WEB_FRONTEND_ORIGINS", "").split(",") if value.strip()]
    app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["GET", "POST", "DELETE"],
                       allow_headers=["Authorization", "Content-Type"], allow_credentials=False)
    hosts = os.getenv("WEB_ALLOWED_HOSTS", "localhost,127.0.0.1,[::1],testserver").split(",")
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[host.strip() for host in hosts])

    @app.middleware("http")
    async def browser_boundary(request: Request, call_next):
        origin = request.headers.get("origin")
        own_origin = str(request.base_url).rstrip("/")
        if request.method in {"POST", "DELETE"} and origin and origin not in [own_origin, *origins]:
            from fastapi.responses import JSONResponse
            return JSONResponse({"detail": "This frontend origin is not allowed."}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(Exception)
    async def backend_error(request, exc):
        from fastapi.responses import JSONResponse
        logger.error("Webshell request failed", exc_info=exc)
        return JSONResponse({"detail": "The workspace operation failed. Check the server log and Docker setup, then retry."}, status_code=503)

    def authorization(authorization: str = Header(default="")):
        if not authorization.startswith("Bearer "):
            raise HTTPException(401, "Start a workspace first.")
        return authorization[7:]

    @app.get("/api/health")
    def health():
        return {"status": "ok", "api_version": 2}

    @app.post("/api/visit")
    def visit(body: VisitInput):
        return {"status": "ok", "visits": visits.record(body.event_id), "active_players": manager.active_count()}

    @app.get("/api/stats")
    def stats():
        return {"visits": visits.count(), "active_players": manager.active_count()}

    @app.post("/api/session/heartbeat")
    def heartbeat(token=Depends(authorization)):
        manager.heartbeat(token)
        return stats()

    @app.get("/api/challenges")
    def catalog():
        return {"challenges": [public_challenge(spec, manager.model) for spec in challenges().values()]}

    @app.post("/api/sessions", status_code=201)
    def create_session(body: SessionInput):
        token, workspace = manager.create(body.challenge_id, open_workspace=body.open_workspace,
                                          max_output_tokens=body.max_output_tokens)
        return {"token": token, "challenge_id": workspace.session["challenge_id"], "cwd": workspace.shell.shell.cwd,
                "guidance": guidance(workspace), "workspace_open": bool(workspace.session.get("container")),
                "instance": instance_status(workspace)}

    @app.get("/api/session")
    def session(token=Depends(authorization)):
        with manager.acquire(token) as workspace:
            return {"challenge_id": workspace.session["challenge_id"], "cwd": workspace.shell.shell.cwd,
                    "solved": workspace.solved, "transcript": workspace.transcript, "guidance": guidance(workspace),
                    "workspace_open": bool(workspace.session.get("container")), "instance": instance_status(workspace)}

    @app.post("/api/session/workspace")
    def open_workspace(token=Depends(authorization)):
        with manager.acquire(token) as workspace:
            with manager.provision_lock, workspace.resource_lock:
                if workspace.cancelled.is_set():
                    raise HTTPException(401, "Your workspace has expired.")
                start_student(workspace.session)
            workspace.shell.shell.container_name = workspace.session["container"]
            return {"workspace_open": True, "cwd": workspace.shell.shell.cwd, "instance": instance_status(workspace)}

    @app.post("/api/session/instance")
    def start_remote_instance(token=Depends(authorization)):
        with manager.acquire(token) as workspace:
            if workspace.session["challenge_id"] != "operation_oni":
                raise HTTPException(409, "This challenge does not use an instance.")
            with manager.provision_lock, workspace.resource_lock:
                if workspace.cancelled.is_set():
                    raise HTTPException(401, "Your workspace has expired.")
                launch_instance(workspace.session)
            return {"instance": instance_status(workspace)}

    @app.delete("/api/session/instance")
    def stop_remote_instance(token=Depends(authorization)):
        with manager.acquire(token) as workspace:
            with workspace.resource_lock:
                stop_instance(workspace.session)
            return {"instance": instance_status(workspace)}

    @app.delete("/api/session", status_code=204)
    def end_session(token=Depends(authorization)):
        manager.remove(token)
        return Response(status_code=204)

    @app.get("/api/session/panels")
    def panels(system: str = "rulebased", token=Depends(authorization)):
        if system not in {"rulebased", "llm", "hybrid"}:
            raise HTTPException(422, "Unknown hint system.")
        workspace = manager.lookup(token)
        result = panel_data(workspace, system)
        return {**result, "guidance": guidance(workspace)}

    @app.post("/api/session/hybrid/generate", status_code=202)
    def prepare_hybrid(body: GenerationInput, token=Depends(authorization)):
        with manager.acquire(token) as workspace:
            if manager.model is None:
                raise HTTPException(409, "LLM is disabled on this server.")
            with workspace.panel_lock:
                if workspace.hybrid_status == "generating":
                    raise HTTPException(409, "A solving loop is already running.")
                workspace.hybrid_status = "generating"
                workspace.hybrid_cancel = threading.Event()
                workspace.hybrid_error = None
                workspace.hybrid_steps = body.max_steps
                workspace.hybrid_loops = body.max_loops
                workspace.hybrid_time_seconds = body.max_time_seconds
                workspace.hybrid_paths = body.solution_paths
                workspace.panel_logs["hybrid"].clear()
            threading.Thread(target=generate_hybrid,
                args=(manager, workspace, body.max_steps, body.max_loops, body.max_time_seconds,
                      body.solution_paths), daemon=True).start()
            return {"status": "generating"}

    @app.post("/api/session/cancel", status_code=202)
    def cancel_generation(body: CancelInput, token=Depends(authorization)):
        workspace = manager.lookup(token)
        with workspace.panel_lock:
            running = workspace.llm_running if body.system == "llm" else workspace.hybrid_status == "generating"
            if not running:
                return {"status": "idle"}
            event = workspace.llm_cancel if body.system == "llm" else workspace.hybrid_cancel
            event.set()
            append_event(workspace, body.system, {"event": "cancellation_requested"})
        if body.system == "hybrid":
            with workspace.resource_lock:
                solvers = list(workspace.solvers)
            manager.stop_resources(solvers)
        return {"status": "cancelling"}

    @app.post("/api/session/command")
    def command(body: CommandInput, token=Depends(authorization)):
        with manager.acquire(token) as workspace:
            if not workspace.session.get("container"):
                raise HTTPException(409, "Open your workspace before running commands.")
            cmd = body.command.strip()
            if not cmd:
                raise HTTPException(422, "Enter a command.")
            if cmd == "submit" or cmd.startswith("submit "):
                entry = workspace.shell.handle_submission(cmd.partition(" ")[2])
            elif cmd == "hint" or cmd.startswith("hint "):
                entry = run_hint_entry(workspace, cmd)
            else:
                entry = workspace.shell.run_command(cmd)
            return record(workspace, entry)

    @app.post("/api/session/flag")
    def submit(body: FlagInput, token=Depends(authorization)):
        with manager.acquire(token) as workspace:
            return record(workspace, workspace.shell.handle_submission(body.flag))

    @app.post("/api/session/settings")
    def update_settings(body: SettingsInput, token=Depends(authorization)):
        with manager.acquire(token) as workspace:
            if workspace.llm_running or workspace.hybrid_status == "generating":
                raise HTTPException(409, "Wait for generation to finish or cancel it before changing the token limit.")
            workspace.max_output_tokens = body.max_output_tokens
            return {"max_output_tokens": workspace.max_output_tokens}

    @app.post("/api/session/hint/reset")
    def reset_hints(body: HintSystemInput, token=Depends(authorization)):
        with manager.acquire(token) as workspace:
            available = public_challenge(select(workspace.session["challenge_id"]), manager.model)["hint_systems"]
            if body.system not in available:
                raise HTTPException(409, "This hint system is not prepared for this challenge.")
            workspace.hint_usage = {key: used for key, used in workspace.hint_usage.items() if key[0] != body.system}
            with workspace.panel_lock:
                for events in workspace.panel_logs.values():
                    events.clear()
                if workspace.hybrid_status != "generating":
                    workspace.hybrid_status = "ready" if workspace.shell.hybrid_system else "idle"
                    workspace.hybrid_error = None
            workspace.transcript = [item for item in workspace.transcript
                                    if item.get("action_type") != "hint_request" or item.get("system_selected") != body.system]
            return {"guidance": guidance(workspace)}

    @app.post("/api/session/hint")
    def hint(body: HintInput, token=Depends(authorization)):
        with manager.acquire(token) as workspace:
            spec = public_challenge(select(workspace.session["challenge_id"]), manager.model)
            if body.system not in spec["hint_systems"]:
                raise HTTPException(409, "This hint system is not prepared for this challenge.")
            _, position = hint_position(workspace, body.system)
            if body.level is None and not position["remaining"]:
                raise HTTPException(409, "All hint levels for this step have been revealed.")
            level = body.level or position["next_level"]
            return record(workspace, run_hint_entry(workspace, f"hint --sys {body.system} --level {level}"))

    app.mount("/", StaticFiles(directory=FRONTEND, html=True), name="frontend")
    return app
