# Changelog

## v1.2.1 — 2026-12-23
- Acceptance fixes: `__guard` now fail-closed when Glob/Grep path and cwd are both
  missing; non-JSON stdout noise no longer resets the stall progress timer;
  `ensure_dirs`/`harden_state_tree` reject a symlinked STATE_DIR itself (not only
  symlinks inside it); `_finalize_interrupted` reports `audit_ok=false` /
  `audit_error` and records audit warnings in calls.jsonl; local config.toml set to
  600 to match README/install.sh. Tests: 39 offline tests (3 new regressions).

## v1.2.0 — 2026-12-23
- P0: resume now restores the session's original working directory; session metadata
  (`sessions/<sid>.json`) with fallback to events-init / calls-index; explicit `--cwd`
  switch re-validated; historical sessions recover cwd; unknown session requires `--cwd`.
- P0: session_id returned by the CLI is compared with the requested resume id
  (`SESSION_ID_MISMATCH`); actual id is exposed, never masked.
- P0: state dirs 700 / files 600 (umask 077 + hardening of existing managed files;
  symlinks/non-owned paths refused with `AUDIT_ERROR`); doctor checks permissions.
- P0: sensitive-path protection via per-run `--settings` `permissions.deny` Read rules
  plus `PreToolUse` hook guard (`__guard`), configurable `deny_paths` /
  `extra_deny_paths` / `deny_name_globs`; state dir and `sync.env` always denied.
- P0: strict config parser/validator (quoted booleans, unknown keys, duplicates,
  trailing comments, ranges, path validity; fail closed; line numbers in errors).
- P1: doctor `--json`, PASS/WARN/FAIL checks, stricter no-tool probe (stream-json,
  result == OK, field types, session_id format, model name), skill consistency and
  openai.yaml checks.
- P1: unified JSON schema for run/resume success and errors with stable `error_code`s,
  single JSON on stdout, diagnostics on stderr, structured CLI arg errors.
- P1: new defaults `max_concurrent=4`, `queue_timeout_s=300`, `total_timeout_s=900`,
  `stall_timeout_s=180` (0 still = unlimited); monotonic timing; queue vs run time
  reported separately; progress-based stall timeout (heartbeats do not reset);
  graceful SIGINT/SIGTERM child-group cleanup; bounded in-memory queues.
- P1: audit reliability — per-call `call_id`, unique transcript filenames, locked
  atomic `calls.jsonl` append, active-session-aware pruning, events truncation marker,
  non-silent audit warnings (`audit_ok`/`audit_error`), secret redaction, thinking
  content omitted by default (`log_thinking=false`).
- P1: `list --json/--full/--caller/--status`; `show --json/--text/--paths`, unique
  prefix lookup, ambiguity errors, multiple calls per session.
- P1: rewritten bilingual SKILL.md (triggers, rules, research-evidence requirements,
  caller review, concurrency, project-instruction inheritance facts, privacy).
- P2: Codex `agents/openai.yaml` metadata; two independent SKILL.md copies kept in
  sync by `install.sh` and checked by doctor; Chinese README + PRIVACY.md.

## v1.1.0 — 2026-12-23
- Generalized for public release: default `allowed_roots=["~"]`, MIT license, README,
  install/sync scripts, `claude-worker-sync` for GitHub.

## 2026-12-23
- Initial release: `claude-worker` wrapper, Agent Skill, install and sync scripts.
- Automatic GitHub sync via `claude-worker-sync` (cron every minute; commit + `pull --rebase` + push).
