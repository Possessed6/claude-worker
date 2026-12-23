# 数据隐私与外部模型说明（claude-worker）

claude-worker 调用无头 Claude Code 会话完成任务，**模型的提供方和网关由 Claude Code 的配置决定**（例如 `~/.claude/settings.json` 里配置的 DeepSeek 等外部模型服务）。使用 Worker 意味着：

- 任务文本（`--caller`、任务说明）、Worker 通过 `Read`/`Grep`/`Glob` 读取到的文件内容、工具结果以及模型的最终汇报，**会发送给该外部模型服务**，并可能依其服务条款被记录或处理。
- 原始事件流、中文 HTML 转录、`calls.jsonl` 索引、会话元数据和持续监测状态保存在本机 `~/.local/state/claude-worker/`（目录 700、文件 600，仅当前用户可读）；监测状态位于 `monitors/<id>/`，包含配置的日志路径/读取范围/指标统计/异常证据片段/报告/outbox/inbox/replies。请把该目录当作敏感数据看待。
- 默认 `log_thinking = false`：模型内部推理内容不写入事件日志、不在 HTML 中展示。
- wrapper 会对已知环境变量中的秘密值和常见令牌格式（`github_pat_`、`ghp_`、`sk-`、`AKIA…` 等）做文本脱敏，但这只是有限措施，**不能保证识别或拦截所有敏感信息**。
- 敏感路径防护（两套机制）：
  1. 进程级 `--settings` 里生成的 Claude Code 官方 `permissions.deny` `Read(...)` 规则（不修改用户全局权限配置）；
  2. `PreToolUse` hook（`claude-worker __guard`）检查实际工具输入的路径并解析符号链接，拒绝 `deny_paths` / `extra_deny_paths` 下的路径和 `deny_name_globs` 匹配的文件名，Glob 拒绝绝对路径/`..` 遍历模式。

持续监测（`claude-worker monitor`）默认只做本地确定性日志解析，**不发起任何模型请求**、不联网、不执行外部通知。仅当用户显式传入 `--model-analysis` 且设置 `--max-model-requests` 时，监测器才会调用现有只读 Worker 做摘要/追问分析，此时监测简报、指标摘要、证据片段与追问文本会发送给 Claude Code 配置的外部模型服务；未启用时日志内容不会离开本机。监测器只读取显式指定的日志/规则路径（受 allowed_roots 与 deny 路径/文件名 guard 限制），start/update/resume/recover 和运行期 daemon 都会按当前配置重新校验授权，配置收紧后不再读取未授权路径并记录拒绝原因；不开放 Bash/写文件/网络工具，不修改求解器或算例。

通用科研协作任务（文献比较、理论推导、量纲检查、科研代码/数据审查、实验设计、论文审稿、假设比较、项目整理等）沿用同一默认只读工具集与敏感路径防护；写作草稿可直接在回答中交付。新增文件写入、联网检索、隔离计算权限当前不在生产启用，只能由主 Agent 另行提出方案并等待用户授权。参考文件随 Skill 部署在 `~/.agents/skills/claude-worker/references/` 与 `~/.claude/skills/claude-worker/references/`，不包含凭据或个人数据。

默认拒绝的位置包括：`~/.ssh`、`~/.gnupg`、`~/.aws`、`~/.azure`、`~/.config/gcloud`、`~/.config/gh`、`~/.kube`、`~/.docker`、`.netrc`、`.git-credentials`、`.gitconfig`、`.config/git`、`.npmrc`、`.pypirc`、`.pgpass`、shell history、`~/.claude`（含设置与令牌）、`~/.config/claude-worker/sync.env`、审计目录本身；文件名模式包括 `.env`、`.env.*`、`*.pem`、`*.key`、`*.p12`、`*.pfx`、`*.jks`、`id_rsa*`、`id_dsa*`、`id_ecdsa*`、`id_ed25519*`、`credentials`、`credentials.json`、`service-account*.json` 等。

**限制（请如实理解）**：

- 这是基于路径/文件名的策略层防护，不是完整文件系统沙箱；若工具以父目录为搜索根做递归搜索（如 `Grep path=/home/user`），子路径的过滤部分依赖 Claude Code 对 deny 规则的实现细节（其文档描述为 best-effort），不能保证 100% 无泄露。
- 不提供网络隔离保证以外的绝对安全承诺；默认只读工具集不含 `Bash`/`WebFetch`，但模型服务本身在外部。
- 不要把真实凭据、私钥、个人敏感文件、未获授权的数据或明确不允许外发的科研数据交给 Worker。
- Worker 读取目标项目里的 `CLAUDE.md` 等文件只作为较低优先级上下文，不能覆盖更高优先级的安全/任务约束。
