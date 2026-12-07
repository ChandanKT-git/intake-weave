"""Run the local app (or pinned model server), stopping only owned process groups."""

import argparse
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
PYTHON = BACKEND / ".venv/bin/python"
NEXT = ROOT / "frontend/node_modules/next/dist/bin/next"
OLLAMA = ROOT / "var/ollama/bin/ollama"


def check_port(port):
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError as exc:
            raise RuntimeError(
                f"Cannot bind 127.0.0.1:{port}: {exc}. Stop the owning service yourself; "
                "this helper never kills a process by port."
            ) from exc


def commands(models):
    if models:
        if not OLLAMA.is_file() or not os.access(OLLAMA, os.X_OK):
            raise RuntimeError(
                "Pinned Ollama is missing; run make models-provision first."
            )
        return [("models", [str(OLLAMA), "serve"], ROOT, 11434)]
    if not PYTHON.is_file():
        raise RuntimeError("Backend virtualenv is missing; run make setup first.")
    node = shutil.which("node")
    if not node or not NEXT.is_file():
        raise RuntimeError(
            "Node or Next.js is missing; install Node 22.23+ or 24 and run make setup."
        )
    return [
        (
            "api",
            [
                str(PYTHON),
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                "8000",
            ],
            BACKEND,
            8000,
        ),
        (
            "frontend",
            [node, str(NEXT), "dev", "--hostname", "127.0.0.1", "--port", "3000"],
            ROOT / "frontend",
            3000,
        ),
        ("worker", [str(PYTHON), "-m", "app.jobs.worker"], BACKEND, None),
    ]


def environment(models):
    env = dict(os.environ)
    env.update(
        PYTHONUNBUFFERED="1",
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        HF_DATASETS_OFFLINE="1",
        PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK="True",
        OMP_NUM_THREADS="4",
        MKL_NUM_THREADS="4",
        OPENBLAS_NUM_THREADS="4",
        NUMEXPR_NUM_THREADS="4",
        TOKENIZERS_PARALLELISM="false",
        NEXT_TELEMETRY_DISABLED="1",
    )
    if models:
        env.update(
            OLLAMA_HOST="127.0.0.1:11434",
            OLLAMA_MODELS=str(ROOT / "var/ollama/models"),
            OLLAMA_NO_CLOUD="1",
            OLLAMA_NUM_PARALLEL="1",
            OLLAMA_MAX_LOADED_MODELS="1",
            OLLAMA_MAX_QUEUE="1",
            OLLAMA_CONTEXT_LENGTH="2048",
            CUDA_VISIBLE_DEVICES="-1",
        )
    return env


def check_children(children):
    for name, child in children:
        status = child.poll()
        if status is not None:
            raise RuntimeError(
                f"{name} exited unexpectedly with status {status}; see its output above."
            )


def wait_listening(port, children, stopped):
    deadline = time.monotonic() + 60
    while not stopped.is_set():
        check_children(children)
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            if time.monotonic() >= deadline:
                raise RuntimeError(f"Startup timed out waiting for 127.0.0.1:{port}.")
            stopped.wait(0.1)


def signal_group(child, sig):
    try:
        os.killpg(child.pid, sig)
    except ProcessLookupError:
        pass


def cleanup(children):
    # Each child is a new session leader; descendants share its owned process group.
    for _, child in reversed(children):
        signal_group(child, signal.SIGTERM)
    deadline = time.monotonic() + 8
    for _, child in reversed(children):
        try:
            child.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            pass
    # A leader may exit before its descendants; clean its group even in that case.
    for _, child in reversed(children):
        signal_group(child, signal.SIGKILL)
    for _, child in children:
        child.wait()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Check local executables and ports without starting services",
    )
    parser.add_argument(
        "--models",
        action="store_true",
        help="Serve only the provisioned Ollama runtime on 127.0.0.1:11434",
    )
    args = parser.parse_args(argv)
    children = []
    stopped = threading.Event()
    received = []

    def stop(signum, _frame):
        received.append(signum)
        stopped.set()

    old_handlers = {
        sig: signal.signal(sig, stop) for sig in (signal.SIGINT, signal.SIGTERM)
    }
    try:
        specs = commands(args.models)
        for _, _, _, port in specs:
            if port:
                check_port(port)
        if args.check:
            print(
                "Executables and ports are available; no services started (no inference or app health check)."
            )
            return 0
        env = environment(args.models)
        for name, command, cwd, port in specs:
            if stopped.is_set():
                break
            print(f"Starting {name}", flush=True)
            child = subprocess.Popen(command, cwd=cwd, env=env, start_new_session=True)
            children.append((name, child))
            if port:
                wait_listening(port, children, stopped)
        if not stopped.is_set():
            check_children(children)
            print(
                "Local processes started. Ctrl-C stops only this helper's children.",
                flush=True,
            )
        while not stopped.wait(0.2):
            check_children(children)
        return 128 + received[0] if received else 0
    except (OSError, RuntimeError) as exc:
        print(f"Startup/runtime error: {exc}", file=sys.stderr)
        return 1
    finally:
        cleanup(children)
        for sig, handler in old_handlers.items():
            signal.signal(sig, handler)


if __name__ == "__main__":
    raise SystemExit(main())
