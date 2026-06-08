"""Analysis backend for the mcptax dashboard.

Builds a global picture of MCP context cost:
  - every configured server, its scope (global / which projects), token cost,
    and real historical usage;
  - per-project fixed token cost (global servers + that project's local servers);
  - a recommendation per server: delete / consider / keep.

Token cost per server comes from the best source available, in order:
  live    — connected right now, exact
  cached  — exact figure captured last time the server was reachable (on disk)
  usage   — estimate: (distinct tools seen in history) x (avg tokens/tool)
  typical — rough placeholder for a server we've never seen reachable or used
The source is reported per server so estimates are never mistaken for measured.
"""
from __future__ import annotations

import asyncio
import json
import os
from collections import Counter

import mcptax  # reuse discovery / connect / usage / token-count helpers

CLAUDE_JSON = os.path.expanduser("~/.claude.json")
DESKTOP_CFG = mcptax.DESKTOP_CFG
CACHE_FILE = os.path.expanduser("~/.cache/mcptax/cache.json")

# recommendation thresholds
CONSIDER_MAX_CALLS = 5
CONSIDER_MIN_TOKENS = 200

_TOOLCACHE: dict[str, dict] = {}     # this-process live connection results
_USAGE_CACHE: Counter | None = None  # scanning 100s of MB of logs is slow; cache it


# ---------------------------------------------------------------------------
# disk cache: remember a server's token cost from whenever it was last reachable
# ---------------------------------------------------------------------------
def _load_disk() -> dict:
    try:
        return json.load(open(CACHE_FILE, encoding="utf-8"))
    except Exception:
        return {}


def _save_disk(cache: dict) -> None:
    try:
        os.makedirs(os.path.dirname(CACHE_FILE), exist_ok=True)
        json.dump(cache, open(CACHE_FILE, "w", encoding="utf-8"))
    except Exception:
        pass


def _config_scopes():
    """Return (global_names:set, project_to_names:dict[path -> set])."""
    global_names: set[str] = set()
    proj: dict[str, set] = {}
    if os.path.exists(CLAUDE_JSON):
        d = json.load(open(CLAUDE_JSON))
        global_names |= set((d.get("mcpServers") or {}).keys())
        for path, cfg in (d.get("projects") or {}).items():
            names = set((cfg.get("mcpServers") or {}).keys())
            mcpjson = os.path.join(path, ".mcp.json")
            if os.path.isfile(mcpjson):
                try:
                    names |= set((json.load(open(mcpjson)).get("mcpServers") or {}).keys())
                except Exception:
                    pass
            if names:
                proj[path] = names
    if os.path.exists(DESKTOP_CFG):
        try:
            d = json.load(open(DESKTOP_CFG))
            global_names |= set((d.get("mcpServers") or {}).keys())
        except Exception:
            pass
    return global_names, proj


def _categorize(calls, tokens, measured):
    if not measured:
        return "unknown"            # never connected -> no real schema -> no cost
    if calls == 0:
        return "delete"             # measured cost, never used -> safe to remove
    if calls <= CONSIDER_MAX_CALLS and tokens >= CONSIDER_MIN_TOKENS:
        return "consider"
    return "keep"


def _settings_state():
    """Current disable state from ~/.claude/settings.json."""
    try:
        s = json.load(open(os.path.expanduser("~/.claude/settings.json"), encoding="utf-8"))
    except Exception:
        s = {}
    return {
        "enabledPlugins": s.get("enabledPlugins") or {},
        "skillOverrides": s.get("skillOverrides") or {},
        "disabledMcpjson": set(s.get("disabledMcpjsonServers") or []),
        "outputStyle": s.get("outputStyle"),
    }


def _plugin_enabled(state, plugin):
    for k, on in state["enabledPlugins"].items():
        if k.split("@")[0] == plugin:
            return bool(on)
    return True


