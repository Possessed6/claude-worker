# claude-worker

把一个无头的 [Claude Code](https://code.claude.com/docs/en/headless) 会话包装成命令行子 agent，让本机其他能跑 shell 的 agent（Claude Code、Codex、Gemini CLI、自写脚本等）把**只读分析任务**（读日志、翻代码、多文件排查）外包给一个更便宜的模型（在 `~/.claude/settings.json` 里配置，例如 DeepSeek）。

附带一份符合 [Agent Skills](https://agentskills.io) 标准的全局 skill，Claude Code / Codex / Gemini 等能自动发现它。

## 特性

- **一条命令调用**：`claude-worker run --cwd DIR "任务"` → stdout 返回一个 JSON（最终汇报 `result`、`session_id`、`is_error`、`usage` 等）。调用方看到的就是 worker 的完成汇报。
- **会话可续**：拿 `session_id` 用 `resume` 继续追问，同一个子会话保留全部上下文。
- **只读是硬限制**：默认只开放 `Read`、`Grep`、`Glob` 三个内置工具，没有 `Bash`（不能起长任务）、没有 `Edit/Write`、没有 `Agent`（不能递归套娃）、没有 `WebFetch`（不能外传数据）。
- **可写档默认关闭**：配置 `allow_write = true` 并传 `--write` 才开放文件编辑工具（依然没有 `Bash`），并带按工作目录的写者锁。
- **审计**：`calls.jsonl` 索引 + `events/<session>.jsonl` 原始事件流 + `transcripts/<时间>-<session>.html` **中文可读转录**（自包含、可折叠工具调用、暗色适配、浏览器/VS Code 预览都能看）。
- **护栏**：`cwd` 白名单（realpath 前缀校验）、总超时（默认 1800 s）+ 停滞超时（默认 600 s）、按进程组杀进程、同会话独占锁、并发默认不限（可配）、嵌套深度限制。
- **保留策略**：`events/` 与 `transcripts/` 有总量封顶，超了按最旧会话整组清理；`calls.jsonl` 到 8 MiB 轮转。
- **自检**：`claude-worker doctor` 检查二进制、必需 CLI 参数、目录权限，并跑一次最小探针。
- **零依赖**：Python 3.10+ 标准库，无 pip/npm 包。

## 环境要求

- Linux 或 macOS，`python3` ≥ 3.10
- 本机已安装 Claude Code CLI（`claude` 在 `PATH`，或自动探测 VS Code 扩展内置二进制；也可在配置里用 `binary` 指定绝对路径）
- Claude Code 本身能正常工作：模型、网关、令牌都在它自己的 `~/.claude/settings.json` 里配置好了（worker 自动继承，本仓库脚本不含任何密钥）
- 可选：`cron` 用来定时同步本仓库

## 安装

```bash
git clone https://github.com/Possessed6/claude-worker.git
cd claude-worker
./install.sh
```

`install.sh` 会：

- 把 `claude-worker`、`claude-worker-sync` 软链到 `~/.local/bin/`
- 把 `SKILL.md` 软链到 `~/.agents/skills/claude-worker/`（Codex、Gemini 等）和 `~/.claude/skills/claude-worker/`（Claude Code）
- 如果 `~/.config/claude-worker/config.toml` 不存在，从 `config.example.toml` 复制一份

然后按需编辑 `~/.config/claude-worker/config.toml` 的 `allowed_roots`（默认只有 `~`），并确认 `~/.local/bin` 在 `PATH` 里：

```bash
claude-worker doctor
```

`doctor` 末尾应显示 `doctor: PASS`。

## 用法

```bash
# 派一个新任务（只读），返回 JSON
claude-worker run --cwd /path/to/project --caller my-agent "用 Grep 查 xxx 在哪里定义，用一句话回答"

# 用 session_id 继续追问同一会话
claude-worker resume <session_id> "刚才那个文件的第 10 行是什么？"

# 查看某次会话的精简文本记录 / 文件路径
claude-worker show <session_id> --text
claude-worker show <session_id> --paths

# 最近调用列表
claude-worker list --limit 10

# 自检
claude-worker doctor --no-probe   # 只做静态检查，不发请求
claude-worker doctor              # 含一次最小真实调用
```

`run` / `resume` 常用选项：

| 选项 | 含义 |
|---|---|
| `--cwd DIR` | 子进程工作目录（必须位于 `allowed_roots` 内，默认当前目录） |
| `--write` | 可写档（需配置 `allow_write = true`；默认只读） |
| `--model NAME` / `--effort LEVEL` | 透传给 `claude`；默认跟随 `settings.json` |
| `--budget USD` | 透传 `--max-budget-usd`（可选；自定义网关下计价字段可能不可靠） |
| `--timeout S` / `--stall-timeout S` | 覆盖默认总超时 / 无事件停滞超时 |
| `--caller LABEL` | 记入日志的调用方标签 |
| `--task-file FILE` | 从文件读任务；任务参数写 `-` 则从 stdin 读 |
| `--resume SESSION_ID` | `run` 也可以带会话 ID 续聊 |

### 返回的 JSON

```json
{
  "ok": true,
  "result": "worker 的最终汇报全文……",
  "session_id": "5b3f2c1a-...",
  "is_error": false,
  "model": "deepseek-flash[1m]",
  "duration_s": 4.31,
  "usage": {"input_tokens": 9887, "output_tokens": 182, "...": "..."},
  "total_cost_usd": 0.037959,
  "num_turns": 4,
  "transcript": "/home/USER/.local/state/claude-worker/transcripts/20261223-202212-<sid>.html",
  "events": "/home/USER/.local/state/claude-worker/events/<sid>.jsonl",
  "timeout": null,
  "exit_code": 0
}
```

- `ok` 为 false 时带有 `error`；进程退出码非 0。
- `result` 只是最终汇报；中间思考、工具调用、工具结果在 HTML 转录和 events jsonl 里。
- `total_cost_usd` 是 Claude Code 客户端按 Anthropic 计价做的估算，走第三方网关（如 DeepSeek）时不代表实际账单。

## 配置（`~/.config/claude-worker/config.toml`）

完整示例见 `config.example.toml`：

| 键 | 默认 | 说明 |
|---|---|---|
| `max_concurrent` | `0` | 0 = 不限流；N > 0 = 最多 N 个并发，超出 FIFO 排队 |
| `queue_timeout_s` | `3600` | 排队等槽位的超时 |
| `allowed_roots` | `["~"]` | 允许作为 `--cwd` 的根目录（realpath 前缀匹配） |
| `total_timeout_s` | `1800` | 单次调用总超时 |
| `stall_timeout_s` | `600` | stdout 无任何事件的停滞超时 |
| `allow_write` | `false` | 是否允许 `--write` 可写档 |
| `max_depth` | `3` | 嵌套深度上限（环境变量 `CLAUDE_WORKER_DEPTH`） |
| `binary` | `""` | 空 = 自动找；否则 `claude` 可执行文件绝对路径 |
| `default_model` / `default_effort` | `""` | 空 = 跟随 `settings.json` |
| `events_total_cap_mb` | `1024` | `events/` 目录总量封顶 |
| `transcripts_total_cap_mb` | `256` | `transcripts/` 目录总量封顶 |
| `calls_index_cap_mb` | `8` | `calls.jsonl` 轮转阈值 |
| `session_events_cap_mb` | `50` | 单会话事件文件封顶 |
| `transcript_max_mb` | `4` | 单份 HTML 封顶 |
| `event_str_max_chars` / `event_line_max_kb` | `16384` / `64` | 事件日志截断阈值 |
| `transcript_tool_result_max_kb` | `32` | HTML 里单条工具结果截断阈值 |

## 状态与日志

默认都在 `~/.local/state/claude-worker/`：

- `calls.jsonl`：每次调用一行摘要（时间、调用方、cwd、任务、会话 ID、状态、耗时、用量、转录路径）。
- `events/<session_id>.jsonl`：原始 stream-json 事件流（唯一真相源）。
- `transcripts/<时间>-<session_id>.html`：中文可读转录，自包含、无外链、无 JS，VS Code 预览或浏览器直接打开。
- `locks/`、`slots/`：会话锁、写者锁、并发槽位。

会话本身（`~/.claude/projects/.../<session_id>.jsonl`）由 Claude Code 管理；`claude -p` 会话不会出现在 Claude Code 的会话选择器里，这是官方行为。要看可以打开 HTML 转录，或在终端 `claude --resume <session_id>`。

## 给其他 agent 用（skill）

`install.sh` 会把本仓库的 `SKILL.md` 软链到：

- `~/.agents/skills/claude-worker/SKILL.md`：遵循 Agent Skills 标准的工具（Codex、Gemini CLI 等）
- `~/.claude/skills/claude-worker/SKILL.md`：Claude Code

调用方 agent 看到 skill 的 `description` 后会在合适任务（大量只读阅读/多步排查）自动加载；也可以显式说“用 claude-worker skill 做……”或在 Claude Code 里输入 `/claude-worker`。想强制默认使用，可在调用方的 `CLAUDE.md` / `AGENTS.md` 里加一行规则。

## 同步 GitHub（可选）

本仓库自带一个同步脚本，适合把私有/公开仓库作为多机备份或团队共享源：

```bash
# 把仓库放在 ~/git/claude-worker，install.sh 已把 claude-worker-sync 软链到 ~/.local/bin
# 需要代理或私有令牌时，反注释/创建 ~/.config/claude-worker/sync.env（不上传）：
cat > ~/.config/claude-worker/sync.env <<'EOF'
export https_proxy=http://127.0.0.1:17890
export http_proxy=http://127.0.0.1:17890
export HTTPS_PROXY=http://127.0.0.1:17890
export HTTP_PROXY=http://127.0.0.1:17890
EOF

# 定时每分钟同步（本机改动 commit+push；GitHub 上改动 pull --rebase 到本地）
(crontab -l 2>/dev/null; echo "* * * * * $HOME/.local/bin/claude-worker-sync >> $HOME/.local/state/claude-worker/sync.log 2>&1") | crontab -
```

同步脚本的行为：有本地改动就提交；有远端改动就 `pull --rebase`（冲突则 `rebase --abort` 并在 `sync.log` 里记 ERROR，不强推）；本地领先就 push。凭据建议用 fine-grained PAT 写入 `~/.git-credentials`（`chmod 600`），脚本和仓库都不保存令牌。`config.toml`、`sync.env`、`.git-credentials` 与 `~/.local/state/` 都不进仓库。

## 安全模型

- 默认只读靠**工具集合硬限制**实现（`--tools Read,Grep,Glob`），不依赖提示词；没有 `Bash` 就不会误启长任务，没有 `Agent` 就不会递归。
- `--cwd` 必须通过白名单 realpath 校验；符号链接和 `..` 绕不出去。
- `--permission-prompts none`：任何需要人工弹窗确认的动作自动拒绝，不会挂起。
- 不受信任的仓库/目录里有 `.claude/settings.json` hooks 时，`claude -p` 默认仍会加载（官方行为）；只对可信目录使用 worker。
- 调用方只应该通过本脚本调用，不要绕过它直接 `claude -p`。

## 常见问题

- **`claude binary not found`**：`which claude` 确认 CLI 在 PATH；或在配置里设 `binary = "/abs/path/to/claude"`。
- **认证失败 / 401**：先确认 Claude Code 本身能跑（例如 `claude -p "ok" --output-format json`）；本工具复用 `~/.claude/settings.json` 的模型与凭据。
- **总是超时**：调大 `total_timeout_s` / `stall_timeout_s`，或拆小任务；`effort` 太高会明显变慢。
- **skill 没被调用**：显式提 `claude-worker`；或把规则写进调用方的 `CLAUDE.md` / `AGENTS.md`；不同工具启用 skill 的方式略有差异（Gemini 激活时可能要求人工确认）。
- **找不到会话历史**：`-p` 会话不进 Claude Code 历史选择器；看 `~/.local/state/claude-worker/transcripts/` 里的 HTML，或 `claude --resume <id>`。

## License

[MIT](LICENSE) © 2026 Possessed6
