"""`kb up` — the whole running system in one container, several processes.

The surfaces (MCP, API, web) are async and share one event loop, so they run in
one uvicorn process. File-crunching is CPU-bound and would block that loop, so
workers are separate processes. The scheduler is a third. This module starts
them, forwards signals, and — the important part — exits the moment any child
dies, so an orchestrator restarts the whole container rather than leaving it
limping with a dead worker.

It is a process supervisor, not a service mesh: no restart-in-place, no health
gymnastics. If a child dies, we die; let Docker's restart policy do the rest.
That is the right amount of machinery for one box.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time

PY = sys.executable


def _spawn(name: str, args: list[str]) -> subprocess.Popen:
    print(f"[up] starting {name}: {' '.join(args)}", file=sys.stderr)
    return subprocess.Popen(args)


def run(host: str, port: int, workers: int) -> int:
    """Start uvicorn + N workers + scheduler; live and die together."""
    children: list[tuple[str, subprocess.Popen]] = []

    surfaces = [
        PY, "-m", "uvicorn", "kb.api.app:app_from_env",
        "--factory", "--host", host, "--port", str(port), "--log-level", "warning",
    ]
    children.append(("surfaces", _spawn("surfaces", surfaces)))

    for i in range(max(1, workers)):
        children.append((f"worker-{i}", _spawn(f"worker-{i}", [PY, "-m", "kb.jobs.worker"])))

    children.append(("scheduler", _spawn("scheduler", [PY, "-m", "kb.jobs.scheduler"])))

    stopping = False

    def shutdown(signum, _frame):
        nonlocal stopping
        if stopping:
            return
        stopping = True
        print(f"[up] signal {signum}; stopping {len(children)} process(es)", file=sys.stderr)
        for _name, proc in children:
            if proc.poll() is None:
                proc.terminate()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    print(f"[up] surfaces on http://{host}:{port}  ·  {max(1, workers)} worker(s)  ·  scheduler",
          file=sys.stderr)

    exit_code = 0
    try:
        while not stopping:
            for name, proc in children:
                rc = proc.poll()
                if rc is not None:
                    # A child exited on its own. In a one-container design that
                    # is a failure of the whole unit — take everything down so
                    # the restart is clean, not a half-running box.
                    print(f"[up] {name} exited with {rc}; bringing the rest down",
                          file=sys.stderr)
                    exit_code = rc or 1
                    shutdown(signal.SIGTERM, None)
                    break
            time.sleep(0.5)
    finally:
        deadline = time.monotonic() + 10
        for name, proc in children:
            remaining = max(0.0, deadline - time.monotonic())
            try:
                proc.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                print(f"[up] {name} did not stop in time; killing", file=sys.stderr)
                proc.kill()
    return exit_code
