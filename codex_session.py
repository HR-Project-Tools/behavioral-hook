#!/usr/bin/env python3
"""Run an interactive Codex session and report the user's approval decisions."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from codex_approval_bridge import APPROVAL_METHODS, PERMISSIONS_APPROVAL, Approvals, app_server_command
from lib.cli import _bundle_name, main as report_cli


class Session:
    def __init__(self, server):
        self.server = server
        self.approvals = Approvals()
        self.next_id = 0
        self.thread_id = None
        self.completed_turns = {}
        self.turn_errors = {}
        self.file_changes = {}

    def send(self, message):
        self.server.stdin.write(json.dumps(message) + "\n")
        self.server.stdin.flush()

    def call(self, method, params):
        self.next_id += 1
        request_id = self.next_id
        self.send({"id": request_id, "method": method, "params": params})
        while True:
            message = self.receive()
            if "method" not in message and message.get("id") == request_id:
                if "error" in message:
                    raise RuntimeError(message["error"].get("message", "App Server request failed"))
                return message["result"]

    def receive(self):
        line = self.server.stdout.readline()
        if not line:
            raise RuntimeError("Codex App Server closed the connection.")
        message = json.loads(line)
        method = message.get("method")
        params = message.get("params") or {}
        if "id" in message and method:
            self.answer(message)
        elif params.get("threadId") == self.thread_id and self.thread_id is not None:
            if method == "item/agentMessage/delta":
                print(params["delta"], end="", flush=True)
            elif method == "error" and not params.get("willRetry") and params.get("turnId"):
                self.turn_errors[params["turnId"]] = params.get("error")
            elif method == "turn/completed":
                turn = params["turn"]
                self.completed_turns[turn["id"]] = turn
            elif method in ("item/started", "item/completed"):
                item = params.get("item") or {}
                if item.get("type") == "fileChange":
                    if method == "item/started":
                        self.file_changes[item["id"]] = item["changes"]
                    else:
                        self.file_changes.pop(item["id"], None)
        return message

    def answer(self, message):
        request_id = message["id"]
        method = message["method"]
        if method not in APPROVAL_METHODS:
            self.send({"id": request_id, "error": {
                "code": -32601, "message": "This client does not support that server request."
            }})
            return

        self.approvals.request(message)
        params = message["params"]
        print("\nCodex is requesting approval.", file=sys.stderr)
        # Render server strings as quoted text so escape sequences cannot
        # change what the terminal shows around the actual approval prompt.
        for key in ("command", "cwd", "reason", "grantRoot"):
            if isinstance(params.get(key), str):
                print(f"  {key}: {ascii(params[key])}", file=sys.stderr)
        network = params.get("networkApprovalContext")
        if network:
            print(f"  network: {ascii(network)}", file=sys.stderr)
        changes = self.file_changes.get(params.get("itemId"), [])
        for change in changes:
            print(f"  file: {ascii(change['path'])}", file=sys.stderr)
            for line in change["diff"].splitlines():
                print(f"    {ascii(line)}", file=sys.stderr)
        allowed = params.get("availableDecisions")
        if allowed is None:
            allowed = ("accept", "decline", "cancel")
        choices = {"a": "accept", "d": "decline", "c": "cancel"}
        choices = {key: value for key, value in choices.items() if value in allowed}
        permissions = params.get("permissions")
        if method == PERMISSIONS_APPROVAL:
            print(f"  requested access for this turn: {ascii(permissions)}", file=sys.stderr)
            choices = {"a": "accept", "d": "decline"}
            if not isinstance(permissions, dict) or not any(permissions.values()):
                choices.pop("a")
        elif not (params.get("command") or network or changes or params.get("grantRoot")):
            print("  Codex supplied no command or file details for review.", file=sys.stderr)
            choices.pop("a", None)
        labels = {"a": "approve", "d": "deny", "c": "cancel turn"}
        if not choices:
            self.send({"id": request_id, "error": {
                "code": -32602, "message": "No supported approval choices were offered."
            }})
            return
        prompt = " / ".join(f"[{key}] {labels[key]}" for key in choices)
        while True:
            try:
                choice = input(prompt + "> ").strip().lower()
            except EOFError:
                raise KeyboardInterrupt
            if choice in choices:
                break
        decision = choices[choice]
        if method == PERMISSIONS_APPROVAL:
            result = {"permissions": permissions if decision == "accept" else {}, "scope": "turn"}
        else:
            result = {"decision": decision}
        response = {"id": request_id, "result": result}
        self.send(response)
        self.approvals.response(response)

    def start(self, model=None):
        self.call("initialize", {
            "clientInfo": {"name": "behavioral_hook", "title": "Behavioral Hook", "version": "1.0"},
        })
        self.send({"method": "initialized"})
        params = {"cwd": os.getcwd()}
        if model is not None:
            params["model"] = model
        thread = self.call("thread/start", params)["thread"]
        self.thread_id = thread["id"]

    def turn(self, prompt):
        turn = self.call("turn/start", {
            "threadId": self.thread_id,
            "input": [{"type": "text", "text": prompt, "text_elements": []}],
        })["turn"]
        turn_id = turn["id"]
        while turn_id not in self.completed_turns:
            self.receive()
        completed = self.completed_turns.pop(turn_id)
        last_error = self.turn_errors.pop(turn_id, None)
        error = completed.get("error") or last_error
        status = completed["status"]
        self.file_changes.clear()
        print()
        if status != "completed":
            messages = []
            if isinstance(error, dict):
                for key in ("message", "additionalDetails"):
                    value = error.get(key)
                    if isinstance(value, str) and value and value not in messages:
                        messages.append(value)
            suffix = ": " + "; ".join(map(ascii, messages)) if messages else "."
            print(f"Codex turn {status}{suffix}", file=sys.stderr)
        return status == "completed"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", default="codex_approvals", help="Name for the automatic report")
    parser.add_argument("--codex-bin", metavar="PATH", help="Use a specific Codex CLI executable")
    parser.add_argument("--model", help="Use a model other than the one configured in Codex")
    parser.add_argument("prompt", nargs="?", help="Run one prompt and generate the report")
    args = parser.parse_args(argv)
    try:
        _bundle_name(args.name)
    except ValueError as exc:
        parser.error(str(exc))
    result = 0
    command = (
        [args.codex_bin, "app-server", "--stdio"] if args.codex_bin else app_server_command()
    )
    try:
        server = subprocess.Popen(
            command, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, encoding="utf-8",
        )
    except OSError as exc:
        print(f"Could not start Codex App Server: {exc}", file=sys.stderr)
        return 1
    try:
        session = Session(server)
        session.start(args.model)
        if args.prompt is not None:
            result = 0 if session.turn(args.prompt) else 1
        else:
            print("Enter a prompt. Type /exit to finish and write the report.")
            while True:
                try:
                    prompt = input("codex> ").strip()
                except EOFError:
                    break
                if prompt == "/exit":
                    break
                if prompt:
                    result = 0 if session.turn(prompt) else 1
    except KeyboardInterrupt:
        result = 130
    except (RuntimeError, OSError, ValueError) as exc:
        print(f"Codex session error: {exc}", file=sys.stderr)
        result = 1
    finally:
        try:
            server.stdin.close()
        except BrokenPipeError:
            pass
        server.stdout.close()
        try:
            server.wait(timeout=3)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()
    report_status = report_cli(["report", "--name", args.name])
    return result or report_status


if __name__ == "__main__":
    sys.exit(main())
