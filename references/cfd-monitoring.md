# 持续监测专项说明（按需加载）

本文件补充 `SKILL.md` 的 monitor 章节，适用于 OpenFOAM/hy2Foam 及其他长跑日志的持续观察。命令入口与通用安全边界以 `SKILL.md` 为准；本文件记录 v1.4.0 的监测语义、规则格式、报告口径和限制，便于主 Agent 正确解读报告、设计任务与复核。

## 1. 职责与权限边界

- 监测器只读配置的日志、规则文件和算例目录元数据（stat），不运行命令行/求解器、不编译、不联网、不修改算例或求解器、不向被监测 pid 发信号。`monitor stop` 只控制监测 daemon，`--force` 也只对已验证 cmdline 的 daemon 发 SIGTERM。
- 默认不发起模型请求。只有启动时显式 `--model-analysis`（且设 `--max-model-requests`，可选 `--budget`/`--model-timeout-s`）才调用现有只读 Worker，把监测摘要/证据片段发往 Claude Code 配置的外部模型；失败/超时记入 `model_errors` 且不打断确定性监测。Worker token 不能换算成 Codex 节省量。
- 路径授权：`--cwd`、每个 `--log`、`--rules` 都必须在 `allowed_roots` 内且通过 deny 路径/文件名 guard。start/update/resume/recover 和 daemon 每次循环都会按当前配置重新校验；配置收紧或 deny 变化后，未授权源/规则不再读取，拒绝原因写入 `authorization_denied` gap、state 与报告；恢复后重新从保存 offset 读取并写 `authorization_restored`。被禁止的 cwd 在 start 即被拒绝，符号链接路径防护保留。
- 多算例用不同 `monitor id`（独立 daemon 与状态目录），不要把多个独立算例硬混成一个 monitor。单 monitor 多来源（如并行 rank 日志）会按 source/generation 隔离时间、指标、异常、恢复和结束状态。

## 2. 报告必须分开的四个维度

主 Agent 汇报监测结果时不得把四者混成一个“正常”：

1. **监测器运行状态**：daemon 是否存活、running/paused/interrupted/finished/stopped/failed，最后检查时间、checks、drain 状态；监测器自身异常与仿真异常分开。
2. **数据覆盖**：每个来源的 inode/generation/offset/line/backlog/read_ranges、coverage.gaps（轮转/截断/重写/缺失/部分行/暂停/权限/规则失效等）、覆盖可信度（完整/降级/不完整）与未覆盖范围。`unknown` 或 `incomplete` 不得标正常。
3. **仿真状态**：由日志观测到的运行阶段、End/pid 退出、已读行数与指标；观测不到的部分标未知，不能仅凭“运行中”推断正常。
4. **科学判断**：规则阈值违背、物理异常、事实/推断/假设/未知；最终科研判断由主 Agent/Codex 综合证据完成，监测器不替代物理审查。历史严重异常即使恢复也保留，不得被后续缺口、正常值或恢复状态掩盖。

## 3. v1.4 关键语义

### 3.1 有界排空与结束（P0-1）

- 日志出现 End、pid 退出、stop/signal 或达到时长/检查上限时，会在最终判定前做有界排空：每轮读 `max_read_bytes`，在 `MONITOR_DRAIN_MAX_ROUNDS`（1024 轮）、`MONITOR_DRAIN_MAX_BYTES`（64 MiB）、`MONITOR_DRAIN_MAX_SECONDS`（5 s）内继续读，直到所有来源 backlog 为 0。
- 若排空到边界仍未读完，记录 `drain_incomplete` gap（含 backlog 字节数），报告数据覆盖不完整，终态记为 failed（如 `end_drain_incomplete` / `pid_exit_drain_incomplete`），绝不误报正常结束。
- 无换行最后一行会在排空完成或最终化时冲刷（`unterminated_tail_processed` gap），按完整行解析异常/指标并标注 `unterminated_tail: true`。
- End 状态按每个来源的当前文件代际记录；只有所有配置来源当前代际都见到 End，才认为全局正常结束。若 End 后又出现非空行，清除该源 End 并记 `content_after_end` gap；若后续内容包括 FATAL，终态为 `fatal_after_end` failed，不把“旧 End”当正常完成。无换行 partial 若匹配 end pattern，只冲刷该来源自身尾行；其他来源尚未换行的 partial 继续缓冲，直到各自补齐换行或真正的全源 End/pid 退出/停止排空阶段，避免拆坏其他来源的指标行。PID 退出判定在读取可用积压并处理 end-like 尾行之后进行：若未读积压中已有合法 End 并正常结束，不写 `process_exit` abnormal 异常/gap；只有没有有效 End 时才记录 `process_exit` 与 abnormal_exit。
- pid 退出后若未见正常 End，终态 `abnormal_exit` failed（先排空积压）；报告同时明确：无 `--pid` 时无法观测进程异常退出，退出码本身不可从 `/proc` 观测。

