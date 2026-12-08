import base64
import io
import json
import unittest
from uuid import uuid4
import wave

from worker import MAX_AUDIO_BYTES, MAX_LINE_BYTES, SAMPLE_RATE, decode_audio, handle_request, serve


def recording(frames=SAMPLE_RATE, sample_rate=SAMPLE_RATE):
    output = io.BytesIO()
    pcm = b"\x00\x10" * frames
    with wave.open(output, "wb") as wav:
        wav.setparams((1, 2, sample_rate, frames, "NONE", "not compressed"))
        wav.writeframes(pcm)
    return output.getvalue(), pcm


class WorkerProtocolTest(unittest.TestCase):
    def setUp(self):
        self.request_id = str(uuid4())

    def request(self, wav):
        return {"id": self.request_id, "audio": base64.b64encode(wav).decode("ascii")}

    def test_accepts_exact_audio_duration_and_size_limit(self):
        wav, pcm = recording(30 * SAMPLE_RATE)
        self.assertEqual(len(wav), MAX_AUDIO_BYTES)
        self.assertEqual(decode_audio(self.request(wav)["audio"]), pcm)

    def test_invalid_audio_never_reaches_model(self):
        normal, _ = recording()
        for audio in (
            "not BASE64!",
            self.request(normal[:-2])["audio"],
            self.request(recording(sample_rate=44100)[0])["audio"],
            self.request(recording(30 * SAMPLE_RATE + 1)[0])["audio"],
        ):
            with self.subTest(audio_length=len(audio)):
                result = handle_request(
                    {"id": self.request_id, "audio": audio},
                    lambda _pcm: self.fail("Invalid audio reached the recognizer"),
                )
                self.assertEqual(result, {"id": self.request_id, "error": "INVALID_AUDIO"})

    def test_short_or_empty_audio_returns_silence(self):
        for frames in (0, SAMPLE_RATE // 5 - 1):
            with self.subTest(frames=frames):
                result = handle_request(
                    self.request(recording(frames)[0]),
                    lambda _pcm: self.fail("Short audio reached the recognizer"),
                )
                self.assertEqual(result, {"id": self.request_id, "error": "SILENCE"})

    def test_model_failure_hides_private_details(self):
        request = self.request(recording()[0])

        def fail(_pcm):
            raise RuntimeError("Private traceback")

        self.assertEqual(handle_request(request, fail), {"id": self.request_id, "error": "ASR_FAILED"})
        self.assertEqual(handle_request(request, lambda _: "…"), {"id": self.request_id, "error": "SILENCE"})

    def test_fixed_jsonl_result_keeps_id_and_chinese_text(self):
        wav, pcm = recording()
        data = io.BytesIO(json.dumps(self.request(wav)).encode("ascii") + b"\n")
        output = io.BytesIO()

        def transcribe(audio):
            self.assertEqual(audio, pcm)
            return "你好，Shorekeeper。"

        serve(data, output, transcribe)
        self.assertEqual(
            [json.loads(line) for line in output.getvalue().decode("ascii").splitlines()],
            [{"ready": True}, {"id": self.request_id, "text": "你好，Shorekeeper。"}],
        )

    def test_oversized_line_closes_protocol(self):
        payload = io.BytesIO(b"x" * MAX_LINE_BYTES + b"\n")
        output = io.BytesIO()
        serve(payload, output, lambda _pcm: self.fail("Oversized input reached the recognizer"))
        self.assertEqual(json.loads(output.getvalue()), {"ready": True})


if __name__ == "__main__":
    unittest.main()
