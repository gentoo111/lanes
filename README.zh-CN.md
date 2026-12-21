# lanes

[English](README.md) | 中文

一个单文件 Python 3 调度工具，根据实时额度余量在 **Claude Code**、**Codex CLI**、**GitHub Copilot CLI** 和 **Antigravity CLI**（`agy`）之间自动调度非交互式 AI 编程任务。

## 解决什么问题

当你同时拥有多个 AI 编程订阅时，各家都有自己的额度限制。每次手动查哪家还有余量、或者代理跑到一半遇到 `429` / `usage limit reached` 后手动接续都很繁琐。

`lanes` 会读取各条线的额度用量，按任务类别把活派给余量最充足的线；如果执行中途触发额度用完，会自动把该线标成冷却，并把未完成的工作目录交接给下一条线继续做完。

## 环境要求

- macOS 或 Linux
- Python 3.10+（只用标准库，无第三方依赖）
- 以下任意一个或多个 CLI：
  - [Claude Code](https://docs.anthropic.com/en/docs/claude-code)（`claude`）
  - [Codex CLI](https://github.com/openai/codex)（`codex`）
  - GitHub Copilot CLI（`copilot`）
  - Antigravity CLI（`agy`）

不需要全部安装；未安装的 CLI 会显示为 `unknown`，调度时排在已知有余量的线之后。

## 安装

克隆仓库并把单文件入口 `lanes` 软链接到 `PATH`：

```bash
git clone https://github.com/gentoo111/lanes ~/src/lanes
mkdir -p ~/.local/bin
ln -sf ~/src/lanes/lanes ~/.local/bin/lanes
```

验证安装：

```bash
lanes --help
```

## 快速开始

查看各条线的 5 小时、周或月额度、冷却状态：

```bash
lanes status
lanes status --json
```

在 git worktree 里自动调度运行任务：

```bash
lanes run \
  --class bulk \
  --cwd /path/to/worktree \
  --brief ./task.md \
  --name fix-parser \
  -t 900 \
  -s 300
```

加 `--prefer codex`（或任一线）可在该线有余量时优先用它；用完照常切到本类的下一条线。

手动冷却或解除冷却：

```bash
lanes cool codex --until +2h
lanes cool claude --until 14:30
lanes uncool codex
```

## 五条线

| lane | 执行方式 | 额度读取方式 | 默认模型 |
|---|---|---|---|
| `claude` | `claude -p --model <opus\|sonnet> --dangerously-skip-permissions "<prompt>"` | `claude -p /usage --output-format stream-json ...`（最少间隔 180 秒，失败退避） | `hard`: `opus`；`bulk`/`play`: `sonnet` |
| `codex` | `codex exec --dangerously-bypass-approvals-and-sandbox --skip-git-repo-check -C <dir> -o <report> "<prompt>"` | 内置 `codex app-server` JSON-RPC（`account/rateLimits/read`，12 秒超时）；可用 `LANES_CODEX_QUOTA_CMD` 覆盖 | CLI 默认 |
| `copilot` | `copilot --no-auto-update --allow-all-tools --silent -p "<prompt>"` | `gh api /copilot_internal/user` | CLI 默认 |
| `agy-gemini` | `agy --dangerously-skip-permissions --model <model> --print-timeout <秒>s -p="<prompt>"` | `agy usage --json`（如配置了本地 CLIProxyAPI 则优先走管理 API），取 Gemini 组 | `gemini-4-neon-medium` |
| `agy-claude` | 同上 | 同上，取 Claude 组 | `hard`: `claude-opus-5-5-high`；`bulk`/`play`: `claude-sonnet-5-5-medium` |

用 `npm install -g @github/copilot` 安装官方 CLI。可复用现有 GitHub 登录，若 CLI 提示认证，运行 `copilot login`。用 `lanes run --prefer copilot --class bulk` 加上常规任务参数即可优先派给它。请确认 `gh` 与 Copilot 使用同一账号。`lanes status` 单独显示 Premium 月剩余比例和重置时间，读不到时显示 `unknown`，用尽时跳过。自定义类别会覆盖默认顺序，需在相应列表中加入 `"copilot"`。

- **缓存与并发锁**：额度读数缓存在 `$LANES_STATE_DIR/quota.json`，超过 3 分钟（180 秒）才按来源刷新，多会话并发时加文件锁去重。超过 15 分钟的旧读数按 `unknown` 处理。
- **CLIProxyAPI 可选**：不装 CLIProxyAPI 也能直接使用。如果本机配置了 `LANES_CPA_CONF`（或存在 `/opt/homebrew/etc/cliproxyapi.conf` / `LANES_CPA_KEY`），管理 key 仅在内存中使用；若配置里的 key 已被 bcrypt 哈希，会直接跳过请求（避免封 IP）并回退到 `agy usage --json`。

## 任务类别与排序

`lanes run --class <class>` 的调度规则：

1. 跳过冷却中的线，以及 5 小时已用 ≥ `90%` 或周已用 ≥ `95%` 的线。
2. 其余的线按**类别优先顺序**依次尝试（可在 `config.json` 里自定）。想先用光哪家的额度，就把它排在最前：不同大小的套餐，百分比没法直接比（大套餐的 10% 可能比小套餐的 80% 还多）。在 `config.json` 里设 `"sort": "weekly"`（或 `LANES_SORT=weekly`）则改为周已用最少的先上。
3. 周已用相同时按类别默认顺序：
   - `hard`：`claude(opus)` → `codex` → `copilot` → `agy-claude(opus)` → `agy-gemini`
   - `bulk`：`agy-gemini` → `copilot` → `codex` → `agy-claude(sonnet)` → `claude(sonnet)`
   - `play`：`agy-gemini` → `agy-claude(sonnet)` → `codex` → `claude(sonnet)`
4. 周排序模式下，有周读数的线优先，其次是只有月读数的 Copilot，最后是额度 `unknown` 的线。

可通过 `~/.config/lanes/config.json` 覆盖类别顺序或自定义类别：

```json
{
  "classes": {
    "hard": [["claude", "opus"], "codex", ["agy-claude", "opus"], "agy-gemini"],
    "fast": ["agy-gemini", ["claude", "sonnet"]]
  }
}
```

## 换线与交接提示词

每次尝试结束后，`lanes` 检查日志末尾（非 0 退出看最后 20 行，0 退出看最后 3 行）是否出现额度用完的特征（`usage limit`、`rate limit`、`quota exceeded/exhausted`、`RESOURCE_EXHAUSTED`、`HTTP 429`、中文「额度/配额/限流」等）。

命中额度用完时：

1. 从日志里的重置时间（Unix 秒、ISO-8601 或 `Resets in ...`）或重新读取的额度窗口计算冷却截止时间，读不到则冷却 1 小时。
2. 写入 `cooldowns.json`，并发会话也会跳过该线。
3. 在同一 `--cwd` 切换到下一条线，并在提示词开头附带交接说明（提示先看 `git status` 和 `git log`，接着完成剩余工作，不要从头重做）。

非额度原因的失败不会换线，直接返回该代理的退出码。

## Token 用量

每次尝试结束后，lanes 从该 CLI 自己的会话记录里读出用量并记下来，不靠模型自报。

- **Claude Code**：每次运行带一个 `--session-id`。用量是 `~/.claude/projects/*/<id>.jsonl` 加上该会话所有子代理的合计；同一条消息写了多次，只算一次。
- **Codex CLI**：读对应 `~/.codex/sessions/**/rollout-*.jsonl` 里最后一次的累计值。
- **Antigravity**：还没找到按次的 token 记录，这类尝试显示 `tokens unknown`。

每次尝试在 `~/.local/state/lanes/usage.jsonl` 写一行。每行字段相同：未缓存输入、缓存读、缓存写、输出、合计。

```bash
lanes usage                      # 最近几次尝试，表格形式
lanes usage --transcript 文件    # 用同一口径量任意 Claude Code 会话或子代理的记录
```

合计里包含每次请求的完整上下文，缓存读也算在内，所以长会话的消耗远大于它最后的上下文大小。要把直接派的子代理和 lanes 运行放在同一口径下比较，用 `--transcript`。

## 进程运行器

如果 `PATH` 上有 `brun`（或通过 `LANES_BRUN` 指定），`lanes` 会继续使用它；否则自动使用内置 Python 运行器，提供相同的保障：

- 硬截止时间（`-t`），
- 无输出卡死检测（`-s`，默认等于 `-t`），
- 超时或卡死时杀掉整个进程组（`SIGTERM` 后 `SIGKILL`），
- 输出实时写入 `~/.local/state/lanes/logs/lanes-<name>-<lane>.log`。

## 状态文件、配置与退出码

### 状态文件（默认在 `~/.local/state/lanes/`）

- `quota.json` — 额度缓存与退避状态
- `cooldowns.json` — 手动与自动冷却记录
- `logs/lanes-<name>-<lane>.log` — 完整运行日志（内置运行器）
- `runs/<name>.jsonl` — 每次尝试的记录（lane、模型、起止时间、退出码、是否换线）
- `runs/<name>.report.md` — 最终报告（`codex` 取 `-o`，`claude`/`agy`/`copilot` 取标准输出）

### 配置项

| 环境变量 / 文件 | 默认值 | 说明 |
|---|---|---|
| `LANES_STATE_DIR` | `~/.local/state/lanes` | 缓存、冷却、日志与报告目录 |
| `LANES_CONFIG` | `~/.config/lanes/config.json` | 可选 JSON 配置，覆盖各类别线序 |
| `LANES_5H_LIMIT` | `90` | 5 小时已用 ≥ 此百分比时跳过 |
| `LANES_WEEKLY_LIMIT` | `95` | 周已用 ≥ 此百分比时跳过 |
| `LANES_AGY_GEMINI_MODEL` | `gemini-4-neon-medium` | `agy-gemini` 使用的模型名 |
| `LANES_CODEX_MODEL` | `gpt-6.3-astra` | `codex` 使用的模型名（作为 `-m` 传入） |
| `LANES_AGY_OPUS_MODEL` | `claude-opus-5-5-high` | `agy-claude`（`opus` 档）使用的模型名 |
| `LANES_AGY_SONNET_MODEL` | `claude-sonnet-5-5-medium` | `agy-claude`（`sonnet` 档）使用的模型名 |
| `LANES_CODEX_QUOTA_CMD` | *(未设置；使用 `codex app-server`)* | 自定义命令，输出 `{"windows":[{"window_minutes":300,"used_percent":N,"resets_at":unix}, ...]}` |
| `LANES_CPA_CONF` | 存在 `/opt/homebrew/etc/cliproxyapi.conf` 时使用，否则无 | 可选 CLIProxyAPI 配置文件路径 |
| `LANES_CPA_KEY` | *(未设置)* | 可选 CLIProxyAPI 管理 key（覆盖配置文件） |
| `LANES_BRUN` | *(自动检测 `PATH` 上的 `brun`)* | `brun` 路径，或设为 `builtin` 强制使用内置运行器 |

### 退出码

- `0` — 执行成功
- `2` — 参数错误或同名任务正在运行
- `75` — 该类别下全部线不可用（冷却中或超阈值）
- `124` — 触发 `-t` 超时或 `-s` 卡死
- 其他非 0 — 代理 CLI 的非额度退出码

## 安全提示

`lanes run` 会跳过代理的交互式权限确认（Claude Code / Antigravity 使用 `--dangerously-skip-permissions`，Codex CLI 使用 `--dangerously-bypass-approvals-and-sandbox`）。请务必只在可丢弃的 git worktree 或沙箱目录中运行。

## 局限性

- 额度读取依赖各家 CLI 自带的用量接口（`claude -p /usage`、`codex app-server`、`agy usage --json`），上游格式变更可能导致读取失败（降级为 `unknown`）。
- Antigravity 的 Claude 额度池相对较小，耗尽后 `lanes` 会自动绕开它。

## 测试

离线单元测试（不调用真实 AI CLI、不联网）：

```bash
python3 -m unittest -v
```

## 参考与致谢

- `claude -p /usage` 的结构化解析与「至少间隔 180 秒 + 失败退避」策略参考了 [`egorpol/claude-orchestrator`](https://github.com/egorpol/claude-orchestrator)（MIT 协议，`skills/delegate/scripts/quota.py`），本仓库代码为独立重写。

## 许可证

[MIT](LICENSE)