### 3.2 原地重写检测（P0-2）

- 每次读取前保存最近 `continuity_window_bytes`（默认 128 字节）已读尾部；下一次检查用同 inode 文件在旧 offset 前的相同长度内容比对。若被截短或该窗口不再匹配，检测为原地重写/截断：记录 `log_rewritten`/`log_truncated` gap 与异常，旧指标归档、建立新代际并从 offset 0 读取。
- 若重写后内容使旧 offset 前那段窗口字节保持不变（例如恰好保留相同前缀或尾部相同），当前算法无法区分“原地重写”与“正常追加”，这是已知检测边界，报告 `limitations` 与 `continuity_window_bytes` 会披露；主 Agent 需要结合 mtime/inode/外部信息判断，不能把未检测到重写说成绝无重写。读取仍按 offset 增量进行，不因检测回到全量重读。

### 3.3 规则生命周期（P0-3）

- rules JSON 顶层可含 `version`（字符串或有限数值）；运行状态记录规则 path、status(`ok|missing|invalid|denied|unreadable|unconfigured`)、error、sha256、version、mtime/size、generation、规则名、需求摘要与 last_known。
- daemon/CLI 每次检查与请求按当前配置重新校验规则。规则缺失/损坏/拒读/内容变化/版本变化会递增 `rules_generation`，写 `rules_missing`/`rules_invalid`/`rules_denied`/`rules_unreadable`/`rules_changed` gap；首次加载不写虚假的 `rules_changed`。规则缺失/损坏/拒读期间**不得报正常**：若没有其他未恢复异常，整体 severity 为 `unknown`；若已有未恢复的 abnormal/critical 异常，则保持其严重度并在 `unknowns` 列出 `rules_unavailable`/`rule_observations_incomplete`（符合“严重异常不得被后续缺口掩盖”）。失效期间不沿用旧指标值，旧指标归档到 `stale_rule_metrics`。
- 规则语义指纹按每条规则自身的 name/pattern/value_group/unit/min/max/severity 计算。仅当同名规则自身定义**确实变化**时，该规则的旧代际 `rule_violation` 才标 `rule_superseded`（包括规则修订前已经 `recovered` 的历史违规）：保留在 `anomalies`/全量报告中（不删除、不伪装 recovered）。仅版本号或 phases 变化、规则缺失/损坏/拒读期间、按相同内容恢复、新规则删除该指标时都不标 superseded（旧严重异常继续保留，不得静默清除）。`rule_superseded` 异常只有在当前规则 status=ok、仍包含该规则名、且异常来源在当前 `rules_generation` 已有该规则的新鲜**有效且合规**观测（可解析有限数值且位于当前规则阈值内；不可解析/NaN 等无效观测不算）后，才从 `anomalies_active`/当前 `severity`/`stop_on_status`/`stop_on_fatal` 排除（计入 `anomalies_superseded`）；尚未重新观测、观测无效/越界或后续删除该指标时，旧严重异常继续驱动当前 severity，不会因规则编辑链回到 normal。`rules_observation.missing_observations` 将当前代际仅有不可解析/非有限观测视为 `current_generation_observation_invalid` 缺失。规则恢复/变化后，当前文件代际必须重新观测每个已配置规则指标，才从 `rules_observation.missing_observations` 消失；此前不沿用旧值。

