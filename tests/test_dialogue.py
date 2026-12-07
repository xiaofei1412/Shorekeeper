import hashlib
import sqlite3
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from starlette.testclient import WebSocketDenialResponse

from shorekeeper.app import create_app
from shorekeeper.config import CoreConfig
from shorekeeper.core.dialogue import DialogueService
from shorekeeper.core.runtime import probe_runtime
from shorekeeper.inference import ContextMeasurement, InferenceError, RuntimeProfile
from shorekeeper.storage.dialogue import DialogueStore


TOKEN = "t" * 43
HEADERS = {"Authorization": f"Bearer {TOKEN}"}
EVENTS = "/api/v1/events"
STREAM = "/api/v1/stream"
ERROR_DETAIL = "private test phrase at E:/fixture/secret.toml"
TERMINAL = {"completed", "cancelled", "failed"}


class FakeRuntime:
    profile = RuntimeProfile(
        "fake", "fake-1", "test-model", "test", (), "", "test", "", "",
        hashlib.sha256(b"test template").hexdigest(), 128, 16, 8,
    )

    def __init__(self):
        self.release = Event()
        self.release.set()
        self.cancelled = Event()
        self.mode = "ready"
        self.plans = []
        self.unconfirmed = False

    def request(self, path, *, timeout):
        if self.mode == "loading":
            raise InferenceError("RUNTIME_ERROR", 'llama.cpp HTTP 503: {"message":"Loading model"}')
        if self.mode == "failed":
            raise ConnectionRefusedError(ERROR_DETAIL)
        if path == "/props":
            return {"chat_template": "test template", "build_info": "test", "model_path": "/test/locked.gguf"}

    def slot(self, *, timeout):
        return {"is_processing": self.mode == "busy"}

    def measure_context(self, messages, *, runtime_profile):
        size = 4 + sum(len(message["content"]) for message in messages)
        return ContextMeasurement(size, 0, True, True, size, "exact_total", runtime_profile.revision)

    def generate(self, plan):
        self.plans.append(plan)
        self.cancelled.clear()
        fields = {"job_id": plan.job_id, "scope_id": plan.scope_id}
        yield fields | {"type": "started", "seq": 1,
                        "measurement": self.measure_context(plan.messages, runtime_profile=self.profile)}
        yield fields | {"type": "text_delta", "seq": 2, "text": "甲"}
        if not self.release.wait(5):
            raise InferenceError("RUNTIME_ERROR", "Test did not release fake model")
        if self.cancelled.is_set():
            yield fields | {"type": "text_delta", "seq": 3, "text": "discard this late text"}
            if self.unconfirmed:
                self.mode = "busy"
                yield fields | {"type": "failed", "seq": 4, "code": "CANCEL_UNCONFIRMED", "detail": ERROR_DETAIL}
            else:
                yield fields | {"type": "cancelled", "seq": 4}
        elif plan.messages[-1]["content"] == "模拟出错":
            yield fields | {"type": "failed", "seq": 3, "code": "RUNTIME_ERROR", "detail": ERROR_DETAIL}
        else:
            yield fields | {"type": "text_delta", "seq": 3, "text": "乙"}
            yield fields | {"type": "completed", "seq": 4, "text": "甲乙",
                            "usage": {"prompt_tokens": plan.budget["input_token_bound"], "completion_tokens": 2},
                            "finish_reason": "stop"}

    def cancel(self, job_id):
        assert job_id == self.plans[-1].job_id
        self.cancelled.set()
        self.release.set()
        return True


def wait_state(client, state):
    deadline = monotonic() + 4
    while monotonic() < deadline:
        status = client.get("/api/v1/status", headers=HEADERS).json()
        if status["components"]["inference"] == state:
            return
        sleep(0.02)
    pytest.fail(f"Inference did not become {state}")


def client_for(config, runtime):
    return TestClient(create_app(TOKEN, dialogue=DialogueService(config, client=runtime)), headers=HEADERS)


def send(client, key, text):
    return client.post(EVENTS, json={"text": text, "idempotency_key": key})


def cancel(client, job):
    return client.post(f"/api/v1/jobs/{job['job_id']}/cancel")


def frames(socket):
    records = []
    while not records or records[-1]["type"] not in TERMINAL:
        records.append(socket.receive_json())
    return records


def stream(client, job, after=0):
    return client.websocket_connect(f"{STREAM}?job_id={job['job_id']}&after_seq={after}", headers=HEADERS)


def one_reply(client, key, text):
    response = send(client, key, text)
    assert response.status_code == 202
    job = response.json()
    with stream(client, job) as socket:
        return job, frames(socket)


