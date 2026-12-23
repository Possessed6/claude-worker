# Changelog

## v1.4.0 — 2026-12-24
- General research collaboration (read-only default preserved): expanded SKILL triggers and
  `agents/openai.yaml` metadata to cover local literature comparison, theory derivation,
  dimensional analysis, research code review, data quality, experimental design, paper
  review, competing hypotheses, project organization and continuous monitoring (CFD is a
  domain example); added on-demand `references/research-workflows.md` and
  `references/cfd-monitoring.md`, deployed to both skill copies and checked by `doctor`
  (availability, identity, relative reference coverage); installer also copies README and
  PRIVACY next to config without touching existing `config.toml`. SKILL documents research
  quality/permission review table, fact/inference/hypothesis/unknown separation, evidence
  location rules, no-fabrication rule, independent investigation/counterexample/prediction
  encouragement, pure-theory directory-template exemption, and explicitly removes fixed
  delegation ratios, worker counts, uniform report lengths and savings claims. Default stays
  read-only; drafts delivered in answers; write/web/isolated-compute permissions only
  proposed for later authorization; implemented / host-dependent / unverified capabilities
  are distinguished explicitly.
- Monitor/audit reliability fixes (v1.3.0 acceptance findings, P0-1..P0-6, P1-1..P1-3, P2-1):
  - P0-1 bounded drain before end/pid-exit/stop/signal finalization (rounds/bytes/seconds
    limits), unterminated-tail flush, per-source/per-generation End state, `content_after_end`
    invalidation, `fatal_after_end` failure, `drain_incomplete` failed status and
    `abnormal_exit` after backlog drain; single-source End does not end active multi-source
    monitors.
  - P0-2 same-inode in-place truncation/rewrite detection via 128-byte continuity window,
    new generation + archived old metrics; documented limitation when rewritten prefix
    window bytes are unchanged.
  - P0-3 rule lifecycle: rules JSON top-level `version`, status/error/sha256/mtime/generation
    and requirements tracked; missing/invalid/denied/unreadable/changed/restored handled
    explicitly, stale rule metrics archived, superseded rule anomalies marked, monitoring
    unknown while invalid, and current-generation re-observation required after recovery.
  - P0-4 all regex matches per line checked with rank/unit extraction (named groups or
    prefixes), per-unit stats/anomalies (value, extrema, counts, column/match index, recovery
    isolated per source/generation/rule generation/unit).
  - P0-5 suspicious JSONL boundaries (invalid UTF-8, truncation, corrupt rows, duplicate
    identity-key init-like rows) interrupt init call_id inheritance; unassigned results never
    attributed to earlier calls; ambiguous equal-length legacy segments yield `uncertain`,
    `verified=false` and preserve all `unassigned_results` (unique mapping positive control
    retained); tightened tests updated accordingly.
  - P0-6 current authorization revalidated on start/update/resume/recover and every daemon
    loop (cwd/logs/rules, realpath/symlink/deny checks); revoked paths no longer read,
    denial reasons recorded (`authorization_denied`/`recovery_denied`/`resume_denied`,
    state/report), restored paths resume from offset; denied cwd rejected.
  - P1-1 model-analysis scheduler with grid-based due advancement, at most one analysis per
    due time (no backlog bursts), max-request/budget skipping recorded (`model_skipped`),
    timeout/missing-binary `model_errors` isolated from monitoring; verified with controlled
    clock and isolated processes.
  - P1-2 pause + old-log rotation: locate old inode (including repeated renames), drain
    complete and unterminated tail with old `evidence_path`; unavailable/partial tails
    explicitly recorded with recoverability/credibility, unknown severity and no absolute
    no-data-loss promise (README/docs revised).
  - P1-3 per-source/per-generation isolation of time, metrics, anomalies, recovery and End
    states; no false time rollback, no stale-value filling after rotation, single-source End
    does not finalize active sources.
  - P2-1 physical-line JSON scanner for multi-line session meta handling nested objects/arrays,
    escapes/`\u`, whitespace, LF/CRLF/CR and Unicode; unlocatable keys report `line unknown`.
  - Unified report separation of monitor runtime status, data coverage, simulation state and
    scientific judgment; unknown/incomplete never reported normal; historical severe
    anomalies not masked by later gaps/normal values/recovery.
