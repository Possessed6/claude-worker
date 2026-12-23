# 数据隐私与外部模型说明（claude-worker）

claude-worker 调用无头 Claude Code 会话完成任务，**模型的提供方和网关由 Claude Code 的配置决定**（例如 `~/.claude/settings.json` 里配置的 DeepSeek 等外部模型服务）。使用 Worker 意味着：

- 任务文本（`--caller`、任务说明）、Worker 通过 `Read`/`Grep`/`Glob` 读取到的文件内容、工具结果以及模型的最终汇报，**会发送给该外部模型服务**，并可能依其服务条款被记录或处理。
- 原始事件流、中文 HTML 转录、`calls.jsonl` 索引和会话元数据保存在本机 `~/.local/state/claude-worker/`（目录 700、文件 600，仅当前用户可读）。其中包含任务摘要、工具调用参数/结果和最终汇报，请把该目录当作敏感数据看待。
- 默认 `log_thinking = false`：模型内部推理内容不写入事件日志、不在 HTML 中展示。
- wrapper 会对已知环境变量中的秘密值和常见令牌格式（`github_pat_`、`ghp_`、`sk-`、`AKIA…` 等）做文本脱敏，但这只是有限措施，**不能保证识别或拦截所有敏感信息**。
- 敏感路径防护（两套机制）：
  1. 进程级 `--settings` 里生成的 Claude Code 官方 `permissions.deny` `Read(...)` 规则（不修改用户全局权限配置）；
  2. `PreToolUse` hook（`claude-worker __guard`）检查实际工具输入的路径并解析符号链接，拒绝 `deny_paths` / `extra_deny_paths` 下的路径和 `deny_name_globs` 匹配的文件名，Glob 拒绝绝对路径/`..` 遍历模式。

默认拒绝的位置包括：`~/.ssh`、`~/.gnupg`、`~/.aws`、`~/.azure`、`~/.config/gcloud`、`~/.config/gh`、`~/.kube`、`~/.docker`、`.netrc`、`.git-credentials`、`.gitconfig`、`.config/git`、`.npmrc`、`.pypirc`、`.pgpass`、shell history、`~/.claude`（含设置与令牌）、`~/.config/claude-worker/sync.env`、审计目录本身；文件名模式包括 `.env`、`.env.*`、`*.pem`、`*.key`、`*.p12`、`*.pfx`、`*.jks`、`id_rsa*`、`id_dsa*`、`id_ecdsa*`、`id_ed25519*`、`credentials`、`credentials.json`、`service-account*.json` 等。

**限制（请如实理解）**：

- 这是基于路径/文件名的策略层防护，不是完整文件系统沙箱；若工具以父目录为搜索根做递归搜索（如 `Grep path=/home/user`），子路径的过滤部分依赖 Claude Code 对 deny 规则的实现细节（其文档描述为 best-effort），不能保证 100% 无泄露。
- 不提供网络隔离保证以外的绝对安全承诺；默认只读工具集不含 `Bash`/`WebFetch`，但模型服务本身在外部。
- 不要把真实凭据、私钥、个人敏感文件、未获授权的数据或明确不允许外发的科研数据交给 Worker。
- Worker 读取目标项目里的 `CLAUDE.md` 等文件只作为较低优先级上下文，不能覆盖更高优先级的安全/任务约束。
