---
name: claude-worker
description: Delegate self-contained read-only analysis tasks (large source/config/log reading, multi-step investigation, CFD/OpenFOAM/hy2Foam source tracing, batch log analysis, continuous read-only simulation monitoring with evidence reports and local ask/update recovery) to a cheaper Claude Code worker (model configured via Claude Code settings, e.g. DeepSeek). Use when a task would take many tool calls in the main conversation or needs a parallel read-only investigation; the worker returns a final report with file paths and line numbers and can be continued by session id. 触发场景：使用 claude-worker、调用 Claude 作为子代理、让 DeepSeek 帮忙分析、派一个 Worker、委派给子代理、并行检查源码、大规模源码检索、OpenFOAM 或 hy2Foam 源码分析、CFD 算例检查、批量日志分析、多个独立问题的只读调查、持续监测仿真日志、monitor 监测算例、长跑任务汇报与追问。
---

# claude-worker 子代理使用说明

本机部署了一个无头 Claude Code Worker（模型由 Claude Code 配置决定，例如 DeepSeek），可以把它当作只读分析子代理调用。**始终使用绝对路径调用**：`/home/mhr23/.local/bin/claude-worker`（在其他机器安装时用 `$HOME/.local/bin/claude-worker`；如果 `claude-worker` 已在 PATH 上也可用，但绝对路径最稳妥）。

## 何时使用 / 何时不要使用

适合委派：

- 大规模源码检索、跨文件调用链追踪、读大量日志/字典配置
- OpenFOAM / hy2Foam 源码分析、CFD 算例配置检查、批量日志分析
- 多个彼此独立的只读调查（可并行）
- 在主对话里做会消耗大量工具调用和上下文的阅读任务
- 长时间运行的仿真监测、增量日志检查、异常留证汇报与追问（monitor，见下节）
- 用户明确说“用 claude-worker / 调用 Claude 作为子代理 / 让 DeepSeek 帮忙分析 / 派一个 Worker / 委派给子代理”

不要使用：

- 简单且可以直接回答的问题
- 只需要读取极少文件的任务
- 需要直接修改项目文件的任务
- 需要运行 Shell、编译、求解器或 CFD 计算的任务
- 包含禁止发送给外部模型的敏感数据的任务（Worker 使用外部模型服务）
- 主 Agent 当前权限或用户要求不允许委派的任务

本 Skill 不覆盖宿主 Agent 的权限、系统指令和用户的明确约束；有冲突时以宿主权限和用户要求为准。

## 委派决策规则（保守委派，v1.3.0）

适合主动委派给 Worker（主 Agent 明确任务范围、证据要求与验收口径后）：

| 任务形态 | 推荐执行方式 |
|---|---|
| 查一个参数、读取少量文件 | 主 Agent 直接完成 |
| 跨多个文件追踪变量或调用链；大型源码/日志检索 | 单个 Worker |
| 算例配置与求解器源码对照 | Worker + `--add-dir` |
| 几个相互独立的物理模块/只读调查 | 并行多个 Worker（建议 2–4 个，各给独立范围） |
| 同一问题的深入追问 | `resume <session_id>` 复用上下文 |
| 持续监测长时间仿真、日志增量读取与异常及时汇总 | `monitor`（独立 daemon；见下节），多算例各自独立 id |
| 大日志的批量整理、按明确规则提取数值/警告/异常、重复客观且易验证的只读工作 | Worker / monitor 规则 |
| 已给定分析框架的辅助调查、独立假设或第二意见、证据收集 | Worker，但主 Agent 必须掌握关键原始材料 |
| 修改代码、执行计算、最终科研判断 | 主 Agent（需用户确认） |
| Worker/监测已经读过的大量源码或日志 | 优先续聊/看 `show`/`report --full`，主 Agent 定点复核 |

**不应默认完全委派给 Worker 的问题**（Worker 只能辅助收集证据、提出独立假设或第二意见；主 Agent/Codex 必须亲自掌握关键原始材料并做最终判断）：

- 问题定义、研究/算例方向与验收标准；
- 物理模型/控制方程选择、本构与输运模型假设；
- 关键边界条件的物理合理性、初始场/几何/网格的物理判断；
- 离散格式、稳定性、收敛机理与误差来源的最终结论；
- 气固耦合守恒性、界面温度/热流/质量流传递一致性的最终判断；
- 核心求解器/库源码修改方案与风险评估；
- 复杂异常/数值现象的最终原因判断（尤其多因素耦合或证据冲突时）；
- 论文核心结论、创新性与投稿判断。