def test_stream_resume_history_and_restarted_identity(tmp_path):
    config = CoreConfig(tmp_path / "dialogue.sqlite3")
    runtime = FakeRuntime()
    runtime.release.clear()
    with client_for(config, runtime) as client:
        wait_state(client, "ready")
        first = send(client, "first", "测试暗号").json()
        with stream(client, first) as socket:
            start = [socket.receive_json() for _ in range(4)]
        assert [f["type"] for f in start] == ["queued", "running", "started", "text_delta"]
        assert start[2]["budget"]["C"] == 128
        assert send(client, "first", "测试暗号").json()["duplicate"] is True
        assert send(client, "first", "冲突文字").status_code == 409
        second = send(client, "second", "第二轮").json()
        assert second["scope_seq"] == 2
        runtime.release.set()
        with stream(client, first, start[-1]["seq"]) as socket:
            resumed = frames(socket)
        assert [f["seq"] for f in start + resumed] == list(range(1, 7))
        assert resumed[-1]["text"] == "甲乙"
        assert all(f["response_id"] == first["response_id"] and f["delivery_id"] == first["delivery_id"]
                   and f["reply_to_event_id"] == first["event_id"] for f in start + resumed)
        with stream(client, second) as socket:
            assert frames(socket)[-1]["type"] == "completed"
        assert [m["content"] for m in runtime.plans[1].messages[1:]] == ["测试暗号", "甲乙", "第二轮"]
        history = client.get(EVENTS).json()
        assert [e["scope_seq"] for e in history["events"]] == [1, 2, 3, 4]
        assert [e["role"] for e in history["events"]] == ["user", "user", "assistant", "assistant"]
        assert client.get(EVENTS + "?limit=2").json()["next_seq"] == 2
        assert client.get(EVENTS + "?after_seq=2").headers["Cache-Control"] == "no-store"

    with client_for(config, None) as client:
        assert client.get(EVENTS).json() == history
        repeated = send(client, "first", "测试暗号").json()
        assert repeated["job_id"] == first["job_id"] and repeated["status"] == "succeeded"
        with stream(client, first) as socket:
            assert frames(socket) == start + resumed
        assert send(client, "third", "需要模型").status_code == 503


def test_auth_scope_and_source(tmp_path):
    with client_for(CoreConfig(tmp_path / "db.sqlite3"), FakeRuntime()) as client:
        wait_state(client, "ready")
        response = send(client, "native", "可信入口")
        job_id = response.json()["job_id"]
        assert client.get(EVENTS, headers={"Authorization": "Bearer wrong"}).status_code == 401
        for field in ("scope_id", "person_id", "authenticated_owner", "channel"):
            assert client.post(EVENTS, json={"text": "a", "idempotency_key": "one", field: "forged"}).status_code == 422
        assert client.post(EVENTS, content=r'{"text":"\ud800","idempotency_key":"invalid"}',
                           headers={"Content-Type": "application/json"}).status_code == 422
        assert client.get(EVENTS + "?scope_id=owner_private:other").status_code == 403
        assert client.get(EVENTS + "?scope_id=wrong&scope_id=desktop").status_code == 422
        assert client.get(EVENTS, headers={"Origin": "null"}).status_code == 403
        assert cancel(client, {"job_id": str(uuid4())}).status_code == 404
        for extra, headers, status in [
            ("", {"Authorization": "Bearer wrong"}, 401),
            ("", HEADERS | {"Origin": "null"}, 403),
            ("", HEADERS | {"Origin": "https://example.invalid"}, 403),
            ("&after_seq=-1", HEADERS, 422),
            ("&after_seq=123", HEADERS, 422),
            ("&scope_id=other", HEADERS, 422),
            ("&job_id=" + str(uuid4()), HEADERS, 422),
        ]:
            with pytest.raises(WebSocketDenialResponse) as denied:
                with client.websocket_connect(f"{STREAM}?job_id={job_id}{extra}", headers=headers):
                    pytest.fail("Forbidden stream was accepted")
            assert denied.value.status_code == status
            assert TOKEN not in denied.value.text


