"""Safety tests for edits.py. NEVER touch the real config — every test writes to a
temp project's .claude/settings.json (scope='project') or an explicit temp file."""
import json
import os
import tempfile
import shutil

import edits

# realistic settings.json with unrelated keys that MUST survive every edit
BASE = {
    "permissions": {"defaultMode": "auto"},
    "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "node x.mjs"}]}]},
    "enabledPlugins": {"concord@concord": True, "photosynth@photosynth": True},
    "skillOverrides": {"keep-me": "name-only"},
    "statusLine": {"type": "command", "command": "echo hi"},
}


def _proj():
    d = tempfile.mkdtemp()
    os.makedirs(os.path.join(d, ".claude"))
    json.dump(BASE, open(os.path.join(d, ".claude", "settings.json"), "w"))
    return d


def _read(d):
    return json.load(open(os.path.join(d, ".claude", "settings.json")))


def _assert_preserved(after, *changed_keys):
    """Every BASE key except the changed ones is byte-for-byte intact."""
    for k, v in BASE.items():
        if k in changed_keys:
            continue
        assert after.get(k) == v, f"key {k} was altered! {after.get(k)} != {v}"


def test_toggle_plugin():
    d = _proj()
    r = edits.toggle_plugin("concord@concord", False, scope="project", project=d)
    assert r["changed"] and os.path.exists(r["backup"])
    a = _read(d)
    assert a["enabledPlugins"]["concord@concord"] is False
    assert a["enabledPlugins"]["photosynth@photosynth"] is True   # other plugin intact
    _assert_preserved(a, "enabledPlugins")
    assert json.load(open(r["backup"])) == BASE                    # backup == original
    # reversible
    edits.toggle_plugin("concord@concord", True, scope="project", project=d)
    assert _read(d)["enabledPlugins"]["concord@concord"] is True
    shutil.rmtree(d)
    print("✓ toggle_plugin disables/re-enables, preserves other keys, backs up")


def test_skill_override():
    d = _proj()
    r = edits.set_skill_override("deep-research", "name-only", scope="project", project=d)
    a = _read(d)
    assert a["skillOverrides"]["deep-research"] == "name-only"
    assert a["skillOverrides"]["keep-me"] == "name-only"          # existing override intact
    _assert_preserved(a, "skillOverrides")
    # 'on' removes just that override; the other stays
    edits.set_skill_override("deep-research", "on", scope="project", project=d)
    a = _read(d)
    assert "deep-research" not in a["skillOverrides"] and a["skillOverrides"]["keep-me"] == "name-only"
    # bad value rejected
    assert "error" in edits.set_skill_override("x", "bogus", scope="project", project=d)
    shutil.rmtree(d)
    print("✓ set_skill_override sets/removes overrides, keeps others, validates value")


def test_mcpjson_and_outputstyle():
    d = _proj()
    edits.toggle_mcpjson("filesystem", True, scope="project", project=d)
    assert _read(d)["disabledMcpjsonServers"] == ["filesystem"]
    edits.toggle_mcpjson("filesystem", False, scope="project", project=d)
    assert "disabledMcpjsonServers" not in _read(d)               # emptied -> key removed
    edits.set_output_style("explanatory", scope="project", project=d)
    assert _read(d)["outputStyle"] == "explanatory"
    edits.set_output_style("Default", scope="project", project=d)
    assert "outputStyle" not in _read(d)
    _assert_preserved(_read(d))
    shutil.rmtree(d)
    print("✓ toggle_mcpjson + set_output_style add/clear cleanly, preserve others")


def test_no_op():
    d = _proj()
    # re-enabling an already-enabled plugin changes nothing -> no backup
    r = edits.toggle_plugin("photosynth@photosynth", True, scope="project", project=d)
    assert r["changed"] is False and "backup" not in r
    shutil.rmtree(d)
    print("✓ no-op edits report changed=False and write nothing")


def test_delete_and_restore():
    fd, path = tempfile.mkstemp(suffix=".json"); os.close(fd)
    cfg = {"numStartups": 9, "mcpServers": {"g": {"url": "x"}},
           "projects": {"/p": {"mcpServers": {"g": {"url": "x"}, "loc": {"url": "y"}}}}}
    json.dump(cfg, open(path, "w"))
    # make_local: remove only global entry
    r = edits.delete_server_safely("g", config_path=path, scope="global")
    after = json.load(open(path))
    assert "g" not in after["mcpServers"] and "g" in after["projects"]["/p"]["mcpServers"]
    assert after["numStartups"] == 9
    # undo restores byte-for-byte
    u = edits.restore_backup(r["backup"])
    assert "g" in json.load(open(path))["mcpServers"], "undo should restore global entry"
    # delete all
    edits.delete_server_safely("g", config_path=path, scope="all")
    a2 = json.load(open(path))
    assert "g" not in a2["mcpServers"] and "g" not in a2["projects"]["/p"]["mcpServers"]
    assert "loc" in a2["projects"]["/p"]["mcpServers"]
    os.remove(path)
    print("✓ delete_server_safely (global/all) + restore_backup undo work")


if __name__ == "__main__":
    test_toggle_plugin()
    test_skill_override()
    test_mcpjson_and_outputstyle()
    test_no_op()
    test_delete_and_restore()
    print("\nALL EDIT TESTS PASSED")
