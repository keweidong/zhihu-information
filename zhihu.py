"""Small, bounded client for the public Zhihu developer APIs.

API contract checked against https://developer.zhihu.com/console/docs on 2026-11-30.
The public docs payload is https://developer.zhihu.com/console/api/v3/docs.
Search returns excerpts and optionally selected comments, never full coverage.
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


HOST = "https://developer.zhihu.com"
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
SEARCH_TIMEOUT = 30
MODEL_TIMEOUT = 90
MODELS = frozenset({"zhida-thinking-1p5", "zhida-fast-1p5"})
_FENCE_LINE = re.compile(r"^[ \t]*```([^`\r\n]*)\r?$", re.MULTILINE)


class ZhihuError(Exception):
    """An actionable error safe to show without exposing credentials or bodies."""


class ModelOutputError(ZhihuError):
    """A completion produced no usable final answer."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward Authorization to another endpoint or host.
        return None


# build_opener retains urllib's standard certificate and hostname verification.
# Exposing this callable also keeps unit tests independent of real credentials.
urlopen = build_opener(_NoRedirect()).open


def _reject_constant(value):
    raise ValueError("Non-JSON number")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate object key")
        result[key] = value
    return result


def _json_object(text: str, message: str) -> dict:
    try:
        parsed = json.loads(
            text, parse_constant=_reject_constant, object_pairs_hook=_unique_object
        )
    except (ValueError, TypeError, RecursionError):
        raise ZhihuError(message) from None
    if not isinstance(parsed, dict):
        raise ZhihuError(message)
    return parsed


def validate_model_name(model: str) -> str:
    """Accept provider model identifiers without allowing whitespace or controls."""
    if (not isinstance(model, str) or not model or len(model) > 200
            or any(char.isspace() or unicodedata.category(char).startswith("C")
                   for char in model)):
        raise ZhihuError("模型名称必须为 1–200 个字符，且不能包含空白或控制字符。")
    return model


def _validate_messages(messages: list) -> None:
    if not isinstance(messages, list) or not messages or any(
        not isinstance(message, dict)
        or message.get("role") not in ("system", "user", "assistant")
        or not isinstance(message.get("content"), str)
        for message in messages
    ):
        raise ZhihuError("模型消息必须包含有效 role 和字符串 content。")


def _answer_object(content: str) -> dict:
    error = "模型未返回可解析的完整 JSON 对象。请减少选中的材料，或切换分析模型后重试。"
    content = content.strip().removeprefix("\ufeff").lstrip()
    if content.startswith("<think>"):
        reasoning, closed, answer = content.partition("</think>")
        if not closed or "<think>" in reasoning[len("<think>"):]:
            raise ModelOutputError(error)
        content = answer.strip()

    if not content.startswith("{"):
        fences = _FENCE_LINE.finditer(content)
        opening = next(fences, None)
        closing = next(fences, None)
        if opening and closing and next(fences, None) is None:
            language = opening[1].strip().lower()
            outside = content[:opening.start()] + content[closing.end():]
            # Surrounding prose is allowed only for an explicitly labeled JSON block.
            if (not closing[1].strip() and language in ("", "json")
                    and (language == "json" or not outside.strip())
                    and not any(marker in outside for marker in ("{", "}", "<think>", "</think>"))):
                content = content[opening.end():closing.start()].strip()
    try:
        return _json_object(content, error)
    except ZhihuError:
        raise ModelOutputError(error) from None


def _completion_object(result: dict, provider: str = "知乎") -> dict:
    """Use one complete assistant answer and keep reasoning separate."""
    if "error" in result:
        raise ZhihuError(provider + "模型调用失败，请检查模型权限、额度及输入长度。")
    choices = result.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ZhihuError(provider + "模型响应缺少 choices，请核对接口状态。")
    choice = choices[0]
    finish_reason = choice.get("finish_reason")
    if finish_reason == "length":
        raise ModelOutputError("模型输出达到长度上限。请减少选中的文章或评论后重试。")
    if finish_reason not in (None, "stop"):
        raise ModelOutputError("模型提前结束生成。请重试或切换分析模型。")
    message = choice.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str) or not content.strip():
        raise ModelOutputError("模型没有返回最终答复。请重试或切换分析模型。")
    return _answer_object(content)


