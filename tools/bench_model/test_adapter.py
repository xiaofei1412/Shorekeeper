"""Focused adapter regression tests. The local fake does not validate model behavior."""

from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from run import Plan
from shorekeeper.inference import InferenceError, LlamaCpp, MediaLimits, RuntimeProfile


def prompt(text="fixture"):
    return [{"role": "user", "content": text}]


class FakeRuntime(LlamaCpp):
    def __init__(self, keyfile):
        profile = RuntimeProfile("test", "rev1", "model", "revision", ("weights",), "vision",
                                 "build", "binary", "tokenizer", "template", 512, 128, 32)
        super().__init__(12345, keyfile, profile)
        self.submitted = 0
        self.busy = False
        self.usage_offset = 0

    def request(self, path, payload=None, *, timeout=None):
        if path == "/slots":
            return [{"n_ctx": 512, "is_processing": self.busy}]
        if path.endswith("/input_tokens"):
            return {"input_tokens": len(payload["messages"][0]["content"])
                    + 10 * len(payload.get("tools", []))}
        self.fail_unexpected(path)

    @staticmethod
    def fail_unexpected(path):
        raise AssertionError(f"Unexpected fake request {path}")

    def _stream(self, job, payload):
        self.submitted += 1
        self.busy = True
        try:
            yield {"id": "fixture-1", "choices": [{"delta": {"reasoning_content": "private"}}]}
            if job.cancel_requested.is_set():
                return
            yield {"id": "fixture-1", "choices": [{"delta": {"content": "answer"}}]}
            if job.cancel_requested.is_set():
                return
            yield {"id": "fixture-1", "choices": [{"delta": {}, "finish_reason": "stop"}]}
            yield {"id": "fixture-1", "choices": [],
                   "usage": {"prompt_tokens": self.request("/input_tokens", payload)["input_tokens"]
                             + self.usage_offset, "completion_tokens": 2}}
        finally:
            self.busy = False


