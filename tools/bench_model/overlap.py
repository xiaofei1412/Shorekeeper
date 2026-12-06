"""Exercise the accepted M05B1 service and M10A renderer without modifying either."""

import argparse
from contextlib import contextmanager, nullcontext
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from time import monotonic, sleep

from run import HERE, WINDOWS_FLAGS, append, free_port, is_released, save, stop_owned, utc
from shorekeeper.config import load_session_token


ROOT = HERE.parents[1]
VOICE_TEXT = "潮水正退去。等这阵风过去，我们再沿着港口走一圈。"


@contextmanager
def voice_service(private_root: Path, folder: Path, label: str):
    original = private_root / "runtime" / "tts-config.json"
    config = {name: str((original.parent / value).resolve())
              for name, value in json.loads(original.read_text(encoding="utf-8-sig")).items()}
    for name, directory in {
        "cache_root": private_root / "cache" / "m00" / "tts",
        "output_root": folder / "assets",
        "log_root": folder / "worker-logs",
    }.items():
        config[name] = str(directory)
    config_file = folder / f"{label}-tts.json"
    save(config_file, config)
    port = free_port()
    key = folder / f"{label}-tts.token"
    load_session_token(key)
    with (folder / f"{label}-tts-service.log").open("wb") as log:
        voice = subprocess.Popen(
            [sys.executable, "-B", "-X", "utf8", "-m", "shorekeeper", "--port", str(port),
             "--tts-config", str(config_file), "--token-file", str(key)],
            cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
        )
        started = monotonic()
        try:
            token = load_session_token(key)
            component = None
            while monotonic() - started < 150:
                if voice.poll() is not None:
                    break
                connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                try:
                    connection.request("GET", "/api/v1/status",
                                       headers={"Authorization": f"Bearer {token}"})
                    with connection.getresponse() as response:
                        if response.status == 200:
                            component = json.load(response)["components"]["tts"]
                            if component == "failed":
                                break
                            if component == "ready":
                                append(folder / "overlap.jsonl", {
                                    "scenario": "tts-service-ready", "utc": utc(),
                                    "load_s": monotonic() - started, "pid": voice.pid, "group": label,
                                })
                                break
                except (OSError, http.client.HTTPException):
                    pass
                finally:
                    connection.close()
                sleep(0.5)
            else:
                component = None
            if voice.poll() is not None or component != "ready":
                raise RuntimeError("Private TTS service failed to become ready")
            yield port, key
        finally:
            if voice.poll() is None:
                try:
                    voice.send_signal(signal.CTRL_BREAK_EVENT)
                    voice.wait(timeout=15)
                except (OSError, subprocess.TimeoutExpired):
                    stop_owned(voice)
            append(folder / "overlap.jsonl", {"scenario": "tts-service-cleanup", "utc": utc(),
                                             "port_released": is_released(port), "exit_code": voice.returncode, "group": label})


def speak(port, key, folder: Path, label: str):
    began = monotonic()
    started = utc()
    target = folder / f"{label}.wav"
    ready = None
    ready_utc = None
    playback_ended_utc = None
    asset = None
    with (folder / f"{label}-speech.log").open("w", encoding="utf-8") as log:
        with subprocess.Popen(
            [sys.executable, "-B", "-X", "utf8", str(ROOT / "tools" / "speech_client" / "run.py"),
             "--port", str(port), "--token-file", str(key), "--text", VOICE_TEXT,
             "--output", str(target), "--play"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
            creationflags=WINDOWS_FLAGS,
        ) as process:
            for line in process.stdout:
                log.write(line)
                if "audio_asset_id=" in line:
                    ready = monotonic() - began
                    ready_utc = utc()
                    asset = line.split("audio_asset_id=", 1)[1].split()[0]
                elif line.strip() == "播放调用结束。":
                    playback_ended_utc = utc()
            code = process.wait()
    record = {"scenario": label, "type": "tts", "submitted_utc": started, "ended_utc": utc(),
              "request_to_validated_wav_s": ready, "audio_asset_id": asset,
              "wav_validated_utc": ready_utc, "playback_call_ended_utc": playback_ended_utc,
              "request_download_play_s": monotonic() - began, "exit_code": code,
              "wav_bytes": target.stat().st_size if target.is_file() else 0,
              "playback": "winsound completed" if code == 0 and playback_ended_utc
              else "not confirmed"}
    append(folder / "overlap.jsonl", record)
    return record


@contextmanager
def avatar(folder: Path, private_root: Path, desktop: Path, label: str, duration: int,
           voice=None):
    port, key = voice if voice else (free_port(), folder / "avatar.token")
    load_session_token(key)
    config_path = folder / f"{label}-desktop.json"
    save(config_path, {"port": port, "token_file": os.path.relpath(key, config_path.parent)})
    ready = folder / f"{label}-avatar-ready"
    with (folder / f"{label}-avatar.log").open("wb") as log:
        process = subprocess.Popen(
            ["node.exe", str(HERE / "m10a.mjs"), str(desktop),
             str(private_root / "cache" / "M04A" / "qa" / "node_modules" / "playwright-core"),
             str(config_path), str(folder / f"{label}-frames.json"), str(ready), str(duration)],
            stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=WINDOWS_FLAGS,
        )
        try:
            deadline = monotonic() + 35
            while not ready.exists():
                if process.poll() is not None or monotonic() > deadline:
                    raise RuntimeError(f"M10A renderer did not initialize; see {label}-avatar.log")
                sleep(0.1)
            yield
            if process.wait(timeout=duration + 20) != 0:
                raise RuntimeError(f"M10A frame collection failed; see {label}-avatar.log")
        finally:
            stop_owned(process)


def model_overlap(bench, private_root: Path, desktop: Path):
    from fixtures import pack, warm_prompt

    messages, _ = pack(bench, 2048, lambda count: warm_prompt(count, "concurrent"))
    folder = bench.report
    for label, use_voice, use_avatar in (
        ("model-only", False, False), ("model-tts", True, False),
        ("model-avatar", False, True), ("model-tts-avatar", True, True),
    ):
        voice_context = voice_service(private_root, folder, label) if use_voice else nullcontext(None)
        try:
            with voice_context as voice:
                frames_context = (avatar(folder, private_root, desktop, label, 90, voice)
                                  if use_avatar else nullcontext())
                with frames_context:
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        playing = pool.submit(speak, *voice, folder, label) if voice else None
                        for sample in range(5):
                            bench.run(f"{label}-{sample + 1}", messages, reserve=256,
                                      cache=False, repeats=label)
                        if playing is not None and playing.result()["playback"] == "not confirmed":
                            raise RuntimeError("TTS WAV playback did not complete")
        except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
            append(folder / "overlap.jsonl", {"scenario": label, "status": "failure",
                                             "detail": str(exc), "utc": utc()})


def baseline():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--private-root", type=Path, required=True)
    parser.add_argument("--desktop", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    args.report.mkdir(parents=True)
    try:
        with voice_service(args.private_root, args.report, "tts-baseline") as voice:
            speak(*voice, args.report, "tts-baseline")
    except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
        append(args.report / "overlap.jsonl", {"scenario": "tts-baseline", "status": "failure",
                                              "detail": str(exc), "utc": utc()})
    with avatar(args.report, args.private_root, args.desktop, "m10a-baseline", 20):
        pass


if __name__ == "__main__":
    baseline()
