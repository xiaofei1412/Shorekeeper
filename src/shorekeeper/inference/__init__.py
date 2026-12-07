"""Single-slot llama.cpp adapter for the pinned M00 chat endpoint."""

import base64
from collections.abc import Callable, Generator, Iterator, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
import http.client
import json
from pathlib import Path
import socket
import struct
from threading import Event, Lock
from time import monotonic, sleep
from typing import Any, Protocol

from shorekeeper.config import HOST, load_session_token


CHAT = "/v1/chat/completions"
CONTROL_MARKERS = ("<__media_", "<|im_start|>", "<|im_end|>", "<|vision_start|>", "<|vision_end|>")
PNG_PREFIX = "data:image/png;base64,"
JSON = dict[str, Any]


@dataclass(frozen=True)
class MediaLimits:
    max_images: int = 1
    max_side_pixels: int = 1024
    max_png_bytes: int = 2 * 1024 * 1024
    max_visual_tokens: int = 1024
    preprocessing: str = "runtime PNG decode and model vision preprocessing"
    measurement_kind: str = "exact_total"


@dataclass(frozen=True)
class RuntimeProfile:
    profile_id: str
    revision: str
    model_id: str
    model_revision: str
    model_sha256: tuple[str, ...]
    mmproj_sha256: str
    runtime_version: str
    runtime_binary_sha256: str
    tokenizer_fingerprint: str
    template_fingerprint: str
    effective_context_tokens: int
    generation_limit_tokens: int
    safety_margin_tokens: int
    enable_thinking: bool = False
    preserve_thinking: bool = False
    media_limits: MediaLimits = field(default_factory=MediaLimits)
    supports_tools: bool = False
    supports_json: bool = False
    supports_cancel: bool = False
    resource_profile: str = "text"


@dataclass(frozen=True)
class ContextMeasurement:
    text_tokens: int
    media_token_bound: int
    includes_template: bool
    includes_tools: bool
    input_token_bound: int
    measurement_kind: str
    profile_revision: str


class ContextPlan(Protocol):
    """Inference consumes this subset of the core's already-authorized plan."""

    job_id: str
    scope_id: str
    runtime_profile_revision: str
    messages: Sequence[JSON]
    selected_tools: Sequence[JSON]
    budget: JSON


class InferenceError(RuntimeError):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code


@dataclass
class _Job:
    id: str
    cancel_requested: Event = field(default_factory=Event)
    stream_socket: socket.socket | None = None


