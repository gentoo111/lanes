# lanes

English | [中文](README.zh-CN.md)

A single-file Python 3 scheduler for running non-interactive AI coding tasks across **Claude Code**, **Codex CLI**, **GitHub Copilot CLI**, and **Antigravity CLI** (`agy`) based on live quota headroom.

## The Problem

If you pay for multiple AI coding subscriptions, each one enforces its own usage limits. Manually checking which subscription still has headroom—and recovering when an agent dies halfway through a task with a `429` or `usage limit reached` error—gets old fast.

`lanes` checks each CLI's current quota usage, dispatches your task to whichever lane has the most headroom for that task class, and if a lane hits a quota limit mid-run, puts that lane into cooldown and hands the half-finished worktree to the next lane automatically.

## Requirements

- macOS or Linux
- Python 3.10+ (standard library only, zero third-party dependencies)
- One or more of:
  - [Claude Code](https://docs.anthropic.com/en/docs/claude-code) (`claude`)
  - [Codex CLI](https://github.com/openai/codex) (`codex`)
  - GitHub Copilot CLI (`copilot`)
  - Antigravity CLI (`agy`)

You do not need all four installed—any missing CLI is simply marked `unknown` and skipped or tried last.

## Install

Clone the repository and symlink the single-file `lanes` executable onto your `PATH`:

```bash
git clone https://github.com/gentoo111/lanes ~/src/lanes
mkdir -p ~/.local/bin
ln -sf ~/src/lanes/lanes ~/.local/bin/lanes
```

Verify installation:

```bash
lanes --help
```

## Quick Start

Check current quota usage across all lanes:

```bash
lanes status
lanes status --json
```

Run a task brief inside a git worktree:

```bash
lanes run \
  --class bulk \
  --cwd /path/to/worktree \
  --brief ./task.md \
  --name fix-parser \
  -t 900 \
  -s 300
```

Add `--prefer codex` (or any lane) to try that lane first when it has quota; it still fails over to the rest of the class.

Manually cool down or clear cooldown on a lane:

```bash
lanes cool codex --until +2h
lanes cool claude --until 14:30
lanes uncool codex
```

## The Five Lanes

| Lane | Execution command | Quota reader | Default model |
|---|---|---|---|
| `claude` | `claude -p --model <opus\|sonnet> --dangerously-skip-permissions "<prompt>"` | `claude -p /usage --output-format stream-json ...` (min 180s interval + backoff on failure) | `hard`: `opus`; `bulk`/`play`: `sonnet` |
| `codex` | `codex exec --dangerously-bypass-approvals-and-sandbox --skip-git-repo-check -C <dir> -o <report> "<prompt>"` | Built-in `codex app-server` JSON-RPC (`account/rateLimits/read`, 12s timeout); overridable via `LANES_CODEX_QUOTA_CMD` | CLI default |
| `copilot` | `copilot --no-auto-update --allow-all-tools --silent -p "<prompt>"` | `gh api /copilot_internal/user` | CLI default |
| `agy-gemini` | `agy --dangerously-skip-permissions --model <model> --print-timeout <sec>s -p="<prompt>"` | `agy usage --json` (or optional local CLIProxyAPI management API if configured), Gemini group | `gemini-4-neon-medium` |
| `agy-claude` | Same as above | Same as above, Claude group | `hard`: `claude-opus-5-5-high`; `bulk`/`play`: `claude-sonnet-5-5-medium` |

Install the official CLI with `npm install -g @github/copilot`. Reuse your GitHub sign-in or run `copilot login` if prompted. Use `lanes run --prefer copilot --class bulk` with the usual task arguments. Keep `gh` and Copilot on the same account. `lanes status` reports monthly premium headroom and reset time separately, or `unknown` if unavailable. Exhausted monthly quota skips the lane. Custom class lists override the defaults, so include `"copilot"` in each applicable list.

- **Quota caching & locking**: Readings are cached in `$LANES_STATE_DIR/quota.json` for 3 minutes (`180s`). Per-source file locks prevent concurrent `lanes` invocations from hammering the same CLI. Readings older than 15 minutes are treated as `unknown`.
- **Optional CLIProxyAPI**: `lanes` works out of the box without CLIProxyAPI. If you run CLIProxyAPI locally and configure `LANES_CPA_CONF` (or have `/opt/homebrew/etc/cliproxyapi.conf` or `LANES_CPA_KEY`), `lanes` reads the management key in memory only, skips bcrypt-hashed keys without sending a request (avoiding IP bans), and falls back to `agy usage --json` on any error.

## Classes and Ordering

When `lanes run --class <class>` picks a lane:

1. Lanes currently in cooldown, or at/above the 5-hour (`90%`) or weekly (`95%`) threshold, are skipped.
2. The remaining lanes are tried in the **class priority order** below (or your own order from `config.json`). Put the quota you want burned first at the top: usage percentages are not comparable across plans of different sizes (10% of a large plan can be more work than 80% of a small one).
3. Set `"sort": "weekly"` in `config.json` (or `LANES_SORT=weekly`) to instead try the lane with the least weekly usage first, ties broken by class order. Default class orders:
   - `hard`: `claude(opus)` → `codex` → `copilot` → `agy-claude(opus)` → `agy-gemini`
   - `bulk`: `agy-gemini` → `copilot` → `codex` → `agy-claude(sonnet)` → `claude(sonnet)`
   - `play`: `agy-gemini` → `agy-claude(sonnet)` → `codex` → `claude(sonnet)`
4. In weekly mode, lanes with weekly readings come first, followed by monthly-only Copilot and then lanes with unknown quota.

You can override class orders or define custom classes in `~/.config/lanes/config.json`:

```json
{
  "classes": {
    "hard": [["claude", "opus"], "codex", ["agy-claude", "opus"], "agy-gemini"],
    "fast": ["agy-gemini", ["claude", "sonnet"]]
  }
}
```

## Continue-Prompt on Failover

After each attempt finishes, `lanes` inspects the tail of the log (last 20 lines on non-zero exit, last 3 lines on exit 0) for quota exhaustion patterns (`usage limit`, `rate limit`, `quota exceeded/exhausted`, `RESOURCE_EXHAUSTED`, `HTTP 429`, etc.).

If quota exhaustion is detected:

1. `lanes` computes a cooldown expiry from any reset timestamp/duration in the log, or by re-reading that lane's quota, falling back to 1 hour.
2. It records the cooldown in `cooldowns.json` so other `lanes` processes also skip the exhausted lane.
3. It switches to the next lane in the same `--cwd` and prepends a handoff instruction to your brief:
   > *The previous agent stopped partway through after hitting a quota limit. Check git status and git log first, then finish the remaining work without starting over.*

Non-quota failures (for example, a build or test error returning exit code 1) do **not** trigger failover; `lanes` exits with that code immediately.

## Token Usage

After every attempt, lanes reads the token count from that CLI's own transcript and records it. The model is never asked to report its own usage.

- **Claude Code**: each run gets a `--session-id`. Usage is summed from `~/.claude/projects/*/<id>.jsonl` plus the session's subagents. A message written more than once is counted once.
- **Codex CLI**: lanes takes the last running total from the matching `~/.codex/sessions/**/rollout-*.jsonl`.
- **Antigravity**: no per-run token record has been found yet, so these attempts show `tokens unknown`.

Each attempt adds one row to `~/.local/state/lanes/usage.jsonl`. Every row uses the same fields: input (uncached), cache read, cache write, output and total.

```bash
lanes usage                      # recent attempts as a table
lanes usage --transcript FILE    # measure any Claude Code session or subagent transcript the same way
```

Totals count every request's full context, including cache reads. A long session therefore costs far more than its final context size. Use `--transcript` to put a directly dispatched subagent on the same scale as a lanes run.

## Process Runner

If `brun` is found on `PATH` (or set via `LANES_BRUN`), `lanes` delegates execution to it. Otherwise `lanes` uses its built-in Python runner, which enforces:

- a hard wall-clock deadline (`-t SECONDS`),
- a stall timeout (`-s SECONDS`, no stdout/stderr output for N seconds; defaults to `-t`),
- full process-group termination (`SIGTERM` then `SIGKILL`) on timeout or stall, and
- live log teeing to `~/.local/state/lanes/logs/lanes-<name>-<lane>.log`.

## State Files, Configuration, and Exit Codes

### State files (under `$LANES_STATE_DIR`, default `~/.local/state/lanes/`)

- `quota.json` — cached quota readings and per-source backoff metadata
- `cooldowns.json` — active manual and automatic cooldowns
- `logs/lanes-<name>-<lane>.log` — full stdout+stderr logs (when using the built-in runner)
- `runs/<name>.jsonl` — append-only attempt history (lane, model, timestamps, exit code, failover details)
- `runs/<name>.report.md` — final report (`codex -o` output, or stdout for `claude`/`agy`/`copilot`)

### Configuration

| Variable / File | Default | Description |
|---|---|---|
| `LANES_STATE_DIR` | `~/.local/state/lanes` | Directory for cache, cooldowns, logs, and run reports |
| `LANES_CONFIG` | `~/.config/lanes/config.json` | Optional JSON file overriding lane order per class |
| `LANES_5H_LIMIT` | `90` | Skip a lane when 5-hour usage is `>=` this percentage |
| `LANES_WEEKLY_LIMIT` | `95` | Skip a lane when weekly usage is `>=` this percentage |
| `LANES_AGY_GEMINI_MODEL` | `gemini-4-neon-medium` | Model name for `agy-gemini` |
| `LANES_CODEX_MODEL` | `gpt-6.3-astra` | Model name for `codex` (passed as `-m`) |
| `LANES_AGY_OPUS_MODEL` | `claude-opus-5-5-high` | Model name for `agy-claude` (`opus` tier) |
| `LANES_AGY_SONNET_MODEL` | `claude-sonnet-5-5-medium` | Model name for `agy-claude` (`sonnet` tier) |
| `LANES_CODEX_QUOTA_CMD` | *(unset; uses `codex app-server`)* | Custom command printing `{"windows":[{"window_minutes":300,"used_percent":N,"resets_at":unix}, ...]}` |
| `LANES_CPA_CONF` | `/opt/homebrew/etc/cliproxyapi.conf` if present, else none | Optional CLIProxyAPI config path |
| `LANES_CPA_KEY` | *(unset)* | Optional CLIProxyAPI management key (overrides config file) |
| `LANES_BRUN` | *(auto-detect `brun` on `PATH`)* | Path to `brun`, or `builtin` to force the built-in runner |

### Exit codes

- `0` — command succeeded
- `2` — invalid arguments or concurrent run with the same `--name`
- `75` — all lanes in the class are exhausted or cooling down (`EX_TEMPFAIL`)
- `124` — agent hit `-t` deadline or `-s` stall timeout
- other non-zero — exit code from the agent CLI (non-quota failure)

## Safety Note

`lanes run` invokes agents non-interactively with permission prompts bypassed (`--dangerously-skip-permissions` for Claude Code and Antigravity, `--dangerously-bypass-approvals-and-sandbox` for Codex CLI). Always point `--cwd` at a disposable git worktree or sandboxed directory, never at an unsaved working copy or sensitive directory.

## Limitations

- Quota readers depend on each CLI's own usage interface (`claude -p /usage`, `codex app-server`, `agy usage --json`), which upstream vendors may change without notice.
- Antigravity's Claude quota pool is relatively small compared to its Gemini pool; if it fills up quickly, `lanes` will automatically route around it.

## Testing

Run the offline unit test suite (no real AI CLIs or network access required):

```bash
python3 -m unittest -v
```

## Credits

- The headless `claude -p /usage` parsing approach and minimum-interval + failure-backoff strategy were learned from [`egorpol/claude-orchestrator`](https://github.com/egorpol/claude-orchestrator) (MIT License, `skills/delegate/scripts/quota.py`). The implementation here was written from scratch.

## License

[MIT](LICENSE)
