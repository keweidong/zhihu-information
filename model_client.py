"""Bounded OpenAI-compatible model calls with a provider-specific credential."""

from __future__ import annotations

import ipaddress
import json
import re
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit, urlunsplit
from urllib.request import Request, build_opener

from zhihu import (MAX_RESPONSE_BYTES, MODEL_TIMEOUT, ZhihuError, _NoRedirect,
                   _completion_object, _json_object, _validate_messages,
                   validate_model_name)


# Keep standard TLS certificate/hostname validation and never forward credentials
# through a redirect, even when the destination happens to share the hostname.
urlopen = build_opener(_NoRedirect()).open


def validate_base_url(base_url: str) -> str:
    """Validate the configured API root; only loopback may use plain HTTP."""
    error = "模型 Base URL 无效：请使用 HTTPS 地址，或本机 HTTP 地址；不能含账号、查询参数或片段。"
    if (not isinstance(base_url, str) or not base_url or len(base_url) > 2000
            or any(char.isspace() or unicodedata.category(char).startswith("C")
                   for char in base_url)
            or any(char in base_url for char in ("\\", "?", "#"))):
        raise ZhihuError(error)
    try:
        address = urlsplit(base_url)
        host = address.hostname
        port = address.port
        if (address.scheme not in ("https", "http") or not host
                or address.username is not None or address.password is not None
                or address.query or address.fragment or address.netloc.endswith(":")):
            raise ValueError
        if port is not None and not 1 <= port <= 65535:
            raise ValueError
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            ip = None
            ascii_host = host.encode("idna").decode("ascii")
            labels = ascii_host.rstrip(".").split(".")
            if (len(ascii_host) > 253 or not all(
                    re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
                    for label in labels)):
                raise ValueError
        if address.scheme == "http" and host.lower() not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError
        normalized_host = host.lower() if ip is not None else ascii_host.lower()
        authority = "[" + normalized_host + "]" if ":" in normalized_host else normalized_host
        if port is not None:
            authority += ":" + str(port)
        # urllib requires an ASCII request target. Preserve already escaped bytes
        # and RFC 3986 path punctuation while encoding Unicode as UTF-8.
        path = quote(address.path, safe="/:@!$&'()*+,;=-._~%").rstrip("/")
        return urlunsplit((address.scheme, authority, path, "", ""))
    except (ValueError, UnicodeError):
        raise ZhihuError(error) from None


def _http_error(status: int) -> str:
    if status in (401, 403):
        return "自定义模型鉴权失败，请检查该模型的 API Key 和访问权限。"
    if status == 429:
        return "自定义模型调用频率或额度受限，请检查余额并稍后重试。"
    if status in (400, 422):
        return "自定义模型拒绝请求参数，请检查模型名称和服务的 Chat Completions 兼容性。"
    if 300 <= status < 400:
        return "自定义模型接口发生重定向，已停止请求；请直接配置最终的 Base URL。"
    if status >= 500:
        return "自定义模型服务暂时不可用，请稍后重试。"
    return "自定义模型请求失败，请检查 Base URL、接口权限及服务状态。"


class OpenAICompatibleClient:
    def __init__(self, base_url: str, api_key: str = ""):
        self._endpoint = validate_base_url(base_url) + "/chat/completions"
        if (not isinstance(api_key, str) or len(api_key) > 8192
                or any(ord(char) < 32 or ord(char) > 126 for char in api_key)):
            raise ZhihuError("模型 API Key 格式无效，请重新从模型服务商复制。")
        self._api_key = api_key.strip()

    def complete_json(self, messages: list, model: str) -> dict:
        validate_model_name(model)
        _validate_messages(messages)
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self._api_key:
            headers["Authorization"] = "Bearer " + self._api_key
        try:
            body = json.dumps({"model": model, "messages": messages, "stream": False},
                              ensure_ascii=False, allow_nan=False).encode("utf-8")
            request = Request(self._endpoint, data=body, headers=headers, method="POST")
            with urlopen(request, timeout=MODEL_TIMEOUT) as response:
                payload = response.read(MAX_RESPONSE_BYTES + 1)
        except HTTPError as exc:
            status = exc.code
            exc.close()
            raise ZhihuError(_http_error(status)) from None
        except (TimeoutError, URLError, OSError):
            raise ZhihuError("自定义模型网络请求失败或超时，请检查地址与网络后重试。") from None
        except (ValueError, TypeError, UnicodeError, RecursionError):
            raise ZhihuError("自定义模型请求格式无效，请检查输入和配置。") from None
        if len(payload) > MAX_RESPONSE_BYTES:
            raise ZhihuError("自定义模型响应超过 4 MB 限制，请减少输入内容后重试。")
        try:
            text = payload.decode("utf-8")
        except UnicodeError:
            raise ZhihuError("自定义模型返回了非 UTF-8 响应，请检查服务状态。") from None
        result = _json_object(text, "自定义模型返回了无效 JSON，请检查服务状态。")
        return _completion_object(result, "自定义")