- Independent cross-review fixes: `--stop-on-status normal` only stops on normal severity
  and unknown no longer satisfies note/abnormal/critical thresholds; PID-exit evaluation
  happens after reading backlog and end-like partial tails so a normal End in backlog is not
  misattributed as process_exit; paused daemon refreshes derived state on authorization/rule
  changes and status/list compute live derived values; inbox request ids validated against
  `[A-Za-z0-9_-]{1,64}` with safe ack/reply paths (path traversal rejected); end-like partial
  flush is scoped to matching source(s) so other sources keep their line boundaries;
  per-rule semantic fingerprints control superseded marking (including previously recovered
  old violations), so identical-content restore, version/phase-only edits and removed
  metrics never silently clear old violations; superseded anomalies leave active/current
  severity/stop conditions only after the current rule still defines that rule and the
  anomaly's source has a fresh valid compliant observation (parseable finite value within
  current bounds) for the current rules generation (invalid/non-finite fresh rows do not
  release old violations; multi-step rule edit chains without re-observation cannot
  normalize, and a recovered old violation does not pin severity forever after a real
  rule-definition fix);
  multi-source anomalies take per-source time/iteration/phase, top-level multi-source time
  fields are null, aggregate `by_unit` merges across sources with unit-level `by_source`;
  built-in Time NaN recovers on later finite Time (historical critical severity retained);
  first rule load emits no false `rules_changed`; single-match `by_unit` uses `default`;
  nested non-top-level duplicate identity-like keys in meta no longer reject or misreport
  top-level lines. Added 7 regression tests (116 total) and updated docs accordingly.
- Tests: added regression coverage for all 10 findings and general research CLI contracts
  (offline fake CLI only; no real model requests). Updated legacy equal-length ambiguity
  assertion to stricter `uncertain` semantics with distinct-cwd positive control.

## v1.3.0 — 2026-12-24
- Continuous simulation monitoring (`claude-worker monitor ...`, detached read-only daemon):
  - Commands: `start`, `status`, `report`, `ask`, `update`, `pause`, `resume`, `recover`,
    `stop`, `list`; JSON (`--json`) and readable text output; per-monitor directory
    `monitors/<id>/` under the 700/600 state tree (`state.json`, `spec.json`,
    `events.jsonl`, `outbox.jsonl`, `reports/`, `inbox/`, `replies/`, `acks/`).
  - Default deterministic monitoring interval 120 s, normal report interval 900 s,
    control poll 1 s. Configurable stop conditions: `--duration-s`, `--max-checks`,
    OpenFOAM-style `--end-pattern` (default `^\s*End\s*$`, overridable),
    `--pid` liveness (read-only /proc check), `--stop-on-status`, `--stop-on-fatal`,
    manual stop. Monitoring is detached (new session), survives caller exits, and never
    signals/modifies/starts/stops the simulation; `stop --force` only targets the
    verified monitor daemon process.
  - Incremental log reading by byte offset/inode/partial-line buffer: no repeated
    from-start reads; records read ranges; handles rotation (rename/replacement),
    truncation, disappearance/reappearance, partial-line completion, time rollback,
    pause gaps and monitor restart gaps as coverage gaps with generations/run segments.
    Parallel/interleaved or multiple logs are processed line-by-line with source path,
    generation, physical line number and byte offset.
  - Scientific monitoring: built-in extraction of OpenFOAM `Time`, `Iteration`,
    `deltaT`, `Courant Number`, residual initial/final values (min/max/last/trend/
    non-monotonic/unchanged samples/ratios), `min/max(field)` extrema,
    `ExecutionTime`, warnings, bounding/clipping, negative/unphysical markers,
    NaN/Inf, FPE/FOAM FATAL ERROR, with zero invented universal thresholds. Optional
    user rules JSON (`--rules`) supplies arbitrary metric regexes, units, explicit
    min/max bounds/severity, and phase patterns for custom coupling/interface heat
    flux/mass flow/conservation/round metrics; missing configured metrics are reported
    as unavailable/unknown, never fabricated. Evidence records preserve first/latest
    time, source/line/offset, snippet, value/unit/sign, extremes, count, duration,
    recovered state; intermediate anomalies remain visible after recovery and overall
    severity never silently returns to normal.
  - Severity levels normal/note/abnormal/critical/unknown; monitor failures and model
    analysis failures are reported separately from simulation status; coverage gaps,
    unparsed lines, unknowns, facts/inferences/limitations and evidence index are kept.
    Layered reports: brief text/JSON summary vs `--full` complete evidence; report
    history files and append-only events/outbox preserve evidence.
  - Active generation and bidirectional local communication: daemon independently
    generates reports and immediate anomaly/recovery/final/outbox entries; Codex/host
    receives them via cursor/long-poll `monitor report <id> --since-seq N --wait S`
    (low-cost pull, no external service). `monitor ask` writes an inbox request and
    the daemon answers deterministically from status/evidence at its next control
    poll, continuing monitoring afterwards; `update` changes intervals/stop conditions/
    logs/rules live; `pause`/`resume` stop and restart reading without loss; `stop`
    writes a final report. Optional `--model-analysis` (off by default, requires
    `--max-model-requests`, optional `--budget`/`--model-timeout-s`) invokes the
    existing read-only worker, records request/time/usage/cost, and never claims token
    savings percentages. No real model request is made by default.
  - Crash/restart recovery: per-monitor `daemon.lock` flock and start lock prevent
    duplicate monitors; `status` reports interrupted/stale state; `recover` /
    `resume` restart from persisted offsets without duplicate line counts and emit a
    recovery report and interruption gap; `stop` safely finalizes a stale monitor.
    Honest limitation: no verified push-wake channel into a closed Codex session and
    no system service/crontab installed; after host reboot run `monitor recover`
    (or `monitor recover --all`). Receive reports via `report --since-seq --wait`.