动态委派规则：

- 不设强制委派比例；不以文件大小/token 数作为唯一依据；不得让 Worker 或监测器决定省略科学证据。
- Worker/监测汇报不能成为高风险科研判断的唯一依据；发现与主 Agent 现有认识冲突时，必须回到原始日志/源码/文件证据核对；必要时主 Agent 完整重读关键材料，而不是只看摘要。
- 避免 Codex 因为只读摘要而失去亲自发现未知异常、隐含假设或关键物理问题的机会；对重要算例，主 Agent 应保留对关键日志片段、边界/输运设置、守恒量和代码路径的直接检查。
- 监测器发现异常时只负责保留证据并及时通知/生成报告，**不得**未经授权自动修改求解器/参数、停止或重启仿真；是否干预由用户/主 Agent 决定。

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

# 离线自检，不发起模型请求
/home/mhr23/.local/bin/claude-worker doctor --no-probe --json

# 在线端到端自检，正常情况下包含一次真实模型探针
/home/mhr23/.local/bin/claude-worker doctor --json

# 只做预检、不启动 Worker（不耗模型）：检查目录/配置/权限/参数
/home/mhr23/.local/bin/claude-worker run --dry-run --cwd "<绝对路径>" --add-dir "<目录>" "<任务>"
```

- `doctor`：合法配置下普通 `doctor` 默认包含一次最小真实模型探针（会发起真实模型请求）；`--no-probe` 仅做离线检查（Python、配置、二进制 `--version`/`--help`、目录、Skill/Codex 元数据、状态权限），不发起模型请求。配置存在但无效（含非 UTF-8 配置文件）时 `doctor` 会报 `config FAIL` 并跳过模型探针（`probe: skipped: invalid config`），且不会启动任何 Claude CLI 子进程或修改状态目录；`allowed_roots` 指向不存在路径或普通文件时 `allowed_roots FAIL`、跳过探针（`probe: skipped: invalid allowed_roots`）且不创建/修改状态目录；配置文件缺失时按默认配置继续（会注明 `not found; using defaults`）。CLI 参数非法（如 `--timeout -1`）返回 `INVALID_ARGS`。
- `list` / `show` 查询不触发模型请求。审计 JSONL 按物理行严格 UTF-8 读取，支持任务、caller、结果中的 U+2028/U+2029/U+0085 等 Unicode 字符；非法 UTF-8 或孤立代理码记录会被跳过并给出诊断，不会破坏 JSON 输出或静默替换。`show` 按 call_id 关联任务与结果并统一校验 session/meta/calls/init/result 的 `session_id`（含 `sessionId` 别名）与 call_id 一致性：同时出现且矛盾拒绝、`null`/空串按历史缺失、非字符串损坏、重复 JSON 身份键拒绝并给物理行；`sessions/<sid>.json` 身份矛盾/相对 `original_cwd`/损坏时 resume 直接报 `AUDIT_ERROR`，不使用错误 cwd/add_dirs、不启动 Worker、不覆盖元数据。显式 call_id 与 init 继承的候选结果先全部收集后统一判定（顺序无关）；多个歧义候选（含重复 init 段同一 call_id 返回不同结果、显式/继承冲突）一律 `uncertain`，所有冲突结果保留在 `unassigned_results` 并给出结果/init/calls 物理行诊断；`call_results`/`unassigned_results` 带 `association_source`（explicit_call_id/init_call_id_inherited/legacy_inferred/unverified）与 `verified`。历史无 call_id 事件必须有匹配 session meta.call_ids、init 边界和完整结果元数据才匹配；结果缺失、无效（`result` 缺失/显式 null 不再显示字符串 `"null"`）、损坏、身份矛盾或关联不确定时会明确标注，并给物理行（meta 多行字段定位实际行；无法定位时写 `line unknown`，不编造行号）。遇到这些标记或 stderr 的 `audit warning`（包括换行/截断残片修复、events 锁失败、重复身份键）时，主 Agent 必须如实说明，不能盲目引用不确定结果作为证据。

实际支持的参数（完整列表见 `claude-worker run --help`）：

- `run`：`--cwd DIR`、`--add-dir DIR`（可重复；同样校验 allowed_roots 与存在性）、`--clear-add-dirs`、`--dry-run`、`--caller LABEL`、`--timeout S`、`--stall-timeout S`、`--model NAME`、`--effort LEVEL`、`--budget USD`、`--task-file FILE`、`--resume SESSION_ID`（`--write` 默认禁用，不要使用）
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

## 持续仿真监测（monitor，v1.3.0）

当仿真会运行数小时至数天、需要按间隔检查日志并在重要异常/正常结束时及时留证汇报时，使用持续监测模式；它独立于普通 `run/resume`，默认只做**确定性只读日志解析，不发起模型请求、不联网、不修改任何文件/求解器**。

```bash
# 启动（默认检查 120 s / 正常汇报 900 s / 控制轮询 1 s；--model-analysis 默认关闭）
/home/mhr23/.local/bin/claude-worker monitor start --id <case_id> \
  --cwd "<算例绝对路径>" --log "<日志绝对路径>" \
  --interval-s 120 --report-interval-s 900 \
  --duration-s 86400 --max-checks 720 [--pid <求解器pid>] \
  [--rules "<算例规则.json>"] [--stop-on-status abnormal|critical] [--json]

