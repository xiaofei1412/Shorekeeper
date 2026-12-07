from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from threading import Event
import tomllib

from shorekeeper.config import CoreConfig, read_session_token
from shorekeeper.inference import ContextPlan, InferenceError, LlamaCpp, RuntimeProfile


CONFIG_DIR = Path(__file__).resolve().parents[3] / "configs"
PERSONA = "你是守岸人。当前与你私下交谈的用户是漂泊者。用自然、简洁的中文回应，语气平静而体贴。"


@dataclass(frozen=True)
class ReplyPlan(ContextPlan):
    job_id: str
    scope_id: str
    runtime_profile_revision: str
    messages: tuple[dict, ...]
    selected_tools: tuple[dict, ...]
    budget: dict


def runtime_client(config: CoreConfig) -> tuple[LlamaCpp | None, str | None]:
    if config.inference_port is None:
        return None, None
    read_session_token(config.inference_token_file)
    lock = json.loads((CONFIG_DIR / "model-lock.json").read_text(encoding="utf-8"))
    with (CONFIG_DIR / "runtime.example.toml").open("rb") as handle:
        daily = tomllib.load(handle)["daily"]
    runtime, verified = lock["runtime"], lock["verification"]
    *weights, projection = lock["gguf"]["files"]
    profile = RuntimeProfile(
        profile_id="m00-16384",
        revision=f"{runtime['tag']}-{verified['runtime_binary_sha256'][:12]}-16384",
        model_id=lock["base"]["id"],
        model_revision=lock["base"]["revision"],
        model_sha256=tuple(weight["sha256"] for weight in weights),
        mmproj_sha256=projection["sha256"],
        runtime_version=f"{runtime['tag']}-{runtime['commit'][:9]}",
        runtime_binary_sha256=verified["runtime_binary_sha256"],
        tokenizer_fingerprint=verified["tokenizer_fingerprint"],
        template_fingerprint=verified["template_fingerprint"],
        effective_context_tokens=daily["context_tokens"],
        generation_limit_tokens=daily["generation_limit_tokens"],
        safety_margin_tokens=daily["safety_margin_tokens"],
        supports_cancel=verified["supports_cancel"],
    )
    client = LlamaCpp(config.inference_port, config.inference_token_file, profile, timeout=30)
    return client, weights[0]["name"]


def probe_runtime(client: LlamaCpp, model_filename: str | None) -> str:
    try:
        client.request("/health", timeout=2)
    except InferenceError as exc:
        if str(exc).startswith("llama.cpp HTTP 503:") and "Loading model" in str(exc):
            return "loading"
        return "failed"
    props = client.request("/props", timeout=2)
    template = props["chat_template"]
    if not isinstance(template, str):
        return "failed"
    fingerprint = hashlib.sha256(template.encode("utf-8")).hexdigest()
    profile = client.profile
    if props["build_info"] != profile.runtime_version or fingerprint != profile.template_fingerprint:
        return "failed"
    if model_filename is not None and Path(props["model_path"]).name != model_filename:
        return "failed"
    return "busy" if client.slot(timeout=2)["is_processing"] else "ready"


def build_reply(client: LlamaCpp, scope_id: str, job_id: str, text: str,
                previous: list[tuple[str, str]], cancelled: Event) -> ReplyPlan | None:
    profile = client.profile
    c = profile.effective_context_tokens
    r = profile.generation_limit_tokens
    s = profile.safety_margin_tokens
    for start in range(len(previous) + 1):
        if cancelled.is_set():
            return None
        messages = [{"role": "system", "content": PERSONA}]
        for user, assistant in previous[start:]:
            messages.extend(({"role": "user", "content": user},
                             {"role": "assistant", "content": assistant}))
        messages.append({"role": "user", "content": text})
        try:
            measured = client.measure_context(messages, runtime_profile=profile)
        except InferenceError as exc:
            # Keep a prior reply containing reserved template markers out of the prompt.
            if exc.code == "INVALID_INPUT" and start < len(previous):
                continue
            raise
        budget = {
            "C": c, "R": r, "S": s, "input_token_bound": measured.input_token_bound,
            "measurement_kind": measured.measurement_kind, "profile_revision": profile.revision,
            "omitted_turns": start,
        }
        if measured.input_token_bound + r + s <= c:
            return ReplyPlan(job_id, scope_id, profile.revision, tuple(messages), (), budget)
    raise InferenceError("CONTEXT_LIMIT", "Current message and output reserve exceed window")