- Reliability fixes (v1.2.8):
  - Unified session identity resolution across events, session meta, calls, init/
    result, historical cwd recovery, show/resume: `session_id`/`sessionId` aliases
    accepted when consistent; both non-empty must agree; null/empty treated as absent
    legacy; non-string invalid; duplicate JSON identity keys rejected with physical
    line diagnostics; relative/NUL `original_cwd` rejected; wrong/contradictory meta
    fails closed without starting a Worker, using wrong cwd/add_dirs or overwriting
    metadata; contradictory call records are not used for cwd recovery or matching.
  - Order-independent call_id/init-inherited result association: all explicit and
    inherited candidate evidence for a call is collected before assignment; multiple
    ambiguous candidates (including duplicate init segments returning different
    results) force `uncertain`, preserve every candidate in `unassigned_results`,
    emit complete conflict diagnostics at result/init/call physical lines, and no
    tentative assignment overrides forced uncertainty. Added `association_source`
    (`explicit_call_id`, `init_call_id_inherited`, `legacy_inferred`, `unverified`)
    and `verified` fields on `call_results`/`unassigned_results`.
  - Physical-line diagnostics for multi-line meta identity fields, duplicate keys,
    invalid/unparseable meta (explicit `line unknown` when exact location cannot be
    determined), calls identity contradictions, and cross-file conflicts including
    related event/init/call physical lines.
  - First creation of an events file no longer leaves an empty file behind when
    `flock` fails (exclusive create + inode-checked cleanup; existing files remain
    untouched). `show` includes calls records referenced by event call_id even when
    their own session identity is wrong, so cross-file conflicts are surfaced.
- Tests: 94 offline tests (new: v1.2.8 meta alias/duplicate-key/multiline/relative
  diagnostics, calls alias/contradiction/cwd refusal, order-independent duplicate
  inherited call_id + source fields, new events flock no-empty-file, P2 cross-file
  diagnostics; monitor lifecycle/incremental offsets/long-poll/ask/pause/resume/
  update/stop, scientific preset scenarios (residual-decreasing energy anomaly,
  recovered NaN, sign-flux, coupling/local-extreme/warning), rotation/truncation/
  rollback/partial/fatal-continue, crash recovery/duplicate-start/no leftover daemon,
  validation/security/pid isolation/normal-end/abnormal-pid/stale-stop, parallel
  monitors/alert dedup/opt-in model analysis/budget and model failure isolation).
  All monitor tests use the offline fake CLI; no real model requests.