def _mcpjson_servers():
    """Server names declared in project-root .mcp.json files (reversibly disable-able)."""
    names = set()
    try:
        projects = json.load(open(CLAUDE_JSON)).get("projects") or {}
    except Exception:
        projects = {}
    for path in projects:
        mj = os.path.join(path, ".mcp.json")
        if os.path.isfile(mj):
            try:
                names |= set((json.load(open(mj)).get("mcpServers") or {}).keys())
            except Exception:
                pass
    return names


def _fm(txt, key):
    import re
    m = re.search(r"^---\n(.*?)\n---", txt, re.S)
    if not m:
        return ""
    f = re.search(rf"{key}:\s*(.*)", m.group(1))
    return f.group(1).strip() if f else ""


def _enum_skills(state, count_tokens):
    """Every skill (personal, project, plugin) with the settings key that toggles it.
    Personal/project use the bare name; plugin skills use '<plugin>:<name>'. Each is
    disable-able via skillOverrides (reversible)."""
    import glob
    H = os.path.expanduser("~/.claude")
    out = {}

    def add(key, name, kind, plugin, txt):
        if key in out:
            return
        out[key] = {"name": name, "key": key, "kind": kind, "plugin": plugin,
                    "tokens": count_tokens(_fm(txt, "name") + " " + _fm(txt, "description")),
                    "override": state["skillOverrides"].get(key, "on")}

    for base, kind in [(H + "/skills", "personal"),
                       (os.path.join(os.getcwd(), ".claude", "skills"), "project")]:
        for f in glob.glob(base + "/**/SKILL.md", recursive=True):
            try:
                txt = open(f, encoding="utf-8", errors="ignore").read()
            except Exception:
                continue
            nm = _fm(txt, "name") or os.path.basename(os.path.dirname(f))
            add(nm, nm, kind, None, txt)

    for f in glob.glob(H + "/plugins/cache/*/*/*/skills/**/SKILL.md", recursive=True):
        parts = f.split(os.sep)
        try:
            plugin = parts[parts.index("cache") + 2]
        except Exception:
            plugin = "?"
        try:
            txt = open(f, encoding="utf-8", errors="ignore").read()
        except Exception:
            continue
        nm = _fm(txt, "name") or os.path.basename(os.path.dirname(f))
        add(f"{plugin}:{nm}", nm, "plugin", plugin, txt)

    return sorted(out.values(), key=lambda s: s["tokens"], reverse=True)


def _enum_plugins(state, by_name, count_tokens):
    """Each enabled/disabled plugin + the always-on tokens it contributes (its MCP
    servers' schemas + its skills' descriptions). Disabling a plugin reclaims all of it."""
    import glob
    H = os.path.expanduser("~/.claude")
    out = []
    for key, on in state["enabledPlugins"].items():
        name = key.split("@")[0]
        mcp_tok = sum(r["tokens"] or 0 for r in by_name.values() if r.get("plugin") == name)
        seen = {}
        for f in glob.glob(f"{H}/plugins/cache/*/{name}/*/skills/**/SKILL.md", recursive=True):
            sk = os.path.basename(os.path.dirname(f))
            if sk in seen:
                continue
            try:
                txt = open(f, encoding="utf-8", errors="ignore").read()
            except Exception:
                continue
            seen[sk] = count_tokens(_fm(txt, "name") + " " + _fm(txt, "description"))
        skill_tok = sum(seen.values())
        out.append({"key": key, "name": name, "enabled": bool(on), "skills": len(seen),
                    "tokens": mcp_tok + skill_tok, "mcp_tokens": mcp_tok, "skill_tokens": skill_tok})
    return sorted(out, key=lambda p: p["tokens"], reverse=True)


