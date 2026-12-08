"""SenseVoiceSmall CPU worker. Stdout is reserved for its JSONL protocol."""

import argparse
import base64
import binascii
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
from uuid import UUID
import wave


SAMPLE_RATE = 16_000
MAX_FRAMES = SAMPLE_RATE * 30
MAX_AUDIO_BYTES = 960_044
MAX_LINE_BYTES = ((MAX_AUDIO_BYTES + 2) // 3) * 4 + 128
MODEL_PATHS = Path(__file__).with_name("model.json")
MODEL_TAG = re.compile(r"<\|[^<>|]+\|>")


class RequestError(Exception):
    pass


def verify_model(model_dir: Path) -> None:
    if not model_dir.is_absolute():
        raise ValueError("The model directory must be absolute")
    spec = json.loads(MODEL_PATHS.read_text(encoding="utf-8"))
    for name, expected in spec["sha256"].items():
        with (model_dir / name).open("rb") as weight_file:
            if hashlib.file_digest(weight_file, "sha256").hexdigest() != expected:
                raise ValueError("Model file checksum mismatch")


def decode_audio(encoded: object) -> bytes:
    if not isinstance(encoded, str) or len(encoded) > MAX_LINE_BYTES:
        raise RequestError("INVALID_AUDIO")
    try:
        wav = base64.b64decode(encoded, validate=True)
        if len(wav) > MAX_AUDIO_BYTES:
            raise RequestError("INVALID_AUDIO")
        with wave.open(io.BytesIO(wav), "rb") as recording:
            frames = recording.getnframes()
            if (
                recording.getnchannels() != 1
                or recording.getsampwidth() != 2
                or recording.getframerate() != SAMPLE_RATE
                or frames > MAX_FRAMES
            ):
                raise RequestError("INVALID_AUDIO")
            pcm = recording.readframes(frames)
    except (binascii.Error, EOFError, ValueError, wave.Error) as error:
        raise RequestError("INVALID_AUDIO") from error
    if len(pcm) != frames * 2:
        raise RequestError("INVALID_AUDIO")
    if frames < SAMPLE_RATE // 5:
        raise RequestError("SILENCE")
    return pcm


def load_recognizer(model_dir: Path):
    import numpy as np
    from sentencepiece import SentencePieceProcessor
    from funasr import AutoModel
    from funasr.register import tables
    from funasr.tokenizer.sentencepiece_tokenizer import SentencepiecesTokenizer

    @tables.register("tokenizer_classes", "InMemorySentencepiecesTokenizer")
    class InMemorySentencepiecesTokenizer(SentencepiecesTokenizer):
        def _build_sentence_piece_processor(self):
            if self.sp is None:
                # SentencePiece's Windows filename loader cannot open the
                # project's non-ASCII path. Preserve the pinned model bytes.
                self.sp = SentencePieceProcessor(model_proto=Path(self.bpemodel).read_bytes())

    recognizer = AutoModel(
        model=str(model_dir),
        tokenizer="InMemorySentencepiecesTokenizer",
        device="cpu",
        ncpu=4,
        disable_update=True,
        trust_remote_code=False,
        disable_pbar=True,
    )

    def transcribe(pcm: bytes) -> str:
        waveform = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        # A 20ms window above -50 dBFS RMS avoids treating digital silence
        # and very low input levels as speech.
        window = SAMPLE_RATE // 50
        complete_windows = waveform[:len(waveform) // window * window].reshape(-1, window)
        if np.max(np.mean(complete_windows ** 2, axis=1)) < 1e-5:
            raise RequestError("SILENCE")
        results = recognizer.generate(input=waveform, fs=SAMPLE_RATE, language="auto", use_itn=True)
        return MODEL_TAG.sub("", results[0]["text"]).strip() if results else ""

    return transcribe


def handle_request(request, transcribe) -> dict[str, str]:
    request_id = request["id"]
    if not isinstance(request_id, str) or str(UUID(request_id)) != request_id:
        raise ValueError("Invalid request ID")
    try:
        text = transcribe(decode_audio(request.get("audio")))
        if not any(character.isalnum() for character in text):
            raise RequestError("SILENCE")
        return {"id": request_id, "text": text}
    except RequestError as error:
        return {"id": request_id, "error": str(error)}
    except Exception:
        return {"id": request_id, "error": "ASR_FAILED"}


def serve(input_stream, protocol, transcribe) -> None:
    def send(message: dict) -> None:
        protocol.write(json.dumps(message, ensure_ascii=True).encode("ascii") + b"\n")
        protocol.flush()

    send({"ready": True})
    while line := input_stream.readline(MAX_LINE_BYTES + 1):
        if len(line) > MAX_LINE_BYTES or not line.endswith(b"\n"):
            return
        try:
            send(handle_request(json.loads(line), transcribe))
        except (KeyError, TypeError, ValueError):
            return
        del line


def reject_network(event: str, args: tuple) -> None:
    if event in {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"}:
        raise OSError("Network is disabled in the ASR worker")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", type=Path, required=True)
    model_dir = parser.parse_args().model_dir
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    sys.addaudithook(reject_network)
    # Preserve only our protocol pipe. Dependency logging and exceptions can
    # contain the audio or draft transcript, so discard both diagnostic streams.
    with os.fdopen(os.dup(sys.stdout.fileno()), "wb") as protocol, open(os.devnull, "wb") as null:
        os.dup2(null.fileno(), sys.stdout.fileno())
        os.dup2(null.fileno(), sys.stderr.fileno())
        try:
            verify_model(model_dir)
            serve(sys.stdin.buffer, protocol, load_recognizer(model_dir))
        except Exception:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
