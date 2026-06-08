"""edits.py — the single, safe writer for every mcptax pruning action.

Every public function: locate the target file, back it up, modify a DEEP COPY
touching only the target key, write atomically (tmp + os.replace), and report
what changed. A real config file is never partially written, and every other key
is preserved untouched. Reversible disables go through settings.json keys; only
~/.claude.json MCP servers (which have no native disable flag) are hard-edited.

Paths are overridable via env vars so tests never touch the real config:
  MCPTAX_SETTINGS -> user settings.json ; MCPTAX_CONFIG -> ~/.claude.json
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import time

_HOME = os.path.expanduser("~")
_USER_SETTINGS = os.path.join(_HOME, ".claude", "settings.json")
_CLAUDE_JSON = os.path.join(_HOME, ".claude.json")

SKILL_VALUES = ("on", "name-only", "user-invocable-only", "off")


def _user_settings():
    return os.environ.get("MCPTAX_SETTINGS", _USER_SETTINGS)


def _claude_json():
    return os.environ.get("MCPTAX_CONFIG", _CLAUDE_JSON)


def _settings_path(scope, project):
    if scope == "project":
        if not project:
            raise ValueError("project scope requires a project path")
        return os.path.join(project, ".claude", "settings.json")
    return _user_settings()


def _load(path):
    try:
        return json.load(open(path, encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _backup(path):
    if not os.path.exists(path):
        return None
    base = f"{path}.mcptax-bak-{time.strftime('%Y%m%d-%H%M%S')}"
    b, i = base, 1
    while os.path.exists(b):          # never overwrite an existing backup (same-second collisions)
        b, i = f"{base}-{i}", i + 1
    shutil.copy2(path, b)
    return b


def _atomic_write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.mcptax-tmp-{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _edit_settings(scope, project, mutate):
    """Load settings.json, deep-copy, run mutate(copy)->detail dict, then (only if
    it actually changed) back up the original and write the copy atomically."""
    path = _settings_path(scope, project)
    data = _load(path)
    new = copy.deepcopy(data)
    detail = mutate(new) or {}
    if new == data:
        return {"changed": False, "path": path, **detail}
    backup = _backup(path)
    _atomic_write(path, new)
    return {"changed": True, "path": path, "backup": backup, **detail}


# ---------------------------------------------------------------------------
# reversible settings.json toggles
# ---------------------------------------------------------------------------
def toggle_plugin(key, enabled, scope="user", project=None):
    """enabledPlugins["name@marketplace"] = enabled (False disables the whole plugin)."""
    def m(d):
        d.setdefault("enabledPlugins", {})[key] = bool(enabled)
        return {"action": "plugin", "key": key, "enabled": bool(enabled)}
    return _edit_settings(scope, project, m)


def set_skill_override(skill, value, scope="user", project=None):
    """skillOverrides[skill] = value. value 'on' removes the override (default)."""
    if value not in SKILL_VALUES:
        return {"error": f"value must be one of {SKILL_VALUES}"}
    def m(d):
        ov = d.setdefault("skillOverrides", {})
        if value == "on":
            ov.pop(skill, None)
        else:
            ov[skill] = value
        if not ov:
            d.pop("skillOverrides", None)
        return {"action": "skill", "skill": skill, "value": value}
    return _edit_settings(scope, project, m)


def toggle_mcpjson(name, disabled, scope="user", project=None):
    """Add/remove `name` in disabledMcpjsonServers (for project .mcp.json servers)."""
    def m(d):
        arr = d.setdefault("disabledMcpjsonServers", [])
        if disabled and name not in arr:
            arr.append(name)
        if not disabled and name in arr:
            arr.remove(name)
        if not arr:
            d.pop("disabledMcpjsonServers", None)
        return {"action": "mcpjson", "name": name, "disabled": bool(disabled)}
    return _edit_settings(scope, project, m)


def set_output_style(value, scope="user", project=None):
    """outputStyle = value; 'Default'/None clears it (revert to built-in)."""
    def m(d):
        if value in (None, "", "Default"):
            d.pop("outputStyle", None)
        else:
            d["outputStyle"] = value
        return {"action": "output_style", "value": value}
    return _edit_settings(scope, project, m)


# ---------------------------------------------------------------------------
# ~/.claude.json MCP servers — no native disable, so hard edit (backup + atomic)
# ---------------------------------------------------------------------------
def delete_server_safely(name, config_path=None, scope="all"):
    """scope='all' removes from global + every project; scope='global' removes only
    the global (user-scope) entry ("make local"). Returns removed_from/remaining/backup."""
    path = config_path or _claude_json()
    if not os.path.exists(path):
        return {"error": f"config not found: {path}"}
    try:
        data = json.load(open(path, encoding="utf-8"))
    except Exception as e:
        return {"error": f"cannot parse config: {e}"}

    new = copy.deepcopy(data)
    removed_from = []
    if name in (new.get("mcpServers") or {}):
        del new["mcpServers"][name]
        removed_from.append("global")
    if scope == "all":
        for proj, cfg in (new.get("projects") or {}).items():
            srv = cfg.get("mcpServers") or {}
            if name in srv:
                del srv[name]
                removed_from.append(proj)
    if not removed_from:
        return {"error": f"server '{name}' not found in the requested scope"}
    remaining = [p for p, cfg in (new.get("projects") or {}).items()
                 if name in (cfg.get("mcpServers") or {})]
    backup = _backup(path)
    _atomic_write(path, new)
    return {"changed": True, "removed_from": removed_from,
            "remaining_local": remaining, "backup": backup}


# ---------------------------------------------------------------------------
# one-click Undo
# ---------------------------------------------------------------------------
def restore_backup(backup_path):
    """Restore a *.mcptax-bak-* file back over its original (backing up the current
    state first), byte-for-byte and atomically."""
    if not backup_path or ".mcptax-bak-" not in backup_path or not os.path.exists(backup_path):
        return {"error": "invalid or missing backup path"}
    orig = backup_path.split(".mcptax-bak-")[0]
    prev = _backup(orig)
    tmp = f"{orig}.mcptax-tmp-{os.getpid()}"
    shutil.copy2(backup_path, tmp)
    os.replace(tmp, orig)
    return {"restored": orig, "prev_backup": prev}
