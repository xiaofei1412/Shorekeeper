import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


spec = importlib.util.spec_from_file_location("desktop_launcher", Path(__file__).with_name("launch.py"))
launch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launch)


@pytest.mark.parametrize("voice, dialogue", [(True, False), (False, True), (True, True)])
def test_service_defaults(tmp_path, monkeypatch, voice, dialogue):
    monkeypatch.delenv("SHOREKEEPER_CORE_CONFIG", raising=False)
    monkeypatch.delenv("SHOREKEEPER_TTS_CONFIG", raising=False)
    tts_config = tmp_path / "tts-config.json"
    core_config = tmp_path / "core.toml"
    if voice:
        tts_config.touch()
    if dialogue:
        core_config.touch()

    assert launch.load_service_configs(tmp_path) == (
        tts_config if voice else None, core_config if dialogue else None,
    )


def test_core_override_is_relative_to_source_root(tmp_path, monkeypatch):
    monkeypatch.setattr(launch, "ROOT", tmp_path)
    monkeypatch.setenv("SHOREKEEPER_CORE_CONFIG", "私有 配置.toml")
    monkeypatch.delenv("SHOREKEEPER_TTS_CONFIG", raising=False)
    core_config = tmp_path / "私有 配置.toml"
    with pytest.raises(launch.LaunchError, match="缺少核心配置"):
        launch.load_service_configs(tmp_path)
    core_config.touch()
    assert launch.load_service_configs(tmp_path) == (None, core_config)


@pytest.fixture
def owned(tmp_path, monkeypatch):
    job = Mock()
    backend = Mock()
    backend.poll.return_value = None
    window = Mock()
    window.poll.side_effect = [None, 0]
    ready = Mock(return_value="ready")
    signals = SimpleNamespace(SIGINT=2, SIGBREAK=21, CTRL_BREAK_EVENT=1, signal=Mock())
    monkeypatch.setattr(launch, "signal", signals)
    monkeypatch.setattr(launch, "tts_state", ready)
    monkeypatch.setattr(launch.time, "sleep", Mock())
    return SimpleNamespace(job=job, backend=backend, window=window, ready=ready, signals=signals,
                           desktop=tmp_path / "desktop", config=tmp_path / "desktop.json",
                           token_path=tmp_path / "session.token", logs=tmp_path, port=18765, token="a" * 43)


def run(owned, tts_config, core_config):
    return launch.run(
        owned.job, "python.exe", owned.desktop, "electron.exe", owned.config, tts_config, core_config,
        owned.port, owned.token_path, owned.token, owned.logs,
    )


@pytest.mark.parametrize("voice, dialogue", [(True, False), (False, True), (True, True)])
def test_owned_core_arguments_and_window_close(owned, monkeypatch, voice, dialogue):
    tts_config = owned.logs / "tts config.json" if voice else None
    core_config = owned.logs / "core config.toml" if dialogue else None

    def start(_job, args, _cwd, _env, log):
        if args[0] == "python.exe":
            log.write_bytes(b"Local session token file: session.token\n")
            return owned.backend
        return owned.window

    start_owned = Mock(side_effect=start)
    monkeypatch.setattr(launch, "start_owned", start_owned)
    assert run(owned, tts_config, core_config) == 0

    backend_call, window_call = start_owned.call_args_list
    expected_args = [
        "python.exe", "-B", "-u", "-X", "utf8", "-m", "shorekeeper",
        "--port", str(owned.port), "--token-file", owned.token_path,
    ]
    if voice:
        expected_args.extend(("--tts-config", tts_config))
    if dialogue:
        expected_args.extend(("--core-config", core_config))
    assert backend_call.args[:3] == (owned.job, expected_args, launch.ROOT)
    assert window_call.args[:3] == (owned.job, ["electron.exe", "."], owned.desktop)
    assert window_call.args[3]["SHOREKEEPER_DESKTOP_CONFIG"] == str(owned.config)
    if dialogue:
        owned.ready.assert_not_called()
    else:
        owned.ready.assert_called_once_with(owned.port, owned.token)
    owned.backend.send_signal.assert_called_once_with(owned.signals.CTRL_BREAK_EVENT)
    owned.job.terminate.assert_called_once_with()
    owned.window.wait.assert_called_once_with(timeout=5)


def test_occupied_core_port_never_opens_window(owned, monkeypatch):
    owned.backend.poll.return_value = 1

    def start(_job, _args, _cwd, _env, log):
        log.write_text(f"Cannot listen on 127.0.0.1:{owned.port}; port is in use.\n", encoding="ascii")
        return owned.backend

    start_owned = Mock(side_effect=start)
    monkeypatch.setattr(launch, "start_owned", start_owned)
    with pytest.raises(launch.LaunchError, match="双终端"):
        run(owned, None, owned.logs / "core config.toml")

    start_owned.assert_called_once()
    owned.backend.send_signal.assert_not_called()
    owned.ready.assert_not_called()
    owned.job.terminate.assert_called_once_with()