def analyze(timeout: float = 15.0, refresh: bool = False) -> dict:
    global _USAGE_CACHE
    servers = mcptax.discover_servers()
    count_tokens, token_method = mcptax.make_token_counter()

    if refresh or _USAGE_CACHE is None:
        _USAGE_CACHE = mcptax.scan_usage()
    usage = _USAGE_CACHE

    if refresh or not _TOOLCACHE:
        try:
            asyncio.run(mcptax.gather_tools(servers, timeout))
        except Exception:
            pass
        for s in servers:
            # token cost from the REAL tool schema: name + description + inputSchema
            toks = sum(count_tokens(mcptax.tool_def_text(n, d, sc)) for n, d, sc in s.tools)
            _TOOLCACHE[s.name] = {"tokens": toks, "tools": len(s.tools), "error": s.error}

    # persist any live (schema-measured) results so they stay exact when offline
    disk = _load_disk()
    for name, c in _TOOLCACHE.items():
        if c.get("error") is None and c.get("tools", 0) > 0:
            disk[name] = {"tokens": c["tokens"], "tools": c["tools"]}
    _save_disk(disk)

    global_names, proj_names = _config_scopes()
    state = _settings_state()
    mcpjson_names = _mcpjson_servers()        # servers declared in project .mcp.json files
    by_name: dict[str, dict] = {}
    for s in servers:
        c = _TOOLCACHE.get(s.name, {})
        calls = sum(cnt for n, cnt in usage.items() if n.startswith(f"mcp__{s.name}__"))

        # Only ever report a token cost computed from the real schema (live now,
        # or cached from a time the server was reachable). No count-based guesses.
        if c.get("error") is None and c.get("tools", 0) > 0:
            tokens, ntools, source, measured = c["tokens"], c["tools"], "live", True
        elif s.name in disk:
            tokens, ntools, source, measured = disk[s.name]["tokens"], disk[s.name]["tools"], "cached", True
        else:
            tokens, ntools, source, measured = None, None, "unknown", False

        is_plugin = (s.source or "").startswith("plugin:")
        plugin = s.source.split(":", 1)[1] if is_plugin else None
        if is_plugin:                       # enabled plugins are user-scope -> every project
            scope, is_global, in_projects = "plugin", True, []
            disable_via = "plugin"
            disabled = not _plugin_enabled(state, plugin)
        else:
            in_projects = sorted(p for p, names in proj_names.items() if s.name in names)
            is_global = s.name in global_names
            scope = "global" if is_global and not in_projects else (
                "both" if is_global else "local")
            if s.name in mcpjson_names:      # from project .mcp.json -> reversible disable
                disable_via = "mcpjson"
                disabled = s.name in state["disabledMcpjson"]
            else:                            # in ~/.claude.json -> delete / make-local only
                disable_via = "config"
                disabled = False
        by_name[s.name] = {
            "name": s.name,
            "scope": scope,
            "is_global": is_global,
            "plugin": plugin,
            "projects": in_projects,
            "tools": ntools,
            "tokens": tokens,
            "calls": calls,
            "source": source,
            "measured": measured,
            "disable_via": disable_via,
            "disabled": disabled,
            "category": ("disabled" if disabled else _categorize(calls, tokens or 0, measured)),
        }

    # servers loaded on every project = config globals + plugin-provided servers
    global_loaded = global_names | {n for n, r in by_name.items() if r["is_global"]}
    projects = []
    for path, names in sorted(proj_names.items()):
        active = [n for n in (global_loaded | names) if n in by_name]
        projects.append({
            "path": path,
            "name": os.path.basename(path.rstrip("/")) or path,
            "active_servers": sorted(active),
            "local_servers": sorted(n for n in names if n in by_name),
            "fixed_tokens": sum(by_name[n]["tokens"] or 0 for n in active),
            "unmeasured": sum(1 for n in active if not by_name[n]["measured"]),
            "tool_count": sum(by_name[n]["tools"] or 0 for n in active),
        })

    server_list = sorted(by_name.values(), key=lambda r: r["tokens"] or 0, reverse=True)
    live = [r for r in server_list if not r["disabled"]]    # disabled servers aren't loaded
    skills = _enum_skills(state, count_tokens)
    plugins = _enum_plugins(state, by_name, count_tokens)
    return {
        "summary": {
            "total_servers": len(server_list),
            "total_tools": sum(r["tools"] or 0 for r in live),
            "global_tokens": sum(r["tokens"] or 0 for r in live if r["is_global"]),
            "total_tokens": sum(r["tokens"] or 0 for r in live),
            "danger_threshold": mcptax.TOOL_DANGER_THRESHOLD,
            "token_method": token_method,
            "deletable": sum(1 for r in server_list if r["category"] == "delete"),
            "deletable_tokens": sum(r["tokens"] or 0 for r in server_list if r["category"] == "delete"),
            "measured_count": sum(1 for r in server_list if r["measured"]),
            "unmeasured_count": sum(1 for r in server_list if not r["measured"]),
            "output_style": state["outputStyle"],
        },
        "servers": server_list,
        "projects": projects,
        "plugins": plugins,
        "skills": skills,
        "extras": _extras(count_tokens),
    }