/home/mhr23/.local/bin/claude-worker monitor status <case_id> --json
/home/mhr23/.local/bin/claude-worker monitor list --json
/home/mhr23/.local/bin/claude-worker monitor report <case_id> --json          # 当前简报
/home/mhr23/.local/bin/claude-worker monitor report <case_id> --full --json   # 完整异常/覆盖/证据索引
/home/mhr23/.local/bin/claude-worker monitor report <case_id> --since-seq <N> --wait 300 --json
/home/mhr23/.local/bin/claude-worker monitor ask <case_id> "能量守恒/界面热流现状？" --wait 30 --json
/home/mhr23/.local/bin/claude-worker monitor update <case_id> --interval-s 60 --report-interval-s 1800 --add-log "<新日志>" --json
/home/mhr23/.local/bin/claude-worker monitor pause <case_id> --json
/home/mhr23/.local/bin/claude-worker monitor resume <case_id> --json
/home/mhr23/.local/bin/claude-worker monitor recover <case_id> --json
/home/mhr23/.local/bin/claude-worker monitor recover --all --json
/home/mhr23/.local/bin/claude-worker monitor stop <case_id> --wait 5 --json
```

监测规则（主 Agent 必须遵守并在汇报中如实说明）：

- **目录/范围**：`--cwd`、每个 `--log`、`--rules` 都必须在 `allowed_roots` 内且通过敏感路径 guard；使用最小范围，不要给整个 `/mnt/sdb` 或其它用户目录；多算例用不同 id（各自独立 daemon/状态），不要把多个不同算例混在一个 monitor 里；`--log` 只指向权威日志（并行日志注明 rank/文件关系），旧副本/归档不要误给。
- **指标与规则**：内置解析 OpenFOAM `Time`、`Iteration/Coupling`、`deltaT`、`Courant`、`Solving for ... residual`（initial/final/min/max/trend/非单调/不变样本）、`min/max(field)`、`ExecutionTime`、NaN/Inf/FPE/FOAM FATAL、negative/unphysical、bounding/clipping、Warning 等；自定义指标（气固界面温度、壁面热流、质量流率、能量/质量守恒、界面传递误差、耦合轮次、松弛因子、收敛指标）必须通过 `--rules` JSON 的正则和明确的单位/方向/符号/阈值设置；**禁止凭空设普适科研阈值**（不要自行给残差、温度、热流等假设一个通用合格线），阈值只能来自用户/算例已确认的规则或文献并注明来源；缺失指标标 unknown/unavailable，不补数。规则字段和示例见 README 第 9 节。
- **证据与异常分级**：异常分 `normal/note/abnormal/critical/unknown`；任何异常必须保留来源路径、物理行号/字节偏移、日志原文片段、物理时间/迭代/阶段、数值/单位/符号、首次/最新时间、极值、出现次数、持续时间、是否恢复；中间出现后恢复的异常（如 NaN 后恢复）仍保留，整体 severity 不静默回到 normal。日志轮转/截断/时间回退/暂停/监测中断都作为 coverage.gaps 保留；不得把截断/轮转/重启后的代际数据混为一谈。日志更新速度、无增长检查次数、ETA（无目标时间标 unavailable）、阶段、残差趋势只作为观测；禁止仅凭残差下降认定收敛/物理正确，禁止把“运行中”等同于“正常”，禁止把“未发现异常”写成“证明无异常”，禁止只报均值藏极值、只报最后几步漏中间异常。
- **分层汇报**：日常简报（状态、进度、关键指标变化、异常摘要、证据索引）；异常报告（首次/最新时间、原始数值/日志片段、前后变化、事实/可能原因/待验证假设、重点复核位置）；完整证据按需用 `monitor report <id> --full`、`reports/` 和原始日志定位。不要把简报当作唯一证据，也不要在异常时隐瞒已恢复的历史异常。
- **主动汇报的真实边界**：monitor daemon 独立后台运行并主动生成报告/告警/最终报告（`reports/` + `outbox.jsonl`），Codex 宿主当前没有验证到可用的主动 push/wake API，且不得未经授权向外部服务发送日志/通知；因此**不能宣称已实现“主动唤醒 Codex”**。最可靠低开销接收方式是在每轮开始/结束或需要时调用 `monitor report <id> --since-seq <N> --wait <S> --json`（长轮询，有新报告立即返回，不消耗模型 token）；也可在宿主后台运行该长轮询命令。开始新一轮工作时先 `monitor list --json` / `status` 检查是否有中断的 monitor；宿主/daemon 重启后用 `monitor recover <id|--all>` 从持久 offset/partial line 恢复（不重复统计，写 recovery 报告和中断 gap）；未修改 crontab/系统服务，不会自动拉起。
- **双向交互**：`monitor ask --wait` 写 inbox 并等待 daemon 回复；daemon 在下一次控制轮询处理追问并**继续监测**（暂停期间也能回答状态类追问，恢复后补齐暂停期间日志）。默认回复基于本地状态/证据索引的确定性检索；只有显式 `--model-analysis` 且设置 `--max-model-requests`（可选 `--budget`/`--model-timeout-s`）时才会调用只读 Worker 做模型分析，模型失败/超时记入 model_errors 且不打断监测。Worker 模型用量/耗时/读取范围会统计，但**Worker token 不等于 Codex 节省 token**，不得虚构节省百分比；评估需同任务真实对照。
- **停止与安全**：`monitor stop` 只停止监测 daemon 并写最终报告，绝不向求解器 pid 发信号；`--force` 也只对已验证 cmdline 的 monitor daemon 发 SIGTERM。监测器不允许运行/编译/修改/终止真实求解器，不允许修改生产配置、crontab、已有审计状态；`--model-analysis` 关闭时没有任何模型请求，不读取真实凭据/API key/私钥/个人敏感设置。
- **正常/异常结束**：日志出现正常结束标记（默认 OpenFOAM `End`，可用 `--end-pattern` 覆盖）时写最终报告并退出；`--pid` 消失且未见正常结束标记时记 `process_exit`/`abnormal_exit` 最终报告；没有 `--pid` 时无法观测进程异常退出，报告会明确这一限制。监测异常/模型异常与仿真异常分开记录，不把监测失败误报成仿真失败。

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

## 宿主环境适配（Codex 沙箱等）

在 Codex 的受限沙箱中，Worker 可能因网络访问限制或生产审计目录写入限制而失败：实测 `doctor` 探针在受限沙箱里报 `ECONNREFUSED` 且耗时很长，而在获准的沙箱外环境约 4 秒即 PASS。调用前先确认当前宿主权限；必要时通过宿主提供的审批机制申请沙箱外执行权限。遇到 `ECONNREFUSED`、耗时异常长或审计目录权限错误时，优先检查执行环境（网络/沙箱/权限），不要在相同条件下反复重试。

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
- 续聊如果切换到另一个算例/目录，优先新建会话；如必须复用原会话，显式传 `--cwd` / `--add-dir` 并在任务里说明。注意：显式 `--cwd` 只影响本次调用、不改变 `original_cwd`（下次续聊仍回到会话最初目录）；历史 `add_dirs` 会被继承，必要时加 `--clear-add-dirs` 清除。

## 任务说明还应写清：背景、问题与验收口径

- 明确要回答的问题和交付要求：输出结构、语言、详细程度、是否必须带文件路径:行号证据；“做到什么程度算完成”。
- 提供领域约定与已知背景：项目/求解器专有术语、字段含义、单位、已知判据、已排除的猜测（例如某字段在本项目中的实际含义）；不要假设 Worker 知道主 Agent 或用户的约定。
- 给具体锚点：优先给关键文件/目录/符号/关键词或日志时间范围，而不是“帮我全面查一下整个仓库”。
- 写明歧义处理方式：信息不足、路径不存在或发现多个候选文件时，停下来在结果里列出缺口和假设，不要扩大搜索范围或默默猜测；不得把假设写成事实。
- 不要交出需要用户确认才能做的决定（如修改求解器/算例、启动计算、改变物理模型）；Worker 只出分析，修改由主 Agent 回到交互会话让用户确认。
- 任务规模要匹配 `--timeout` / `--stall-timeout`：大日志/大仓库请拆小，用关键词或时间范围限定（先 Grep 定位再读局部），不要把 100 MB 日志整包丢给 Worker；超大任务可调大 `--timeout` 或拆分后并发/续聊。

## 任务说明模板（可直接复用）

```text
任务目标：
- 需要解决的具体问题

