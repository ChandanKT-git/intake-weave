import importlib.util
import os
import signal
import socket
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.fixture
def supervisor():
    path = Path(__file__).resolve().parents[2] / "scripts/dev.py"
    spec = importlib.util.spec_from_file_location("intake_dev", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_occupied_loopback_port_is_refused_without_signalling(supervisor, monkeypatch):
    kill = Mock()
    monkeypatch.setattr(supervisor.os, "killpg", kill)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        with pytest.raises(RuntimeError, match="never kills a process by port"):
            supervisor.check_port(listener.getsockname()[1])
    kill.assert_not_called()


def test_app_commands_use_fixed_loopback_and_one_worker(supervisor, monkeypatch, tmp_path):
    python = tmp_path / "python"
    next_script = tmp_path / "next"
    python.touch()
    next_script.touch()
    monkeypatch.setattr(supervisor, "PYTHON", python)
    monkeypatch.setattr(supervisor, "NEXT", next_script)
    monkeypatch.setattr(supervisor.shutil, "which", lambda name: "/usr/bin/node")
    specs = supervisor.commands(False)
    assert [name for name, *_ in specs] == ["api", "frontend", "worker"]
    api, frontend, worker = [command for _, command, *_ in specs]
    assert api[api.index("--host") + 1] == "127.0.0.1"
    assert frontend[frontend.index("--hostname") + 1] == "127.0.0.1"
    assert worker == [str(python), "-m", "app.jobs.worker"]
    assert [port for *_, port in specs] == [8000, 3000, None]


def test_model_commands_never_substitute_a_global_runtime(supervisor, monkeypatch, tmp_path):
    monkeypatch.setattr(supervisor, "OLLAMA", tmp_path / "missing-ollama")
    with pytest.raises(RuntimeError, match="Pinned Ollama is missing"):
        supervisor.commands(True)
    runtime = tmp_path / "ollama"
    runtime.touch(mode=0o755)
    monkeypatch.setattr(supervisor, "OLLAMA", runtime)
    assert supervisor.commands(True) == [
        ("models", [str(runtime), "serve"], supervisor.ROOT, 11434)
    ]


def test_model_environment_overrides_network_and_concurrency_settings(supervisor, monkeypatch):
    for name in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "OLLAMA_NO_CLOUD"):
        monkeypatch.setenv(name, "0")
    monkeypatch.setenv("OLLAMA_HOST", "0.0.0.0:11434")
    monkeypatch.setenv("OLLAMA_NUM_PARALLEL", "12")
    monkeypatch.setenv("INTAKE_DATA_DIR", "/tmp/synthetic-state")
    environment = supervisor.environment(True)
    assert environment["OLLAMA_HOST"] == "127.0.0.1:11434"
    assert environment["OLLAMA_NO_CLOUD"] == "1"
    assert environment["OLLAMA_NUM_PARALLEL"] == "1"
    assert environment["OLLAMA_MAX_LOADED_MODELS"] == "1"
    assert environment["HF_HUB_OFFLINE"] == "1"
    assert environment["TRANSFORMERS_OFFLINE"] == "1"
    assert environment["CUDA_VISIBLE_DEVICES"] == "-1"
    assert environment["OMP_NUM_THREADS"] == "4"
    assert environment["INTAKE_DATA_DIR"] == "/tmp/synthetic-state"
    assert os.environ["OLLAMA_HOST"] == "0.0.0.0:11434"


def test_preflight_starts_no_processes(supervisor, monkeypatch, tmp_path):
    monkeypatch.setattr(
        supervisor, "commands", lambda models: [("test", ["unused"], tmp_path, 45678)]
    )
    port = Mock()
    spawn = Mock(side_effect=AssertionError("Preflight must not spawn"))
    monkeypatch.setattr(supervisor, "check_port", port)
    monkeypatch.setattr(supervisor.subprocess, "Popen", spawn)
    assert supervisor.main(["--check"]) == 0
    port.assert_called_once_with(45678)
    spawn.assert_not_called()


def test_partial_startup_failure_cleans_only_started_groups(supervisor, monkeypatch, tmp_path):
    specs = [("api", ["first"], tmp_path, 45678), ("frontend", ["second"], tmp_path, 45679)]
    monkeypatch.setattr(supervisor, "commands", lambda models: specs)
    monkeypatch.setattr(supervisor, "check_port", Mock())
    monkeypatch.setattr(supervisor, "wait_listening", Mock())
    child = Mock(pid=1234567)
    child.wait.return_value = 0
    spawn = Mock(side_effect=[child, OSError("Synthetic startup failure")])
    monkeypatch.setattr(supervisor.subprocess, "Popen", spawn)
    kill = Mock()
    monkeypatch.setattr(supervisor.os, "killpg", kill)
    handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
    assert supervisor.main([]) == 1
    assert [call.args for call in kill.call_args_list] == [
        (child.pid, signal.SIGTERM),
        (child.pid, signal.SIGKILL),
    ]
    assert all(call.kwargs["start_new_session"] for call in spawn.call_args_list)
    assert {sig: signal.getsignal(sig) for sig in handlers} == handlers


def test_unexpected_child_exit_is_not_reported_as_ready(supervisor):
    child = Mock()
    child.poll.return_value = 7
    with pytest.raises(RuntimeError, match="worker exited unexpectedly with status 7"):
        supervisor.check_children([("worker", child)])


def test_cleanup_stops_owned_process_but_leaves_another_session_alive(supervisor):
    program = "import sys; print('ready', flush=True); sys.stdin.read()"
    owned = subprocess.Popen(
        [sys.executable, "-c", program],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        start_new_session=True,
    )
    other = subprocess.Popen(
        [sys.executable, "-c", program],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        assert owned.stdout.readline() == b"ready\n"
        assert other.stdout.readline() == b"ready\n"
        supervisor.cleanup([("owned-test", owned)])
        assert owned.returncode == -signal.SIGTERM
        assert other.poll() is None
    finally:
        for child in (owned, other):
            if child.poll() is None:
                supervisor.cleanup([("test-fixture", child)])
            child.stdin.close()
            child.stdout.close()