## v1.2.7 — 2026-12-24
- Stability fixes from v1.2.6 acceptance:
  - Unified session identity validation (`inspect_session_meta` / `require_valid_session_meta`):
    `sessions/<sid>.json` must be a regular valid UTF-8 JSON file whose internal
    `session_id` (if present) equals `<sid>` and whose `original_cwd` is valid.
    `resume` / `run --resume` reject contradictory/corrupt metadata with
    `AUDIT_ERROR` before using cwd/add_dirs, starting subprocesses, or rewriting
    metadata; `save_session_meta` refuses to overwrite invalid metadata; `show`
    hides invalid meta, emits `session_meta_invalid`, and marks result association
    uncertain.
  - Unified event/call/meta identity and `session_id`/`sessionId` alias checks across
    init, result, and calls records, with diagnostics pointing to the actual
    physical line in events.jsonl, calls.jsonl, or the meta file. Contradictory
    `session_id`, alias conflicts, missing/wrong call record identity, and
    call_id conflicts in a segment are rejected instead of silently matched.
  - Init-event call_id identity is now used for results lacking call_id in the same
    segment (no positional indexing); result/init call_id conflicts are diagnosed
    at both lines. Mixed new/old segments with contradictory init call_id positions
    no longer use positional legacy mapping.
  - Removed the single call/result no-init/no-meta fallback: historical events
    without call_id now require session meta `call_ids` matching the calls index,
    init boundaries matching call count, and complete `result_chars`/`is_error`/
    `ok`/cwd/session_id evidence; otherwise results stay `uncertain` and in
    `unassigned_results`. This resolves the README-vs-behavior contradiction and
    tightens the legacy single-pair test expectation from matched to uncertain.
  - Newline-style-aware JSONL append boundary handling for LF, CRLF, and pure CR:
    pure CR/CRLF terminated files no longer produce false truncated warnings and
    new records/event lines use the existing newline style. EventWriter now fails
    closed if the events file `flock(LOCK_EX)` fails (no boundary repair or write,
    `last_error` recorded) instead of silently ignoring lock errors.
- Tests: 82 offline tests (new: session meta identity contradiction + show/save
  refusal, init call_id inheritance with scrambled segments and conflicts, identity
  physical-line diagnostics + sessionId alias + call identity conflict, legacy
  minimum-evidence matrix, pure CR/CRLF append without false warnings, EventWriter
  flock failure fail-closed).

## v1.2.6 — 2026-12-24
- Stability fixes from v1.2.5 acceptance:
  - Legacy task/result alignment now requires session meta `call_ids` to match the
    calls index order exactly (index integrity), init-event boundaries to match the
    call count, and each pair to pass `result_chars`/`is_error`/`ok`/cwd/session_id
    validation; calls/events each missing a different call with equal remaining
    count, cwd and result length now stays `uncertain` with unassigned results
    preserved instead of being falsely `matched`.
  - Events with matching `call_id` but contradictory `session_id` are rejected
    (marked uncertain/unassigned and diagnosed); legacy init/result session_id
    mismatches likewise never match.
  - JSONL append boundary safety for `calls.jsonl` and events: under lock, a
    complete final record without trailing newline or a truncated/invalid final
    fragment is preserved, a newline separator is inserted, and the new record is
    appended as an independent line. Boundary repairs/truncated tails surface via
    stderr `audit warning`, `audit_ok=false`/`audit_error`, and calls `audit_warnings`.
  - Unicode hardening: JSONL lines are strictly UTF-8 decoded per physical line;
    invalid UTF-8 bytes and isolated surrogate escapes (`\ud800`/`\udc80`) are
    rejected with safe diagnostics (path/line/exception, no corrupt content echoed),
    other valid records remain readable, and stdout is strict valid UTF-8 JSON.
    Live model output containing isolated surrogates is sanitized to U+FFFD with an
    audit warning.
  - Non-UTF-8 `config.toml` is classified as `INVALID_CONFIG`; `doctor` reports
    config FAIL, probe `skipped: invalid config`, zero Claude CLI subprocesses and
    zero state side effects.
  - `result` events missing the `result` field or with explicit `null` (non-error)
    are treated as invalid results (`invalid_results` + diagnostics) instead of
    fabricating the string `"null"`; normal results and legal error events remain
    matched, with an explicit placeholder for error events without text.
  - `doctor` treats missing/non-directory `allowed_roots` as failed prerequisites:
    `allowed_roots FAIL`, `state_permissions` skipped with no state changes,
    `probe skipped: invalid allowed_roots` and no probe subprocess; missing config
    file still uses defaults and preserves normal behavior.