目录与范围：
- --cwd：
- --add-dir：
- 权威来源：
- 明确忽略：

背景与已知事实：
- 项目约定、单位、变量含义、已排除的情况

检查要求：
- 具体文件、符号、调用链或检查判据
- 禁止扩大检查范围

交付要求：
- 结论摘要
- 关键证据（绝对路径:行号）
- 已确认事实
- 推断与依据
- 尚未确认的问题
- 建议主 Agent 复核的位置

输出限制：
- 中文，约 1500 字（简报/标准/深入三档见下）
- 只读，不执行命令，不修改文件
```

## 科研分析要求（CFD / OpenFOAM / hy2Foam）

发给 Worker 的任务里应要求：

- 所有源码结论提供具体文件路径和行号。
- 大文件先用 `Grep` 定位，再用 `Read` 的 `offset`/`limit` 读局部，不要整读超大日志/字典；报告里注明是否只读了部分、是否有截断。
- 引用精确的符号名与字典键名（大小写敏感）；找不到目标时说明查过的路径与关键词，不要把“没找到”直接写成“不存在”。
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
- 汇报篇幅分三档（在任务说明中指定；默认“标准”）：
  - 简报：300～500 字（参数定位、快速排查）
  - 标准：1000～2000 字（源码分析、算例检查，默认）
  - 深入：3000～5000 字（复杂调用链、多物理场分析）
- 避免大段复制源码、重复任务背景和无关解释。

## 主 Agent 复核要求

- Worker 无法访问主 Agent 的完整对话上下文；主 Agent 必须提供自包含的任务说明，并传递必要的约束和项目背景。
- Worker 的输出是辅助分析证据。涉及求解器修改、物理模型判断、科研结论的关键内容，必须由主 Agent 独立复核（必要时自己打开文件核对）。
- 复核 Worker 引用的路径是否来自权威目录/版本（而不是旧副本、编译产物或其他算例）。
- 不得将 Worker 的未经验证推断当作已证实事实；保留 Worker 的不确定性声明与限制说明，不要把推断改写成确定结论。
- 监测报告只是日志证据的整理：必须区分事实/推断/未知/缺口；回看 `report --full` 的原始路径:行号/字节偏移，异常是否恢复、是否历史遗留、覆盖是否有缺口（缺失/轮转/截断/时间回退/暂停）都要如实保留；不得把 `normal`/残差下降解读为物理正确。
- 同一主题/算例的追问优先 `resume <session_id>` 复用上下文（省 token）；新主题/算例优先新建会话，避免历史上下文与新目录混用。`resume` 默认继承会话最初工作目录（`original_cwd`）、历史 `add_dirs` 与上下文。显式 `--cwd` 只对本次调用生效，不改变 `original_cwd`（下次不传 `--cwd` 仍回到最初目录）；显式 `--add-dir` 会重新校验并持久化更新会话元数据；`--clear-add-dirs` 可清除继承的附加目录（不能与 `--add-dir` 同时用）。临时 `--cwd` 若与历史 `add_dirs` 中的目录重合，本次实际传给 CLI 的 `add_dirs` 会临时去掉该目录（去重），但会话元数据里的持久化 `add_dirs` 保留，下次回到原 cwd 续聊会恢复它。
- Worker 失败或部分完成时，主 Agent 必须如实说明；可用 `claude-worker show <session_id> --text` / `list --status failed` 查看已有记录，必要时拆小任务重试或在该会话上续聊。
- 审计记录出现缺失、损坏、结果无效或结果关联不确定时（`show` 显示“结果缺失/结果无效/关联不确定/无法确认归属”，或 `list`/`show`/`run` stderr 出现 `audit warning`），主 Agent 不得引用归属不确定或无效的结果作为证据，应向用户明确说明审计数据不完整或关联不确定，并按需用 `show --json` 的 `call_results` / `unassigned_results` / `invalid_results` / `diagnostics` 复核。
- Worker 不能再派 Worker（只读工具集里没有 Bash / Agent 工具）；需要进一步并行时由主 Agent 拆分任务，并给每个 Worker 互不重叠的范围与目录。

## 并发策略

- 只并发执行真正独立的任务。
- 避免多个 Worker 重复读取完全相同的大量内容。
- 任务之间存在依赖时顺序执行（或在前一个的 `session_id` 上继续）。
- 日常建议 2 至 4 个 Worker（默认并发上限就是 4，超出会排队）。
- 每个 Worker 应有清晰的检查范围和输出目标，并在任务说明里写明各自的目录结构/文件范围（见“任务说明必须包含：目录结构与范围”），避免多个 Worker 重复读同一批文件或把不同算例搞混；结果中注明归属。
- 适当复用现有 `session_id` 续聊，避免重复分析和上下文浪费。
- 同一 `session_id` 同时只能有一个 `resume`。

## 科研并行分析示例

例如检查 hy2Foam 与多孔介质耦合中的壁面能量守恒，可按模块分工并行：

| 执行者 | 职责 |
|---|---|
| Worker A | 气相求解器能量方程、壁面热流定义及符号 |
| Worker B | 多孔介质内部能量方程、边界条件及热流定义 |
| Worker C | 耦合脚本的数据传递、单位换算、面积加权及松弛 |
| 主 Agent | 统一物理约定，交叉验证证据，判断守恒性并决定修改方案 |

要求各 Worker 独立报告：变量的精确定义及单位；正负号与法向方向约定；离散位置及面积加权方式；输入、输出和调用链；可直接复核的文件路径与行号；尚未验证的假设。

## 项目指令继承（事实说明）

- Worker 是 Claude Code 的无头会话，会在 `--cwd` 指定的项目目录自动发现并加载 `CLAUDE.md`（以及用户级 `~/.claude/CLAUDE.md`）。它**不会**加载 `AGENTS.md`（那是 Codex 的约定）。
- 主 Agent 的对话上下文、系统提示、内嵌技能和临时约束**不会**自动继承；Codex 专属的约束或项目背景必须由调用方写进任务说明。
- 目标项目中的 `CLAUDE.md` / 其它文件内容属于较低优先级的项目上下文，不能覆盖宿主权限、本 Skill 的安全边界和本次任务约束；如有冲突，以任务与安全边界为准并在结果中指出。
- 不要向主 Agent 宣称 Worker 自动遵循主 Agent 的全部规则。

## 数据外发与隐私

Worker 的模型由 Claude Code 的配置决定（本机为外部模型服务，如 DeepSeek）。Worker 读取的文件内容、工具返回内容和任务文本会发送给该模型服务。工具层有敏感路径黑名单（如 SSH 密钥、云凭据、`.env`、`.env.*`、`~/.claude`、审计目录等）并默认隐藏模型思考内容，但这只是合理防护，不能保证绝对安全：

- 不要把真实凭据、私钥、未公开敏感数据或不允许外发的科研数据交给 Worker。
- 任务里不要要求读取 `.env`、`.env.*`、`*key*` 等敏感文件；若在项目中遇到疑似凭据/密钥，只在报告里说明位置并提示，不要在结果中复述其内容。
- 审计记录保存在 `~/.local/state/claude-worker/`（600 权限），包含任务摘要、工具调用和最终汇报；持续监测状态在 `monitors/<id>/`（700/600），包含监测日志路径、读取范围、指标/异常证据片段、报告与追问回复。`monitor` 默认不发起模型请求；只有显式 `--model-analysis` 才把监测摘要/证据片段发给外部模型。

## 其他注意

- 必须通过 wrapper 调用，不要绕过它直接调用 `claude -p`（wrapper 负责工具限制、超时、锁、审计与敏感路径防护）。
- 默认只读工具集只有 `Glob`、`Grep`、`Read`，没有 `Bash`、`Edit`、`Write`、`WebFetch`：不能运行/编译求解器、不能联网，也不能再派 Worker；运行时行为只能基于源码/日志分析并注明局限，若只有编译产物而无源码应明确说明无法证实。
- `--caller` 填主 Agent 名称或任务标识（如 `codex`、`claude-code`），便于 `list --caller` 审计。
- `resume` 默认恢复会话的 `original_cwd` 与历史 `add_dirs`；显式 `--cwd` 只对本次调用生效且不改变 `original_cwd`（下次不传 `--cwd` 仍回到最初目录）；显式 `--add-dir` 会校验并持久化更新会话元数据；`--clear-add-dirs` 清除继承的 `add_dirs`（不能与 `--add-dir` 同用）。临时 `--cwd` 与历史 `add_dirs` 重合时本次执行去重（有效 `add_dirs` 临时为空/去掉该项），但持久化 `add_dirs` 不清除、回到原 cwd 会恢复。切换独立算例/目录优先新建会话。
- 优先使用最小 `--cwd` 加 `--add-dir` 组合多个目录，不要用很宽的祖先目录当 `--cwd`。
- 持续监测（`monitor`）默认不发起模型请求；只有显式 `--model-analysis` 才会调用只读 Worker 并把简报/证据片段发往 Claude Code 配置的外部模型，启用前评估数据外发；监测日志/规则路径必须最小化并位于 allowed_roots 内。不要声称 monitor 能主动唤醒 Codex（当前只能本地 outbox + `report --since-seq --wait` 长轮询）；宿主重启后需 `monitor recover`；监测器不修改/停止/重启仿真。
- 工具执行期间（已发出 `tool_use`、等待 `tool_result`，如大日志 Grep / 慢 Read）静默不会触发 `STALL_TIMEOUT`；模型自身长时间无输出仍受 `stall_timeout_s` 限制；整次调用始终受 `total_timeout_s` 限制。超大日志任务请适当调大 `--timeout`。
- 需要更多细节时用 `claude-worker show <session_id> --text`，不要让 Worker 重复叙述。
- 审计记录查询（`show`/`list`）不会触发模型请求；`show --text` 若提示“结果缺失/关联不确定/无法确认归属”，不要根据调用顺序猜测结果归属，应直接说明无法确认或查看 `show --json` 的关联信息。
- 把 Worker 的最终汇报整理后汇报给用户，不要直接倾倒原始 JSON（除非用户要求）。

## 失败与错误处理

| 错误/现象 | 建议处理 |
|---|---|
| `CWD_NOT_ALLOWED` | 检查 `--cwd` / `--add-dir` 路径与 allowed_roots |
| `WRITE_DISABLED` | 修改类任务不能委派，由主 Agent 在交互会话处理 |
| `SESSION_BUSY` | 等待现有续聊完成，或另开新会话 |
| `STALL_TIMEOUT` | 检查任务规模/模型响应；拆小任务或调大 `--stall-timeout` / `--timeout` |
| `TOTAL_TIMEOUT` | 拆小任务或调大 `--timeout`，并确保宿主命令超时更大 |
| `MODEL_ERROR` | 查看 `error` 与模型服务状态，必要时隔一段时间重试一次 |
| `AUDIT_ERROR` | 检查状态/审计目录权限与是否被篡改（不要绕过） |
| `ECONNREFUSED` / 耗时异常长 | 优先检查宿主沙箱/网络权限（见“宿主环境适配”） |
| `MONITOR_EXISTS` | 同 id 已有 monitor；先用 status/report/resume/recover，或换新 id，不要重复启动 |
| `MONITOR_BUSY` | monitor 未运行/已结束或控制请求失败；用 status 查看，必要时 recover/resume |
| `MONITOR_NOT_FOUND` / `INVALID_MONITOR_STATE` | 检查 monitor id 与状态目录权限/损坏；不要手工改状态文件 |
| `ASK_TIMEOUT` / `UPDATE_TIMEOUT` / `MONITOR_STOP_TIMEOUT` | 检查 daemon 是否存活/控制轮询；必要时 `monitor recover` 后再试，避免反复强杀 |
| monitor 报告 severity=unknown | 数据缺失/不可读/关键规则指标未观测；查看 `unknowns` 与 `coverage.gaps`，不要当作正常 |

避免无限重试；保留失败调用的 `session_id` 和 `call_id`，用 `claude-worker show <session_id> --text` 与 `claude-worker list --status failed` 排查。