def _extras(count_tokens) -> list:
    """Other things (besides MCP) that sit in the model's context every turn:
    CLAUDE.md, the skill list (name+description of every installed skill), and
    custom slash commands. Skill *bodies* load only when invoked — reported as a
    note, not in the always-on figure."""
    import glob
    import re
    H = os.path.expanduser("~/.claude")
    out = []

    cm = os.path.join(H, "CLAUDE.md")
    if os.path.exists(cm):
        try:
            out.append({"name": "CLAUDE.md (user)", "kind": "memory",
                        "tokens": count_tokens(open(cm, encoding="utf-8").read()),
                        "note": "loaded every turn"})
        except Exception:
            pass

    def _fm(txt, key):
        m = re.search(r"^---\n(.*?)\n---", txt, re.S)
        if not m:
            return ""
        f = re.search(rf"{key}:\s*(.*)", m.group(1))
        return f.group(1).strip() if f else ""

    sf = (glob.glob(H + "/skills/**/SKILL.md", recursive=True)
          + glob.glob(H + "/plugins/**/SKILL.md", recursive=True))
    if sf:
        desc_tok = body_tok = 0
        for f in sf:
            try:
                txt = open(f, encoding="utf-8", errors="ignore").read()
            except Exception:
                continue
            desc_tok += count_tokens(_fm(txt, "name") + " " + _fm(txt, "description"))
            body_tok += count_tokens(txt)
        out.append({"name": f"Skills ({len(sf)})", "kind": "skills", "tokens": desc_tok,
                    "note": f"name+description always in context; the {len(sf)} bodies "
                            f"(~{body_tok:,} tok total) load only when a skill runs"})

    cmds = glob.glob(H + "/commands/*.md")
    if cmds:
        ct = 0
        for c in cmds:
            try:
                ct += count_tokens(_fm(open(c, encoding="utf-8").read(), "description") or "")
            except Exception:
                pass
        out.append({"name": f"Slash commands ({len(cmds)})", "kind": "commands",
                    "tokens": ct, "note": "command list (descriptions); bodies load on invoke"})

    styles = glob.glob(H + "/output-styles/**/*.md", recursive=True)
    if styles:
        out.append({"name": f"Output styles ({len(styles)})", "kind": "styles",
                    "tokens": count_tokens(open(styles[0], encoding="utf-8", errors="ignore").read()),
                    "note": "only the active style is in context"})

    managed = "/Library/Application Support/ClaudeCode/CLAUDE.md"
    if os.path.exists(managed):
        out.append({"name": "CLAUDE.md (managed)", "kind": "memory",
                    "tokens": count_tokens(open(managed, encoding="utf-8", errors="ignore").read()),
                    "note": "org-enforced, every turn"})

    try:
        enabled = [k for k, v in (json.load(open(os.path.join(H, "settings.json")))
                   .get("enabledPlugins") or {}).items() if v]
    except Exception:
        enabled = []
    if enabled:
        out.append({"name": f"Enabled plugins ({len(enabled)})", "kind": "plugins", "tokens": 0,
                    "note": "their MCP servers are listed in the table above; their skills are "
                            f"counted in Skills. Active: {', '.join(p.split('@')[0] for p in enabled)}"})
    return out


if __name__ == "__main__":
    print(json.dumps(analyze(), indent=2, ensure_ascii=False))
