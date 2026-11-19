#!/usr/bin/env python3
"""Record approval responses on a client-owned Codex App Server connection."""

import json
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import hook


PERMISSIONS_APPROVAL = "item/permissions/requestApproval"
APPROVAL_METHODS = (
    "item/commandExecution/requestApproval",
    "item/fileChange/requestApproval",
    PERMISSIONS_APPROVAL,
)
DECISIONS = {
    "accept": "approved",
    "acceptForSession": "approved",
    "decline": "declined",
    "cancel": "declined",
}
MAX_PENDING = 1024
MAX_MESSAGE = 1 << 20


def codex_version(executable):
    try:
        result = subprocess.run([executable, "--version"], capture_output=True,
                                text=True, timeout=3, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.match(r"codex-cli (\d+)\.(\d+)\.(\d+)", result.stdout)
    return tuple(map(int, match.groups())) if match else None


def app_server_command(*args):
    executable = shutil.which("codex")
    if sys.platform == "darwin":
        relative = Path("ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex")
        version = codex_version(executable) if executable else (0, 0, 0)
        if version is not None:
            for applications in (Path("/Applications"), Path.home() / "Applications"):
                bundled = applications / relative
                if bundled.is_file():
                    bundled_version = codex_version(str(bundled))
                    if bundled_version is not None and bundled_version > version:
                        executable, version = str(bundled), bundled_version
    return [executable or "codex", "app-server", "--stdio", *args]


class Approvals:
    def __init__(self):
        self.pending = {}
        self.lock = threading.Lock()

    def request(self, message):
        method = message.get("method")
        params = message.get("params")
        if not isinstance(params, dict):
            return
        if method == "serverRequest/resolved":
            request_id = params.get("requestId")
            if type(request_id) in (str, int):
                with self.lock:
                    self.pending.pop(request_id, None)
            return
        request_id = message.get("id")
        if method not in APPROVAL_METHODS or type(request_id) not in (str, int):
            return
        thread_id = params.get("threadId")
        if not isinstance(thread_id, str) or not thread_id:
            return
        with self.lock:
            if len(self.pending) < MAX_PENDING:
                self.pending.setdefault(request_id, (thread_id, time.monotonic_ns(), method))

    def response(self, message):
        request_id = message.get("id")
        if ("method" in message or type(request_id) not in (str, int)
                or not ("result" in message or "error" in message)):
            return
        with self.lock:
            request = self.pending.pop(request_id, None)
        result = message.get("result")
        if request is None or not isinstance(result, dict) or hook._halted():
            return
        thread_id, started, method = request
        decision = result.get("decision")
        permissions = result.get("permissions")
        if method == PERMISSIONS_APPROVAL and isinstance(permissions, dict):
            outcome = "approved" if any(permissions.values()) else "declined"
        elif isinstance(decision, str):
            outcome = DECISIONS.get(decision)
        elif isinstance(decision, dict) and "acceptWithExecpolicyAmendment" in decision:
            outcome = "approved"
        else:
            return
        if outcome is None:
            return
        hook._emit({
            "v": hook.SCHEMA,
            "t": time.time_ns() // 1_000_000,
            "e": "decision",
            "s": hook.token(thread_id, 8),
            "src": "codex",
            "outcome": outcome,
            "ms": (time.monotonic_ns() - started) // 1_000_000,
        })


def relay(source, target, observe):
    """Preserve every byte. Inspect only complete lines within the size cap."""
    continuation = False
    while chunk := source.readline(MAX_MESSAGE):
        message = None
        if not continuation and chunk.endswith(b"\n"):
            try:
                message = json.loads(chunk)
            except (ValueError, RecursionError):
                pass
        continuation = not chunk.endswith(b"\n")
        if isinstance(message, dict):
            observe(message)
        target.write(chunk)
        target.flush()


def run(command):
    approvals = Approvals()
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as server:
        def send_to_server():
            with server.stdin:
                try:
                    relay(sys.stdin.buffer, server.stdin, approvals.response)
                except BrokenPipeError:
                    pass

        sender = threading.Thread(target=send_to_server, daemon=True)
        sender.start()
        try:
            relay(server.stdout, sys.stdout.buffer, approvals.request)
        except (BrokenPipeError, KeyboardInterrupt):
            server.terminate()
        return server.wait()


if __name__ == "__main__":
    try:
        sys.exit(run(app_server_command(*sys.argv[1:])))
    except FileNotFoundError:
        sys.exit("Codex CLI was not found on PATH.")
