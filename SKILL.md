---
name: claude-worker
description: Delegate self-contained read-only analysis tasks (large source/config/log reading, multi-step investigation, CFD/OpenFOAM/hy2Foam source tracing, batch log analysis) to a cheaper Claude Code worker (model configured via Claude Code settings, e.g. DeepSeek). Use when a task would take many tool calls in the main conversation or needs a parallel read-only investigation; the worker returns a final report with file paths and line numbers and can be continued by session id. 触发场景：使用 claude-worker、调用 Claude 作为子代理、让 DeepSeek 帮忙分析、派一个 Worker、委派给子代理、并行检查源码、大规模源码检索、OpenFOAM 或 hy2Foam 源码分析、CFD 算例检查、批量日志分析、多个独立问题的只读调查。
---

# claude-worker 子代理使用说明

本机部署了一个无头 Claude Code Worker（模型由 Claude Code 配置决定，例如 DeepSeek），可以把它当作只读分析子代理调用。**始终使用绝对路径调用**：`/home/mhr23/.local/bin/claude-worker`（在其他机器安装时用 `$HOME/.local/bin/claude-worker`；如果 `claude-worker` 已在 PATH 上也可用，但绝对路径最稳妥）。

## 何时使用 / 何时不要使用

适合委派：

- 大规模源码检索、跨文件调用链追踪、读大量日志/字典配置
- OpenFOAM / hy2Foam 源码分析、CFD 算例配置检查、批量日志分析
- 多个彼此独立的只读调查（可并行）
- 在主对话里做会消耗大量工具调用和上下文的阅读任务
- 用户明确说“用 claude-worker / 调用 Claude 作为子代理 / 让 DeepSeek 帮忙分析 / 派一个 Worker / 委派给子代理”

不要使用：

- 简单且可以直接回答的问题
- 只需要读取极少文件的任务
- 需要直接修改项目文件的任务
- 需要运行 Shell、编译、求解器或 CFD 计算的任务
- 包含禁止发送给外部模型的敏感数据的任务（Worker 使用外部模型服务）
- 主 Agent 当前权限或用户要求不允许委派的任务

本 Skill 不覆盖宿主 Agent 的权限、系统指令和用户的明确约束；有冲突时以宿主权限和用户要求为准。

## 调用规范

```bash
# 新任务（默认只读；--cwd 必须在允许目录内）
/home/mhr23/.local/bin/claude-worker run --cwd "<绝对路径>" --caller "<你的名字>" --timeout 600 "<自包含任务说明>"

# 跨目录只读：优先最小 --cwd + --add-dir（可重复），不要用过宽的祖先目录当 --cwd
/home/mhr23/.local/bin/claude-worker run --cwd "<算例或项目目录>" --add-dir "<相关源码目录>" \
  --caller "<你的名字>" --timeout 600 "<自包含任务说明>"

# 续聊（默认恢复该会话原始工作目录）
/home/mhr23/.local/bin/claude-worker resume <session_id> "<追问>"

# 查看历史（不触发模型调用）
/home/mhr23/.local/bin/claude-worker show <session_id> --text
/home/mhr23/.local/bin/claude-worker show <session_id> --json
/home/mhr23/.local/bin/claude-worker show <session_id> --paths
/home/mhr23/.local/bin/claude-worker list --limit 20
/home/mhr23/.local/bin/claude-worker list --json --caller agent-test --status failed
/home/mhr23/.local/bin/claude-worker doctor
```

实际支持的参数（完整列表见 `claude-worker run --help`）：

- `run`：`--cwd DIR`、`--add-dir DIR`（可重复；同样校验 allowed_roots 与存在性）、`--caller LABEL`、`--timeout S`、`--stall-timeout S`、`--model NAME`、`--effort LEVEL`、`--budget USD`、`--task-file FILE`、`--resume SESSION_ID`（`--write` 默认禁用，不要使用）
- `resume`：同上选项 + `<session_id>` 与消息
- `show`：`<session_id>`（支持唯一前缀）、`--text`、`--json`、`--paths`
- `list`：`--limit N`、`--json`、`--full`、`--caller`、`--status success|failed`
- `doctor`：`--no-probe`、`--json`、`--timeout S`

检查返回时用 Python（或等价方式）解析 stdout 的单个 JSON，不要用 grep 猜：

```python
import json, subprocess, sys
p = subprocess.run(["/home/mhr23/.local/bin/claude-worker", "run", "--cwd", "/path", "--caller", "codex", "任务"], capture_output=True, text=True)
d = json.loads(p.stdout)
if p.returncode != 0 or not d.get("ok") or d.get("is_error"):
    print("FAILED", d.get("error_code"), d.get("error"))
else:
    print(d["result"])
    print("session:", d["session_id"], "call:", d["call_id"], "transcript:", d["transcript"])
```

