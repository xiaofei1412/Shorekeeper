import asyncio
from contextlib import asynccontextmanager, suppress
from pathlib import Path
import re
import secrets
from uuid import uuid4

from fastapi import FastAPI, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import TypeAdapter, UUID4, ValidationError

from shorekeeper.config import CoreConfig
from shorekeeper.contracts import ApiError, ErrorResponse, LocalTextRequest, SpeechRequest
from shorekeeper.core.dialogue import DialogueFailure, DialogueService
from shorekeeper.storage.dialogue import TERMINAL
from shorekeeper.voice.service import SpeechFailure, VoiceService


MAX_SEQUENCE = 2**63 - 1


def create_app(session_token: str, tts_config: Path | None = None, *,
               service: VoiceService | None = None, core_config: CoreConfig | None = None,
               dialogue: DialogueService | None = None) -> FastAPI:
    dialogue = dialogue if dialogue is not None else DialogueService(core_config) if core_config else None
    tts = service if service is not None else VoiceService(tts_config)
    generations: set[asyncio.Task] = set()

    @asynccontextmanager
    async def lifespan(app):
        if dialogue is not None:
            await dialogue.start()
        try:
            tts.start()
            yield
        finally:
            try:
                await tts.close()
                if generations:
                    await asyncio.gather(*generations, return_exceptions=True)
            finally:
                if dialogue is not None:
                    await dialogue.close()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.tts = tts

    def error(request, status: int, code: str, message: str, *, retryable: bool = False) -> JSONResponse:
        body = ErrorResponse(error=ApiError(
            code=code, message=message, request_id=request.state.request_id, retryable=retryable,
        ))
        return JSONResponse(
            status_code=status,
            content=body.model_dump(mode="json", exclude_none=True),
            headers={"WWW-Authenticate": "Bearer"} if status == 401 else None,
        )

    def has_session(connection) -> bool:
        values = connection.headers.getlist("authorization")
        if len(values) != 1:
            return False
        scheme, _, token = values[0].partition(" ")
        return scheme.lower() == "bearer" and secrets.compare_digest(
            token.encode("utf-8"), session_token.encode("utf-8")
        )

    @app.middleware("http")
    async def session_auth(request: Request, call_next):
        request.state.request_id = uuid4()
        path = request.url.path.rstrip("/")
        private_dialogue = path == "/api/v1/events" or path.startswith("/api/v1/jobs/")
        protected = (private_dialogue or path in {"/api/v1/status", "/api/v1/speech", "/api/v1/audio"}
                     or path.startswith("/api/v1/audio/"))
        if protected and not has_session(request):
            return error(request, 401, "UNAUTHENTICATED", "A valid local session token is required.")
        if private_dialogue and "origin" in request.headers:
            return error(request, 403, "FORBIDDEN", "The connection origin is not allowed.")
        response = await call_next(request)
        if private_dialogue:
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        message = "Invalid speech request." if request.url.path == "/api/v1/speech" else "Invalid request."
        return error(request, 422, "INVALID_ARGUMENT", message)

    @app.get("/api/v1/health")
    async def health():
        return {"status": "ok", "scope": "process_only"}

    @app.get("/api/v1/status")
    async def status():
        return {
            "product_ready": False,
            "components": {
                "inference": dialogue.state if dialogue is not None else "not_configured",
                "tts": tts.state,
                "memory": "not_configured",
                "qq": "not_configured",
                "identity": "ready" if dialogue is not None else "not_configured",
                "tools": "not_configured",
            },
        }

    @app.post("/api/v1/speech", responses={503: {"model": ErrorResponse}})
    async def speech(body: SpeechRequest, request: Request):
        # The generation keeps its slot on client disconnect; cancellation is a later slice.
        task = asyncio.create_task(tts.synthesize(body.text, body.voice_profile_version))
        generations.add(task)
        task.add_done_callback(generations.discard)
        task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        try:
            asset_id, asset = await asyncio.shield(task)
        except SpeechFailure as failure:
            return error(request, failure.status, failure.code, "The speech request could not be completed.")
        return {
            "status": "succeeded", "audio_asset_id": str(asset_id), "format": "wav",
            "duration_s": asset.duration_s, "error": None,
        }

    @app.get("/api/v1/audio/{audio_asset_id}")
    async def audio(audio_asset_id: UUID4, request: Request):
        asset = tts.assets.get(audio_asset_id)
        if asset is None:
            return error(request, 404, "NOT_FOUND", "Audio is not available in this session.")
        return FileResponse(asset.path, media_type="audio/wav", headers={"Cache-Control": "no-store"})

    def local_dialogue() -> DialogueService:
        if dialogue is None:
            raise DialogueFailure(503, "DEPENDENCY_UNAVAILABLE", "Local dialogue is not configured.")
        return dialogue

    @app.exception_handler(DialogueFailure)
    async def dialogue_error(request: Request, failure: DialogueFailure):
        return error(request, failure.status, failure.code, failure.message,
                     retryable=failure.code in {"BUSY", "DEPENDENCY_UNAVAILABLE"})

    @app.post("/api/v1/events", status_code=202)
    async def accept_event(body: LocalTextRequest, request: Request):
        check_query(request, set())
        return local_dialogue().accept(body.text, body.idempotency_key, str(request.state.request_id))

    @app.get("/api/v1/events")
    async def history(request: Request, after_seq: int = Query(0, ge=0, le=MAX_SEQUENCE),
                      limit: int = Query(50, ge=1, le=100), scope_id: str | None = None):
        core = local_dialogue()
        check_query(request, {"after_seq", "limit", "scope_id"})
        core.require_scope(scope_id)
        events = core.store.history(after_seq, limit)
        return {"scope_id": core.store.scope_id, "events": events,
                "next_seq": events[-1]["scope_seq"] if events else after_seq}

    @app.post("/api/v1/jobs/{job_id}/cancel")
    async def cancel(job_id: UUID4, request: Request):
        check_query(request, set())
        return local_dialogue().cancel(str(job_id))

    def check_query(connection, allowed: set[str]) -> None:
        pairs = connection.query_params.multi_items()
        if len(pairs) != len(connection.query_params) or any(key not in allowed for key, _ in pairs):
            raise DialogueFailure(422, "INVALID_ARGUMENT", "Invalid query parameters.")

    @app.websocket("/api/v1/stream")
    async def stream(websocket: WebSocket):
        websocket.state.request_id = uuid4()
        try:
            if not has_session(websocket):
                raise DialogueFailure(401, "UNAUTHENTICATED", "A valid local session token is required.")
            if "origin" in websocket.headers:
                raise DialogueFailure(403, "FORBIDDEN", "The connection origin is not allowed.")
            core = local_dialogue()
            check_query(websocket, {"job_id", "after_seq"})
            raw_seq = websocket.query_params.get("after_seq", "0")
            if re.fullmatch(r"[0-9]{1,19}", raw_seq) is None or int(raw_seq) > MAX_SEQUENCE:
                raise DialogueFailure(422, "INVALID_ARGUMENT", "Invalid stream cursor.")
            after = int(raw_seq)
            try:
                job_id = str(TypeAdapter(UUID4).validate_python(websocket.query_params.get("job_id")))
            except ValidationError:
                raise DialogueFailure(422, "INVALID_ARGUMENT", "Invalid job identifier.") from None
            core.require_job(job_id)
            if after > core.store.last_frame(job_id):
                raise DialogueFailure(422, "INVALID_ARGUMENT", "Stream cursor is ahead of this job.")
        except DialogueFailure as failure:
            await websocket.send_denial_response(error(websocket, failure.status, failure.code, failure.message))
            return

        await websocket.accept()
        incoming = asyncio.create_task(websocket.receive())
        try:
            while not incoming.done():
                changed = core.changed
                frames = core.store.frames(job_id, after)
                for frame in frames:
                    await websocket.send_json(frame)
                    after = frame["seq"]
                if core.store.job(job_id)["status"] in TERMINAL and after == core.store.last_frame(job_id):
                    await websocket.close(code=1000)
                    return
                if not frames:
                    update = asyncio.create_task(changed.wait())
                    try:
                        await asyncio.wait((incoming, update), return_when=asyncio.FIRST_COMPLETED)
                    finally:
                        update.cancel()
                        with suppress(asyncio.CancelledError):
                            await update
            if incoming.result()["type"] != "websocket.disconnect":
                await websocket.close(code=1008)
        except WebSocketDisconnect:
            pass
        finally:
            incoming.cancel()
            with suppress(asyncio.CancelledError, WebSocketDisconnect):
                await incoming

    return app
