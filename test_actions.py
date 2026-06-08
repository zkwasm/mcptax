"""End-to-end test of every dashboard *button* path through the HTTP layer.

Each UI button (Disable/Enable plugin, name-only/off/Restore skill, Disable/Enable
.mcp.json server, reset output style, Make local / Delete MCP, Undo) ultimately
POSTs to /api/action, /api/delete or /api/undo. This drives the real do_POST
dispatch and the real edits.py writers against TEMP configs, asserting that the
right key is written, a backup is made, unrelated keys are preserved, and Undo
restores. analyze() (the post-action re-render) is stubbed so the test never
touches the real config or the network. Run:

    uv run --with mcp --with tiktoken python3 test_actions.py
"""
import http.client
import json
import os
import shutil
import tempfile
import threading


def run():
    d = tempfile.mkdtemp(prefix="mcptax_btn_")
    settings_path = os.path.join(d, "settings.json")
    claude_path = os.path.join(d, "claude.json")
    # settings.json carries SENTINEL keys we must never clobber
    json.dump({"_sentinel": "keep-me", "permissions": {"allow": ["x"]}},
              open(settings_path, "w"))
    # claude.json: a deletable server in global + a project copy
    json.dump({"mcpServers": {"testsrv": {"command": "x"}},
               "projects": {"/p": {"mcpServers": {"testsrv": {"command": "x"}}}}},
              open(claude_path, "w"))

    os.environ["MCPTAX_SETTINGS"] = settings_path
    os.environ["MCPTAX_CONFIG"] = claude_path
    os.environ["MCPTAX_NO_BROWSER"] = "1"

    import dashboard
    dashboard.analyzer.analyze = lambda *a, **k: {"stub": True}  # no real config / no network

    from http.server import ThreadingHTTPServer
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def post(path, payload):
        c = http.client.HTTPConnection("127.0.0.1", port)
        c.request("POST", path, json.dumps(payload), {"Content-Type": "application/json"})
        return json.loads(c.getresponse().read())

    def settings():
        return json.load(open(settings_path))

    def claude():
        return json.load(open(claude_path))

    n = 0

    def check(label, cond):
        nonlocal n
        assert cond, f"FAILED: {label}"
        print(f"  ✓ {label}")
        n += 1

    try:
        # Plugin Disable / Enable
        r = post("/api/action", {"kind": "plugin", "name": "foo@bar", "enabled": False})
        check("plugin Disable -> enabledPlugins['foo@bar']==False + backup",
              r.get("changed") and r.get("backup") and settings()["enabledPlugins"]["foo@bar"] is False)
        post("/api/action", {"kind": "plugin", "name": "foo@bar", "enabled": True})
        check("plugin Enable -> ==True", settings()["enabledPlugins"]["foo@bar"] is True)

        # Skill name-only / off / Restore(on) / invalid
        post("/api/action", {"kind": "skill", "name": "myskill", "value": "name-only"})
        check("skill name-only", settings()["skillOverrides"]["myskill"] == "name-only")
        post("/api/action", {"kind": "skill", "name": "myskill", "value": "off"})
        check("skill off", settings()["skillOverrides"]["myskill"] == "off")
        post("/api/action", {"kind": "skill", "name": "myskill", "value": "on"})
        check("skill Restore(on) -> override removed", "myskill" not in settings().get("skillOverrides", {}))
        r = post("/api/action", {"kind": "skill", "name": "myskill", "value": "bogus"})
        check("skill invalid value -> error", "error" in r)

        # .mcp.json server Disable / Enable
        post("/api/action", {"kind": "mcpjson", "name": "srvA", "disabled": True})
        check("mcpjson Disable -> listed", "srvA" in settings()["disabledMcpjsonServers"])
        post("/api/action", {"kind": "mcpjson", "name": "srvA", "disabled": False})
        check("mcpjson Enable -> key removed when empty", "disabledMcpjsonServers" not in settings())

        # Output style set / reset
        post("/api/action", {"kind": "output_style", "value": "Explanatory"})
        check("output_style set", settings()["outputStyle"] == "Explanatory")
        post("/api/action", {"kind": "output_style", "value": "Default"})
        check("output_style reset -> key removed", "outputStyle" not in settings())

        # MCP Make local (global only)
        r = post("/api/action", {"kind": "mcp", "name": "testsrv", "mode": "global"})
        check("mcp Make local -> off global, kept in project",
              r.get("changed") and "testsrv" not in claude().get("mcpServers", {})
              and "testsrv" in claude()["projects"]["/p"]["mcpServers"])

        # MCP Delete everywhere (the Delete/Remove button -> /api/delete)
        r = post("/api/delete", {"name": "testsrv", "mode": "all"})
        del_backup = r.get("backup")
        check("mcp Delete all -> gone from project too + backup",
              r.get("changed") and "testsrv" not in claude()["projects"]["/p"]["mcpServers"] and del_backup)

        # Undo
        post("/api/undo", {"backup": del_backup})
        check("undo -> testsrv restored", "testsrv" in claude()["projects"]["/p"]["mcpServers"])

        # Unknown kind
        check("unknown kind -> error", "error" in post("/api/action", {"kind": "nope"}))

        # Unrelated keys preserved through everything
        s = settings()
        check("unrelated settings keys preserved",
              s.get("_sentinel") == "keep-me" and s.get("permissions") == {"allow": ["x"]})
    finally:
        httpd.shutdown()
        shutil.rmtree(d, ignore_errors=True)

    print(f"\nALL BUTTON-PATH TESTS PASSED ({n} checks)")


if __name__ == "__main__":
    run()