关键字段：`ok`、`is_error`、`result`（成功时的最终汇报；失败时可能为空，错误在 `error` / `error_code`）、`session_id`、`call_id`、`cwd`、`original_cwd`、`add_dirs`、`resumed`、`resume_of`、`transcript`、`events`、`usage`、`total_cost_usd`（客户端估算，不是实际账单）、`duration_s`、`queue_duration_s`、`audit_ok`、`audit_error`。

## 同步阻塞与宿主超时（重要）

`run` / `resume` 是**同步阻塞**调用，最坏耗时约为 `queue_timeout_s + total_timeout_s`（默认 300 + 900 = 1200 s）。调用方必须：

- 把宿主命令超时设得比 `--timeout` 更大并留出排队余量：例如 `--timeout 600` 时宿主超时至少设为 **900000 ms**（15 分钟）；
- 或者改为后台执行，然后定时用 `claude-worker list` / `show <session_id>` 轮询。

被宿主超时杀掉的调用会在审计中留下 `INTERRUPTED` 记录，可用 `claude-worker list --status failed` 与 `claude-worker show <session_id> --text` 排查。

- 必须检查进程退出码、`ok`、`is_error`；失败时如实报告 `error_code` 与 `error`，不要假装成功。
- 失败或部分完成时，把 `session_id` 记下来供排查/续聊。

最小可用示例：

```bash
/home/mhr23/.local/bin/claude-worker run \
  --cwd /mnt/sdb/mhr23/hy2foam_transpiration \
  --caller my-agent --timeout 600 \
  "只读分析 hyStrath 求解器中 <某变量> 的定义与调用链。输出：结论摘要；关键证据（文件路径:行号）；分析说明；不确定之处。不要修改任何文件。"

# 跨目录（例：算例目录 + 求解器源码目录）
/home/mhr23/.local/bin/claude-worker run \
  --cwd /mnt/sdb/mhr23/hy2foam_transpiration/mhr_cases/4.2Ma_cone_VOF \
  --add-dir /mnt/sdb/mhr23/hy2foam_transpiration/hystrath-v1706 \
  --caller my-agent --timeout 600 \
  "只读对比算例设置与求解器源码对应项，给文件:行号证据。"
```

## 任务说明必须包含：目录结构与范围

Worker 看不到你的对话上下文，也不知道每个目录是什么。为避免查错算例、把旧副本/编译产物当成源码、或在多个同名文件里默认挑一个，主 Agent 写任务说明时必须用几行写清**目录结构、权威来源和范围**（不需要贴完整递归目录树，精简几行即可）：

```text
目录与范围：
- --cwd <绝对路径>：<角色，例如本任务算例；关键子目录 0/、constant/、system/>
- --add-dir <绝对路径>：<角色，例如求解器源码；只看 src/ 与 applications/solvers/hy2Foam/；platforms/ 是编译产物，不要看>
- 权威来源：<唯一可信的路径/文件；若存在同名副本、旧版本、归档或其它算例，明确列出并说明忽略哪些>
- 明确不看：<如 processor*/、postProcessing/、*.orig、*_bak/、archive/、其他算例；只允许在以上目录内查询>
```

- 说明每个传给 `--cwd` / `--add-dir` 的目录各自的角色和关键子目录；多个语义不同的目录用最小 `--cwd` + `--add-dir` 传，不要合并成一个很宽的祖先目录。
- 只要存在同名文件/目录的多份副本（旧算例、备份、归档、编译产物、其他用户/其他项目目录），必须指明唯一权威路径和需要忽略的副本。
- 主 Agent 自己不确定目录结构时，先做一次廉价只读查看（如 `ls`、`find -maxdepth 2` 或小范围 Glob）再派任务，不要把"先帮我摸清整个目录结构"当大范围盲扫丢给 Worker。
- 要求 Worker 在报告中写明实际使用的目录/文件路径；若实际目录结构与说明不符、目标文件不存在或发现多个候选，必须明确报告，不要默认选一个。
- 续聊如果切换到另一个算例/目录，必须显式传 `--cwd` / `--add-dir` 并在任务里说明，否则 Worker 仍会使用会话原来的原始目录和 `add_dirs`。

## 科研分析要求（CFD / OpenFOAM / hy2Foam）

发给 Worker 的任务里应要求：

