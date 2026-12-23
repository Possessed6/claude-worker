#!/usr/bin/env python3
"""Fake Claude Code CLI for offline claude-worker tests."""
import json
import os
import sys
import time
import uuid

REQUIRED = [
    "--print", "--output-format", "--resume", "--tools", "--permission-prompts",
    "--strict-mcp-config", "--permission-mode", "--effort", "--no-session-persistence",
    "--settings", "--include-partial-messages", "--add-dir",
]


def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main():
    argv = sys.argv[1:]
    log = os.environ.get("FAKE_CLAUDE_LOG")

    def log_startup(mode):
        if log:
            with open(log, "a", encoding="utf-8") as f:
                f.write(json.dumps({"pid": os.getpid(), "argv": argv, "mode": mode},
                                   ensure_ascii=False) + "\n")

    if "--version" in argv:
        log_startup("version")
        print("fake-claude 9.9.9")
        return 0
    if "--help" in argv:
        log_startup("help")
        for f in REQUIRED:
            print(f"  {f}")
        return 0
    prompt = None
    resume = None
    tools = []
    settings = None
    add_dirs = []
    i = 0
    value_flags = {"--resume", "--tools", "--settings", "--output-format", "--permission-prompts",
                   "--permission-mode", "--model", "--effort", "--max-budget-usd", "--input-format",
                   "--max-turns", "--display"}
    while i < len(argv):
        a = argv[i]
        if a in ("-p", "--print"):
            i += 1
            continue
        if a == "--add-dir":
            i += 1
            while i < len(argv) and not argv[i].startswith("-"):
                add_dirs.append(argv[i])
                i += 1
            continue
        if a in value_flags:
            val = argv[i + 1] if i + 1 < len(argv) else ""
            if a == "--resume":
                resume = val
            elif a == "--tools":
                tools = [t.strip() for t in val.split(",") if t.strip()]
            elif a == "--settings":
                settings = val
            i += 2
            continue
        if a.startswith("-"):
            i += 1
            continue
        if prompt is None:
            prompt = a
        i += 1
    prompt = prompt or ""
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps({
                "pid": os.getpid(), "argv": argv, "cwd": os.getcwd(),
                "resume": resume, "tools": tools, "settings": settings,
                "add_dirs": add_dirs,
                "has_claudecode_env": "CLAUDECODE" in os.environ,
                "has_auth_env": "ANTHROPIC_AUTH_TOKEN" in os.environ,
                "depth": os.environ.get("CLAUDE_WORKER_DEPTH"),
                "prompt": prompt,
            }, ensure_ascii=False) + "\n")

    sid = resume or str(uuid.uuid4())
    if "MODE_MISMATCH" in prompt:
        sid = str(uuid.uuid4())
    bad = os.environ.get("FAKE_CLAUDE_BAD")
    model = "wrong-model" if bad == "model" else "fake-model"
    emit({"type": "system", "subtype": "init", "model": model, "cwd": os.getcwd(),
          "tools": tools, "session_id": sid})

    def result(text, is_error=False, exit_code=0):
        rtext = text
        if bad == "result":
            rtext = "NOT_OK"
        emit({"type": "result", "subtype": "success" if not is_error else "error",
              "is_error": bool(is_error), "result": rtext, "session_id": sid,
              "usage": {"input_tokens": 10, "output_tokens": 5},
              "total_cost_usd": 0.001, "num_turns": 1, "duration_ms": 5})
        return exit_code

    if "MODE_SILENT:" in prompt:
        sec = float(prompt.split("MODE_SILENT:", 1)[1].split()[0])
        time.sleep(sec)
        return result("OK")
    if "MODE_SLOW_TOOL:" in prompt:
        sec = float(prompt.split("MODE_SLOW_TOOL:", 1)[1].split()[0])
        emit({"type": "assistant", "session_id": sid,
              "message": {"content": [
                  {"type": "tool_use", "id": "t1", "name": "Read",
                   "input": {"file_path": os.path.join(os.getcwd(), "x")}}]}})
        time.sleep(sec)
        emit({"type": "user", "session_id": sid,
              "message": {"content": [
                  {"type": "tool_result", "tool_use_id": "t1",
                   "content": [{"type": "text", "text": "ok"}], "is_error": False}]}})
        return result("OK")
    if "MODE_TOOL_HANG:" in prompt:
        sec = float(prompt.split("MODE_TOOL_HANG:", 1)[1].split()[0])
        emit({"type": "assistant", "session_id": sid,
              "message": {"content": [
                  {"type": "tool_use", "id": "t1", "name": "Read",
                   "input": {"file_path": os.path.join(os.getcwd(), "x")}}]}})
        time.sleep(sec)
        return result("OK")
    if "MODE_NO_RESULT" in prompt:
        emit({"type": "assistant", "session_id": sid,
              "message": {"content": [{"type": "text", "text": "partial"}]}})
        return 0
    if "MODE_ERROR" in prompt:
        return result("boom", is_error=True, exit_code=1)
    if "MODE_BADNUM" in prompt:
        emit({"type": "result", "subtype": "success", "is_error": False,
              "result": "OK", "session_id": sid,
              "usage": {"input_tokens": float("nan"), "output_tokens": float("inf")},
              "total_cost_usd": float("inf"), "num_turns": 1, "duration_ms": 5})
        return 0
    if "MODE_SURROGATE" in prompt:
        sys.stdout.write(
            '{"type": "result", "subtype": "success", "is_error": false, '
            '"result": "bad\\ud800ok", "session_id": "' + sid + '", '
            '"usage": {"input_tokens": 1, "output_tokens": 1}, '
            '"total_cost_usd": 0.001, "num_turns": 1, "duration_ms": 5}\n')
        sys.stdout.flush()
        return 0
    if "MODE_SLEEP:" in prompt:
        sec = float(prompt.split("MODE_SLEEP:", 1)[1].split()[0])
        end = time.time() + sec
        while time.time() < end:
            emit({"type": "system", "subtype": "thinking_tokens", "estimated_tokens": 1,
                  "session_id": sid})
            time.sleep(0.1)
        emit({"type": "assistant", "session_id": sid,
              "message": {"content": [{"type": "text", "text": "OK"}]}})
        return result("OK")
    if "MODE_RAWNOISE:" in prompt:
        sec = float(prompt.split("MODE_RAWNOISE:", 1)[1].split()[0])
        end = time.time() + sec
        while time.time() < end:
            sys.stdout.write("not-json noise line\n")
            sys.stdout.flush()
            time.sleep(0.1)
        return result("OK")
    if "MODE_HEARTBEAT:" in prompt:
        sec = float(prompt.split("MODE_HEARTBEAT:", 1)[1].split()[0])
        end = time.time() + sec
        while time.time() < end:
            emit({"type": "system", "subtype": "thinking_tokens", "estimated_tokens": 1,
                  "session_id": sid})
            emit({"type": "stream_event", "session_id": sid,
                  "event": {"type": "message_start"}})
            time.sleep(0.1)
        return result("OK")
    if "MODE_DELTA:" in prompt:
        sec = float(prompt.split("MODE_DELTA:", 1)[1].split()[0])
        end = time.time() + sec
        while time.time() < end:
            emit({"type": "stream_event", "session_id": sid,
                  "event": {"type": "content_block_delta",
                            "delta": {"type": "text_delta", "text": "x"}}})
            time.sleep(0.1)
        emit({"type": "assistant", "session_id": sid,
              "message": {"content": [{"type": "text", "text": "OK"}]}})
        return result("OK")
    if "MODE_THINKING" in prompt:
        emit({"type": "assistant", "session_id": sid,
              "message": {"content": [{"type": "thinking", "thinking": "SECRET_THINKING_TEXT"},
                                      {"type": "text", "text": "ok"}]}})
        return result("ok")
    if "MODE_TOOLS" in prompt:
        emit({"type": "assistant", "session_id": sid,
              "message": {"content": [
                  {"type": "text", "text": "reading"},
                  {"type": "tool_use", "id": "t1", "name": "Glob",
                   "input": {"pattern": "*.md", "path": os.getcwd()}}]}})
        emit({"type": "user", "session_id": sid,
              "message": {"content": [
                  {"type": "tool_result", "tool_use_id": "t1",
                   "content": [{"type": "text", "text": "a.md"}], "is_error": False}]}})
        return result("OK")
    text = "OK"
    if "ECHO:" in prompt:
        text = prompt.split("ECHO:", 1)[1].split()[0]
    if "MODE_SLEEP" in prompt:
        return result(text)
    emit({"type": "assistant", "session_id": sid,
          "message": {"content": [{"type": "text", "text": text}]}})
    return result(text)


if __name__ == "__main__":
    sys.exit(main())
