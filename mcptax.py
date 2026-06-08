#!/usr/bin/env python3
"""mcptax — usage-weighted MCP tool-budget advisor for Claude Code.

Every MCP server you connect injects ALL of its tool definitions into the
model's context on (potentially) every turn. With many servers this is a large,
silent "context tax" — and it also degrades tool selection past ~40-50 tools.

Existing tools COUNT this tax. The missing piece is deciding what to cut: this
advisor cross-references each server's token cost against how often you actually
called its tools (mined from your real Claude Code session history), so pruning
is evidence-based instead of guesswork:

    "server X costs ~N tokens/turn and you have NEVER called it -> disable it."

Token counts are estimates via the cl100k tokenizer (a proxy for Claude's), so
treat absolute numbers as ballpark; the ranking and usage counts are exact.

Usage:
    python mcptax.py                 # full report on your Claude Code config
    python mcptax.py --no-connect    # usage-only (skip network; no token costs)
    python mcptax.py --json          # machine-readable output
"""
from __future__ import annotations

import argparse
import asyncio
import glob
import json
import os
import sys
from collections import Counter
from dataclasses import dataclass, field

CLAUDE_JSON = os.path.expanduser("~/.claude.json")
DESKTOP_CFG = os.path.expanduser(
    "~/Library/Application Support/Claude/claude_desktop_config.json"
)
PROJECTS_GLOB = os.path.expanduser("~/.claude/projects/**/*.jsonl")

# Past this many concurrently-visible tools, model tool-selection accuracy is
# widely reported to degrade (Cursor warns ~40; quality drops well before 50).
TOOL_DANGER_THRESHOLD = 40