- Tests: 75 offline tests (new: legacy meta-integrity misalignment, newline/truncated
  append for calls/events incl. combined, invalid UTF-8/surrogate isolation + live
  surrogate output, result attribute missing/null/error semantics, session_id
  contradiction, event ordering/duplicates, invalid UTF-8 config, invalid
  allowed_roots doctor/state/missing-config behavior).

## v1.2.5 — 2026-12-24
- Stability fixes from v1.2.4 acceptance:
  - Unicode JSONL audit compatibility: all audit readers (`calls.jsonl`, events,
    historical cwd recovery, show/list) now iterate physical lines (LF/CRLF/CR) via a
    shared helper instead of `str.splitlines()`, so U+2028/U+2029/U+0085 inside task,
    caller, result, or path strings no longer split records or silently drop them.
  - Reliable call/result association: new event lines include a compatible
    `_claude_worker_call_id` field; `show` matches calls to results by call_id and keeps
    `results` plus new optional `call_results` / `unassigned_results` fields. Missing
    results are reported explicitly; damaged/truncated/partial/legacy records are only
    aligned when verifiable (init boundaries, result_chars, is_error, cwd), never
    unconditionally by array index; unassigned results are shown separately with an
    attribution-uncertain note.
  - Corrupt JSONL diagnostics: malformed/truncated/non-object lines are skipped while
    valid records remain readable; stderr `audit warning` and JSON `diagnostics` report
    file path, physical line number, and exception type without echoing raw line content;
    `list`/`show` stdout stays a single valid JSON document.
  - `doctor` no longer falls back to default config after an invalid config file:
    config FAIL / overall FAIL / exit 1, probe explicitly `skipped: invalid config`,
    no Claude CLI subprocess (including --version/--help/probe), and no state directory
    creation/chmod/writes; independent checks (Python, Skill format/consistency, Codex
    metadata) still run. Missing config file continues to use defaults and is reported
    as `not found; using defaults`.
- Tests: 67 offline tests (new: 6 audit Unicode/alignment/corruption/legacy tests and
  4 doctor invalid-config probe/state tests).

## v1.2.4 — 2026-12-23
- Stability fixes from v1.2.3 acceptance:
  - Shared side-effect-free state inspection (`inspect_state_layout` / `inspect_state_tree`):
    `--dry-run` validates `STATE_DIR`, required subdirs (`events`, `transcripts`, `sessions`,
    `locks`, `slots`) and fixed audit files (`calls.jsonl`, `calls.jsonl.1`) with the same
    `AUDIT_ERROR` semantics as normal execution (exit 2, `ok=false`, `is_error=true`,
    `dry_run=true` on dry-run). Missing dirs stay allowed for dry-run and are created/chmodded
    by normal runs; normal execution re-checks layout after creation.
  - Structured `severity`/`code`/`path`/`message` classification replaces substring matching on
    `"too open"`: permission-too-open findings are warnings only; symlinks/ownership/wrong file
    types are fatal and take precedence regardless of path names (spaces, Unicode, or literal
    `"too open"` in the path). `state.permission_problems` readable message list is preserved.
  - Config numeric validation rejects NaN/±Inf, exponent overflow (`1.0e999`), oversized
    integers and booleans in numeric fields across all numeric keys with line/key/reason
    (`INVALID_CONFIG`, exit 2) before worker/state/audit side effects. JSON output uses
    `allow_nan=False` plus non-finite sanitization (`null`) for payload/events/calls/doctor,
    so malformed model event values do not make audit records unreadable.
  - `doctor --timeout` reuses `_validate_cli_number` (finite and > 0) before any Claude CLI
    subprocess (`--version`/`--help`/probe); invalid values return `INVALID_ARGS` exit 2.
    `doctor --json` emits parseable error JSON with `error_code`/`error`; text mode prints a
    concise stderr message; `--no-probe` with invalid timeout is still validated; valid
    `--no-probe` does not trigger a model probe.
