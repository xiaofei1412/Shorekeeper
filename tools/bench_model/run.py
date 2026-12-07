"""Run the pinned M00 runtime on Windows and write private reproducibility evidence."""

import argparse
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
import hashlib
import http.client
import json
import os
from pathlib import Path
import socket
import subprocess
from time import monotonic, sleep
from uuid import uuid4

from fetch import digest, LOCK
from shorekeeper.config import HOST, load_session_token
from shorekeeper.inference import InferenceError, LlamaCpp, RuntimeProfile


HERE = Path(__file__).resolve().parent
WINDOWS_FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def save(path: Path, content: dict) -> None:
    path.write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def append(path: Path, content: dict) -> None:
    with path.open("a", encoding="utf-8") as output:
        output.write(json.dumps(content, ensure_ascii=False) + "\n")


def cmd_output(*args: str, encoding: str = "utf-8") -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True,
                          encoding=encoding, errors="replace", timeout=15,
                          creationflags=WINDOWS_FLAGS).stdout.strip()


def power_status() -> dict:
    ps = "(Get-CimInstance Win32_OperatingSystem | Select-Object TotalVisibleMemorySize,FreePhysicalMemory)"
    ps += " | ConvertTo-Json -Compress"
    return {
        "ram_kib": json.loads(cmd_output("powershell.exe", "-NoProfile", "-Command", ps)),
        "power_scheme": cmd_output("powercfg.exe", "/getactivescheme",
                                   encoding="mbcs" if os.name == "nt" else "utf-8"),
        "nvidia_csv": cmd_output(
            "nvidia-smi.exe", "--query-gpu=name,driver_version,memory.total,memory.free",
            "--format=csv,noheader,nounits",
        ),
    }


def start_ps(script: str, *args: str, stdout) -> subprocess.Popen:
    return subprocess.Popen(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "RemoteSigned", "-File",
         str(HERE / script), *args],
        stdin=subprocess.DEVNULL, stdout=stdout, stderr=subprocess.STDOUT,
        creationflags=WINDOWS_FLAGS,
    )


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind((HOST, 0))
        return listener.getsockname()[1]


def is_released(port: int) -> bool:
    if os.name == "nt":
        for line in cmd_output("netstat.exe", "-ano", "-p", "tcp").splitlines():
            fields = line.split()
            if len(fields) == 5 and fields[0] == "TCP" and fields[1].endswith(f":{port}"):
                if fields[3] == "LISTENING":
                    return False
        return True
    try:
        with socket.create_connection((HOST, port), timeout=1):
            return False
    except ConnectionRefusedError:
        return True


def stop_owned(process: subprocess.Popen | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=10)


@dataclass
class Plan:
    job_id: str
    scope_id: str
    runtime_profile_revision: str
    messages: list[dict]
    selected_tools: list[dict]
    budget: dict


class Bench:
    def __init__(self, client: LlamaCpp, report: Path) -> None:
        self.client = client
        self.profile = client.profile
        self.report = report

    def run(self, name: str, messages: list[dict], *, reserve: int = 128,
            tools: list[dict] | None = None, response_format: dict | None = None,
            expected=None, cancel: bool = False, cache: bool = True,
            repeats: str | None = None, expected_error: str | None = None) -> dict:
        profile = self.profile
        tools = tools or []
        started_utc = utc()
        began = monotonic()
        try:
            measurement = self.client.measure_context(messages, tools)
        except (InferenceError, OSError, ValueError, http.client.HTTPException) as exc:
            result = {"scenario": name, "utc": started_utc, "status": "failure",
                      "terminal": {"type": "failed", "code": getattr(exc, "code", "RUNTIME_ERROR"),
                                   "detail": str(exc)}, "group": repeats, "events": []}
            append(self.report / "requests.jsonl", result)
            print(f"{name} measurement failed: {exc}", flush=True)
            return result
        measured_s = monotonic() - began
        plan = Plan(
            uuid4().hex, "m00", profile.revision, messages, tools,
            {"C": profile.effective_context_tokens, "R": reserve,
             "S": profile.safety_margin_tokens, "input_token_bound": measurement.input_token_bound},
        )
        sequence = []
        first = None
        start = monotonic()
        cancellation = None
        terminal = {}
        generation_started_utc = None
        for event in self.client.generate(plan, response_format=response_format, cache_prompt=cache):
            kind = event["type"]
            sequence.append([event["seq"], kind])
            if kind == "started":
                generation_started_utc = utc()
            if first is None and kind == "text_delta":
                first = monotonic() - start
                if cancel:
                    busy = self.client.slot()["is_processing"]
                    wrong = self.client.cancel("different-job")
                    cancellation = {"active_slot_seen": busy, "wrong_id_accepted": wrong,
                                    "requested": self.client.cancel(plan.job_id),
                                    "repeat_requested": self.client.cancel(plan.job_id)}
            if kind in ("completed", "failed", "cancelled"):
                terminal = event
        duration_s = monotonic() - start
        result = {
            "scenario": name, "utc": started_utc, "job_id": plan.job_id,
            "input": asdict(measurement), "output_reserve": reserve, "cache_prompt": cache,
            "measurement_s": measured_s, "first_visible_s": first,
            "measurement_plus_generation_first_visible_s": measured_s + first if first is not None else None,
            "request_duration_s": duration_s, "generation_started_utc": generation_started_utc,
            "generation_ended_utc": utc() if generation_started_utc is not None else None,
            "events": sequence, "terminal": terminal, "group": repeats,
        }
        status = terminal.get("type") == "completed"
        if expected_error is not None:
            result["expected_error"] = expected_error
            status = sequence == [[1, "failed"]] and terminal.get("code") == expected_error
        if cancel:
            idle = not self.client.slot()["is_processing"]
            result["cancellation"] = {**(cancellation or {}), "idle_after": idle}
            status = (terminal.get("type") == "cancelled" and idle and cancellation is not None
                      and cancellation["active_slot_seen"] and cancellation["requested"]
                      and cancellation["repeat_requested"] and not cancellation["wrong_id_accepted"])
        if expected is not None:
            try:
                status = bool(expected(terminal)) and status
            except (ValueError, KeyError, TypeError, IndexError) as exc:
                result["assertion_error"] = str(exc)
                status = False
        if [item[0] for item in sequence] != list(range(1, len(sequence) + 1)):
            status = False
            result["event_sequence_error"] = True
        result["status"] = "pass" if status else "failure"
        append(self.report / "requests.jsonl", result)
        print(f"{name} {result['status']} input={measurement.input_token_bound} "
              f"ttft={first} elapsed={duration_s:.2f}s {terminal.get('type')}", flush=True)
        return result


