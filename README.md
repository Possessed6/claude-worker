# claude-worker

把无头的 [Claude Code](https://code.claude.com/docs/en/headless) 会话包装成命令行子 agent，让本机其他能跑 shell 的 agent（Claude Code、Codex、Gemini CLI、自写脚本等）把**只读分析任务**（读日志、翻代码、多文件排查、CFD 科研源码分析）外包给一个更便宜的模型（在 `~/.claude/settings.json` 里配置，例如 DeepSeek）。

附带一份符合 [Agent Skills](https://agentskills.io) 标准的全局 skill，Claude Code / Codex / Gemini 等能自动发现它。

当前版本：**v1.4.0**（2026-12-24：通用科研协作扩展、按需参考文件，以及持续监测/审计的 10 项可靠性修复；保留 v1.3.0 持续监测与 v1.2.8 身份/关联可靠性能力，见 [CHANGELOG](CHANGELOG.md)）。

## 1. 系统架构

```
调用方 Agent (Claude Code / Codex / 脚本)
        │  shell 执行  ~/.local/bin/claude-worker
        ▼
claude-worker（Python 3 标准库）
  ├─ 配置严格校验 / 会话元数据 / 会话锁 / 并发槽位 / 超时与信号处理
  ├─ 生成进程级 --settings：permissions.deny（敏感路径）+ PreToolUse hook
  └─ 调用 claude -p --output-format stream-json（子进程）
        └─ 模型/凭据来自 Claude Code 自己的 ~/.claude/settings.json
        │
        ▼  stdout JSON（result / session_id / call_id / transcript / usage …）
调用方 Agent

持续监测（可选，独立于单次 run/resume）：
调用方 ── monitor start ──▶ 后台 monitor daemon（新会话/独立进程，只读确定性解析）
                               ├─ 增量读取指定日志（字节偏移/inode/partial line）
                               ├─ 状态、证据、报告、outbox、inbox 持久化在 monitors/<id>/
                               └─ 可选 --model-analysis 才调用只读 Worker（默认关闭）
调用方 ◀─ monitor report --since-seq --wait / monitor ask --wait ── 本地文件通信
```

- 只读档硬限制工具集为 `Glob`、`Grep`、`Read`（没有 `Bash`/`Edit`/`Write`/`WebFetch`/`Agent`）。
- 敏感路径由两层防护：Claude Code 官方 `permissions.deny` 的 `Read(...)` 规则 + `PreToolUse` hook（`claude-worker __guard`，校验实际工具输入路径，符号链接解析后判断）。
- 每次调用都会记录审计：`calls.jsonl` 索引、`events/<session>.jsonl` 原始事件流、`transcripts/<时间>-<call_id>-<session>.html` 中文可读转录。
- 默认不持久化/不展示模型内部推理（`log_thinking = false`），并对常见凭据格式做脱敏（不能保证绝对安全，见 [PRIVACY.md](PRIVACY.md)）。

## 2. 文件布局

安装后：

```
~/.local/bin/claude-worker            封装脚本（可执行）
~/.local/bin/claude-worker-sync       可选：GitHub 自动同步脚本
~/.config/claude-worker/config.toml   配置（600；从 config.example.toml 复制）
~/.config/claude-worker/sync.env      可选：本地代理等环境变量（不进 git）
~/.agents/skills/claude-worker/SKILL.md          Codex / Gemini 等读取（独立副本）
~/.agents/skills/claude-worker/references/       按需参考文件（research-workflows.md、cfd-monitoring.md）
~/.agents/skills/claude-worker/agents/openai.yaml  Codex 界面元数据（可选）
~/.claude/skills/claude-worker/SKILL.md          Claude Code 读取（独立副本）
~/.claude/skills/claude-worker/references/       按需参考文件（与上侧保持相同副本）
~/.config/claude-worker/README.md / PRIVACY.md   部署文档副本
examples/codex-AGENTS.md              仓库内参考：Codex 全局 ~/.codex/AGENTS.md 示例
~/.local/state/claude-worker/          状态与审计（目录 700、文件 600）
  ├─ calls.jsonl                       调用索引（8 MiB 轮转）
  ├─ events/<session_id>.jsonl         原始 stream-json 事件流（单会话 50 MiB 封顶）
  ├─ transcripts/<时间>-<call_id>-<sid>.html  中文可读转录（单文件 4 MiB 封顶）
  ├─ sessions/<session_id>.json        会话元数据（原始工作目录等）
  ├─ locks/                            会话锁 / 写者锁
  ├─ slots/                            并发槽位
  └─ monitors/<monitor_id>/            持续监测状态（所有文件 600、目录 700）
       ├─ state.json / spec.json       持久状态、配置、偏移/部分行、指标、异常、停止条件
       ├─ events.jsonl / outbox.jsonl  追加式证据事件、报告/告警/追问回复 outbox
       ├─ reports/r-000001.{json,txt}  全量证据报告与简报（分层获取）
       ├─ inbox/ replies/ acks/        追问/控制请求、回复与确认
       ├─ daemon.lock / daemon.log     单实例锁与后台日志
       └─ reports/                    完整证据保留；可回溯到原始日志路径:行号/字节偏移
```

两份 `SKILL.md` 及两侧 `references/` 参考文件采用“独立副本 + 安装脚本同步”方案（方案 B）：由 `./install.sh` 从仓库正本覆盖安装，`doctor` 检查两份 Skill 内容及参考文件是否齐全、一致且被 SKILL.md 引用。安装脚本同时把 README.md/PRIVACY.md 复制到 `~/.config/claude-worker/`（不覆盖已有 config.toml）。

## 3. 快速开始

```bash
git clone https://github.com/Possessed6/claude-worker.git
cd claude-worker
./install.sh          # 安装脚本软链、复制两份 SKILL.md、references/、openai.yaml 与部署文档，生成 config.toml
# 编辑 ~/.config/claude-worker/config.toml 的 allowed_roots（默认只有 ~）
claude-worker doctor  # 自检（含一次最小真实探针）
```

环境要求：Linux/macOS、Python ≥ 3.10；本机已安装可用的 Claude Code CLI（`claude` 在 PATH，或自动探测 VS Code 扩展内置二进制，或配置 `binary = "/abs/path/claude"`）；Claude Code 自身已配置好模型/网关/凭据；不需要任何新的 pip/npm 依赖。

## 4. 常用命令

```bash
# 新任务（默认只读）
claude-worker run --cwd /path/to/project --caller my-agent "任务描述"

# 用 session_id 续聊（默认恢复该会话原始工作目录）
claude-worker resume <session_id> "追问"

# 查看历史（不触发模型调用）
claude-worker show <session_id> --text
claude-worker show <session_id> --json
claude-worker show <session_id> --paths
claude-worker list --limit 20
claude-worker list --json --caller agent-test --status failed
claude-worker list --full

# 自检
claude-worker doctor                      # 在线端到端自检（合法配置下含一次最小真实模型探针）
claude-worker doctor --no-probe           # 离线自检，不发起模型请求
claude-worker doctor --json

# 持续监测（默认确定性解析，不发起模型请求；详见第 9 节）
claude-worker monitor start --id case1 --cwd /path/to/case --log /path/to/case/log \
  --interval-s 120 --report-interval-s 900 --duration-s 86400
claude-worker monitor status case1 --json
claude-worker monitor report case1 --json
claude-worker monitor report case1 --since-seq 0 --wait 300 --json
claude-worker monitor ask case1 "当前残差和能量守恒指标如何？" --wait 30 --json
claude-worker monitor stop case1 --wait 5 --json
```

`run` / `resume` 选项：`--cwd DIR`、`--add-dir DIR`（可重复）、`--clear-add-dirs`、`--dry-run`、`--caller LABEL`、`--timeout S`、`--stall-timeout S`、`--model NAME`、`--effort LEVEL`、`--budget USD`、`--task-file FILE`（任务写 `-` 从 stdin 读）、`--resume SESSION_ID`（run 用）。`--write` 仅在配置 `allow_write = true` 时可用，默认拒绝。

- `--add-dir DIR`：让 Worker 额外读取另一个目录（推荐：`--cwd` 设为算例或项目目录，再用 `--add-dir` 补充关联源码目录，不要把 `--cwd` 设成过宽的祖先目录）。每个目录都用 realpath 校验：不存在/不是目录报 `INVALID_CWD`（exit 2，不启动子进程），不在 `allowed_roots` 内报 `CWD_NOT_ALLOWED`（exit 2，不启动子进程）；与 `cwd` 相同或重复的目录去重后忽略。敏感路径 `deny_paths`/`deny_name_globs` 仍然生效。`calls.jsonl`、`sessions/<sid>.json` 和返回 JSON 的 `add_dirs` 字段都会记录它；`resume` 不传 `--add-dir` 时从会话元数据恢复并重新校验，显式传入则以新值为准并更新记录。
- `--clear-add-dirs`：`resume` 时清除继承的 `add_dirs`（不能与 `--add-dir` 同时使用）。
- `--dry-run`：只做参数/目录/配置/权限/二进制等预检并输出计划（`dry_run: true`、`would_run`、`state`），不启动 Worker、不发起模型请求、不写审计记录、不创建状态目录。状态预检与正常执行共享规则：检查 `STATE_DIR` 与必要子目录（`events`/`transcripts`/`sessions`/`locks`/`slots`）以及固定审计文件（`calls.jsonl`、`calls.jsonl.1`）的结构、属主与类型；缺失目录允许（dry-run 不创建，正常执行创建并收紧为 700），仅权限过宽作为 warning 列入 `state.permission_problems` 并允许通过，普通文件占位/符号链接/非本人所有等结构性问题是致命 `AUDIT_ERROR`。
- **JSONL 审计与 Unicode 兼容**：`calls.jsonl` 与 `events/<sid>.jsonl` 按物理行（LF/CRLF/CR）读取，不使用会拆分 U+2028、U+2029、U+0085 等 Unicode 行分隔符的 `splitlines()`；每行严格按 UTF-8 解码，非法 UTF-8 字节和孤立代理码（如 `\ud800`、`\udc80`）会被判为损坏记录并给出诊断，不会被替换字符静默接受；任务、caller、结果、路径中的合法 Unicode、中文、Emoji、反斜杠转义、换行/制表符完整保留，历史文件无需迁移或重写。模型实时输出中的孤立代理码会被替换为 U+FFFD 并记录 `audit warning`，stdout 始终输出严格合法的 UTF-8 JSON。
- **JSONL 追加边界安全**：`calls.jsonl` 与 events 在持锁追加前检查末尾换行；若已有文件末尾缺少换行，会先补一个与已有风格一致的分隔符（LF、CRLF 或纯 CR）再追加新记录，历史合法记录不丢失；若末尾是截断/非法残片，则保留残片原字节作为独立行并在其后再追加，新记录独立可读；纯 CR/CRLF 合法结尾不会被误报为截断。任何边界修复或截断残片都会通过 stderr `audit warning`、返回 JSON 的 `audit_ok:false` / `audit_error` 及 `calls.jsonl` 的 `audit_warnings` 明确报告，不再静默返回 `audit_ok=true`。events 文件锁获取失败时会中止边界检查/修复并记录 `events writer error`，不会在未持锁情况下继续修改文件；首次创建 events 文件使用独占创建，若随后的 `flock` 失败会清理刚创建的空文件，不留下空 events 文件，已有文件保持字节不变。
- **`show` 的任务-结果关联与统一身份校验**：当前会话、session meta、calls 记录、init 事件、result 事件统一校验 `session_id`（含 `sessionId` 别名，二者同时出现且矛盾则拒绝）和 call_id 矛盾。事件 `_claude_worker_call_id` 优先按 result 自身 call_id 匹配；若 init 事件带 call_id 而 result 缺少 call_id，则继承同一事件段 init 的 call_id（不按数组位置猜测）；init 与 result 的 call_id 矛盾、同一调用重复结果、event/call session_id 矛盾均拒绝关联并标为不确定，诊断指向对应物理行（events 行、calls.jsonl 行或 meta 文件）。历史 events 完全缺少 call_id 时，最低可靠证据为：session meta 存在且 `call_ids` 与 calls 索引顺序完全一致、init 事件边界数与调用数一致、每条结果同时具备匹配的 `result_chars`/`is_error`/`ok`/cwd，且 init/result/call 的 `session_id` 一致；任一字段缺失或不匹配、仅有单调用单结果但无 init 边界或无 meta.call_ids，均返回 `uncertain` 并保留 `unassigned_results`，不按数量/长度/cwd/session_id 猜测配对。`result` 事件缺少 `result` 属性或显式 `null`（非错误事件）仍视为无效结果（不伪造字符串 `"null"`），正常字符串结果和合法错误事件（`is_error:true`，无文本时显示错误事件占位）区分处理，并记录在 `invalid_results` / `diagnostics`。`show --json` 保留 `session_id`、`meta`、`calls`、`transcripts`、`events`、`results` 原有字段，并增加 `call_results`、`unassigned_results`、可选 `invalid_results` 及（有诊断时）`diagnostics`；`call_results`/`unassigned_results` 带 `association_source`（`explicit_call_id` / `init_call_id_inherited` / `legacy_inferred` / `unverified`）和 `verified` 字段，区分显式 call_id、init 继承、历史证据推定及无法验证；`show --text` 单独展示未归属结果并注明归属不确定。同一调用无论显式 call_id 还是 init 继承，都先收集全部候选证据再决定归属；存在多个无法唯一确定候选结果（包括两个 init 段各自带同一 call_id 但结果缺少独立 call_id、或显式/继承结果冲突）时强制 `uncertain`，所有冲突结果保留在 `unassigned_results`，并在结果/init/calls 物理行给出完整冲突诊断；`forced_uncertain` 不会被已有 tentative assignment 覆盖，归属不依赖事件出现顺序。
- **会话元数据与身份策略**：统一解析 `session_id`/`sessionId` 合法别名：两者同时非空必须一致；`null`/空串按历史缺失处理；非字符串为损坏；重复 JSON 身份键（`session_id`/`sessionId`/`call_id` 重复）拒绝并给出物理行。`sessions/<sid>.json` 必须为普通文件、有效 UTF-8 JSON，身份字段若存在必须等于请求的 `<sid>`，`original_cwd` 必须是绝对路径（拒绝相对路径/NUL）；`calls.jsonl` 中身份矛盾记录不参与 `show` 匹配，也不用于历史 cwd 恢复。身份矛盾/损坏/symlink/重复键元数据在 `resume`/`run --resume` 时明确返回 `AUDIT_ERROR`（退出码 2），不启动子进程、不使用其中的错误 cwd/add_dirs、不创建/重写元数据；`save_session_meta` 拒绝覆盖矛盾/无效元数据；`show` 不展示矛盾元数据，报告 `session_meta_invalid` 诊断（多行 JSON 定位到实际字段物理行；无法确定行号时明确写 `line unknown`，不伪造第 1 行）并将结果关联标为不确定；跨文件身份冲突诊断包含相关 events/init/calls 物理行。
- **损坏 JSONL 诊断**：损坏、截断、非法 UTF-8、孤立代理码或非对象记录会被单独跳过，其他合法记录继续可用；stderr 输出 `audit warning`，JSON 模式额外在 `diagnostics` 字段给出文件路径、物理行号和异常类型，不回显损坏行内容；`list`/`show` 的 stdout 仍保持单个合法 UTF-8 JSON。
- **`doctor` 行为**：合法配置下不带 `--no-probe` 时包含一次最小真实模型探针；`--no-probe` 只执行离线检查，不发起模型请求。配置存在但解析/校验失败（包括非 UTF-8 配置文件）时：`config` 为 `FAIL`、`overall=FAIL`、退出码 1，`probe` 显示 `skipped: invalid config`，不执行任何 Claude CLI 子进程（含 `--version`/`--help`/探针），也不创建、修改或收紧状态目录；Python、Skill 格式/一致性、两侧参考文件一致性与引用、Codex 元数据等独立检查仍会执行。`allowed_roots` 中任一路径不存在或不是目录（普通文件/失效路径）时：`allowed_roots` 为 `FAIL`、`overall=FAIL`，`state_permissions` 跳过（无状态写入），`probe` 显示 `skipped: invalid allowed_roots`，不启动任何探针（离线 `--version`/`--help` 检查仍可执行）。配置文件不存在时按内置默认配置继续（`config` 检查注明 `not found; using defaults`，默认根 `~` 存在时正常执行探针）。
- **同步阻塞与宿主命令超时**：`run`/`resume` 是同步阻塞调用，最坏耗时约为 `queue_timeout_s + total_timeout_s`（默认 300 + 900 = 1200 s）。调用方必须把宿主命令超时设得比 `--timeout` 更大并留出排队余量：例如 `--timeout 600` 时宿主超时至少设为 900000 ms（15 分钟）；或者改为后台执行后定时用 `show`/`list` 轮询。被宿主超时杀掉的调用会在审计里留下 `INTERRUPTED` 记录，可用 `show` / `list --status failed` 排查。

返回 JSON（成功与失败结构一致，缺失值为 `null`）：

```json
{
  "ok": true, "is_error": false, "result": "最终汇报全文……",
  "error": null, "error_code": null,
  "session_id": "5b3f2c1a-...", "call_id": "a1b2c3d4e5f60708",
  "cwd": "/abs/dir", "original_cwd": "/abs/dir", "add_dirs": [],
  "resumed": false, "resume_of": null,
  "model": "deepseek-flash[1m]",
  "duration_s": 4.31, "queue_duration_s": 0.0,
  "usage": {"input_tokens": 9887, "output_tokens": 182},
  "total_cost_usd": 0.038, "estimated_cost_usd": 0.038,
  "num_turns": 4,
  "transcript": "/home/USER/.local/state/claude-worker/transcripts/…html",
  "events": "/home/USER/.local/state/claude-worker/events/<sid>.jsonl",
  "timeout": null, "exit_code": 0,
  "audit_ok": true, "audit_error": null,
  "dry_run": false
}
```

- 退出码：`0` 成功；`1` 运行失败（超时 / 模型错误 / 结果缺失 / session 不一致 / 被信号中断）；`2` 预检失败（参数、配置、目录护栏、写保护、锁/排队、二进制缺失等）；`3` 内部错误。
- `total_cost_usd` / `estimated_cost_usd` 是 Claude Code 客户端按 Anthropic 计价做的**估算**，走第三方网关（如 DeepSeek）时不是实际账单金额。
- `--dry-run` 在相同字段基础上返回 `dry_run: true`、`would_run`（binary/cwd/add_dirs/readonly/resumed/超时/预算等计划）与 `state`（状态目录存在性与权限问题列表），不触发模型；状态目录结构/必要子目录/固定审计文件异常与正常执行一样返回 `AUDIT_ERROR`（exit 2）。

## 5. 配置字段及默认值

`~/.config/claude-worker/config.toml`（严格校验：未知键、重复键、类型错误、非法范围都会报错并指出行号；非 UTF-8 配置文件归入 `INVALID_CONFIG`；布尔值必须是未加引号的 `true`/`false`，`allow_write = "false"` 会被拒绝而不是误开写入；数值字段必须是有限数值，`NaN`/`±Inf`/指数溢出（如 `1.0e999`）/过大的整数会被 `INVALID_CONFIG` 拒绝；`doctor --timeout` 等 CLI 数值参数也要求有限且满足范围，非法返回 `INVALID_ARGS`）。配置文件不存在时使用内置默认值；文件存在但无效时 `doctor` 报 `config FAIL` 并跳过模型探针与所有依赖配置的检查：

| 键 | 默认 | 说明 |
|---|---|---|
| `max_concurrent` | `4` | 最大并发 Worker 数；`0` = 不限；有槽位竞争式排队（非严格 FIFO） |
| `queue_timeout_s` | `300` | 等待并发槽位的超时 |
| `allowed_roots` | `["~"]` | 允许作为 `--cwd` 的根目录（realpath 前缀校验；必须是已存在的目录，不存在或为普通文件时 `doctor` 报 `allowed_roots FAIL` 并跳过探针与状态修改） |
| `total_timeout_s` | `900` | 单次调用总超时（monotonic clock） |
| `stall_timeout_s` | `180` | 无“实质进展”事件的停滞超时（心跳不算进展） |
| `allow_write` | `false` | 是否允许 `--write` 可写档（仅文件编辑工具，无 Bash） |
| `max_depth` | `3` | 嵌套深度上限（环境变量 `CLAUDE_WORKER_DEPTH`） |
| `binary` | `""` | 空 = 自动探测（VS Code 扩展二进制 / PATH claude）；或绝对路径 |
| `default_model` / `default_effort` | `""` | 空 = 跟随 `settings.json`；effort 可选 low/medium/high/xhigh/max |
| `default_budget_usd` | `0` | >0 时作为默认 `--max-budget-usd` |
| `deny_paths` | 见示例 | 敏感路径黑名单（绝对路径或 `~/...`），默认含 SSH/云凭据/浏览器凭据/`~/.claude`/`sync.env` 等 |
| `extra_deny_paths` | `[]` | 追加的敏感路径 |
| `deny_name_globs` | 见示例 | 敏感文件名模式（`.env`、`.env.*`、`*.pem`、`*.key`、`id_rsa*` 等） |
| `log_thinking` | `false` | 是否记录/显示模型内部推理内容（默认不记录不展示） |
| `events_total_cap_mb` | `1024` | `events/` 目录总量封顶 |
| `transcripts_total_cap_mb` | `256` | `transcripts/` 目录总量封顶 |
| `calls_index_cap_mb` | `8` | `calls.jsonl` 轮转阈值 |
| `session_events_cap_mb` | `50` | 单会话事件文件封顶（到顶写截断标记） |
| `transcript_max_mb` | `4` | 单份 HTML 封顶 |
| `event_str_max_chars` / `event_line_max_kb` | `16384` / `64` | 事件日志截断阈值 |
| `transcript_tool_result_max_kb` | `32` | HTML 里单条工具结果截断阈值 |

## 6. 正常只读调用示例

```bash
claude-worker run --cwd /mnt/sdb/mhr23/hy2foam_transpiration --caller codex --timeout 600 \
  "只读分析 hyStrath 求解器中某变量的定义与调用链，输出结论摘要、关键证据（文件路径:行号）、不确定之处。不要修改任何文件。"

# 跨目录只读：--cwd 只设算例/项目目录，用 --add-dir 补充另一个源码目录，不要用过宽的祖先目录当 --cwd
claude-worker run --cwd /mnt/sdb/mhr23/hy2foam_transpiration/mhr_cases/4.2Ma_cone_VOF \
  --add-dir /mnt/sdb/mhr23/hy2foam_transpiration/hystrath-v1706 \
  --caller codex --timeout 600 \
  "只读对比算例配置与 hyStrath 求解器源码中的对应设置，输出文件路径:行号证据与差异。"
```

任务说明里要写清**目录结构和范围**（几行即可，不要贴完整递归目录树）：`--cwd` / `--add-dir` 各自的角色与关键子目录、唯一权威路径、需要忽略的副本/编译产物/其他算例。例如：`--cwd` 是本任务算例（`0/`、`constant/`、`system/`）；`--add-dir` 是求解器源码（只看 `src/` 与 `applications/solvers/hy2Foam/`，`platforms/` 编译产物不看）；权威来源为某路径；存在同名旧副本/归档时列出并忽略；只允许在以上目录内查询。若主 Agent 自己不确定结构，先自己做一次廉价只读查看（`ls` / `find -maxdepth 2` / 小范围 Glob）再派任务；并要求 Worker 报告实际使用的路径、发现与说明不符或存在多个候选时明确指出。续聊切换算例/目录时要显式传 `--cwd` / `--add-dir`。

任务说明还应写清：要回答的问题与交付/验收口径、项目术语与已知约束、具体锚点（文件/符号/日志关键词或时间范围）、歧义时报告缺口和假设而不扩大搜索或猜测。大文件先 `Grep` 定位再读局部；同一主题用 `resume` 复用上下文，不同主题/算例开新会话。Worker 不能再派 Worker，也不能运行/编译/联网。完整可复用的任务模板、科研质量与权限分级、独立判断/事实-推断-假设-未知规则、各工作流检查表见 `SKILL.md` 与 `references/research-workflows.md`；不设统一报告长度或固定人数。

## 7. 续聊

```bash
claude-worker resume <session_id> "刚才那个函数在哪个文件第几行？"
# 或
claude-worker run --resume <session_id> --cwd /abs/dir "追问"
```

- 续聊默认恢复会话原始工作目录 `original_cwd`（来自 `sessions/<sid>.json`；历史会话依次回退到 events 的 init 事件 cwd、calls 索引），不会静默使用调用方当前目录；无法确定时要求显式 `--cwd`。
- 显式 `--cwd` 只对本次调用生效：会重新校验 `allowed_roots`，但**不改变** `original_cwd`；下次不传 `--cwd` 的续聊仍回到会话最初目录。
- `add_dirs` 同样从 `sessions/<sid>.json` 恢复并重新做存在性与 `allowed_roots` 校验（恢复的目录越界报 `CWD_NOT_ALLOWED`、缺失报 `INVALID_CWD`，且不启动子进程）；显式 `--add-dir` 以新值为准并**持久化更新**会话元数据；`--clear-add-dirs` 可清除继承的附加目录（不能与 `--add-dir` 同用）。
- 切换独立算例/目录时优先**新建会话**（避免历史上下文与新目录混用）；`resume` 会继承历史 `add_dirs`，只切 `--cwd` 不会清掉它们。若临时 `--cwd` 恰好等于历史 `add_dirs` 中的某个目录：本次实际传给 CLI 的 `add_dirs` 会临时去重去掉它（payload/calls 的有效 `add_dirs` 为空/不含该项），但 session meta 中的持久化 `add_dirs` 保留，下次回到原 cwd 续聊会恢复。
- 同一 `session_id` 同时只能有一个 `resume`；底层返回的 session_id 与请求不一致会报 `SESSION_ID_MISMATCH`。

## 8. 并发调用

- 默认最多 4 个并发 Worker，超出在共享槽位池竞争等待（不是严格 FIFO）；`max_concurrent = 0` 取消上限。
- 不同独立会话可并行；同会话续聊互斥；并发写入 `calls.jsonl` 有文件锁与原子追加；清理策略不会删除正在运行的会话数据。
- `doctor` 可确认当前并发配置；`list --json` 可查每次 `call_id`、耗时、排队时间。

## 8.1 通用科研协作（v1.4.0）

`claude-worker` 不只面向 CFD：默认只读 Worker 可用于本地文献比较、理论推导、量纲检查、科研代码静态审查、数据质量审查、实验设计、论文审稿、竞争性假设、项目整理及持续监测（CFD/OpenFOAM/hy2Foam 只是领域示例）。命令仍复用 `run` / `resume` / `show` / `list` / `monitor`：

- 任务说明可以鼓励独立调查、推导、批判性复核、反例/遗漏变量/可检验预测；独立复核任务可不提供主 Agent 的倾向。纯理论/量纲任务免填无关目录结构模板，但 CLI 仍须使用 `allowed_roots` 内的合法 `--cwd` 并注明无需检查该目录。
- 详细工作流模板（每种任务应要求的证据、检查项与输出结构）在按需加载的 `references/research-workflows.md`；监测专项细节在 `references/cfd-monitoring.md`。参考文件随安装部署到两侧 Skill 目录，`doctor` 校验一致性。
- 科研质量与权限分级（低影响抽查样本；中影响检查关键来源/异常/反例/未覆盖；高影响直接检查原始材料并独立验证决定性步骤；极高影响全面复核）写在 `SKILL.md`；最终科研判断由主 Agent/Codex 综合证据完成，多个模型一致不替代验证。报告必须区分事实、推断、假设与未知，按源码版本:行号、论文页码/章节/公式、数据字段/样本/单位定位证据；严禁伪造引用、数据、执行结果或覆盖范围。
- 不设委派比例、固定 Worker 人数、统一报告长度或节省指标；不把开发验收限制写成所有科研工作的永久限制。默认只读与最小权限保持不变：写作草稿可在回答中交付；新增文件写入、联网检索、隔离计算权限当前不在生产启用，只能由主 Agent 另行提出方案等待授权。能力说明区分已实现、需宿主配合（如主动唤醒 Codex/外部通知/系统服务）和尚未验证（真实模型科研推理质量等）。
- 本节及 `SKILL.md` 的通用工作流只验证 CLI 编排、证据传递与报告契约（离线 fake CLI）；fake CLI 不能证明真实模型的科研推理、数学推导或审稿质量，真实质量需用户授权下在线评估。

## 9. 持续仿真监测（monitor，v1.4.0）

`monitor` 是独立于普通 `run/resume` 的只读持续监测模式：默认只做确定性日志解析，不调用模型；监测进程以新会话后台运行，不依赖调用方进程存活。所有监测状态写入 `~/.local/state/claude-worker/monitors/<id>/`（700/600），不修改生产配置、crontab、已有 `calls/events` 审计状态，也不会修改/启动/停止/终止求解器或算例。

### 9.1 命令族

```bash
# 启动（默认检查间隔 120 s、正常汇报间隔 900 s、控制轮询 1 s；可显式指定停止条件）
claude-worker monitor start --id case1 --cwd /path/to/case \
  --log /path/to/case/log.hy2Foam \
  --interval-s 120 --report-interval-s 900 --duration-s 86400 \
  --max-checks 720 --pid 12345 --rules /path/to/monitor_rules.json

# 日志/规则/算例目录都必须位于 allowed_roots 内并受 deny_paths/deny_name_globs 保护；
# 默认 --model-analysis 关闭，默认不发起任何模型请求。

claude-worker monitor status case1 --json
claude-worker monitor list --json
claude-worker monitor report case1 --json              # 当前简报（默认 brief）
claude-worker monitor report case1 --full --json       # 完整异常/覆盖/证据索引
claude-worker monitor report case1 --since-seq 3 --wait 300 --json  # 增量/长轮询接收

# 运行中追问/调整/暂停/恢复/停止
claude-worker monitor ask case1 "能量守恒和界面热流目前有无异常？" --wait 30 --json
claude-worker monitor ask case1 "分析当前异常" --analyze --wait 60 --json  # 仅 --model-analysis 开启时调用 Worker
claude-worker monitor update case1 --interval-s 60 --report-interval-s 1800 \
  --add-log /path/to/case/postProcessing/extra.dat
claude-worker monitor pause case1 --json
claude-worker monitor resume case1 --json
claude-worker monitor stop case1 --wait 5 --json
# 宿主/后台进程异常退出后恢复（从持久 offset/partial line 继续，不重复计数，写恢复报告）
claude-worker monitor recover case1 --json
claude-worker monitor recover --all --json
```

- 默认间隔：检查间隔 `120 s`（1–5 分钟建议区间内），正常阶段汇报间隔 `900 s`（15–30 分钟建议区间内），控制轮询 `1 s`。停止条件明确记录在 `spec.json`/报告 `stop_conditions`：`--duration-s`、`--max-checks`、`--end-pattern`（默认 OpenFOAM  `^\s*End\s*$`，可重复覆盖）、`--pid`（只读 `/proc/<pid>/stat` 检查，绝不发信号）、`--stop-on-status`、`--stop-on-fatal`、手动 `stop`。`--max-model-requests`/`--budget` 限制可选模型分析，不限制确定性监测。
- `start` 是幂等的单实例：同一 id 已存在（运行中、暂停、中断或已结束）会返回 `MONITOR_EXISTS`，不会启动第二个 daemon；daemon 持有 `daemon.lock` flock。`start/update/resume/recover` 与运行中的 daemon 都会按**当前**配置重新校验 cwd、日志与规则授权；配置收紧/新增 deny 后立即停止读取未授权路径并写 `authorization_denied`/拒绝原因，恢复授权后写 `authorization_restored` 并从保存 offset 继续；被禁止的 cwd 会被拒绝。`stop` 只向已验证 cmdline 属于该 monitor 的 daemon 发控制请求（`--force` 也只发 SIGTERM，绝不碰仿真 pid）；停止后写最终报告并释放锁。
- `pause` 暂停读取但 daemon 继续存活并可响应 `ask/update/resume/stop`（暂停期间授权撤销或规则失效会刷新派生状态，status/list/report 不报旧 normal）；`resume` 从保存的字节偏移继续，暂停期间新写入日志会尽量补齐并写 `coverage.gaps`。若旧日志被 rename 轮转，监测器会按 dev/inode 在源目录中定位旧文件并尽量读完其完整行与无换行尾行（连续轮转也尝试）；旧文件被移出/删除/不可读时明确记录 `rotated_tail_unavailable`/`rotated_tail_incomplete`、覆盖可信度降级与 `unknown` 严重度，**不提供绝对无丢失保证**。`update` 可在线修改间隔、停止条件、增加/移除日志、规则、pid 等并写 `update_applied` 事件。
- `recover`/`resume` 用于 daemon 被 kill、宿主关闭/重启后的恢复：状态和 offset/partial 已持久化，恢复后从上次位置继续（不会重复统计已读行），并写 `monitor_interrupted` gap 与 recovery 报告。**未安装 systemd/cron 自动拉起**（不修改用户 crontab）；宿主重启后需在下次 Codex/Claude 开始时执行 `monitor list` 查看 interrupted，再 `monitor recover --all`。

### 9.2 主动汇报、双向通信与能力边界（务必如实理解）

- **已实现**：独立 daemon 持续运行并主动生成报告/告警/最终报告（写入 `reports/` 和 `outbox.jsonl`）；重要异常/恢复/状态变化/正常结束/异常退出会立即生成报告条目，不等待 Codex 查询；调度报告按 `--report-interval-s` 自动生成；正常无变化重复异常不会重复告警（同 key 聚合计数并保留首末证据）。`monitor ask` 写入 `inbox/`，daemon 在控制轮询内回复 `replies/`/outbox，随后继续监测；暂停期间也可回答状态类追问。默认回复是确定性状态/证据检索，只有显式 `--model-analysis` 才可能调用只读 Worker 做分析。报告分层：日常简报（默认 report）、异常证据索引、`--full` 完整证据；原始证据保留路径/物理行/字节偏移/数值/单位/方向/首末时间/极值/持续时间/恢复状态。
- **接收方式（本地低开销替代）**：`monitor report <id> --since-seq N --wait S --json` 是阻塞式长轮询（outbox 有新条目立即返回，否则最多等 S 秒），Codex 在每轮结束或需要时调用；也可在宿主后台运行该命令并在返回时处理。它**不是主动唤醒 Codex**：本机没有验证到 Codex 宿主的 push/wake API（`codex` 不在 PATH，不发起未授权模型请求），且未部署任何外部通知服务。`monitor` 只写本地文件，不向外部服务发送科研数据/日志/通知。若要接近实时，需要宿主自身提供唤醒/监控能力并由用户授权集成；当前最可靠低开销方案是 daemon 独立运行 + `report --since-seq --wait` 长轮询 + 每轮开始 `monitor list/status` 检查 interrupted。
- **原生能力调研对照（离线实测/边界）**：本机 Claude Code 2.1.353 的 `--help`/`--version` 离线确认存在 `--bg/--background`、`agents/attach/logs/stop/rm`、`--input-format stream-json`（实时流式输入）、`--resume`、`--max-budget-usd`、`--permission-prompts none`、`--tools` 等；当前 Claude Code 宿主环境提供 `/loop` skill 与 Monitor 工具，但它们属于当前交互宿主，不能由独立 `claude-worker` + Codex 直接调用，也不能假设 DeepSeek 后端/Codex 宿主的在线端到端通知可用（本轮未发起真实模型请求，相关在线行为待用户授权后验证）。因此 `monitor` 采用 stdlib 独立 daemon + 文件 outbox/inbox 的 host-agnostic 方案，不依赖特定宿主的 `/loop`/Monitor/定时任务。
- **恢复边界**：Codex 会话关闭或 CLI 退出不影响 detached daemon；daemon/宿主崩溃后状态保留，恢复需要 `monitor recover`（或 `resume`）；宿主重启不会自动恢复 daemon（无系统服务改动），且无法观测没有 `--pid` 时求解器进程异常退出，只能根据日志 fatal/error 与 End 标记判断，报告会写明这些限制。
- **安全边界**：monitor 只读指定日志与规则文件，路径必须在 `allowed_roots` 内且经过 deny 路径/文件名 guard；不开放 Bash/网络/文件修改；`--model-analysis` 默认关闭，仅调用现有只读 Worker（无 Bash/Edit/Write/WebFetch），并把摘要/证据片段发给 Claude Code 配置的外部模型（启用前评估数据外发风险）；不会自动修改求解器/参数/停止/重启。真实模型请求数、耗时、usage（输入/输出 token）、客户端估算费用记入监测报告；**Worker token 用量不等于 Codex token 节省，报告不声称节省百分比**。

### 9.3 科研监测内容与规则

内置解析（无普适科研阈值，只识别日志事实/文本异常）：

- 进度：`Time =`（物理时间/稳态迭代时间；单位未在日志声明时标 null）、`Iteration/Coupling` 数字段、`deltaT`、`Courant Number mean/max`、`ExecutionTime`、日志更新时刻/mtime、累计/最近处理行数、增长速度、无增长连续检查次数、ETA（无目标时间时明确 unavailable）、阶段（`Starting time loop`、`End` 或规则 `phases`）。
- 数值稳定性：`Solving for <var>, Initial residual = ..., Final residual = ...`（初值/终值/first/last/min/max/peak/trend/非单调（震荡候选）/连续不变次数/比值；明确声明残差下降不能单独证明物理正确）；`min/max(field)`、`min(field)`、`max(field)` 极值；`NaN/Inf` token、`Floating point exception/SIGFPE`、`FOAM FATAL/FATAL ERROR`、`negative`、`unphysical/non-physical`、`bounding/clipping`、`FOAM Warning`。
- 物理/耦合自定义指标：通过 `--rules` JSON 的 `metrics` 正则表达式与显式 `min/max/severity/unit` 提取任意指标（气固界面温度、壁面热流、质量流率、能量/质量守恒/界面传递误差、耦合轮次、松弛因子、收敛指标等）；未配置或未观测到的指标列入 `coupling.unavailable_rule_metrics`/`unknowns`，**绝不凭空补数值或阈值**。没有规则阈值时只报告观测值/极值/趋势，不擅自判定物理对错。

规则文件示例（阈值仅为演示格式，必须按具体算例、变量单位、符号方向自行定义；不要照抄成普适阈值）：

```json
{
  "description": "OpenFOAM/hy2Foam gas-solid coupling monitor rules example (thresholds MUST be case-specific)",
  "metrics": [
    {"name": "interface_T_min", "pattern": "interface min T\\s*=\\s*(?P<value>\\S+)",
     "unit": "K", "min": 0, "max": 2000, "severity": "abnormal",
     "description": "example bounds only; replace with case-specific physically justified bounds"},
    {"name": "wall_heat_flux", "pattern": "wall heat flux\\s*=\\s*(?P<value>\\S+)",
     "unit": "W/m^2", "severity": "abnormal",
     "description": "add min/max with explicit sign convention to flag sign errors"},
    {"name": "mass_flow_coolant", "pattern": "coolant mass flow\\s*=\\s*(?P<value>\\S+)",
     "unit": "kg/s"},
    {"name": "energy_imbalance", "pattern": "energy imbalance\\s*=\\s*(?P<value>\\S+)",
     "unit": "1", "min": -0.001, "max": 0.001, "severity": "abnormal"},
    {"name": "coupling_round", "pattern": "^coupling iteration\\s*=\\s*(?P<value>\\d+)",
     "unit": "1"}
  ],
  "phases": [
    {"name": "coupled_loop", "pattern": "^coupling phase started"},
    {"name": "postprocess", "pattern": "^postProcessing started"}
  ]
}
```

（上例中 `severity` 只能取 `note|abnormal|critical`，省略时默认 `abnormal`；JSON 顶层键只允许 `metrics`/`phases`/`description`/`version`（`version` 可选，字符串或有限数值），每个 metric 只允许 `name/pattern/value_group/unit/min/max/severity/description`。更完整可运行示例见 `tests/test_claude_worker.py` 的 `test_scientific_quality_presets_evidence_and_layer_detail`。）

关于记录与判断边界：

- 异常分级：`normal`（正常，仅表示已观测日志中未检出异常，不代表物理正确）< `note`（注意：warning/bounding/log rotation 等）< `abnormal`（异常：负值/规则阈值违背/时间回退/日志截断/进程异常退出等）< `critical`（紧急：NaN/Inf/FATAL/FPE 等）；`unknown`（数据缺失/日志不可读/关键规则指标未观测/无法确认）。历史异常即使随后恢复也保留在异常列表并以 `recovered:true` 标注，整体 severity 不会静默回到 normal；`facts`/`inferences`/`unknowns`/`limitations`/`facts_vs_inferences` 明确区分事实、推断、未知与缺口。
- 证据：每条异常记录 `id/kind/severity/message/source/generation/line/offset/stream_line/snippet`、首次/最新时间与行号、`physical_time/iteration/phase`、数值 `value/unit`、`extreme_value/min_value/max_value`、`count`、`duration_s`、恢复信息；`evidence_index` 指向实际日志路径:物理行/字节偏移；完整异常与全部 gaps 在 `--full` 报告和 `reports/`、`events.jsonl` 中可追溯。
- 覆盖与缺口：`coverage.sources` 每个源的 inode/generation/offset/line/read_ranges/mtime/exists；`coverage.gaps` 记录日志缺失/重现、轮转、截断、部分行丢弃、时间回退、暂停/恢复、监测中断/恢复；`coverage.run_segments`/`phase_history` 保留阶段/代际切换，避免阶段混淆；未识别行数 `unparsed_lines_total` 明示覆盖缺口（可能含未观测指标）。
- **v1.4 可靠性与统一判定**：
  - 最终判定前有界排空（轮数/字节/时间上限）；排空不完整记录 `drain_incomplete`、覆盖不完整且终态 failed；无换行尾行冲刷解析；仅匹配 end pattern 的来源自身 partial 会被冲刷，其他来源未完成行继续缓冲；PID 退出判定在读取可用积压与 end-like 尾行之后，未读积压含正常 End 时不写假 `process_exit`；End 按来源与当前代际核对，End 后非空内容清除旧 End（`content_after_end`），End 后 FATAL 判 `fatal_after_end` failed。
  - 原地截断/重写通过 `continuity_window_bytes`（默认 128 字节）连续性窗口检测并建立新代际，旧代际指标归档；保持窗口字节不变的重写无法区分，报告披露限制。
  - 规则记录 `version`/sha256/status/需求与代际：缺失/损坏/拒读/变化/恢复显式记录；首次加载不写虚假 `rules_changed`；失效期间不得报正常（无其他未恢复异常时 unknown，已有严重异常保持并列入 unknowns），不沿用旧值。规则语义指纹按每条规则自身定义计算；仅同名规则自身定义确实变化时其旧违规（含已 recovered）标 `rule_superseded`，历史保留；只有当前规则仍含该规则且异常来源在当前代际已有新鲜有效且合规观测（可解析有限且在阈值内）后才退出 active/severity/stop 条件；不可解析/NaN 不算；版本/phase-only 变化、同内容恢复、规则失效期间或删除指标均不清除旧违规（规则编辑链不能在未观测时回到 normal）。
  - 同行多 rank/unit 匹配逐项检查并保留位置/来源/极值/计数/恢复状态；单匹配无 unit 归入 `by_unit.default`，多匹配无 unit 按列区分；多日志按 source+generation 隔离时间/指标/异常/恢复/结束状态，异常时间/迭代/相来自本来源；多来源顶层时间/迭代/相为 null；聚合 `by_unit` 跨来源合并并保留 unit 内 `by_source`，聚合 ratios/trend/recent/non_monotonic 等派生字段重算且 `source="multi"`。
  - 内建 `Time` NaN 后有限值按来源/代际标 recovered，历史 critical 严重度仍保留；`--stop-on-status normal` 仅在 severity=normal 时停止，unknown 不满足 note/abnormal/critical；暂停期间授权撤销/规则失效会刷新派生状态，status/list/report 口径一致；inbox 请求 id 严格校验 `[A-Za-z0-9_-]{1,64}`，非法/路径穿越被拒绝且不写 reply。
  - 报告分开呈现监测器运行状态、数据覆盖、仿真状态与科学判断；`unknown`/`incomplete` 不标正常，已发现严重异常不被后续缺口、正常值或恢复状态掩盖。详细语义见 `references/cfd-monitoring.md`。
- 行为约束：监测器不自动修改求解器/参数/日志、不自动停止或重启仿真、不自动执行备份文件替换；异常会及时保留证据并通知（通过 outbox/长轮询），是否处理由主 Agent/用户决定。发现异常时不会因为后续残差下降而抹去历史异常。

## 10. 查看 HTML 调用记录

- 路径：`~/.local/state/claude-worker/transcripts/<时间>-<call_id前8位>-<session_id>.html`
- 自包含（内联 CSS、无外链、无 JS、Content-Security-Policy `default-src 'none'`），中文界面，工具调用/结果可折叠，暗色模式自适应；VS Code 预览或浏览器直接打开。
- 默认不展示模型内部推理；超长工具结果按阈值截断并标注；凭据样式的文本会被脱敏。

## 11. 查询 JSON 审计记录

- 索引：`~/.local/state/claude-worker/calls.jsonl`（每行一次调用的摘要：`ts`、`call_id`、`caller`、`cwd`、`original_cwd`、`add_dirs`、`mode`、`task`、`resume_of`、`session_id`、`ok`、`is_error`、`error_code`、`duration_s`、`queue_duration_s`、`usage`、`total_cost_usd`、`transcript`、`events` 等）。
- `claude-worker list --json` 返回 `{"count": N, "calls": [...]}`，支持 `--caller`、`--status success|failed`、`--limit`、`--full`。
- `claude-worker show <sid> --json` 返回 `session_id`、`meta`、`calls`、`transcripts`、`events`、`results`；支持唯一前缀。

## 12. 权限边界（允许启动目录 / 允许读取文件 / 允许外发内容）

三个概念区分开：

- **允许在哪个目录启动**：`allowed_roots`，realpath 前缀校验（防 `..` 和符号链接逃逸）。应优先用**最小的 `--cwd` 加 `--add-dir`** 来组合多个目录（例如 `--cwd` 只设算例目录、`--add-dir` 指向求解器源码目录），而不是把 `--cwd` 设成很宽的祖先目录；每个 `--add-dir` 同样做 realpath 与 `allowed_roots` 校验，并继续受 `deny_paths`/`deny_name_globs` 约束。
- **允许读取哪些文件**：默认只读工具 `Glob/Grep/Read` 只在工作目录/附加目录内无需审批；外部路径在 `--permission-prompts none` 下自动被拒。另外对 `deny_paths` / `extra_deny_paths` / `deny_name_globs` 做两层拦截：Claude Code 官方 `permissions.deny` 的 `Read(...)` 规则（进程级 `--settings`，不改用户全局配置）+ `PreToolUse` hook 按实际 `tool_input` 路径（含 realpath）判断（Glob 拒绝绝对路径和 `..` 遍历模式）。默认拒绝 `~/.ssh`、`~/.gnupg`、`~/.aws`、`~/.azure`、`~/.config/gcloud`、`~/.config/gh`、`~/.kube`、`~/.docker`、`.netrc`、`.git-credentials`、`.gitconfig`、`.config/git`、`.npmrc`、`.pypirc`、`.pgpass`、shell history、`~/.claude`、`~/.config/claude-worker/sync.env`、审计目录本身，以及 `.env`、`.env.*`、`*.pem`、`*.key`、`id_rsa*` 等文件名模式。
- **允许将哪些内容发送给外部模型**：Worker 的模型与网关由 Claude Code 配置决定（本机为 DeepSeek）；任务文本、读取的文件内容和工具结果都会发送给该外部模型。wrapper 只能按路径/文件名做合理拦截，**不是完整沙箱**：递归 Grep/Glob 在父目录搜索时对子目录的过滤依赖 Claude Code 的 deny 规则尽力而为，无法保证 100%；不要把不允许外发的数据交给 Worker。

## 13. 数据外发及隐私说明

详见 [PRIVACY.md](PRIVACY.md)。要点：Worker 使用外部模型服务 → 读到的内容会离开本机；默认隐藏思考内容与脱敏是缓解措施而非绝对保证；审计文件权限 700/600（仅当前用户可读）。

## 14. 错误码

| error_code | 含义 | 退出码 |
|---|---|---|
| `INVALID_CONFIG` | 配置文件解析/校验失败（含行号；数值须有限，拒绝 NaN/Inf/溢出） | 2 |
| `INVALID_ARGS` | 参数错误 / 缺任务 / 非法数值（含 `doctor --timeout`） | 2 |
| `INVALID_CWD` | cwd 或 `--add-dir` 不存在/非法/无法确定历史会话原始目录（需显式 `--cwd`） | 2 |
| `CWD_NOT_ALLOWED` | cwd 或 `--add-dir` 不在 allowed_roots 内（含符号链接逃逸） | 2 |
| `WRITE_DISABLED` | 请求 `--write` 但 `allow_write=false` | 2 |
| `WRITE_LOCK_BUSY` | 同目录已有写者 | 2 |
| `INVALID_SESSION` | session_id 非法 | 2 |
| `SESSION_NOT_FOUND` | show/resume 找不到会话 | 2 |
| `SESSION_AMBIGUOUS` | show 前缀匹配多个会话 | 2 |
| `SESSION_BUSY` | 同一会话正在被另一个 resume 使用 | 2 |
| `QUEUE_TIMEOUT` | 等待并发槽位超时 | 2 |
| `BINARY_NOT_FOUND` | 找不到 claude 可执行文件 | 2 |
| `AUDIT_ERROR` | 状态/审计目录异常（必要目录或固定审计文件被普通文件/目录/符号链接占用、非本人所有、权限无法收紧等） | 2 |
| `TOTAL_TIMEOUT` | 总超时 | 1 |
| `STALL_TIMEOUT` | 无实质进展超时（心跳不算进展） | 1 |
| `MODEL_ERROR` | Worker 返回 is_error 或非零退出 | 1 |
| `RESULT_MISMATCH` | 没有收到 result 事件 | 1 |
| `SESSION_ID_MISMATCH` | resume 请求的 session_id 与底层返回不一致 | 1 |
| `INTERRUPTED` | wrapper 收到 SIGINT/SIGTERM，已清理子进程组 | 1 |
| `MONITOR_NOT_FOUND` | monitor id/状态不存在 | 2 |
| `MONITOR_EXISTS` | 同 id monitor 已存在，拒绝重复启动 | 2 |
| `MONITOR_BUSY` | monitor 未运行/已终止/无法接受请求 | 2 |
| `MONITOR_START_FAILED` | monitor daemon 启动握手失败 | 2 |
| `MONITOR_STOP_TIMEOUT` | 控制请求后 monitor 未在等待时间内停止 | 1 |
| `ASK_TIMEOUT` | `monitor ask --wait` 等待回复超时 | 1 |
| `UPDATE_TIMEOUT` | `monitor update --wait` 等待确认超时 | 1 |
| `INVALID_MONITOR_STATE` | monitor 状态文件损坏/schema 不支持 | 2 |
| `INTERNAL_ERROR` | 未预期异常（仍保证输出合法 JSON） | 3 |

审计写入失败不会把成功的模型任务判成失败：JSON 中 `audit_ok:false` / `audit_error` 给出告警，stderr 也输出 `audit warning`。

## 15. 常见问题排查

- **`doctor` 报 config FAIL**：按提示的行号和原因修 `~/.config/claude-worker/config.toml`；注意布尔值不要加引号，数值字段不要写 `NaN`/`Inf` 或溢出的指数。配置无效时 doctor 会跳过模型探针（`probe: skipped: invalid config`）并且不会启动任何 Claude CLI 子进程或修改状态目录；修好配置后先跑 `doctor --no-probe` 再跑普通 `doctor`。
- **`doctor` 报 allowed_roots FAIL**：`allowed_roots` 中每个路径都必须是已存在的目录（普通文件、失效路径、指向文件的符号链接均会失败）；此时 doctor 会跳过探针（`probe: skipped: invalid allowed_roots`）且不创建/修改状态目录；修复路径后重跑 `doctor --no-probe` 与普通 `doctor`。
- **`show`/`list` 报审计警告或结果不确定**：检查 stderr 的 `audit warning` 和 `--json` 的 `diagnostics`（文件、物理行号、异常类型）。无效 UTF-8 或孤立代理码行会被跳过、不回显内容；出现“结果缺失”“结果无效”“关联不确定/无法确认归属”时不要盲目引用该结果，先确认 `calls.jsonl`/events/session meta 是否损坏或不完整；查询本身不会触发模型请求。`result` 事件缺少 `result` 字段或显式为 `null` 不会显示成字符串 `"null"`，会列入 `invalid_results` 并标注无效。
- **审计文件末尾缺少换行**：wrapper 追加前会安全补换行或分隔截断残片，并通过 `audit_ok:false` / `audit_warnings` / stderr 报告；历史合法记录保留，新记录独立可读；截断残片会在查询时给出 `diagnostics`。
- **`doctor --timeout` 非法**：`--timeout` 必须是有限正数（如 `0.5`、`10`、`180`）；`-1`、`0`、`nan`、`inf`、`1e999` 会在启动任何 Claude CLI 子进程之前返回 `INVALID_ARGS`（exit 2，`doctor --json` 输出可解析的错误 JSON；`--no-probe` 与非法 timeout 同时使用时仍会校验）。
- **`claude binary not found`**：`which claude` 确认 PATH；或配置 `binary` 绝对路径；升级 Claude Code 后先跑 `claude-worker doctor`。
- **认证 / 401 / 模型异常**：确认 Claude Code 自己能跑（`claude -p "ok" --output-format json`）；wrapper 复用 `~/.claude/settings.json` 的模型与凭据。
- **超时与宿主命令超时**：`run`/`resume` 同步阻塞，最坏约 `queue_timeout_s + total_timeout_s`。宿主命令超时要大于 `--timeout` 加排队余量（`--timeout 600` 时宿主至少 900000 ms），或后台执行后用 `show`/`list` 轮询；被宿主杀掉的调用记录为 `INTERRUPTED`。`CLAUDE_CODE_EFFORT_LEVEL` 太高会变慢；心跳不断但无进展仍会触发 `STALL_TIMEOUT`（设计如此）。
- **模型无输出 / 工具执行期间的 stall**：工具执行期间（assistant 发出 `tool_use` 等待 `tool_result`，如大日志 Grep、慢 Read）不会触发 `STALL_TIMEOUT`；模型自身长时间无输出仍受 `stall_timeout_s` 限制；整次调用始终受 `total_timeout_s` 限制。超大日志任务请适当调大 `--timeout`（必要时也调大 `--stall-timeout`）。
- **wrapper 被 SIGKILL 后的子进程**：Linux 上子进程设置了父进程死亡信号（`PR_SET_PDEATHSIG=SIGTERM`），wrapper 被 SIGKILL 后子 Claude 会在数秒内退出；非 Linux 平台优雅降级（不设置该信号）。
- **`--add-dir` 被拒绝**：目录不存在/不是目录报 `INVALID_CWD`，不在 `allowed_roots` 内报 `CWD_NOT_ALLOWED`，均发生在启动子进程之前；即使目录允许，敏感路径 `deny_paths`/名称模式仍会拦截。
- **读敏感文件被拒**：这是预期行为（permissions.deny 或 `__guard` hook）；确需读取时修改 `deny_paths`/`extra_deny_paths`，但请先评估数据外发风险。
- **找不到历史**：`claude -p` 会话不进 Claude Code 历史选择器；看 `transcripts/` 或 `claude --resume <id>`。
- **skill 未被触发**：显式提 `claude-worker`；或把规则写进调用方的 `CLAUDE.md`/`AGENTS.md`。
- **Codex 沙箱里 `ECONNREFUSED` / 耗时异常长**：受限沙箱可能拦截 Worker 的网络访问或审计目录写入（实测受限沙箱里 `doctor` 探针 `ECONNREFUSED` 耗时约 178 s，获准沙箱外 3.86 s PASS）。先确认宿主权限，必要时通过宿主审批机制在沙箱外执行；不要在相同条件下反复重试。
- **失败处理**：按错误码处理（`CWD_NOT_ALLOWED` 查路径、`WRITE_DISABLED` 由主 Agent 处理修改任务、`SESSION_BUSY` 等待或新会话、`STALL_TIMEOUT`/`TOTAL_TIMEOUT` 拆小或调超时、`MODEL_ERROR` 查错误与模型服务、`AUDIT_ERROR` 查审计目录、`ECONNREFUSED` 查宿主沙箱/网络）；避免无限重试，保留 `session_id`/`call_id` 用 `show`/`list --status failed` 排查。

## 16. 版本升级及回滚

- 升级前先备份现有 `claude-worker`、`config.toml`、两份 `SKILL.md`、两侧 `references/` 与部署文档（例如备份到 `~/.local/state/claude-worker/backups/pre-<版本>-<日期>/`，目录 700、文件 600）。
- 升级步骤：`git pull`（或同步仓库）→ `./install.sh` → `claude-worker doctor` → 跑一次最小只读调用。`install.sh` 会同步两份 `SKILL.md`、`references/*.md`、Codex 元数据与 `~/.config/claude-worker/{README,PRIVACY}.md`，不覆盖已有 `config.toml` 与生产审计/监测状态。`doctor --json` 用于自动化验收；`doctor --no-probe` 为离线检查（含两侧参考文件一致性/引用）。
- 回滚：把备份文件拷回 `~/.local/bin/claude-worker`、`~/.config/claude-worker/config.toml`、两处 `SKILL.md` 与 `references/`（或 `git checkout <旧提交>` 后重跑 `install.sh`），再执行 `claude-worker doctor`。审计记录/会话文件不会被升级删除。

## 17. 在 Codex / Claude Code 中调用 Skill

- Claude Code：全局 skill 位于 `~/.claude/skills/claude-worker/SKILL.md`，会话启动时自动发现；可以自然语言触发（“用 claude-worker / 调用 Claude 作为子代理 / 让 DeepSeek 帮忙分析 / 委派给子代理”等），或输入 `/claude-worker` 显式加载。
- Codex：读取 `~/.agents/skills/claude-worker/SKILL.md`（可选的 `agents/openai.yaml` 提供通用科研协作/持续监测的 `display_name`、`short_description`、`default_prompt` 界面元数据）；用 `/skills` 或 `$claude-worker` 显式调用，或按描述隐式触发（Codex 各版本行为略有差异）。详细模板和监测专项说明按需读取同目录下 `references/` 文件；是否在 VS Code 插件设置页显示独立条目由 Codex 扩展决定，这里无法保证；以 `$claude-worker` / `/skills` 入口为准。
- 调用方需要能执行 `/home/mhr23/.local/bin/claude-worker`（或本机对应绝对路径）；若权限模式要求审批，首次需放行。
- Codex 全局 `~/.codex/AGENTS.md` 的多模型协作规则示例随仓库提供在 [examples/codex-AGENTS.md](examples/codex-AGENTS.md)：可复制到 `~/.codex/AGENTS.md`，并按本机实际安装路径调整 `~/.agents/skills/claude-worker/SKILL.md` 与 `~/.local/bin/claude-worker`。本仓库的 `install.sh` 不会自动覆盖现有 `~/.codex/AGENTS.md`。

### 贴近科研场景的示例

```bash
# 1) 分析 OpenFOAM 边界条件字典
claude-worker run --cwd /path/to/case --caller codex \
  "只读检查 0/U、0/T、0/p 的边界条件类型与参数，列出每个 patch 的设置（文件路径:行号），指出与 constant/polyMesh/boundary 不一致之处。"

# 2) 检查 hy2Foam 求解器变量调用链
claude-worker run --cwd /mnt/sdb/mhr23/hy2foam_transpiration --caller claude-code \
  "只读追踪 hy2Foam 中反应源项相关变量的定义与调用链，列出类/函数/成员变量及 文件:行号，区分源码事实与推断。"

# 3) 比较两个算例的字典配置
claude-worker run --cwd /mnt/sdb/mhr23 --caller codex \
  "只读比较算例 A 与 B 的 system/controlDict、fvSchemes、fvSolution，列出差异字段及文件路径:行号。"

# 4) 检查计算发散日志
claude-worker run --cwd /path/to/case --caller claude-code \
  "只读检查 log 文件（用 Grep 定位发散/残差突增），找出首次异常的时间步与对应变量，给出证据行号。"

# 5) 三个 Worker 分别分析质量、动量、能量方程（并发）
claude-worker run --cwd /path/to/src --caller codex "只读分析质量守恒方程实现…" &
claude-worker run --cwd /path/to/src --caller codex "只读分析动量方程实现…" &
claude-worker run --cwd /path/to/src --caller codex "只读分析能量方程实现…" &
wait
```

### 通用科研协作示例（v1.4.0）

```bash
# 6) 本地文献比较（保留冲突与页码/公式定位）
claude-worker run --cwd /path/to/papers --caller codex --timeout 600 \
  "只读比较本地两份论文关于 <模型/参数> 的定义、假设与适用条件：逐项定位 PDF/页码公式或行号，保留冲突，不补外部引用。"

# 7) 理论推导与量纲检查（纯理论免填目录模板，仅用合法 cwd）
claude-worker run --cwd /path/to/allowed_dir --caller claude-code --timeout 600 \
  "只读核对以下公式推导的每一项量纲、极限情形与可检验预测，标出假设与待确认项；该目录仅作合法 cwd，无需检查目录内容。"

# 8) 独立审稿/竞争性假设（主 Agent 不给倾向）
claude-worker run --cwd /path/to/manuscript --caller codex --timeout 900 \
  "以独立审稿人视角检查稿件的核心主张与证据链（页码/章节/图号定位），另列出至少两个竞争解释及可区分预测。"
```

## 同步 GitHub（可选）

```bash
# 仓库放 ~/git/claude-worker，claude-worker-sync 可收到 ~/.local/bin
cat > ~/.config/claude-worker/sync.env <<'EOF'
export https_proxy=http://127.0.0.1:17890
export http_proxy=http://127.0.0.1:17890
EOF
(crontab -l 2>/dev/null; echo "* * * * * $HOME/.local/bin/claude-worker-sync >> $HOME/.local/state/claude-worker/sync.log 2>&1") | crontab -
```

同步脚本：有本地改动就提交；有远端改动就 `pull --rebase`（冲突则中止并记日志，不强推）；本地领先就 push。`config.toml`、`sync.env`、`.git-credentials`、`~/.local/state/` 都不进仓库。

## 测试

```bash
python3 -m unittest tests.test_claude_worker -v
```

离线测试（stdlib unittest + `tests/fake_claude.py` 测试替身，共 116 项）覆盖配置严格校验与非 UTF-8/数值溢出/非有限值、护栏、续聊目录恢复、session meta 身份别名/矛盾/重复身份键/相对 original_cwd/多行物理行诊断与拒绝覆盖、session 一致性、calls 身份矛盾与 cwd 拒绝、并发/队列、超时/心跳、信号清理、审计权限/修剪/轮转、JSONL Unicode 行分隔符与严格 UTF-8/孤立代理码容错、LF/CRLF/纯 CR 换行与缺失换行/截断残片安全追加、events 文件锁失败 fail-closed 且首次创建不留下空文件、任务-结果 call_id/init call_id 继承关联（顺序无关、重复继承冲突 uncertain 且全部 unassigned、association_source/verified）、session meta.call_ids 完整性校验、身份矛盾物理行与跨文件诊断、缺失/损坏/截断/错序/重复/混合新旧/历史最小证据兼容、result 属性缺失/null/错误事件语义、审计损坏诊断、dry-run 状态目录结构与权限分类、HTML 转义与脱敏、list/show、doctor 参数/超时/非法配置与非 UTF-8 配置跳过探针/非法 allowed_roots 跳过探针与状态修改/状态无副作用；以及 monitor 生命周期/增量偏移/报告长轮询/追问/暂停恢复/在线更新/停止、科学预设异常（残差下降但能量守恒异常、恢复后的 NaN 仍保留、热流符号错误、耦合轮次/局部极值/警告）、轮转/截断/时间回退/部分行/fatal 后继续、崩溃恢复/重复启动/无残留 daemon、参数与路径安全/pid 隔离/正常结束/异常 pid 退出/stale stop、多 monitor 并行/告警去重/可选模型分析与预算及模型失败隔离；v1.4 增加有界 End/pid 排空与无换行尾行/旧 End 后重启/多源 End、原地重写、规则生命周期、多 rank 匹配、权限撤销与恢复校验、模型调度可控时钟/超时/缺失二进制、暂停轮转旧尾排空与不可恢复缺口、来源/代际隔离、损坏边界中断继承与等长历史段歧义、多行 meta 嵌套数组/转义/CR/CRLF/Unicode 物理行号、非 CFD 通用科研工作流编排契约；以及独立评审后补充的 stop_on_status 语义、暂停期间授权/规则撤销派生状态、inbox 请求 id 路径穿越拒绝、单源尾行不跨源 flush、rule_superseded 定义变化/同内容恢复/删除指标边界、多来源异常时间隔离与聚合 by_unit、多来源顶层时间 null、Time NaN 恢复、单匹配 by_unit default、嵌套重复身份键 meta 等；全部使用离线 fake CLI，不产生真实模型请求。

## License

[MIT](LICENSE) © 2026 Possessed6