def _http_error(status: int) -> str:
    if status in (401, 403):
        return "知乎鉴权失败：请检查 Access Secret、账号权限及本机时间。"
    if status == 429:
        return "知乎调用频率或额度受限：请检查剩余额度并稍后重试。"
    if status in (400, 422):
        return "知乎拒绝请求参数：请检查查询、模型名称和消息格式。"
    if 300 <= status < 400:
        return "知乎接口发生重定向，已停止请求；请核对官方接口地址。"
    if status >= 500:
        return "知乎服务暂时不可用，请稍后重试。"
    return "知乎请求失败，请检查接口权限及服务状态。"


def _api_error(code: int) -> str:
    return {
        10001: "知乎请求参数无效：请检查关键词和排序表达式。",
        20001: "知乎鉴权失败：请检查 Access Secret、账号权限及本机时间。",
        30001: "知乎调用频率或额度受限：请检查剩余额度并稍后重试。",
        30002: "知乎接口配额已耗尽：请在开放平台查看剩余额度。",
        30003: "知乎风控拒绝本次调用：请在开放平台核对账号状态，不要反复重试。",
        90001: "知乎服务暂时不可用，请稍后重试。",
    }.get(code, "知乎接口返回失败，请检查账号权限、额度及官方服务状态。")


def _validate_query(query: str) -> str:
    if not isinstance(query, str) or not query.strip():
        raise ZhihuError("请输入非空的搜索关键词。")
    return query.strip()


def _validate_sort(sort_by: str) -> str:
    if not isinstance(sort_by, str):
        raise ZhihuError("排序参数必须是字符串，例如 VoteUpCount:desc。")
    match = re.fullmatch(
        r"(VoteUpCount|CommentCount|EditTime|CreateTime)"
        r"(?::((?i:asc|desc|none))?)?(?::\((\d*),(\d*)\))?",
        sort_by,
    )
    if not match:
        raise ZhihuError("排序参数无效，请使用 VoteUpCount:desc 或 CommentCount:desc。")
    lower, upper = match.group(3), match.group(4)
    if lower and upper and int(lower) > int(upper):
        raise ZhihuError("排序筛选的最小值不能大于最大值。")
    return sort_by


