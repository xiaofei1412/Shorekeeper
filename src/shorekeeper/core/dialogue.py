import asyncio
import http.client
import sqlite3
from threading import Event

from shorekeeper.config import CoreConfig
from shorekeeper.core.runtime import build_reply, probe_runtime, runtime_client
from shorekeeper.inference import InferenceError, LlamaCpp
from shorekeeper.storage.dialogue import DialogueStore, TERMINAL


class DialogueFailure(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status = status
        self.code = code
        self.message = message


ERRORS = {
    "CONTEXT_LIMIT": ("BUDGET_EXCEEDED", "The current message exceeds the model window.", False),
    "INVALID_INPUT": ("INVALID_ARGUMENT", "The message contains a reserved model marker.", False),
    "CONFLICT": ("CONFLICT", "The configured runtime profile changed.", False),
    "BUSY": ("BUSY", "The model slot is busy.", True),
    "TIMEOUT": ("TIMEOUT", "The model did not respond in time.", True),
    "DEPENDENCY_UNAVAILABLE": ("DEPENDENCY_UNAVAILABLE", "The model is unavailable.", True),
    "CANCEL_UNCONFIRMED": ("DEPENDENCY_UNAVAILABLE", "The model did not confirm cancellation.", False),
    "RESTARTED": ("INTERNAL", "The service stopped before finishing this job.", False),
    "INTERNAL": ("INTERNAL", "The model reply could not be completed.", False),
}
PROBE_ERRORS = (OSError, ValueError, TypeError, KeyError, IndexError, http.client.HTTPException, InferenceError)


class DialogueService:
    def __init__(self, config: CoreConfig, *, client: LlamaCpp | None = None):
        self.config = config
        self.client, self.model_filename = runtime_client(config) if client is None else (client, None)
        self.state = "loading" if self.client is not None else "not_configured"
        self.changed = asyncio.Event()
        self._wake = asyncio.Event()
        self._shutdown = asyncio.Event()
        self._active: tuple[str, Event] | None = None
        self._probe_revision = 0
        self._tasks: list[asyncio.Task] = []

    async def start(self) -> None:
        self.store = await asyncio.to_thread(DialogueStore, self.config.database)
        try:
            for job in self.store.unfinished():
                self._fail(job, "CANCEL_UNCONFIRMED" if job["status"] == "cancelling" else "RESTARTED")
            if self.client is not None:
                self._tasks = [asyncio.create_task(self._monitor()), asyncio.create_task(self._schedule())]
        except BaseException:
            self.store.close()
            raise

    async def close(self) -> None:
        self._shutdown.set()
        self._notify()
        if self._active is not None:
            self.cancel(self._active[0])
        try:
            await asyncio.gather(*self._tasks)
        finally:
            self.store.close()

    def _notify(self) -> None:
        old, self.changed = self.changed, asyncio.Event()
        old.set()
        self._wake.set()

    def accept(self, text: str, key: str, request_id: str) -> dict:
        job = self.store.find_input(key)
        duplicate = job is not None
        if duplicate:
            if text != job["text"]:
                raise DialogueFailure(409, "CONFLICT", "The idempotency key was used for different text.")
        else:
            if self.state != "ready":
                raise DialogueFailure(503, "DEPENDENCY_UNAVAILABLE", "The model is unavailable.")
            # Every pending request in this slice belongs to the same desktop scope.
            if self.store.pending_count() >= min(self.config.max_pending, self.config.max_pending_per_scope):
                raise DialogueFailure(429, "BUSY", "The dialogue queue is full.")
            job = self.store.accept(text, key, request_id)
            self._notify()
        return {key: job[key] for key in ("job_id", "response_id", "delivery_id", "segment_id", "event_id",
                                         "scope_seq", "status", "request_id")} | {
            "scope_id": self.store.scope_id, "duplicate": duplicate,
        }

    def require_scope(self, scope_id: str | None) -> None:
        if scope_id is not None and scope_id != self.store.scope_id:
            raise DialogueFailure(403, "FORBIDDEN", "This conversation scope is unavailable.")

    def require_job(self, job_id: str) -> sqlite3.Row:
        job = self.store.job(job_id)
        if job is None:
            raise DialogueFailure(404, "NOT_FOUND", "This dialogue job is unavailable.")
        return job

    def cancel(self, job_id: str) -> dict:
        job = self.require_job(job_id)
        status = job["status"]
        if status == "queued":
            status = "cancelled"
            self.store.change(job, status, status)
            self._notify()
        elif status == "running":
            status = "cancelling"
            self.store.change(job, status, status)
            self._active[1].set()
            self.client.cancel(job_id)
            self._notify()
        return {key: job[key] for key in ("job_id", "response_id", "request_id")} | {"status": status}

    async def _monitor(self) -> None:
        while not self._shutdown.is_set():
            revision = self._probe_revision
            try:
                state = await asyncio.to_thread(probe_runtime, self.client, self.model_filename)
            except PROBE_ERRORS:
                state = "failed"
            if revision == self._probe_revision and state != "busy" and state != self.state:
                self.state = state
                self._notify()
            try:
                await asyncio.wait_for(self._shutdown.wait(), 1)
            except TimeoutError:
                pass

    async def _schedule(self) -> None:
        while not self._shutdown.is_set():
            self._wake.clear()
            job = self.store.next_job() if self.state == "ready" else None
            if job is None:
                await self._wake.wait()
                continue
            cancelled = Event()
            self._active = (job["job_id"], cancelled)
            self.store.change(job, "running", "running")
            self._notify()
            previous = self.store.recent_turns(job["scope_seq"])
            try:
                await asyncio.to_thread(self._run, asyncio.get_running_loop(), job, previous, cancelled)
            finally:
                self._active = None

    def _run(self, loop, job: sqlite3.Row, previous: list[tuple[str, str]], cancelled: Event) -> None:
        async def publish(kind, **data):
            self._publish(job, kind, **data)

        def emit(kind, **data):
            asyncio.run_coroutine_threadsafe(publish(kind, **data), loop).result()

        job_id = job["job_id"]
        try:
            plan = build_reply(self.client, self.store.scope_id, job_id, job["text"], previous, cancelled)
        except PROBE_ERRORS as exc:
            code = ("TIMEOUT" if isinstance(exc, TimeoutError) else "DEPENDENCY_UNAVAILABLE"
                    if isinstance(exc, (OSError, http.client.HTTPException)) else getattr(exc, "code", "INTERNAL"))
            emit("cancelled" if cancelled.is_set() else "failed", code=code)
            return
        if plan is None or cancelled.is_set():
            emit("cancelled")
            return

        visible = []
        terminal = ("failed", {"code": "INTERNAL"})
        seq = 0
        try:
            for event in self.client.generate(plan):
                seq += 1
                if (event["job_id"] != job_id or event["scope_id"] != plan.scope_id or event["seq"] != seq):
                    raise InferenceError("INTERNAL", "Unexpected runtime stream identity or order")
                kind = event["type"]
                if kind == "started":
                    emit(kind, budget=plan.budget | {"input_token_bound": event["measurement"].input_token_bound})
                    if cancelled.is_set():
                        self.client.cancel(job_id)
                elif kind == "text_delta":
                    text = event["text"]
                    text.encode("utf-8")
                    visible.append(text)
                    emit(kind, text=text)
                elif kind == "completed":
                    text = event["text"]
                    usage = {key: event["usage"][key] for key in ("prompt_tokens", "completion_tokens")}
                    if not (text.strip() and text == "".join(visible)
                            and event["finish_reason"] in ("stop", "length")
                            and all(type(value) is int and value >= 0 for value in usage.values())):
                        raise InferenceError("INTERNAL", "Invalid completed text response")
                    terminal = (kind, {"text": text, "usage": usage, "finish_reason": event["finish_reason"]})
                elif kind in ("failed", "cancelled"):
                    terminal = (kind, {"code": event.get("code", "INTERNAL")})
                else:
                    raise InferenceError("INTERNAL", "Unexpected runtime stream event")
        except PROBE_ERRORS as exc:
            terminal = ("failed", {"code": getattr(exc, "code", "INTERNAL")})
        kind, fields = terminal
        emit(kind, **fields)

    def _publish(self, original: sqlite3.Row, kind: str, **data) -> None:
        job = self.store.job(original["job_id"])
        if job["status"] in TERMINAL:
            return
        if kind in ("started", "text_delta"):
            if job["status"] == "running":
                self.store.frame(job, kind, status="running", **data)
            else:
                return
        elif kind == "cancelled" or (kind == "completed" and job["status"] == "cancelling"):
            self.store.change(job, "cancelled", "cancelled")
        elif kind == "completed":
            self.store.change(job, "succeeded", "completed", **data)
        else:
            code = data["code"]
            if job["status"] == "cancelling":
                code = "CANCEL_UNCONFIRMED"
            self._fail(job, code)
        self._notify()

    def _fail(self, job: sqlite3.Row, code: str) -> None:
        if code in ("CANCEL_UNCONFIRMED", "DEPENDENCY_UNAVAILABLE", "RUNTIME_ERROR", "CONFLICT"):
            self._probe_revision += 1
            if self.client is not None:
                self.state = "failed"
        public_code, message, retryable = ERRORS.get(code, ERRORS["INTERNAL"])
        error = {"code": public_code, "message": message, "request_id": job["request_id"],
                 "retryable": retryable}
        if code in ("CANCEL_UNCONFIRMED", "RESTARTED"):
            error["details"] = {"reason": code}
        self.store.change(job, "failed", "failed", error=error)