### 3.4 多匹配与多 rank（P0-4）

- 每条规则在单行内 `finditer` 检查所有有效匹配，不只看第一个/最后一个。可用命名组 `rank/proc/processor/pe/source_unit/stream` 或行前缀 `rankN`/`procN`/`peN`/`[N]` 提取 unit；单行多匹配且无 unit 时保留列/匹配位置扩展（`col:N`）；单匹配且无 unit 时归入 `by_unit.default`，不按行前缀列位置碎片化。指标统计与异常按 unit 分开保存（`by_unit`），极值/计数/恢复状态各自独立。多来源时逐来源 `metrics_by_source` 完整保留；顶层聚合指标的 `by_unit` 会跨来源合并 count/min/max/last 并保留 unit 内 `by_source`，聚合的 ratios/trend/recent/non_monotonic/unchanged_samples 与 `source="multi"` 由合并结果重新计算，不同来源不相互抵消。边界说明：聚合 `unchanged_samples` 在合并后的 `recent` 窗口（最多 8 个样本）内按尾部连续相等计算（窗口内与单来源流式口径一致；单来源对全部流式样本计数）；`recent` 按秒级 `at` 字符串排序，同一秒跨来源的先后依赖 `by_source` 插入顺序，逐源完整统计始终保存在 `metrics_by_source`/`by_source`。
- 同一行不同 unit 的异常不会相互抵消或覆盖恢复；异常记录保留 `source`、`source_unit`、`column`、`match_index`、`generation`、`rule_generation`、`rule_version`、`evidence_path`、行号/字节偏移/数值/单位。恢复仅匹配同 source、同文件代际、同规则代际、同 unit。

### 3.5 来源/代际隔离（P1-3）

- 时间、迭代、阶段、指标、异常、End 状态都按 source + 文件 generation 独立维护。异常/指标的 `physical_time`/`iteration`/`phase` 取当前来源文件状态，不从其他来源或全局值回退；多来源时顶层 `physical_time`/`iteration`/`phase` 为 null（避免按配置顺序取最后来源造成“假回退”误读），逐来源值以 `source_states` 为准。两个日志分别从 Time 1 到 2 不会互相触发时间回退；轮转建立新代际，旧代际指标进入 `historical_metrics`，新代际缺 energy 时不会用旧值填补（`rules_observation.missing_observations` 保留），旧代际未恢复异常仍保持未恢复。内建 `Time` 出现 NaN/Inf 后，同代际后续有限 Time 会标记该 non_finite 异常 `recovered`（记录恢复行/值）；按统一判定，历史 critical 严重度仍保留、不被恢复状态掩盖。
- 报告提供 `source_states`、`end_sources`、`sources_not_ended`、`metrics_by_source`、`observed_rule_metrics_by_source` 等字段；单源 End 不提前结束其他仍在运行的源。

### 3.6 暂停/轮转/旧尾部（P1-2）

- 暂停期间日志继续增长；恢复后从保存 offset 补齐并写 pause/resume gap。若旧日志被 rename 轮转，监测器扫描同一源目录（排除符号链接与受限路径）按 dev/inode 找旧文件，从保存 offset 读到 EOF，尽量处理完整行与无换行尾行（`partial_line_at_rotation`、`unterminated_tail_processed`），旧证据标注 `evidence_path` 为旧文件路径、`source` 为配置的原路径、旧 generation。
- 连续多次 rename 不改变 inode，仍可定位到最新旧路径并排空。若旧文件移出源目录/被删除/无法读取，记录 `rotated_tail_unavailable` 或 `rotated_tail_incomplete`（`tail_recoverable: false`、credibility 标记）；覆盖可信度降级、无更高异常时 severity 为 `unknown`，并把未恢复尾部字节列为未知，报告 limitations 明确**不承诺绝对无丢失**。无法读到旧尾部时不得猜测其内容。

## 4. 规则文件字段与示例