# ---------------------------------------------------------------------------
# token estimation
# ---------------------------------------------------------------------------
def make_token_counter():
    """Return fn(str)->int. Uses tiktoken if present, else a ~chars/4 fallback."""
    try:
        import tiktoken
        enc = tiktoken.get_encoding("cl100k_base")
        return lambda s: len(enc.encode(s)), "cl100k"
    except Exception:
        return lambda s: max(1, len(s) // 4), "chars/4"


def tool_def_text(name: str, description: str | None, schema) -> str:
    """The text that actually lands in context for one tool definition."""
    return json.dumps(
        {"name": name, "description": description or "", "input_schema": schema or {}},
        ensure_ascii=False,
    )


# ---------------------------------------------------------------------------
# config discovery
# ---------------------------------------------------------------------------
@dataclass
class Server:
    name: str
    config: dict
    source: str
    tools: list = field(default_factory=list)   # list of (name, desc, schema)
    error: str | None = None
    tokens: int = 0
    calls: int = 0


def discover_servers() -> list[Server]:
    """Collect unique MCP servers from Claude Code + Claude Desktop configs."""
    found: dict[str, Server] = {}

    def add(name, cfg, source):
        if name not in found:        # first definition wins; note dupes in source
            found[name] = Server(name=name, config=cfg, source=source)

    if os.path.exists(CLAUDE_JSON):
        d = json.load(open(CLAUDE_JSON))
        for n, c in (d.get("mcpServers") or {}).items():
            add(n, c, "claude.json:global")
        for proj, pcfg in (d.get("projects") or {}).items():
            for n, c in (pcfg.get("mcpServers") or {}).items():
                add(n, c, "claude.json:project")
    if os.path.exists(DESKTOP_CFG):
        d = json.load(open(DESKTOP_CFG))
        for n, c in (d.get("mcpServers") or {}).items():
            add(n, c, "claude_desktop")

    _discover_plugin_servers(add)
    return list(found.values())


def _subst_plugin_root(cfg, root):
    def sub(x):
        if isinstance(x, str):
            return x.replace("${CLAUDE_PLUGIN_ROOT}", root)
        if isinstance(x, list):
            return [sub(i) for i in x]
        if isinstance(x, dict):
            return {k: sub(v) for k, v in x.items()}
        return x
    return sub(cfg)


def _discover_plugin_servers(add):
    """MCP servers contributed by enabled plugins (declared in each plugin's
    .claude-plugin/plugin.json `mcpServers`, with ${CLAUDE_PLUGIN_ROOT} expanded).
    Enabled plugins are listed in ~/.claude/settings.json `enabledPlugins` and are
    user-scope, so they load in every project — like global servers."""
    settings = os.path.expanduser("~/.claude/settings.json")
    cache = os.path.expanduser("~/.claude/plugins/cache")
    try:
        enabled = (json.load(open(settings)).get("enabledPlugins") or {})
    except Exception:
        return
    for key, on in enabled.items():
        if not on:
            continue
        plugin, _, market = key.partition("@")
        market = market or plugin
        pdir = os.path.join(cache, market, plugin)
        if not os.path.isdir(pdir):
            continue
        vers = [v for v in os.listdir(pdir) if os.path.isdir(os.path.join(pdir, v))]

        def in_use(v):
            iu = os.path.join(pdir, v, ".in_use")
            try:
                return os.path.isdir(iu) and bool(os.listdir(iu))
            except Exception:
                return False
        chosen = next((v for v in sorted(vers, reverse=True) if in_use(v)), None)
        chosen = chosen or (sorted(vers)[-1] if vers else None)
        if not chosen:
            continue
        root = os.path.join(pdir, chosen)
        man_path = os.path.join(root, ".claude-plugin", "plugin.json")
        try:
            man = json.load(open(man_path))
        except Exception:
            continue
        for skey, cfg in (man.get("mcpServers") or {}).items():
            add(f"plugin_{plugin}_{skey}", _subst_plugin_root(cfg, root),
                f"plugin:{plugin}")


# ---------------------------------------------------------------------------
# tool listing (connect to each server, read-only tools/list)
# ---------------------------------------------------------------------------
def _root_cause(e: BaseException) -> str:
    """Unwrap ExceptionGroup / chained errors to a readable cause."""
    seen = 0
    while seen < 6:
        sub = getattr(e, "exceptions", None)
        if sub:
            e = sub[0]
        elif e.__cause__ is not None:
            e = e.__cause__
        else:
            break
        seen += 1
    return f"{type(e).__name__}: {e}"


async def list_tools_for(server: Server, timeout: float) -> None:
    from mcp import ClientSession

    cfg = server.config
    kind = cfg.get("type") or ("http" if cfg.get("url") else "stdio")

    async def run():
        if kind in ("http", "streamable-http", "sse"):
            from mcp.client.streamable_http import streamablehttp_client
            async with streamablehttp_client(cfg["url"]) as (r, w, _):
                async with ClientSession(r, w) as s:
                    await s.initialize()
                    return (await s.list_tools()).tools
        else:
            from mcp import StdioServerParameters
            from mcp.client.stdio import stdio_client
            params = StdioServerParameters(
                command=cfg["command"], args=cfg.get("args", []),
                env={**os.environ, **(cfg.get("env") or {})},
            )
            devnull = open(os.devnull, "w")  # silence the server's own stderr logs
            async with stdio_client(params, errlog=devnull) as (r, w):
                async with ClientSession(r, w) as s:
                    await s.initialize()
                    return (await s.list_tools()).tools

    try:
        tools = await asyncio.wait_for(run(), timeout=timeout)
        server.tools = [(t.name, t.description, t.inputSchema) for t in tools]
    except Exception as e:
        server.error = _root_cause(e)[:120]


async def gather_tools(servers: list[Server], timeout: float) -> None:
    await asyncio.gather(*(list_tools_for(s, timeout) for s in servers))


# ---------------------------------------------------------------------------
# usage mining from session history
# ---------------------------------------------------------------------------
def scan_usage() -> Counter:
    """Count tool_use invocations per fully-qualified tool name across history.

    Claude Code logs the same assistant message many times (resumes replay
    history), so we dedupe by the API `message.id` and count each message's
    tool_use blocks once — otherwise call counts are inflated ~2x.
    """
    counts: Counter = Counter()
    seen: set = set()
    for path in glob.glob(PROJECTS_GLOB, recursive=True):
        try:
            with open(path, encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    if '"tool_use"' not in line:
                        continue
                    try:
                        rec = json.loads(line)
                    except Exception:
                        continue
                    msg = rec.get("message")
                    if not isinstance(msg, dict):
                        continue
                    mid = msg.get("id") or rec.get("uuid")
                    if mid in seen:
                        continue
                    seen.add(mid)
                    content = msg.get("content")
                    if not isinstance(content, list):
                        continue
                    for b in content:
                        if isinstance(b, dict) and b.get("type") == "tool_use":
                            counts[b.get("name", "")] += 1
        except Exception:
            continue
    return counts


# ---------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------
def build_report(servers, usage, count_tokens, token_method, connected):
    for s in servers:
        s.tokens = sum(count_tokens(tool_def_text(n, d, sc)) for n, d, sc in s.tools)
        # MCP tool calls are recorded as mcp__<server>__<tool>
        prefix = f"mcp__{s.name}__"
        s.calls = sum(c for name, c in usage.items() if name.startswith(prefix))

    total_tools = sum(len(s.tools) for s in servers)
    total_tokens = sum(s.tokens for s in servers)
    return {
        "servers": servers,
        "total_tools": total_tools,
        "total_tokens": total_tokens,
        "token_method": token_method,
        "connected": connected,
    }


def print_report(rep):
    servers = sorted(rep["servers"], key=lambda s: s.tokens, reverse=True)
    tm = rep["token_method"]
    print("\n  MCP TOOL-BUDGET REPORT")
    print("  " + "=" * 68)
    print(f"  servers discovered : {len(servers)}")
    print(f"  tools (reachable)  : {rep['total_tools']}")
    print(f"  context tax/turn   : ~{rep['total_tokens']:,} tokens  (est. {tm}, all tool defs)")
    if rep["total_tools"] > TOOL_DANGER_THRESHOLD:
        print(f"  ⚠ over {TOOL_DANGER_THRESHOLD} concurrently-visible tools — tool selection likely degrading")
    print()
    print(f"  {'server':<22}{'tools':>6}{'~tokens':>10}{'calls':>9}  status")
    print("  " + "-" * 68)
    for s in servers:
        status = "ok" if not s.error else f"unreachable ({s.error.split(':')[0]})"
        print(f"  {s.name[:21]:<22}{len(s.tools):>6}{s.tokens:>10,}{s.calls:>9}  {status}")

    # prune candidates: reachable, has cost, zero historical usage
    prune = [s for s in servers if s.tools and s.tokens > 0 and s.calls == 0]
    prune.sort(key=lambda s: s.tokens, reverse=True)
    print()
    if prune:
        reclaim = sum(s.tokens for s in prune)
        print(f"  PRUNE CANDIDATES — never called in your history, ~{reclaim:,} tokens/turn reclaimable:")
        for s in prune:
            print(f"    • {s.name}  (~{s.tokens:,} tok, {len(s.tools)} tools, 0 calls)  [{s.source}]")
        print("\n  To disable a server in Claude Code:  claude mcp remove <name>")
        print("  (or delete it from the mcpServers block in ~/.claude.json)")
    else:
        print("  No zero-usage reachable servers — nothing obviously safe to prune.")

    unreachable = [s for s in servers if s.error]
    if unreachable:
        print(f"\n  Note: {len(unreachable)} server(s) could not be probed for token cost "
              f"(offline/auth/timeout); usage counts still shown above.")


def main():
    ap = argparse.ArgumentParser(description="Usage-weighted MCP tool-budget advisor")
    ap.add_argument("--no-connect", action="store_true",
                    help="skip connecting to servers (usage only, no token costs)")
    ap.add_argument("--timeout", type=float, default=20.0,
                    help="per-server connect timeout seconds (default 20)")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args()

    import logging
    logging.disable(logging.INFO)  # quiet MCP client/server chatter

    servers = discover_servers()
    if not servers:
        print("No MCP servers found in ~/.claude.json or Claude Desktop config.")
        return
    usage = scan_usage()
    count_tokens, token_method = make_token_counter()

    connected = False
    if not args.no_connect:
        try:
            asyncio.run(gather_tools(servers, args.timeout))
            connected = True
        except Exception as e:
            print(f"(connection phase failed: {e}; falling back to usage-only)", file=sys.stderr)

    rep = build_report(servers, usage, count_tokens, token_method, connected)

    if args.json:
        out = {
            "total_tools": rep["total_tools"],
            "total_tokens": rep["total_tokens"],
            "token_method": rep["token_method"],
            "servers": [
                {"name": s.name, "tools": len(s.tools), "tokens": s.tokens,
                 "calls": s.calls, "source": s.source, "error": s.error}
                for s in rep["servers"]
            ],
        }
        print(json.dumps(out, indent=2, ensure_ascii=False))
    else:
        print_report(rep)


if __name__ == "__main__":
    main()
