"""Safety + behavior tests. NEVER touches the real ~/.claude.json — all delete
tests run against a temp copy passed explicitly."""
import json
import os
import tempfile
import threading
import urllib.request
from http.server import ThreadingHTTPServer

import dashboard

SAMPLE = {
    "numStartups": 42,                       # unrelated key that must survive
    "tipsHistory": {"a": 1},
    "mcpServers": {"keepme": {"type": "http", "url": "x"},
                   "gone": {"type": "http", "url": "y"}},
    "projects": {
        "/p1": {"mcpServers": {"gone": {"url": "y"}, "local1": {"url": "z"}},
                "history": ["msg"]},
        "/p2": {"mcpServers": {"other": {"url": "w"}}},
    },
}


def test_delete_safety():
    fd, path = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    json.dump(SAMPLE, open(path, "w"))

    res = dashboard.delete_server_safely("gone", config_path=path)
    assert "error" not in res, res
    assert set(res["removed_from"]) == {"global", "/p1"}, res
    assert os.path.exists(res["backup"]), "backup must exist"

    after = json.load(open(path))
    # target gone everywhere
    assert "gone" not in after["mcpServers"]
    assert "gone" not in after["projects"]["/p1"]["mcpServers"]
    # everything else intact
    assert "keepme" in after["mcpServers"]
    assert "local1" in after["projects"]["/p1"]["mcpServers"]
    assert "other" in after["projects"]["/p2"]["mcpServers"]
    assert after["numStartups"] == 42
    assert after["tipsHistory"] == {"a": 1}
    assert after["projects"]["/p1"]["history"] == ["msg"]
    # backup equals original
    assert json.load(open(res["backup"])) == SAMPLE
    print("✓ delete removes only the target, preserves everything, backs up")

    # deleting a missing server is a no-op error (no new backup)
    res2 = dashboard.delete_server_safely("nope", config_path=path)
    assert "error" in res2, res2
    print("✓ deleting a non-existent server is a safe no-op error")
    os.remove(path)


def test_http_endpoints():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    try:
        html = urllib.request.urlopen(base + "/").read().decode()
        assert "Context Token Budget" in html, "dashboard HTML must render"
        print("✓ GET / serves the dashboard HTML")

        data = json.loads(urllib.request.urlopen(base + "/api/data").read())
        assert {"summary", "servers", "projects"} <= set(data), data.keys()
        assert "total_tokens" in data["summary"]
        print(f"✓ GET /api/data returns analysis "
              f"({data['summary']['total_servers']} servers, "
              f"~{data['summary']['total_tokens']} tok)")
    finally:
        httpd.shutdown()


def test_http_delete_against_tempcopy():
    # point dashboard at a temp copy so POST /api/delete can't hit real config
    fd, path = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    json.dump(SAMPLE, open(path, "w"))
    old = dashboard.CONFIG_PATH
    dashboard.CONFIG_PATH = path
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/delete",
            data=json.dumps({"name": "gone"}).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        res = json.loads(urllib.request.urlopen(req).read())
        assert "error" not in res, res
        assert "gone" not in json.load(open(path))["mcpServers"]
        print("✓ POST /api/delete edits the (temp) config end-to-end")
    finally:
        httpd.shutdown()
        dashboard.CONFIG_PATH = old
        os.remove(path)


if __name__ == "__main__":
    test_delete_safety()
    test_http_endpoints()
    test_http_delete_against_tempcopy()
    print("\nALL TESTS PASSED")