顶层只允许 `metrics`、`phases`、`description`、`version`。每个 metric 只允许 `name`（唯一非空）、`pattern`、`value_group`（默认 `value` 或命名/编号组）、`unit`、`min`、`max`、`severity`（`note|abnormal|critical`，默认 `abnormal`）、`description`。阈值必须来自具体算例/文献/用户确认，以下仅是格式演示，禁止当作普适科研阈值：

```json
{
  "version": "caseA-rules-2026-12-24",
  "description": "case-specific rules; bounds are illustrative only",
  "metrics": [
    {"name": "interface_T_min", "pattern": "interface min T\\s*=\\s*(?P<value>\\S+)",
     "unit": "K", "min": 0, "max": 2000, "severity": "abnormal"},
    {"name": "wall_heat_flux", "pattern": "wall heat flux\\s*=\\s*(?P<value>\\S+)",
     "unit": "W/m^2", "min": 0, "severity": "abnormal",
     "description": "sign convention must be confirmed for this case"},
    {"name": "energy_imbalance", "pattern": "energy imbalance\\s*=\\s*(?P<value>\\S+)",
     "unit": "1", "min": -0.001, "max": 0.001, "severity": "abnormal"},
    {"name": "energy", "pattern": "^\\s*(?:rank\\s*(?P<rank>\\d+)\\s*)?energy\\s*=\\s*(?P<value>\\S+)",
     "unit": "1", "min": -0.01, "max": 0.01, "severity": "abnormal"}
  ],
  "phases": [
    {"name": "coupled_loop", "pattern": "^coupling phase started"},
    {"name": "postprocess", "pattern": "^postProcessing started"}
  ]
}
```

内置解析覆盖 OpenFOAM 常见进度/残差/极值/NA/Inf/FATAL/FPE/Warning/bounding 等；非 CFD 日志可用同样规则机制定义字段、单位与阈值。未配置或未观测到指标必须列为 unavailable/unknown。

## 5. 模型分析调度（P1-1）

- 显式启用 `--model-analysis` 后，模型分析与报告周期按策略到期触发：同一时刻到期只触发一次，不补发积压；多个周期到期按网格推进，不 burst；请求前检查累计成本与 `--max-model-requests`，并把剩余 `--budget` 传给受限 Worker，超限记入 `model_skipped`（含原因）并在报告中可见；模型超时/二进制缺失记 `model_errors` 而不停止监测。报告应用 `--report-interval-s` 周期及显式 `report` 请求。`--stop-on-status normal` 仅在当前 severity 为 `normal` 时停止；`unknown` 不会被当作达到 `note`/`abnormal`/`critical` 条件，`normal` 也不会在异常/未知状态触发停止。
- 模型分析的调度/次数/超时/缺失二进制可以用可控时钟和隔离 fake 进程离线测试；真实模型推理质量不在离线测试覆盖内。

## 6. 已知限制（必须如实向用户说明）

- 无已验证的 Codex 主动 push/wake API，未部署外部通知；本地通过 `report --since-seq --wait` 长轮询/manual report 接收。宿主重启后 daemon 不会自动拉起，需 `monitor recover`。
- 无 `--pid` 时无法观测求解器异常退出；有 `--pid` 时退出码不可从 `/proc` 精确获得。
- 重写检测基于连续性窗口，无法识别保持窗口字节不变的重写；`unparsed_lines`、未覆盖规则指标、旧尾部不可用、权限撤销、排空不完整等都会明确降级为未知/不完整，不宣称绝对完整。
- 监测 daemon 不修改/停止/重启仿真，不自动修复数据；所有判断和干预由主 Agent/用户完成。
- 暂停/两次检查之间发生多次轮转时，已跟踪旧 inode 的尾部会被排空；若中间新建文件在未被读取前就被再次改名或删除（未跟踪 inode），其内容无法恢复也不伪造，轮转 gap 保留实际观察到的信息。
- inbox 请求 `id` 仅接受 `[A-Za-z0-9_-]{1,64}`；非法 id（路径分隔符、`..`、空串等）请求被拒绝并写安全命名的 ack，不用于 replies/acks 路径拼接。
- 离线 fake CLI 只验证编排、调度、隔离和证据链，不能证明真实模型的科研推理质量。
