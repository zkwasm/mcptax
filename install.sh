#!/usr/bin/env bash
# mcptax installer — registers the /mcptax slash command for Claude Code.
#
#   curl -fsSL https://raw.githubusercontent.com/zkwasm/mcptax/main/install.sh | bash
#   # or, from a clone:
#   bash install.sh
#
# It (1) checks for `uv`, (2) makes sure the code is on disk, and (3) writes
# ~/.claude/commands/mcptax.md pointing at that checkout. Re-runnable; backs up
# any existing command file. Uninstall: rm ~/.claude/commands/mcptax.md
set -euo pipefail

REPO="${MCPTAX_REPO:-https://github.com/zkwasm/mcptax.git}"
DEST="${MCPTAX_DIR:-$HOME/.mcptax}"
CMD_DIR="$HOME/.claude/commands"
CMD_FILE="$CMD_DIR/mcptax.md"

say() { printf '%s\n' "$*"; }

say "mcptax installer"

# 1) uv is required (it pulls mcp + tiktoken on the fly — no venv to manage)
if ! command -v uv >/dev/null 2>&1; then
  say "✗ 'uv' is not installed."
  say "  Install it, then re-run:  curl -LsSf https://astral.sh/uv/install.sh | sh"
  exit 1
fi

# 2) locate or fetch the code
if [ -f "$(pwd)/open-dashboard.sh" ] && [ -f "$(pwd)/dashboard.py" ]; then
  DEST="$(pwd)"                                   # running from inside a clone
  say "• Using current directory: $DEST"
elif [ -f "$DEST/open-dashboard.sh" ]; then
  say "• Found existing checkout: $DEST (updating)"
  git -C "$DEST" pull --ff-only || say "  (skipped update — not a git checkout)"
else
  say "• Cloning $REPO -> $DEST"
  git clone --depth 1 "$REPO" "$DEST"
fi

# 3) write the slash command (back up any existing one)
mkdir -p "$CMD_DIR"
if [ -f "$CMD_FILE" ]; then
  bak="$CMD_FILE.bak-$(date +%Y%m%d-%H%M%S)"
  cp "$CMD_FILE" "$bak"
  say "• Backed up existing command -> $bak"
fi

cat > "$CMD_FILE" <<EOF
---
description: Open the MCP token-budget dashboard (global view + per-project cost + click-to-delete)
---
Launch the mcptax token-budget dashboard for the user.

Run this launcher in the background (it starts a local web server, opens the
browser, and keeps running until stopped), then tell the user the URL it prints:

    bash $DEST/open-dashboard.sh

The dashboard shows global context-token cost, per-project fixed cost, and lets
the user click to prune unused servers / plugins / skills (with automatic backups).
EOF

say "✓ Installed."
say "  command : $CMD_FILE"
say "  code    : $DEST"
say ""
say "In Claude Code, run:  /mcptax"
say "Or directly:          bash $DEST/open-dashboard.sh"
