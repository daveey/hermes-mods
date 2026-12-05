#!/usr/bin/env python3
"""Opt-in offline replay through real Codex and an installed strict vet adapter.

All Responses bytes are SYNTHETIC; no inference or vet budget entry point is used.
Run with the installed vet Python (for schema validation), explicit adapter path,
source under test and optional baseline source. Never supply real credentials.
"""
import argparse
import ast
from contextlib import contextmanager
import hashlib
import http.server
import importlib.util
import json
import os
from pathlib import Path
import sys
import subprocess
import tempfile
import threading


@contextmanager
def retained_directory(prefix, parent):
    """Never race surviving runtime writers or delete failure diagnostics.

    A returned subprocess is not proof that its descendants have exited. Keep
    these opt-in fixtures on both success and failure; reclamation is explicit
    and external, after the operator verifies writer quiescence (see README).
    """
    directory = Path(tempfile.mkdtemp(prefix=prefix, dir=parent)).resolve()
    state_path = directory / "retention.json"
    state = {"state": "running", "cleanup": "manual-after-writer-quiescence",
             "directory": str(directory)}
    state_path.write_text(json.dumps(state, indent=2))
    print("Retained synthetic evidence: " + str(directory), file=sys.stderr)
    try:
        yield str(directory)
    except BaseException as exc:
        state.update(state="failed", error_type=type(exc).__name__)
        state_path.write_text(json.dumps(state, indent=2))
        raise
    else:
        # Retained is a lifecycle state, NOT a validation verdict.
        state["state"] = "retained"
        state_path.write_text(json.dumps(state, indent=2))


def save_output(home, stdout, stderr):
    for name, value in (("codex.stdout.jsonl", stdout), ("codex.stderr.txt", stderr)):
        Path(home, name).write_bytes(value if isinstance(value, bytes) else (value or "").encode())


def load_translation(path):
    source = path.read_text()
    tree = ast.parse(source)
    names = {"_response_terminal", "_responses_to_sse_events"}
    namespace = {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in names:
            segment = ast.get_source_segment(source, node)
            assert segment is not None
            exec(segment, namespace)
    return namespace["_responses_to_sse_events"]


def replay(translate, adapter, codex, directory, status, output, tool=False):
    count = 0
    terminals = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            nonlocal count
            self.rfile.read(int(self.headers["content-length"]))
            count += 1
            response = {"id": "resp_synthetic", "object": "response", "model": "auto",
                        "status": status, "output": output,
                        "usage": {"input_tokens": 1, "output_tokens": 10, "total_tokens": 11}}
            if status == "incomplete":
                response["incomplete_details"] = {"reason": "max_output_tokens"}
            if tool and count == 1:
                response["output"] = [{"type": "function_call", "id": "fc_synthetic",
                    "call_id": "call_synthetic", "name": "exec_command",
                    "arguments": json.dumps({"cmd": "printf synthetic-offline-marker"})}]
            events = translate(response)
            terminals.append(events[-1]["type"])
            raw = ("\n\n".join("event: " + e["type"] + "\ndata: " + json.dumps(e)
                                  for e in events) + "\n\n").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, format, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with retained_directory("synthetic-codex-", directory) as home:
            Path(home, "config.toml").write_text(
                'model="auto"\nmodel_provider="offline"\n[model_providers.offline]\n'
                'name="Synthetic offline replay"\nbase_url="http://127.0.0.1:'
                + str(server.server_port) + '/v1"\nwire_api="responses"\n'
                'request_max_retries=0\nstream_max_retries=0\n')
            env = dict(os.environ, CODEX_HOME=home)
            try:
                result = subprocess.run([codex, "exec", "--sandbox", "read-only",
                    "--skip-git-repo-check", "--json", "-"],
                    input="Synthetic offline terminal test; no provider call.", text=True,
                    capture_output=True, cwd=directory, env=env, timeout=30)
            except subprocess.TimeoutExpired as exc:
                save_output(home, exc.stdout, exc.stderr)
                raise
            save_output(home, result.stdout, result.stderr)
            events = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
            try:
                text = adapter["final_text"](events)
                from vet.issue_identifiers import common
                list(common.generate_issues_from_response_texts([text]))
                accepted = result.returncode == 0
            except Exception:
                accepted = False
            row = {"status": status, "empty_output": not output, "tool_continuation": tool,
                    "codex_exit": result.returncode, "accepted": accepted, "requests": count,
                    "terminals": terminals, "events": events, "evidence_directory": home}
            Path(home, "replay.json").write_text(json.dumps(row, indent=2))
            return row
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--baseline-source", type=Path)
    parser.add_argument("--adapter", type=Path, required=True)
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args()
    if args.receipt.exists():
        parser.error("--receipt must be a new path; never reuse a previous verdict")
    spec = importlib.util.spec_from_file_location("offline_vet_adapter", args.adapter)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    adapter = vars(module)
    adapter["apply"]()
    output = [{"type": "message", "id": "msg_synthetic", "role": "assistant",
               "status": "completed", "content": [{"type": "output_text",
               "text": '{"issues":[]}', "annotations": []}]}]
    receipt = {"synthetic": True, "provider_calls": 0,
               "source_sha256": hashlib.sha256(args.source.read_bytes()).hexdigest(),
               "adapter_sha256": hashlib.sha256(args.adapter.read_bytes()).hexdigest(),
               "codex_version": subprocess.check_output([args.codex, "--version"], text=True).strip()}
    with retained_directory("terminal-replay-", args.receipt.parent) as directory:
        receipt["evidence_directory"] = directory
        if args.baseline_source:
            baseline = replay(load_translation(args.baseline_source), adapter, args.codex,
                              directory, "incomplete", output)
            receipt["baseline_red"] = baseline
            assert baseline["accepted"], baseline
        translate = load_translation(args.source)
        cases = []
        for status in ("incomplete", "failed", "unknown", None, "in_progress", "completed"):
            for payload in (output, []):
                row = replay(translate, adapter, args.codex, directory, status, payload)
                cases.append(row)
                assert row["accepted"] == (status == "completed" and bool(payload)), row
                if status != "completed":
                    assert row["codex_exit"] != 0, row
        row = replay(translate, adapter, args.codex, directory, "completed", output, tool=True)
        cases.append(row)
        assert row["accepted"] and row["requests"] == 2, row
        assert any(e.get("item", {}).get("type") == "command_execution" and
                   e["item"].get("status") == "completed" for e in row["events"]), row
        receipt["corrected_cases"] = cases
        try:
            adapter["final_text"]([{"type": "item.completed", "item": {"type": "agent_message",
                "text": '{"issues":[]}'}}, {"type": "turn.completed"},
                {"type": "error", "message": "Synthetic late failure"}])
        except Exception:
            receipt["late_error_rejected"] = True
        else:
            raise AssertionError("installed adapter accepted a later error")
    receipt["all_passed"] = True
    with args.receipt.open("x") as stream:
        stream.write(json.dumps(receipt, indent=2))
    print(json.dumps({"synthetic": True, "corrected_cases": len(cases),
                      "all_passed": True, "receipt": str(args.receipt)}))


if __name__ == "__main__":
    main()