def test_cancel_queue_late_chunks_and_slot_recovery(tmp_path):
    runtime = FakeRuntime()
    runtime.release.clear()
    with client_for(CoreConfig(tmp_path / "db.sqlite3", 2, 1), runtime) as client:
        wait_state(client, "ready")
        first = send(client, "first", "待取消").json()
        with stream(client, first) as socket:
            for _ in range(4):
                socket.receive_json()
            queued = send(client, "queued", "排队").json()
            full = send(client, "overflow", "队满")
            assert (full.status_code, full.json()["error"]["code"]) == (429, "BUSY")
            assert cancel(client, queued).json()["status"] == "cancelled"
            with stream(client, queued) as other:
                assert [record["type"] for record in frames(other)] == ["queued", "cancelled"]
            assert cancel(client, first).json()["status"] == "cancelling"
            assert [record["type"] for record in frames(socket)] == ["cancelling", "cancelled"]
        assert cancel(client, first).json()["status"] == "cancelled"
        assert one_reply(client, "next", "恢复生成")[1][-1]["text"] == "甲乙"

        runtime.release.clear()
        runtime.unconfirmed = True
        third = send(client, "unconfirmed", "未确认").json()
        with stream(client, third) as socket:
            for _ in range(4):
                socket.receive_json()
            queued = send(client, "after", "等待空闲").json()
            assert cancel(client, third).json()["status"] == "cancelling"
            remaining = frames(socket)
        assert [f["type"] for f in remaining] == ["cancelling", "failed"]
        failure = remaining[-1]["error"]
        assert failure["details"]["reason"] == "CANCEL_UNCONFIRMED"
        assert ERROR_DETAIL not in str(remaining)
        wait_state(client, "failed")
        sleep(1.15)
        assert runtime.plans[-1].job_id == third["job_id"]
        runtime.mode = "ready"
        with stream(client, queued) as socket:
            assert frames(socket)[-1]["type"] == "completed"


def test_budget_preserves_input_and_runtime_error_is_redacted(tmp_path):
    runtime = FakeRuntime()
    runtime.mode = "loading"
    with client_for(CoreConfig(tmp_path / "db.sqlite3"), runtime) as client:
        wait_state(client, "loading")
        assert send(client, "blocked", "模型加载中").status_code == 503
        runtime.mode = "ready"
        wait_state(client, "ready")
        text = "字" * 200
        job, records = one_reply(client, "budget", text)
        assert [record["type"] for record in records] == ["queued", "running", "failed"]
        assert records[-1]["error"]["code"] == "BUDGET_EXCEEDED"
        assert runtime.plans == []
        assert client.get(EVENTS).json()["events"][0]["parts"][0]["text"] == text
        _, records = one_reply(client, "runtime", "模拟出错")
        assert records[-1]["type"] == "failed"
        assert "private test phrase" not in str(records)
        assert "E:/fixture/secret.toml" not in str(records)
        assert all(e["role"] == "user" for e in client.get(EVENTS).json()["events"])
        runtime.mode = "failed"
        wait_state(client, "failed")
        assert send(client, "missing", "模型不可达").status_code == 503


def test_existing_db_backup_lock_and_interrupted_jobs(tmp_path):
    database = tmp_path / "dialogue.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE legacy (name TEXT)")
        connection.execute("INSERT INTO legacy VALUES ('preserved')")
    connection.close()

    store = DialogueStore(database)
    with pytest.raises(OSError):
        DialogueStore(database)
    identity = store.person_id
    queued = store.accept("queued", "first", str(uuid4()))
    running = store.accept("running", "second", str(uuid4()))
    store.change(running, "running", "running")
    cancelling = store.accept("cancelling", "third", str(uuid4()))
    store.change(cancelling, "running", "running")
    store.change(cancelling, "cancelling", "cancelling")
    store.close()

    backup, = tmp_path.glob("*.bak")
    with sqlite3.connect(backup) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (0,)
        assert connection.execute("SELECT name FROM legacy").fetchone() == ("preserved",)
    connection.close()

    for _ in range(2):
        with client_for(CoreConfig(database), None) as client:
            history = client.get(EVENTS).json()["events"]
            assert [e["person_id"] for e in history] == [identity] * 3
            assert [e["status"] for e in history] == ["failed"] * 3
            for job, reason in [(queued, "RESTARTED"), (running, "RESTARTED"),
                                (cancelling, "CANCEL_UNCONFIRMED")]:
                with stream(client, job) as socket:
                    failures = [record for record in frames(socket) if record["type"] == "failed"]
                assert len(failures) == 1
                assert failures[0]["error"]["details"]["reason"] == reason
    assert list(tmp_path.glob("*.bak")) == [backup]


def test_probe_checks_configured_model_filename():
    runtime = FakeRuntime()
    assert probe_runtime(runtime, "locked.gguf") == "ready"
    assert probe_runtime(runtime, "wrong.gguf") == "failed"