class ZhihuClient:
    def __init__(self, secret: str):
        if not isinstance(secret, str) or not secret.strip():
            raise ZhihuError("请配置知乎 Access Secret 后再调用在线功能。")
        if any(ord(char) < 32 or ord(char) > 126 for char in secret):
            raise ZhihuError("Access Secret 格式无效，请重新从知乎个人中心复制。")
        self._secret = secret.strip()

    def _request(self, path: str, *, params=None, body=None, timeout: int) -> dict:
        url = HOST + path
        if params:
            url += "?" + urlencode(params)
        headers = {
            "Authorization": "Bearer " + self._secret,
            "X-Request-Timestamp": str(int(time.time())),
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        try:
            data = None if body is None else json.dumps(
                body, ensure_ascii=False, allow_nan=False
            ).encode("utf-8")
            request = Request(url, data=data, headers=headers,
                              method="GET" if body is None else "POST")
            with urlopen(request, timeout=timeout) as response:
                payload = response.read(MAX_RESPONSE_BYTES + 1)
        except HTTPError as exc:
            status = exc.code
            exc.close()
            raise ZhihuError(_http_error(status)) from None
        except (TimeoutError, URLError, OSError):
            raise ZhihuError("知乎网络请求失败或超时，请检查网络连接后重试。") from None
        except (ValueError, TypeError, UnicodeError, RecursionError):
            raise ZhihuError("知乎请求格式无效，请检查输入和配置。") from None
        if len(payload) > MAX_RESPONSE_BYTES:
            raise ZhihuError("知乎响应超过 4 MB 限制，请缩小查询范围后重试。")
        try:
            text = payload.decode("utf-8")
        except UnicodeError:
            raise ZhihuError("知乎返回了非 UTF-8 响应，请稍后重试。") from None
        return _json_object(text, "知乎返回了无效 JSON，请稍后重试或检查官方服务状态。")

    @staticmethod
    def _items(result: dict, *, counts_required: bool) -> list[dict]:
        code = result.get("Code")
        if type(code) is not int:
            raise ZhihuError("知乎响应缺少有效 Code，请核对最新接口文档。")
        if code != 0:
            raise ZhihuError(_api_error(code))
        data = result.get("Data")
        if not isinstance(data, dict) or not isinstance(data.get("Items"), list):
            raise ZhihuError("知乎响应缺少 Data.Items 列表，请核对最新接口文档。")
        items = data["Items"]
        for item in items:
            if not isinstance(item, dict) or any(
                not isinstance(item.get(key), str)
                for key in ("Title", "ContentID", "ContentText", "Url")
            ):
                raise ZhihuError("知乎搜索条目字段不完整，请核对最新接口文档。")
            try:
                address = urlsplit(item["Url"])
                valid_url = (address.scheme in ("https", "http") and address.hostname
                             and not address.username and not address.password)
            except ValueError:
                valid_url = False
            if not item["ContentID"] or not valid_url:
                raise ZhihuError("知乎搜索条目缺少有效来源链接或标识，请检查接口返回。")
            if counts_required and any(
                type(item.get(key)) is not int or item[key] < 0
                for key in ("VoteUpCount", "CommentCount")
            ):
                raise ZhihuError("知乎搜索条目的赞同数或评论数字段无效，请检查接口返回。")
            if "CommentInfoList" in item and (
                not isinstance(item["CommentInfoList"], list)
                or any(not isinstance(comment, dict)
                       or not isinstance(comment.get("Content"), str)
                       for comment in item["CommentInfoList"])
            ):
                raise ZhihuError("知乎精选评论字段格式无效，请检查接口返回。")
        return items

    def quotas(self) -> list[dict]:
        """Validate authentication through the official non-billable quota API.

        A successful or empty response does not prove any business API works.
        Missing quota counts remain unknown, never zero or unlimited.
        """
        result = self._request(
            "/api/v1/quota",
            params={"APIIDs": "zhihu_search,global_search,zhida_openai"},
            timeout=SEARCH_TIMEOUT,
        )
        code = result.get("Code")
        if type(code) is not int:
            raise ZhihuError("知乎额度响应缺少有效 Code，请核对最新接口文档。")
        if code != 0:
            raise ZhihuError(_api_error(code))
        rows = result.get("Data")
        if not isinstance(rows, list) or len(rows) > 100:
            raise ZhihuError("知乎额度响应缺少有效 Data 列表，请核对最新接口文档。")
        quotas, seen = [], set()
        for row in rows:
            if not isinstance(row, dict) or any(
                not isinstance(row.get(key), str) or not row[key].strip()
                for key in ("APIID", "APIName")
            ):
                raise ZhihuError("知乎额度条目字段不完整，请检查官方接口状态。")
            if row["APIID"] in seen:
                raise ZhihuError("知乎额度响应包含重复接口，请检查官方接口状态。")
            seen.add(row["APIID"])
            normalized = {"api_id": row["APIID"], "api_name": row["APIName"]}
            for source, target in (("TotalQuota", "total"), ("TotalUsed", "used"),
                                   ("RemainingQuota", "remaining")):
                value = row.get(source)
                if value is not None and (type(value) is not int or value < 0):
                    raise ZhihuError("知乎额度数值无效，请检查官方接口状态。")
                normalized[target] = value
            quotas.append(normalized)
        return quotas

    def search(self, query: str, sort_by: str = "VoteUpCount:desc") -> list[dict]:
        """Return one documented batch (at most 10), without invented paging."""
        result = self._request(
            "/api/v1/content/zhihu_search",
            params={"Query": _validate_query(query), "Count": 10,
                    "SortBy": _validate_sort(sort_by)},
            timeout=SEARCH_TIMEOUT,
        )
        return self._items(result, counts_required=True)

    def global_search(self, query: str) -> list[dict]:
        """Normalize documented global-search excerpts; do not infer dates."""
        result = self._request(
            "/api/v1/content/global_search",
            params={"Query": _validate_query(query), "Count": 20, "SearchDB": "all"},
            timeout=SEARCH_TIMEOUT,
        )
        return [{
            "id": item["ContentID"],
            "title": item["Title"],
            "url": item["Url"],
            "text": item["ContentText"],
            "scope": "excerpt",
            # EditTime is an update timestamp, not reliable publication time.
            "published_at": "",
        } for item in self._items(result, counts_required=False)]

    def complete_json(self, messages: list, model: str) -> dict:
        """Parse an object from message.content; never execute or guess JSON."""
        validate_model_name(model)
        _validate_messages(messages)
        result = self._request(
            "/v1/chat/completions",
            body={"model": model, "messages": messages, "stream": False},
            timeout=MODEL_TIMEOUT,
        )
        return _completion_object(result)