- Tests: 57 offline tests (new: `test_dry_run_rejects_invalid_state_subdirs`,
  `test_dry_run_permission_classification`, `test_config_numeric_overflow`,
  `test_doctor_invalid_timeout`).

## v1.2.3 — 2026-12-23
- Stability fixes from v1.2.2 acceptance:
  - Separate persisted session `add_dirs` from per-call effective `add_dirs`: a temporary
    `--cwd` equal to a saved add-dir no longer erases it from session metadata; effective
    dirs are deduped against the current cwd for CLI/payload/calls, persisted list is kept
    (restored when returning to the original cwd).
  - `--dry-run` validates STATE_DIR path type/owner/symlink and fatal permission problems
    (same AUDIT_ERROR semantics as a real run).
  - CLI numeric validation: `--timeout`/`--stall-timeout` must be finite and > 0,
    `--budget` finite and >= 0 (rejects negative/NaN/Infinity; keeps JSON standard-compliant).
  - Offline tests isolate auth env (simulated ANTHROPIC_AUTH_TOKEN) instead of depending
    on host env.
  - SKILL.md privacy wording adds `.env.*`; list default output compresses multiline caller.
- Tests: 53 offline tests (new: resume cwd equal saved add-dir, dry-run state regular file,
  non-finite/negative CLI values, auth env isolation, multiline caller).

## v1.2.2 — 2026-12-23
- From Codex end-to-end skill acceptance: SKILL.md gains host-sandbox guidance
  (Codex restricted sandbox ECONNREFUSED), delegation decision table + proactive
  delegation rule, output length tiers (brief/standard/deep), reusable task template,
  failure-handling table, parallel research workflow example; clarified resume cwd
  semantics (explicit --cwd is per-call and does not change original_cwd; explicit
  --add-dir persists; use new sessions for different cases); doc wording `.env`/`.env.*`.
- Wrapper: `--dry-run` preflight (no model request/audit/state creation),
  `--clear-add-dirs` (cannot combine with --add-dir), `show --text` prints add_dirs,
  `list` default compresses task summary to one line; payload adds `dry_run`.
- Tests: 48 offline tests (new: dry-run, clear-add-dirs, single-line list/show add_dirs).

## v1.2.1 后续更新（版本号未 bump）— 2026-12-23
- `--add-dir DIR`（可重复）：跨目录只读，realpath + allowed_roots 校验，去重/忽略 cwd；
  转发到 Claude CLI（命令行末尾以单次 `--add-dir dir1 dir2...` 传递）；
  写入 payload/calls.jsonl/sessions meta/HTML；resume 自动恢复并重新校验，显式覆盖；
  guard 仍拦截 deny_paths/deny_name_globs；REQUIRED_CLI_FLAGS 加入 `--add-dir`。
- 同步阻塞说明（SKILL/README：最坏 queue+total，宿主超时要留余量 / 后台轮询 / INTERRUPTED 排查）；
  Linux 子进程设置 `PR_SET_PDEATHSIG=SIGTERM`（非 Linux 优雅降级），wrapper 被 SIGKILL 后子进程退出。
- 工具执行期 stall 豁免：`tool_use.id` 进入 pending 集合，`tool_result` 后移除（缺 id 清空兜底），
  pending 非空不触发 STALL_TIMEOUT，仍受 total_timeout_s 约束。
- SKILL/README 文档补强：目录结构/权威来源/忽略项模板、背景与验收口径、大文件阅读纪律、
  歧义/证据边界、会话复用、Worker 能力边界、疑似凭据只报位置、`--caller` 审计说明。
- 验收补丁：`test_sigkill_parent_kills_child` 仅 Linux 运行；损坏的 session meta `add_dirs`
  （非 list）fail-closed 报 AUDIT_ERROR。离线测试：45 项。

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