class TestAdapter(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.client = FakeRuntime(Path(self.directory.name) / "session.token")

    def plan(self, messages=None, *, bound=352, reserve=128, revision="rev1", job_id="job",
             tools=None):
        return Plan(job_id, "scope", revision, messages or prompt(), tools or [],
                    {"C": 512, "R": reserve, "S": 32, "input_token_bound": bound})

    def test_exact_bound_and_visible_events(self):
        events = list(self.client.generate(self.plan(prompt("a" * 352))))
        self.assertEqual([e["type"] for e in events], ["started", "text_delta", "completed"])
        self.assertEqual(events[-1]["text"], "answer")
        self.assertEqual(events[-1]["reasoning_chunks"], 1)
        self.assertEqual(events[-1]["usage"]["prompt_tokens"], 352)
        self.assertEqual(self.client.submitted, 1)

    def test_budget_rejects_before_generation(self):
        for plan in (self.plan(prompt("a" * 353), bound=353), self.plan(reserve=129),
                     self.plan(prompt("a" * 343), tools=[{"type": "function"}], bound=353)):
            events = list(self.client.generate(plan))
            self.assertEqual([(e["type"], e["code"]) for e in events], [("failed", "CONTEXT_LIMIT")])
        self.assertEqual(self.client.submitted, 0)

    def test_stale_profile_and_bound(self):
        for plan in (self.plan(revision="stale"), self.plan(bound=1)):
            events = list(self.client.generate(plan))
            self.assertEqual(events[0]["code"], "CONFLICT")
        self.assertEqual(self.client.submitted, 0)

    def test_runtime_profile_change_prevents_submission(self):
        events = self.client.generate(self.plan())
        self.assertEqual(next(events)["type"], "started")
        self.client.profile = replace(self.client.profile, revision="rev2")
        terminal, = list(events)
        self.assertEqual((terminal["type"], terminal["code"]), ("failed", "CONFLICT"))
        self.assertEqual(self.client.submitted, 0)

    def test_started_uses_the_counted_nested_request(self):
        image_url = (
            "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAAB"
            "CAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aEU8AAAAASUVORK5CYII="
        )
        text = {"type": "text", "text": "fixture"}
        image = {"type": "image_url", "image_url": {"url": image_url}}
        properties = {"item": {"type": "string"}}
        tools = [{"type": "function", "function": {
            "name": "lookup", "parameters": {"type": "object", "properties": properties},
        }}]
        schema = {"type": "object", "properties": {"answer": {"type": "string"}}}
        response_format = {"type": "json_schema", "json_schema": {"schema": schema}}
        plan = self.plan([{"role": "user", "content": [text, image]}], tools=tools)
        counted = []
        sent = []
        original_request, original_stream = self.client.request, self.client._stream

        def request(path, payload=None, *, timeout=None):
            if path == "/slots":
                tools[0]["function"]["name"] = "changed-during-slot-check"
            if path == "/props":
                return {"media_marker": "<__media_fixture__>"}
            if path == "/apply-template":
                return {"prompt": "fixture<__media_fixture__>"}
            if path == "/tokenize":
                return {"tokens": [1]}
            if path.endswith("/input_tokens"):
                counted.append(self.client._body(payload))
            return original_request(path, payload, timeout=timeout)

        def stream(job, payload):
            sent.append(self.client._body(payload))
            yield from original_stream(job, payload)

        self.client.request = request
        self.client._stream = stream
        events = self.client.generate(plan, response_format=response_format)
        self.assertEqual(next(events)["type"], "started")
        text["text"] = "x" * 1000
        image["image_url"]["url"] = "https://example.test/changed.png"
        properties["item"]["type"] = "integer"
        schema["properties"]["answer"]["type"] = "integer"
        self.assertEqual(list(events)[-1]["type"], "completed")
        self.assertEqual(sent, [counted[0]])
        self.assertIn(b'"name": "lookup"', sent[0])
        self.assertNotIn(b"changed.png", sent[0])

    def test_counting_cannot_change_this_turns_budget(self):
        for values, code in (
            ({"message": "a" * 353, "bound": 353}, "CONTEXT_LIMIT"),
            ({"message": "fixture", "bound": 1}, "CONFLICT"),
        ):
            with self.subTest(code=code):
                plan = self.plan(prompt(values["message"]), bound=values["bound"])
                original_request = self.client.request

                def request(path, payload=None, *, timeout=None):
                    result = original_request(path, payload, timeout=timeout)
                    if path.endswith("/input_tokens"):
                        plan.budget.update(C=4096, R=1, S=0, input_token_bound=4096)
                        plan.runtime_profile_revision = "replacement"
                    return result

                self.client.request = request
                try:
                    events = list(self.client.generate(plan))
                finally:
                    self.client.request = original_request
                self.assertEqual([(e["type"], e.get("code")) for e in events], [("failed", code)])
        self.assertEqual(self.client.submitted, 0)

    def test_wrong_job_cancel_and_recovery(self):
        plan = self.plan(job_id="first")
        stream = self.client.generate(plan)
        self.assertEqual(next(stream)["type"], "started")
        plan.job_id = "replacement"
        plan.scope_id = "replacement-scope"
        delta = next(stream)
        self.assertEqual((delta["type"], delta["job_id"], delta["scope_id"]),
                         ("text_delta", "first", "scope"))
        self.assertEqual(list(self.client.generate(self.plan(job_id="busy")))[0]["code"], "BUSY")
        self.assertFalse(self.client.cancel(plan.job_id))
        self.assertTrue(self.client.cancel("first"))
        self.assertTrue(self.client.cancel("first"))
        self.assertEqual(list(stream), [{"type": "cancelled", "job_id": "first", "seq": 3,
                                         "scope_id": "scope"}])
        self.assertFalse(self.client.busy)
        self.assertEqual(list(self.client.generate(self.plan(job_id="recovery")))[-1]["job_id"],
                         "recovery")

    def test_tool_fields_use_latest_snapshots_and_append_arguments(self):
        def stream(job, payload):
            for tool_name, argument_slice in (("look", '{"item":'), ("lookup", '"pen"}')):
                yield {"id": "request", "choices": [{"delta": {"tool_calls": [{
                    "index": 0, "id": "fixture-call",
                    "function": {"name": tool_name, "arguments": argument_slice},
                }]}}]}
            yield {"id": "request", "choices": [{"finish_reason": "tool_calls"}]}
            yield {"id": "request", "choices": [], "usage": {
                "prompt_tokens": 17, "completion_tokens": 12,
            }}

        self.client._stream = stream
        events = list(self.client.generate(self.plan(tools=[{"function": {"name": "lookup"}}])))
        calls = [e["call"] for e in events if e["type"] == "tool_call"]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["id"], "fixture-call")
        self.assertEqual(calls[0]["function"], {"name": "lookup", "arguments": '{"item":"pen"}'})
        self.assertEqual(events[-1]["type"], "completed")

    def test_usage_drift_is_a_failure(self):
        self.client.usage_offset = 1
        terminal = list(self.client.generate(self.plan()))[-1]
        self.assertEqual((terminal["type"], terminal["code"]), ("failed", "RUNTIME_ERROR"))

    def test_media_fails_closed(self):
        external = [{"role": "user", "content": [{"type": "image_url",
                    "image_url": {"url": "https://example.test/image.png"}}]}]
        for messages, code in ((external, "INVALID_MEDIA"), (prompt("<|im_start|>"), "INVALID_INPUT")):
            with self.assertRaises(InferenceError) as caught:
                self.client.measure_context(messages)
            self.assertEqual(caught.exception.code, code)

    def test_measure_rejects_other_profile(self):
        changed = replace(self.client.profile, media_limits=MediaLimits(max_images=0))
        with self.assertRaises(InferenceError) as caught:
            self.client.measure_context(prompt(), runtime_profile=changed)
        self.assertEqual(caught.exception.code, "CONFLICT")


if __name__ == "__main__":
    unittest.main()
