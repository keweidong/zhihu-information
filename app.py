"""Local-only Zhihu research UI. Run: python app.py --port 18765."""
from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import threading

from article import analyze_article, normalize_article, prepare_links, read_public_article
from domain import InputError, normalize_dataset, now
from pipeline import analyze, search
from model_client import OpenAICompatibleClient
from settings import SettingsStore
from zhihu import ZhihuClient, ZhihuError

ROOT = Path(__file__).resolve().parent
MAX_BODY = 2 * 1024 * 1024
ACTIVE = threading.BoundedSemaphore(1)
SETTINGS = SettingsStore()
STATIC = {"/": ("index.html", "text/html; charset=utf-8"),
          "/index.html": ("index.html", "text/html; charset=utf-8"),
          "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/style.css": ("style.css", "text/css; charset=utf-8")}
STATIC["/topics"] = STATIC["/"]
STATIC["/article"] = STATIC["/"]
STATIC["/static/signal-field.png"] = ("signal-field.png", "image/png")
STATIC["/static/app.js"] = STATIC["/app.js"]
STATIC["/static/style.css"] = STATIC["/style.css"]


def _zhihu_client(payload):
    supplied = payload.pop("secret", "")
    if not isinstance(supplied, str):
        raise InputError("知乎 Access Secret 必须是文本。")
    secret = supplied.strip() or SETTINGS.zhihu_secret()
    if not secret:
        raise InputError("请在设置中填写并保存知乎 Access Secret，或配置 ZHIHU_ACCESS_SECRET 环境变量。")
    return ZhihuClient(secret)


def _connect(payload):
    save_secret = payload.get("save_secret", False)
    if not isinstance(save_secret, bool):
        raise InputError("保存密钥选项必须为布尔值。")
    secret = payload.get("secret", "")
    if save_secret and (not isinstance(secret, str) or not secret.strip()):
        raise InputError("请先填写要验证并保存的知乎 Access Secret。")
    quotas = _zhihu_client(payload).quotas()
    result = {"connected": True, "checked_at": now(), "quotas": quotas,
              "capabilities": {"authentication": "verified", "search": "not_checked",
                               "analysis": "not_checked", "research": "not_checked"}}
    if save_secret:
        try:
            result["saved_config"] = SETTINGS.update({"zhihu_secret": secret})
        except InputError as exc:
            result["save_error"] = str(exc)
    return result


def _analyze(payload):
    if type(payload.get("research", True)) is not bool:
        raise InputError("research 必须是布尔值 true 或 false。")
    profile = SETTINGS.model_profile(payload.get("model"))
    if profile["provider"] == "zhihu":
        research_client = model_client = _zhihu_client(payload)
    else:
        # Keys are deliberately separate: a custom endpoint never receives the Zhihu key.
        research_client = _zhihu_client(payload) if payload.get("research", True) else None
        payload.pop("secret", None)
        model_client = OpenAICompatibleClient(profile["base_url"], profile["api_key"])
    report = analyze(payload, research_client, model_client=model_client, model_name=profile["model"])
    report["analysis_model"] = {key: profile[key] for key in ("id", "label", "provider", "model")}
    return {"report": report}


def _analyze_article(payload):
    source = normalize_article(payload)
    profile = SETTINGS.model_profile(payload.get("model"))
    if profile["provider"] == "zhihu":
        client = _zhihu_client(payload)
    else:
        client = OpenAICompatibleClient(profile["base_url"], profile["api_key"])
    report = analyze_article(source, client, profile["model"])
    report["analysis_model"] = {key: profile[key] for key in ("id", "label", "provider", "model")}
    return {"report": report}


class Handler(BaseHTTPRequestHandler):
    server_version = "ZhihuInsight/1.0"

    def log_message(self, format, *args):
        # Do not log bodies, credentials, query strings, or upstream error payloads.
        pass

    def _allowed(self):
        port = self.server.server_port
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        origin = self.headers.get("Origin")
        return self.headers.get("Host") in hosts and (not origin or origin in {"http://" + h for h in hosts})

    def _send(self, body, status=200, content_type="application/json; charset=utf-8"):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        if not self._allowed():
            return self._send({"error": "仅接受本机同源访问。"}, 403)
        path = self.path.split("?", 1)[0]
        if path == "/api/config":
            try:
                return self._send(SETTINGS.public_config())
            except InputError as exc:
                return self._send({"error": str(exc)}, 400)
            except Exception:
                return self._send({"error": "无法读取本机设置，请检查配置文件及当前账户权限。"}, 500)
        if path == "/api/demo":
            from demo import make_demo
            return self._send(make_demo())
        if path in STATIC:
            filename, content_type = STATIC[path]
            try:
                return self._send((ROOT / "static" / filename).read_bytes(), content_type=content_type)
            except FileNotFoundError:
                return self._send({"error": "界面文件缺失。"}, 404)
        return self._send({"error": "未找到资源。"}, 404)

    def do_POST(self):
        if not self._allowed():
            return self._send({"error": "仅接受本机同源访问。"}, 403)
        if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
            return self._send({"error": "请使用 application/json。"}, 415)
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self._send({"error": "请求长度无效。"}, 400)
        if not 0 < length <= MAX_BODY:
            return self._send({"error": "请求须为非空且不超过2MB的JSON。"}, 413)
        if not ACTIVE.acquire(blocking=False):
            return self._send({"error": "已有请求正在处理，请等待完成后再试。"}, 409)
        try:
            self.connection.settimeout(15)
            payload = json.loads(self.rfile.read(length).decode("utf-8-sig"))
            if not isinstance(payload, dict):
                raise InputError("请求必须是JSON对象。")
            if self.path == "/api/import":
                result = normalize_dataset(payload.get("dataset"))
            elif self.path == "/api/settings":
                result = SETTINGS.update(payload)
            elif self.path == "/api/secret/reveal":
                result = {"secret": SETTINGS.reveal(payload.get("target"))}
            elif self.path == "/api/analyze":
                result = _analyze(payload)
            elif self.path == "/api/article/read":
                result = read_public_article(payload.get("url"))
            elif self.path == "/api/article/analyze":
                result = _analyze_article(payload)
            elif self.path == "/api/links":
                result = prepare_links(payload.get("links"))
            elif self.path == "/api/connect":
                result = _connect(payload)
            elif self.path == "/api/search":
                result = search(payload, _zhihu_client(payload))
            else:
                return self._send({"error": "未找到接口。"}, 404)
            return self._send(result)
        except (InputError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            return self._send({"error": str(exc) if isinstance(exc, InputError) else "JSON格式无效，请检查文件。"}, 400)
        except ZhihuError as exc:
            return self._send({"error": str(exc)}, 502)
        except TimeoutError:
            return self._send({"error": "请求读取超时，请重试。"}, 408)
        except Exception:
            return self._send({"error": "处理失败，未生成报告。请检查输入结构后重试。"}, 500)
        finally:
            ACTIVE.release()


def main():
    parser = argparse.ArgumentParser(description="知乎事件观点分析器（仅本机访问）")
    parser.add_argument("--port", type=int, default=18765)
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        print(f"Zhihu Insight: http://127.0.0.1:{server.server_port}", flush=True)
        print("Local only. Press Ctrl+C to stop. Saved secrets are encrypted for this Windows user; reports stay in memory.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
