# mcptax — context-budget dashboard for Claude Code

A global view of what your Claude Code **extensions** cost you in context tokens,
weighted by how often you actually use them — so you can prune the dead weight
with **one safe, reversible click**, across MCP servers, plugins, and skills.

![dashboard](preview.png)

## Install

One line — clones to `~/.mcptax` and registers the `/mcptax` command:

```bash
curl -fsSL https://raw.githubusercontent.com/zkwasm/mcptax/main/install.sh | bash
```

Or from a clone:

```bash
git clone https://github.com/zkwasm/mcptax.git
cd mcptax && bash install.sh
```

The installer checks for [`uv`](https://docs.astral.sh/uv/) (it pulls `mcp` +
`tiktoken` on the fly — no venv to manage), writes the slash command to
`~/.claude/commands/mcptax.md` pointing at your checkout, and backs up any
existing one. Then run `/mcptax` in Claude Code. **Requirements:** `uv`,
Python 3.12+, macOS/Linux. **Uninstall:** `rm ~/.claude/commands/mcptax.md`.

## One-click pruning (all reversible unless noted)

| Extension | Action | Mechanism | Reversible |
|---|---|---|---|
| **Plugin** (its MCP + skills at once) | Disable / Enable | `enabledPlugins` in `settings.json` | ✅ |
| **Skill** (personal/project/plugin) | name-only / off / Restore | `skillOverrides` in `settings.json` | ✅ |
| **MCP from project `.mcp.json`** | Disable / Enable | `disabledMcpjsonServers` | ✅ |
| **Output style** | reset to Default | `outputStyle` | ✅ |
| **MCP in `~/.claude.json`** (user/local) | Make local / Delete | edit `~/.claude.json` | ⚠ via backup |

Every write goes through `edits.py`: **backup → modify a deep copy touching only the
target key → atomic write**, so all your other settings (hooks, permissions, …) are
preserved. Disabled items stay listed with an **Enable** button; an **Undo** banner
reverts the last change from its backup. Changes take effect after **`/reload-plugins`**
or a session restart (the banner says so). `name-only` keeps a skill usable via `/`
while dropping its description from the always-on context.

Two views, one local server (switch via the link at the top):

- **Budget** (`/`) — the fixed *context tax*: every MCP server's tool-definition
  cost vs how often you use it, with one-click pruning. (screenshot above)
- **Panorama** (`/panorama`) — the real *consumption*: total tokens, list-price
  cost, and breakdowns by project / model / month / tool — summed from the
  `usage` fields of **all** your sessions. (screenshot: `panorama.png`)

![panorama](panorama.png)

## Why

Every connected MCP server injects all of its tool definitions into the model's
context, on (potentially) every turn. With several servers this is a large,
silent "context tax", and past ~40–50 visible tools the model starts
mis-selecting tools (Cursor warns at ~40).

- *"A Claude Code session with 5–10 MCPs typically burns 50,000–67,000 tokens
  before the user types a first prompt."* — [getunblocked, MCP Token Cost 2026](https://getunblocked.com/blog/mcp-token-budget-autopsy/)
- *"Past ~50 visible tools the model starts picking the wrong one… Cursor has a
  soft ceiling of ~40."* — [codersera 2026](https://codersera.com/blog/best-mcp-servers-claude-code-cursor-2026/)

Existing tools **count** the tax. The missing piece — *what to cut* — is still
manual guesswork. `mcptax` makes it evidence-based by cross-referencing each
server's cost against your real call history mined from `~/.claude/projects/`.

## Use it

```
/mcptax                     # in Claude Code → opens the dashboard in your browser
```

or directly:

```
bash open-dashboard.sh      # launches the local dashboard (uv pulls deps)
python mcptax.py            # plain-text CLI report (no browser)
python mcptax.py --json     # machine-readable
```

**Lifecycle:** the local server is throwaway. The open page sends a heartbeat
every 5s; once you close the tab the heartbeat stops and the server **shuts
itself down ~10 min later** (configurable via `MCPTAX_IDLE`; no lingering
background process). If the backend goes away while a tab is still open, the
page shows a **Retry** overlay instead of a raw connection error. `Ctrl-C`
stops it immediately if you launched it in the foreground.

The dashboard shows:

- **Total context tax / turn**, and how much comes from global servers (paid in
  *every* project).
- **Reclaimable now** — token cost of servers you've never called.
- **Per-server table**: scope (global / local / both), tool count, tokens
  (computed from the real schema — see below), historical call count, and a
  recommendation:
  - 🔴 **Remove** — measured cost, never called → safe to remove
  - 🟡 **Review** — measured, rarely used → you decide
  - 🟢 **Keep** — meaningfully used
  - ⚪ **Unknown** — offline, schema not readable → cost shown as `—`
- **Per-project fixed cost**: what each project pays every turn (global + its
  local servers).
- A **Remove** button per server → safely edits `~/.claude.json`.

## How token cost is computed

Every token figure is computed from the server's **real tool schema** — each
tool's `name` + `description` + `inputSchema`, serialized and counted with the
`cl100k` tokenizer (a close proxy for Claude's; counts are estimates of the
exact API figure, but they're derived from the actual schema, not a guess).

| source | how | shown as |
|---|---|---|
| **live** | connected right now → real schema read & counted | exact number |
| **cached** | the real figure from the last time it *was* reachable, saved to `~/.cache/mcptax/cache.json` | exact number |
| **unknown** | offline / unreachable now — schema can't be read | `—` |

There is **no count-based guessing**: a server's schema must actually be read to
get a number. Local/LAN servers are often not running, so they show `—`; start
one once and hit **↻ Refresh** and its real cost is measured and cached, staying
exact even after it goes offline again. Only servers with a measured cost and
zero calls land in the high-confidence *Remove* bucket.

## Safety

Deletion **backs up `~/.claude.json` first** (`~/.claude.json.mcptax-bak-<ts>`),
removes only the named server from the global block and any project blocks, and
writes back **atomically**. A server you've used but that's merely offline right
now is protected (its usage history keeps it out of the "delete" bucket).
`tools/list` (used to read tool definitions) is a read-only metadata call.

Tested (`python test_dashboard.py`): delete touches only the target and never
corrupts the rest of the config; HTTP endpoints and the end-to-end delete flow
all pass against a temp copy — your real config is never used in tests.

## Honest caveats

- Token counts are **estimates** via the `cl100k` tokenizer (a proxy for
  Claude's); the **ranking and the usage counts are exact**.
- Claude Code defers tool schemas (loads on demand), so its *live* tax is lower
  than the full footprint shown — but a server you never use is pure waste
  regardless, which is exactly what the recommendation targets.
- "Never called" is a strong prune signal, not proof you'll never need it —
  candidates are suggestions, applied only when you click.

## Files

| file | role |
|---|---|
| `dashboard.py` | local web server + interactive HTML (Budget + Panorama) |
| `analyze.py` | per-server / per-project analysis + 4-way recommendation |
| `panorama.py` | all-sessions token + cost consumption model |
| `mcptax.py` | discovery, MCP connection, usage mining, token counting, CLI |
| `edits.py` | the single safe writer (backup → atomic write) for every change |
| `open-dashboard.sh` | detached launcher used by `/mcptax` |
| `install.sh` | one-shot installer for the slash command |
| `test_dashboard.py`, `test_edits.py`, `test_actions.py` | safety + behavior tests (incl. every button's API path) |

Install of the slash command: `~/.claude/commands/mcptax.md` (remove that file to
uninstall).
