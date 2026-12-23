---
name: claude-worker
description: Delegate self-contained, read-only analysis tasks (heavy code/config/log reading, multi-step investigation) to a cheaper Claude Code worker (model configured in your Claude Code settings, e.g. DeepSeek) on this machine. Use when a task would otherwise take many tool calls in the main conversation; the worker returns a final report and can be continued by session id. 触发场景：调用 claude 作为子代理、把任务外包/委派给子代理或 worker、用 claude-worker 干活、让子代理去查日志或读代码。
---

# claude-worker delegation

A cheaper headless Claude Code worker is available as a shell command on this machine. Call it as `claude-worker` (normally installed at `~/.local/bin/claude-worker`; if that is not on PATH, use `$HOME/.local/bin/claude-worker`):

```bash
claude-worker run --cwd "/abs/path/to/dir" "self-contained task description"
```

- The worker runs **read-only** by default (`Read`, `Grep`, `Glob` only). It cannot edit files, run shell commands, or use the web.
- It automatically loads the project's `CLAUDE.md` for the chosen `--cwd` and follows the same rules as the main assistant.
- The command prints one JSON object to stdout. Read `ok` / `is_error`; `result` is the worker's final report text. Also present: `session_id`, `duration_s`, `usage`, `transcript`.
- Always check `is_error`; if the command exit code is non-zero or `ok` is false, inspect `error` and report the failure rather than pretending success.

## Continuing a conversation

Pass the returned `session_id` to ask follow-up questions in the same context:

```bash
claude-worker resume <session_id> "follow-up question"
```

or `claude-worker run --resume <session_id> --cwd "<dir>" "follow-up"`.

## Rules

- Write a self-contained brief: state the working directory (`--cwd` is required in practice; it defaults to the current directory), what to inspect, and the exact output you want back. The worker cannot see your conversation.
- Default to read-only analysis. Do NOT ask the worker to modify `.C` / `.H` files, solver code, or case dictionaries, or to start long CFD runs. Such work must go through the user's interactive confirmation.
- Never bypass this wrapper by calling `claude -p` directly — the wrapper enforces tool restrictions, timeouts, locking and logging.
- One worker per task is fine; parallel workers are allowed if tasks are independent.
- If you need details behind the final report, run `claude-worker show <session_id> --text` instead of asking the worker to repeat itself.
- Pass the worker's final report back to the user as your own summary (do not dump raw JSON unless asked).