class LlamaCpp:
    def __init__(self, port: int, token_file: Path, profile: RuntimeProfile, *,
                 timeout: float = 300, cancel_timeout: float = 15) -> None:
        self.port = port
        self.profile = profile
        self.timeout = timeout
        self.cancel_timeout = cancel_timeout
        self._token = load_session_token(token_file)
        self._lock = Lock()
        self._active: _Job | None = None

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"}

    @staticmethod
    def _body(payload: JSON | None) -> bytes | None:
        if payload is None:
            return None
        return json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")

    @staticmethod
    def _check_status(response: http.client.HTTPResponse) -> None:
        if response.status != 200:
            detail = response.read(4096).decode("utf-8", errors="replace")
            raise InferenceError("RUNTIME_ERROR", f"llama.cpp HTTP {response.status}: {detail}")

    def request(self, path: str, payload: JSON | None = None, *,
                timeout: float | None = None) -> Any:
        connection = http.client.HTTPConnection(HOST, self.port, timeout=timeout or self.timeout)
        try:
            connection.request("GET" if payload is None else "POST", path,
                               self._body(payload), self._headers())
            with connection.getresponse() as response:
                self._check_status(response)
                return json.load(response)
        finally:
            connection.close()

    def slot(self, *, timeout: float | None = None) -> JSON:
        return self._slot(self.profile.effective_context_tokens, timeout=timeout)

    def _slot(self, context_tokens: int, *, timeout: float | None = None) -> JSON:
        slots = self.request("/slots", timeout=timeout)
        if len(slots) != 1 or slots[0]["n_ctx"] != context_tokens:
            raise InferenceError("CONFLICT", "Runtime slot count or effective window changed")
        return slots[0]

    def _image(self, media: Sequence[str], limits: MediaLimits) -> None:
        if len(media) > limits.max_images:
            raise InferenceError("INVALID_MEDIA", "Too many images")
        for url in media:
            if (not isinstance(url, str) or not url.startswith(PNG_PREFIX)
                    or len(url) > len(PNG_PREFIX) + 4 * ((limits.max_png_bytes + 2) // 3)):
                raise InferenceError("INVALID_MEDIA", "Only bounded inline PNG is supported")
            try:
                data = base64.b64decode(url[len(PNG_PREFIX):], validate=True)
                width, height = struct.unpack(">II", data[16:24])
            except (ValueError, struct.error) as exc:
                raise InferenceError("INVALID_MEDIA", "Invalid inline PNG") from exc
            if (len(data) > limits.max_png_bytes or data[:16] != b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR"
                    or not all(0 < side <= limits.max_side_pixels for side in (width, height))):
                raise InferenceError("INVALID_MEDIA", "PNG exceeds the pixel or byte limit")

    def _payload(self, messages: Sequence[JSON], tools: Sequence[JSON],
                 media: Sequence[str] | None, options: JSON,
                 profile: RuntimeProfile) -> tuple[JSON, int]:
        # Keep all nested request data private across runtime calls and stream yields.
        messages, tools, options = deepcopy((list(messages), list(tools), options))
        serialized = json.dumps([messages, tools, options], ensure_ascii=False)
        if any(marker in serialized for marker in CONTROL_MARKERS):
            raise InferenceError("INVALID_INPUT", "Reserved model control marker in chat data")
        inline = []
        for message in messages:
            content = message.get("content")
            if not isinstance(content, list):
                continue
            for part in content:
                if part["type"] == "image_url" and message["role"] == "user":
                    inline.append(part["image_url"]["url"])
                elif part["type"] != "text":
                    raise InferenceError("INVALID_MEDIA", "Unsupported chat content part")
        if media is not None and list(media) != inline:
            raise InferenceError("INVALID_MEDIA", "Media must match inline chat parts in order")
        self._image(inline, profile.media_limits)
        payload = {
            **options,
            "messages": messages,
            "reasoning_effort": "low" if profile.enable_thinking else "off",
            "chat_template_kwargs": {"preserve_thinking": profile.preserve_thinking},
        }
        if tools:
            payload["tools"] = tools
        return payload, len(inline)

    def _measure(self, payload: JSON, image_count: int, profile: RuntimeProfile) -> ContextMeasurement:
        total = self.request(f"{CHAT}/input_tokens", payload)["input_tokens"]
        text = total
        if image_count:
            marker = self.request("/props")["media_marker"]
            prompt = self.request("/apply-template", payload)["prompt"]
            pieces = prompt.split(marker)
            if len(pieces) != image_count + 1:
                raise InferenceError("INVALID_MEDIA", "Rendered image markers do not match the input")
            # b12977 MTMD tokenizes each text span separately; image wrappers
            # are inserted by MTMD. The pinned Qwen4 tokenizer adds no BOS/EOS.
            text = sum(len(self.request("/tokenize", {
                "content": piece, "add_special": False, "parse_special": True,
            })["tokens"]) for piece in pieces if piece)
        media = total - text
        if (text < 0 or (image_count and media <= 0)
                or media > profile.media_limits.max_visual_tokens):
            raise InferenceError("INVALID_MEDIA", "Image exceeds runtime token budget")
        return ContextMeasurement(text, media, True, True, total, "exact_total",
                                  profile.revision)

    def measure_context(self, messages: Sequence[JSON], tools: Sequence[JSON] = (),
                        media: Sequence[str] | None = None,
                        runtime_profile: RuntimeProfile | None = None) -> ContextMeasurement:
        profile = self.profile
        if runtime_profile is not None and runtime_profile != profile:
            raise InferenceError("CONFLICT", "Measurement profile changed")
        payload, image_count = self._payload(messages, tools, media, {}, profile)
        return self._measure(payload, image_count, profile)

    def cancel(self, job_id: str) -> bool:
        """Request cancellation of the matching active job; generate confirms the slot."""
        with self._lock:
            job = self._active
            if job is None or job.id != job_id:
                return False
            job.cancel_requested.set()
            if job.stream_socket is not None:
                try:
                    job.stream_socket.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            return True

    def _confirm_idle(self, context_tokens: int) -> None:
        deadline = monotonic() + self.cancel_timeout
        while monotonic() < deadline:
            try:
                timeout = min(1.0, max(0.01, deadline - monotonic()))
                if not self._slot(context_tokens, timeout=timeout)["is_processing"]:
                    return
            except (OSError, http.client.HTTPException):
                pass
            sleep(0.05)
        raise InferenceError("CANCEL_UNCONFIRMED", "Runtime did not release the cancelled slot")

    def _stream(self, job: _Job, payload: JSON) -> Iterator[JSON]:
        connection = http.client.HTTPConnection(HOST, self.port, timeout=self.timeout)
        try:
            connection.connect()
            with self._lock:
                if job.cancel_requested.is_set():
                    return
                job.stream_socket = connection.sock
            connection.request("POST", CHAT, self._body(payload), self._headers())
            with connection.getresponse() as response:
                self._check_status(response)
                for line in response:
                    if job.cancel_requested.is_set():
                        return
                    if not line.startswith(b"data:"):
                        continue
                    data = line[5:].strip()
                    if data == b"[DONE]":
                        return
                    yield json.loads(data)
        finally:
            connection.close()
            with self._lock:
                job.stream_socket = None

    def generate(self, plan: ContextPlan, *, response_format: JSON | None = None,
                 cache_prompt: bool = True, seed: int = 42) -> Iterator[JSON]:
        job_id, scope_id = plan.job_id, plan.scope_id
        profile = self.profile
        sequence = 0

        def event(kind: str, **fields: Any) -> JSON:
            nonlocal sequence
            sequence += 1
            return {"type": kind, "job_id": job_id, "seq": sequence,
                    "scope_id": scope_id, **fields}

        job = _Job(job_id)
        with self._lock:
            accepted = self._active is None
            if accepted:
                self._active = job
        if not accepted:
            yield event("failed", code="BUSY", detail="Single runtime slot is in use")
            return

        submitted = False
        terminal = None
        try:
            revision = plan.runtime_profile_revision
            budget = plan.budget
            context_tokens, reserve, margin = budget["C"], budget["R"], budget["S"]
            input_bound = budget["input_token_bound"]
            if (revision != profile.revision
                    or context_tokens != profile.effective_context_tokens
                    or margin != profile.safety_margin_tokens):
                raise InferenceError("CONFLICT", "Context plan profile changed")
            if type(reserve) is not int or not 0 < reserve <= profile.generation_limit_tokens:
                raise InferenceError("CONTEXT_LIMIT", "Output reservation is outside the profile")
            options = {"max_tokens": reserve, "temperature": 0, "seed": seed,
                       "stream": True, "stream_options": {"include_usage": True},
                       "cache_prompt": cache_prompt}
            if response_format is not None:
                options["response_format"] = response_format
            payload, image_count = self._payload(plan.messages, plan.selected_tools, None, options, profile)
            if self._slot(context_tokens)["is_processing"]:
                raise InferenceError("BUSY", "Runtime slot is already in use")
            measurement = self._measure(payload, image_count, profile)
            if measurement.input_token_bound + reserve + margin > context_tokens:
                raise InferenceError("CONTEXT_LIMIT", "Full prompt and reserves exceed the slot")
            if measurement.input_token_bound > input_bound:
                raise InferenceError("CONFLICT", "Measured prompt exceeds the plan's input bound")

            if not job.cancel_requested.is_set():
                yield event("started", measurement=measurement)
                if not job.cancel_requested.is_set():
                    if self.profile != profile:
                        raise InferenceError("CONFLICT", "Runtime profile changed before submission")
                    submitted = True
                    terminal = yield from self._decode(
                        job, payload, reserve, measurement, event
                    )
        except (InferenceError, OSError, ValueError, KeyError, TypeError,
                IndexError, http.client.HTTPException) as exc:
            terminal = {"type": "failed", "code": getattr(exc, "code", "RUNTIME_ERROR"),
                        "detail": str(exc)}
        finally:
            with self._lock:
                cancelled = job.cancel_requested.is_set()
                if not cancelled:
                    self._active = None
            if cancelled:
                try:
                    if submitted:
                        self._confirm_idle(profile.effective_context_tokens)
                    terminal = {"type": "cancelled"}
                except (InferenceError, OSError, ValueError, http.client.HTTPException) as exc:
                    terminal = {"type": "failed", "code": "CANCEL_UNCONFIRMED", "detail": str(exc)}
                finally:
                    with self._lock:
                        self._active = None
        if terminal is not None:
            kind = terminal.pop("type")
            yield event(kind, **terminal)

    def _decode(self, job: _Job, payload: JSON, reserve: int,
                measurement: ContextMeasurement,
                event: Callable[..., JSON]) -> Generator[JSON, None, JSON | None]:
        visible: list[str] = []
        calls: dict[int, JSON] = {}
        usage = None
        reason = None
        timings = None
        reasoning_chunks = 0
        runtime_id = None
        for chunk in self._stream(job, payload):
            if chunk.get("error"):
                raise InferenceError("RUNTIME_ERROR", str(chunk["error"]))
            if runtime_id is None:
                runtime_id = chunk.get("id")
            elif chunk.get("id") != runtime_id:
                raise InferenceError("RUNTIME_ERROR", "Runtime request ID changed midstream")
            usage = chunk.get("usage") or usage
            timings = chunk.get("timings") or timings
            for choice in chunk.get("choices", ()):
                reason = choice.get("finish_reason") or reason
                delta = choice.get("delta", {})
                if delta.get("reasoning_content"):
                    reasoning_chunks += 1
                if text := delta.get("content"):
                    if job.cancel_requested.is_set():
                        return None
                    visible.append(text)
                    yield event("text_delta", text=text)
                for part in delta.get("tool_calls", ()):
                    call = calls.setdefault(part["index"], {
                        "id": "", "type": "function", "function": {"name": "", "arguments": ""},
                    })
                    if identifier := part.get("id"):
                        call["id"] = identifier
                    function = part.get("function", {})
                    if name := function.get("name"):
                        call["function"]["name"] = name
                    call["function"]["arguments"] += function.get("arguments") or ""

        if job.cancel_requested.is_set():
            return None
        if (usage is None or reason is None or usage["prompt_tokens"] != measurement.input_token_bound
                or not 0 <= usage["completion_tokens"] <= reserve):
            raise InferenceError("RUNTIME_ERROR", "Missing or inconsistent generation usage")
        tool_calls = [calls[index] for index in sorted(calls)]
        if tool_calls and reason != "tool_calls":
            raise InferenceError("RUNTIME_ERROR", "Tool call generation ended without a complete call")
        known_tools = {tool["function"]["name"] for tool in payload.get("tools", ())}
        for call in tool_calls:
            function = call["function"]
            if (not call["id"] or function["name"] not in known_tools
                    or not isinstance(json.loads(function["arguments"]), dict)):
                raise InferenceError("RUNTIME_ERROR", "Invalid or unregistered tool call")
        for call in tool_calls:
            if job.cancel_requested.is_set():
                return None
            yield event("tool_call", call=call)
        return {"type": "completed", "text": "".join(visible), "tool_calls": tool_calls,
                "usage": usage, "finish_reason": reason, "timings": timings,
                "reasoning_chunks": reasoning_chunks, "runtime_id": runtime_id}