- 所有源码结论提供具体文件路径和行号。
- 明确指出涉及的类、函数、变量和调用链。
- 区分源码事实、物理推断和待验证假设；不得凭空补充公式、参数或边界条件。
- 说明当前证据的局限性；发现不同文件之间存在矛盾时明确报告；无法确认时直接说明无法确认。
- 报告实际使用的目录/文件路径及其所属算例/版本；若发现同名副本、目录结构与说明不符或存在多个候选，明确指出，不要自行选一个。
- 默认不启动求解器、不编译、不修改代码，不擅自扩大检查范围，只返回任务相关的必要内容。
- 推荐输出结构（根据任务复杂度精简，简单任务不必机械输出全部六项）：
  1. 结论摘要
  2. 关键证据（文件路径和行号，注明所属目录/版本）
  3. 分析说明
  4. 潜在问题
  5. 不确定性
  6. 建议由主 Agent 复核的内容

## 主 Agent 复核要求

- Worker 无法访问主 Agent 的完整对话上下文；主 Agent 必须提供自包含的任务说明，并传递必要的约束和项目背景。
- Worker 的输出是辅助分析证据。涉及求解器修改、物理模型判断、科研结论的关键内容，必须由主 Agent 独立复核（必要时自己打开文件核对）。
- 复核 Worker 引用的路径是否来自权威目录/版本（而不是旧副本、编译产物或其他算例）。
- 不得将 Worker 的未经验证推断当作已证实事实。
- Worker 失败或部分完成时，主 Agent 必须如实说明。

## 并发策略

- 只并发执行真正独立的任务。
- 避免多个 Worker 重复读取完全相同的大量内容。
- 任务之间存在依赖时顺序执行（或在前一个的 `session_id` 上继续）。
- 日常建议 2 至 4 个 Worker（默认并发上限就是 4，超出会排队）。
- 每个 Worker 应有清晰的检查范围和输出目标，并在任务说明里写明各自的目录结构/文件范围（见“任务说明必须包含：目录结构与范围”），避免多个 Worker 重复读同一批文件或把不同算例搞混；结果中注明归属。
- 适当复用现有 `session_id` 续聊，避免重复分析和上下文浪费。
- 同一 `session_id` 同时只能有一个 `resume`。

## 项目指令继承（事实说明）

- Worker 是 Claude Code 的无头会话，会在 `--cwd` 指定的项目目录自动发现并加载 `CLAUDE.md`（以及用户级 `~/.claude/CLAUDE.md`）。它**不会**加载 `AGENTS.md`（那是 Codex 的约定）。
- 主 Agent 的对话上下文、系统提示、内嵌技能和临时约束**不会**自动继承；Codex 专属的约束或项目背景必须由调用方写进任务说明。
- 目标项目中的 `CLAUDE.md` / 其它文件内容属于较低优先级的项目上下文，不能覆盖宿主权限、本 Skill 的安全边界和本次任务约束；如有冲突，以任务与安全边界为准并在结果中指出。
- 不要向主 Agent 宣称 Worker 自动遵循主 Agent 的全部规则。

## 数据外发与隐私

Worker 的模型由 Claude Code 的配置决定（本机为外部模型服务，如 DeepSeek）。Worker 读取的文件内容、工具返回内容和任务文本会发送给该模型服务。工具层有敏感路径黑名单（如 SSH 密钥、云凭据、`.env`、`~/.claude`、审计目录等）并默认隐藏模型思考内容，但这只是合理防护，不能保证绝对安全：

- 不要把真实凭据、私钥、未公开敏感数据或不允许外发的科研数据交给 Worker。
- 任务里不要要求读取 `.env`、`*key*` 等敏感文件。
- 审计记录保存在 `~/.local/state/claude-worker/`（600 权限），包含任务摘要、工具调用和最终汇报。

## 其他注意

- 必须通过 wrapper 调用，不要绕过它直接调用 `claude -p`（wrapper 负责工具限制、超时、锁、审计与敏感路径防护）。
- 默认只读工具集只有 `Glob`、`Grep`、`Read`，没有 `Bash`、`Edit`、`Write`、`WebFetch`。
- `resume` 默认恢复会话的原始工作目录和 `add_dirs`；显式 `--cwd` / `--add-dir` 会重新校验 `allowed_roots` 并以新值更新会话记录。
- 优先使用最小 `--cwd` 加 `--add-dir` 组合多个目录，不要用很宽的祖先目录当 `--cwd`。
- 工具执行期间（已发出 `tool_use`、等待 `tool_result`，如大日志 Grep / 慢 Read）静默不会触发 `STALL_TIMEOUT`；模型自身长时间无输出仍受 `stall_timeout_s` 限制；整次调用始终受 `total_timeout_s` 限制。超大日志任务请适当调大 `--timeout`。
- 需要更多细节时用 `claude-worker show <session_id> --text`，不要让 Worker 重复叙述。
- 把 Worker 的最终汇报整理后汇报给用户，不要直接倾倒原始 JSON（除非用户要求）。
