"""Run against an already managed preview; never starts a process or calls paid APIs."""
import json
import re
import sys
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener


BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:18765"
opener = build_opener(ProxyHandler({}))


def request(path, body=None, extra_headers=None):
    headers = {"Content-Type": "application/json"} if body is not None else {}
    headers.update(extra_headers or {})
    req = Request(BASE + path, headers=headers,
                  data=json.dumps(body, ensure_ascii=False).encode() if body is not None else None)
    try:
        with opener.open(req, timeout=10) as response:
            return response.status, response.headers, response.read()
    except HTTPError as exc:
        with exc:
            return exc.code, exc.headers, exc.read()


status, headers, page = request("/")
assert status == 200 and b"viewport" in page
for route in ("/topics", "/article"):
    route_status, route_headers, route_page = request(route)
    assert route_status == 200 and "text/html" in route_headers["Content-Type"]
    assert route_page == page
status, image_headers, image = request("/static/signal-field.png")
assert status == 200 and image_headers["Content-Type"] == "image/png" and image.startswith(b"\x89PNG\r\n\x1a\n")
for path in re.findall(r'(?:src|href)="(/static/[^"?#]+)"', page.decode()):
    status, asset_headers, content = request(path)
    assert status == 200 and len(content) > 100, (path, status)
    assert "javascript" in asset_headers["Content-Type"] or "css" in asset_headers["Content-Type"]
assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
status, _, raw = request("/api/demo")
demo = json.loads(raw)
assert status == 200 and demo["report"]["demo"] is True
claims = demo["report"]["claims"]
assert [c["total_score"] for c in claims] == [81, None, None, None]
assert claims[1]["scores"]["accuracy"]["level"] is None
status, _, raw = request("/api/import", {"dataset": demo})
assert status == 200 and len(json.loads(raw)["sources"]) == 2
status, _, raw = request("/api/import", {"dataset": {"event": "test", "sources": [{"text": "x", "url": "javascript:alert(1)"}]}})
assert status == 400
assert request("/api/config", extra_headers={"Origin": "https://unrelated.example"})[0] == 403
assert request("/domain.py")[0] == 404
status, _, raw = request("/api/config")
config = json.loads(raw)
assert set(config) == {"has_secret", "secret_source", "saved_secret", "models", "default_model"}
assert config["default_model"] in {model["id"] for model in config["models"]}
assert all("api_key" not in model and "secret" not in model for model in config["models"])
assert request("/api/secret/reveal")[0] == 404
assert request("/api/settings", {}, {"Origin": "https://unrelated.example"})[0] == 403
assert request("/api/secret/reveal", {"target": "zhihu"}, {"Origin": "https://unrelated.example"})[0] == 403
if not config["has_secret"]:
    status, _, raw = request("/api/connect", {})
    assert status == 400 and "Access Secret" in json.loads(raw)["error"]
    status, _, raw = request("/api/search", {"event": "no-network-test", "queries": []})
    assert status == 400 and "Access Secret" in json.loads(raw)["error"]
print("HTTP smoke passed: page/assets, synthetic demo, import, errors, origins, and secret boundary.")