def verified_weights(model_dir: Path, files: list[dict]) -> dict:
    attestation = model_dir / ".m00-verified.json"
    observed = []
    for entry in files:
        path = model_dir / entry["name"]
        if not path.is_file() or path.stat().st_size != entry["bytes"]:
            raise SystemExit(f"Missing pinned asset: {entry['name']}. Run fetch first.")
        observed.append({**entry, "mtime_ns": path.stat().st_mtime_ns})
    if attestation.is_file():
        prior = json.loads(attestation.read_text(encoding="utf-8"))
        if prior["files"] == observed:
            return prior
    for entry in observed:
        path = model_dir / entry["name"]
        if digest(path) != entry["sha256"] or path.stat().st_mtime_ns != entry["mtime_ns"]:
            raise SystemExit(f"Weight hash or timestamp changed: {entry['name']}")
    record = {"verification_utc": utc(), "files": observed}
    temporary = attestation.with_suffix(".partial")
    save(temporary, record)
    temporary.replace(attestation)
    return record


def launch(args) -> None:
    lock = json.loads(LOCK.read_text(encoding="utf-8"))
    files = lock["gguf"]["files"]
    weights = verified_weights(args.model_dir, files)
    args.report.mkdir(parents=True)
    keyfile = args.report / "session.token"
    load_session_token(keyfile)
    c, r, s = args.context, 2048 if args.context == 32768 else 1024, 512
    port = free_port()
    command = [
        str(args.server), "--host", HOST, "--port", str(port), "--api-key-file", str(keyfile),
        "--model", str(args.model_dir / files[0]["name"]), "--mmproj",
        str(args.model_dir / files[3]["name"]), "--device", "CUDA0", "--parallel", "1",
        "--ctx-size", str(c), "--n-gpu-layers", "all", "--n-cpu-moe", str(args.cpu_moe),
        "--load-mode", args.load_mode, "--lazy-mode", args.lazy, "--cache-type-k", "f16", "--cache-type-v", "f16",
        "--batch-size", str(args.batch), "--ubatch-size", str(args.batch), "--fit", "off",
        "--no-context-shift", "--spec-type", "none", "--cache-ram", "0",
        "--ctx-checkpoints", str(args.checkpoints), "--image-max-tokens", "1024",
        "--jinja", "--reasoning-format", "deepseek",
        "--no-reasoning-preserve",
    ]
    if args.stage == "smoke" or args.load_mode == "none" and args.stage == "matrix":
        command.extend(("--log-verbosity", "4"))
    if args.vision_cpu:
        command.append("--no-mmproj-offload")
    server_hash = digest(args.server)
    if server_hash != lock["verification"]["runtime_binary_sha256"]:
        raise SystemExit(f"Runtime binary SHA-256 differs from the verified build: {server_hash}")
    for name, expected in lock["runtime"]["dll_sha256"].items():
        if digest(args.server.with_name(name)) != expected:
            raise SystemExit(f"Runtime DLL SHA-256 differs from the verified build: {name}")
    preflight = power_status()
    profile = RuntimeProfile(
        f"m00-{c}", f"{lock['runtime']['tag']}-{server_hash[:12]}-{c}-{args.cpu_moe}"
                    f"-{args.batch}-{args.load_mode}-{args.lazy}-cp{args.checkpoints}"
                    f"-{'cpu' if args.vision_cpu else 'gpu'}",
        lock["base"]["id"], lock["base"]["revision"],
        tuple(item["sha256"] for item in files[:3]), files[3]["sha256"],
        lock["runtime"]["tag"], server_hash, lock["verification"]["tokenizer_fingerprint"],
        "", c, r, s,
        supports_tools=lock["verification"]["supports_tools"],
        supports_json=lock["verification"]["supports_json"],
        supports_cancel=lock["verification"]["supports_cancel"],
        resource_profile="voice-bench" if args.stage == "concurrent" else "text",
    )
    client = LlamaCpp(port, keyfile, profile)
    metadata = {"started_utc": utc(), "commit": cmd_output("git.exe", "rev-parse", "HEAD"),
                "dirty": bool(cmd_output("git.exe", "status", "--porcelain")),
                "command": command, "upstream_lock": lock, "preflight": preflight,
                "verified_weights": weights,
                "process_cache": "cold process", "file_cache": "unknown",
                "sample_interval_floor_s": 2, "port": port}
    save(args.report / "run.json", metadata)
    server = sampler = None
    with (args.report / "server.log").open("wb") as log, (args.report / "sampler.log").open("wb") as sampling:
        try:
            start = monotonic()
            server = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log,
                                      stderr=subprocess.STDOUT, creationflags=WINDOWS_FLAGS)
            sampler = start_ps("sample.ps1", "-ModelPid", str(server.pid),
                               "-OutputFile", str(args.report / "resources.jsonl"), stdout=sampling)
            while True:
                if server.poll() is not None:
                    raise RuntimeError(f"llama-server exited with code {server.returncode}")
                try:
                    client.request("/health", timeout=2)
                    break
                except (OSError, InferenceError, http.client.HTTPException):
                    if monotonic() - start > 240:
                        raise RuntimeError("llama-server did not become ready in 240 seconds")
                    sleep(0.25)
            metadata["load_to_ready_s"] = monotonic() - start
            props = client.request("/props")
            template_bytes = props["chat_template"].encode("utf-8")
            (args.report / "chat-template.jinja").write_bytes(template_bytes)
            template_hash = hashlib.sha256(template_bytes).hexdigest()
            if template_hash != lock["verification"]["template_fingerprint"]:
                raise RuntimeError(f"Actual runtime template differs from pinned hash: {template_hash}")
            client.profile = replace(profile, template_fingerprint=template_hash,
                                     runtime_version=props["build_info"])
            metadata["profile"] = asdict(client.profile)
            metadata["slot"] = client.slot()
            save(args.report / "run.json", metadata)

            if args.stage == "smoke":
                bench = Bench(client, args.report)
                bench.run("smoke-text", [{"role": "user", "content": "只回答这四个数字：3075"}],
                          expected=lambda item: "3075" in item["text"])
                from fixtures import image_cases
                image_cases(bench, first_only=True)
            elif args.stage == "concurrent":
                from overlap import model_overlap
                model_overlap(Bench(client, args.report), args.private_root, args.desktop)
            else:
                from fixtures import run_stage
                run_stage(Bench(client, args.report), args.stage, args.minutes)
        finally:
            stop_owned(server)
            if sampler is not None:
                try:
                    sampler.wait(timeout=6)
                except subprocess.TimeoutExpired:
                    stop_owned(sampler)
            metadata["stopped_utc"] = utc()
            metadata["server_exit_code"] = server.returncode if server else None
            metadata["port_released"] = is_released(port)
            metadata["after"] = power_status()
            save(args.report / "run.json", metadata)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", required=True, type=lambda value: Path(value).resolve(strict=True))
    parser.add_argument("--model-dir", required=True, type=lambda value: Path(value).resolve(strict=True))
    parser.add_argument("--report", required=True, type=lambda value: Path(value).resolve())
    parser.add_argument("--context", type=int, choices=(8192, 16384, 32768), required=True)
    parser.add_argument("--stage", choices=("smoke", "matrix", "soak", "concurrent"), required=True)
    parser.add_argument("--cpu-moe", type=int, default=28, choices=range(41))
    parser.add_argument("--batch", type=int, default=512)
    parser.add_argument("--checkpoints", type=int, default=32, choices=range(33))
    parser.add_argument("--vision-cpu", action="store_true")
    parser.add_argument("--load-mode", choices=("mmap", "none"), default="mmap")
    parser.add_argument("--lazy", choices=("on", "off"), default="on")
    parser.add_argument("--minutes", type=int, default=60)
    parser.add_argument("--private-root", type=Path)
    parser.add_argument("--desktop", type=Path)
    args = parser.parse_args()
    if args.stage == "concurrent" and not (args.private_root and args.desktop):
        parser.error("--stage concurrent requires --private-root and --desktop")
    launch(args)


if __name__ == "__main__":
    main()
