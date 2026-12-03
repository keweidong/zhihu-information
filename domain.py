"""Input boundaries and sampling. No LLM or network needed."""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
from hashlib import sha256
import re
from urllib.parse import urlsplit, urlunsplit


class InputError(ValueError):
    pass


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def text(value, name: str, limit: int = 30000, required: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise InputError(f"{name} 必须是文本。")
    value = value.strip()
    if required and not value:
        raise InputError(f"请填写 {name}。")
    if len(value) > limit:
        raise InputError(f"{name} 超过 {limit} 字符，请缩小材料范围。")
    return value


def count(value, name: str, default=None):
    if value is None or value == "":
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise InputError(f"{name} 必须为非负整数或 null。")
    return value


def url(value) -> str:
    value = text(value, "链接", 3000)
    if not value:
        return ""
    try:
        parts = urlsplit(value)
        if parts.scheme not in ("https", "http") or not parts.hostname or parts.username or parts.password:
            raise ValueError()
        if any(ord(c) < 33 for c in value):
            raise ValueError()
    except ValueError as exc:
        raise InputError("来源链接须为有效的 http/https 地址，不得含账号密码。") from exc
    return value


def canonical_url(value: str) -> str:
    p = urlsplit(value)
    # Query parameters can identify arbitrary evidence documents; remove them only for Zhihu IDs.
    if p.hostname and (p.hostname == "zhihu.com" or p.hostname.endswith(".zhihu.com")):
        return urlunsplit((p.scheme, p.netloc.lower(), p.path.rstrip("/"), "", ""))
    return value


def identifier(value, prefix: str, index: int) -> str:
    value = text(value, "ID", 160) or f"{prefix}{index}"
    if not re.fullmatch(r"[\w:.-]+", value):
        raise InputError("ID 只能包含字母、数字、下划线、点、冒号和连字符。")
    return value


def sequence(value, name: str, maximum: int) -> list:
    if not isinstance(value, list):
        raise InputError(f"{name} 必须是数组。")
    if len(value) > maximum:
        raise InputError(f"{name} 最多允许 {maximum} 项。")
    return value


def normalize_dataset(data: dict) -> dict:
    if not isinstance(data, dict):
        raise InputError("JSON 顶层必须是对象，包含 event、sources 和 evidence。")
    event = text(data.get("event"), "事件", 200, required=True)
    sources, evidence, warnings, seen_ids, seen_urls = [], [], [], set(), set()
    for i, raw in enumerate(sequence(data.get("sources", []), "sources", 100), 1):
        if not isinstance(raw, dict):
            raise InputError("每条来源必须是对象。")
        sid = identifier(raw.get("id"), "s", i)
        if sid in seen_ids:
            raise InputError(f"来源 ID 重复：{sid}。")
        seen_ids.add(sid)
        link = url(raw.get("url"))
        canon = canonical_url(link)
        if canon and canon in seen_urls:
            warnings.append(f"已按链接去重：{sid}。")
            continue
        if canon:
            seen_urls.add(canon)
        scope = raw.get("content_scope", "excerpt")
        if scope not in ("full", "excerpt"):
            raise InputError("content_scope 只能为 full 或 excerpt。")
        comments, seen_comments = [], set()
        for j, c in enumerate(sequence(raw.get("comments", []), "comments", 300), 1):
            if not isinstance(c, dict):
                raise InputError("评论须为对象。")
            cid = identifier(c.get("id"), sid + "-c", j)
            if cid in seen_comments:
                raise InputError(f"来源 {sid} 的评论 ID 重复。")
            seen_comments.add(cid)
            comments.append({"id": cid, "text": text(c.get("text"), "评论正文", 6000, True),
                             "parent_id": text(c.get("parent_id"), "父评论 ID", 160) or None,
                             "votes": count(c.get("votes"), "评论点赞数"),
                             "author": text(c.get("author"), "评论作者", 200)})
        for c in comments:
            if c["parent_id"] and c["parent_id"] not in seen_comments:
                warnings.append(f"评论 {c['id']} 缺少父评论，请谨慎解释上下文。")
        comments_scope = raw.get("comments_scope", "sample" if comments else "none")
        if comments_scope not in ("full", "sample", "none"):
            raise InputError("comments_scope 只能为 full、sample 或 none。")
        if comments and comments_scope == "none":
            comments_scope = "sample"
        total_comments = count(raw.get("comment_count"), "评论数")
        if comments_scope == "full" and total_comments is not None and total_comments != len(comments):
            comments_scope = "sample"
            warnings.append(f"{sid} 的导入评论数量与总数不一致，已标记为评论样本。")
        sources.append({"id": sid, "title": text(raw.get("title"), "标题", 500) or "未命名材料",
                        "url": link, "author": text(raw.get("author"), "作者", 200),
                        "kind": text(raw.get("kind"), "内容类型", 50) or "article",
                        "text": text(raw.get("text"), "来源正文", 30000, True),
                        "content_scope": scope, "votes": count(raw.get("votes"), "赞同数"),
                        "comment_count": total_comments, "comments": comments,
                        "comments_scope": comments_scope,
                        "created_at": text(raw.get("created_at"), "发布时间", 80),
                        "collected_at": text(raw.get("collected_at"), "获取时间", 80) or now(),
                        "provenance": "synthetic" if raw.get("provenance") == "synthetic" else "provided"})
    seen_eids = set()
    for i, raw in enumerate(sequence(data.get("evidence", []), "evidence", 60), 1):
        if not isinstance(raw, dict):
            raise InputError("每条证据必须是对象。")
        eid = identifier(raw.get("id"), "e", i)
        if eid in seen_eids:
            raise InputError(f"证据 ID 重复：{eid}。")
        seen_eids.add(eid)
        scope = raw.get("scope", "excerpt")
        if scope not in ("full", "excerpt"):
            raise InputError("证据 scope 只能为 full 或 excerpt。")
        evidence.append({"id": eid, "title": text(raw.get("title"), "证据标题", 500),
                         "url": url(raw.get("url")), "text": text(raw.get("text"), "证据正文", 30000, True),
                         "scope": scope, "published_at": text(raw.get("published_at"), "证据日期", 80),
                         "provenance": "synthetic" if raw.get("provenance") == "synthetic" else "provided"})
    if any(s["content_scope"] != "full" for s in sources):
        warnings.append("部分材料仅有摘要，分析仅覆盖已获取文本；其观点不计算完整质量总分。")
    if any(s["comments_scope"] != "full" for s in sources):
        warnings.append("评论未完整获取，样本观点分布不能代表整个评论区或公众意见。")
    return {"event": event, "sources": sources, "evidence": evidence, "warnings": warnings}


def from_search(item: dict) -> dict:
    cid = str(item.get("ContentID", ""))
    link = url(item.get("Url"))
    kind = str(item.get("ContentType", "answer")).lower()
    sid = "zh-" + sha256((kind + (cid or canonical_url(link))).encode()).hexdigest()[:16]
    created = item.get("CreateTime")
    try:
        created = datetime.fromtimestamp(int(created), timezone.utc).isoformat() if created else ""
    except (ValueError, TypeError, OverflowError, OSError):
        created = ""
    comments = [{"id": f"{sid}-c{i}", "text": c["Content"]} for i, c in
                enumerate(item.get("CommentInfoList") or [], 1) if isinstance(c, dict) and c.get("Content")]
    return {"id": sid, "title": item.get("Title", ""), "url": link, "kind": kind,
            "author": item.get("AuthorName", ""), "text": item.get("ContentText", ""),
            "content_scope": "excerpt", "votes": item.get("VoteUpCount"),
            "comment_count": item.get("CommentCount"), "created_at": created,
            "collected_at": now(), "comments": comments, "comments_scope": "sample" if comments else "none"}


def date_bound(value: str, end=False):
    if not value:
        return None
    try:
        d = datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone(timedelta(hours=8)))
        return (d + timedelta(days=1) if end else d).timestamp()
    except (ValueError, TypeError) as exc:
        raise InputError("日期必须为 YYYY-MM-DD。") from exc


def filter_sources(sources, min_votes=0, min_comments=0, start_date="", end_date=""):
    min_votes = count(min_votes, "最低赞同数", 0)
    min_comments = count(min_comments, "最低评论数", 0)
    start, end = date_bound(start_date), date_bound(end_date, True)
    if start is not None and end is not None and start >= end:
        raise InputError("开始日期不能晚于结束日期。")
    result = []
    for s in sources:
        if min_votes and (s["votes"] is None or s["votes"] < min_votes):
            continue
        if min_comments and (s["comment_count"] is None or s["comment_count"] < min_comments):
            continue
        if start is not None or end is not None:
            try:
                d = datetime.fromisoformat(s["created_at"].replace("Z", "+00:00"))
                if d.tzinfo is None:
                    d = d.replace(tzinfo=timezone(timedelta(hours=8)))
                stamp = d.timestamp()
            except (ValueError, TypeError):
                continue
            if (start is not None and stamp < start) or (end is not None and stamp >= end):
                continue
        result.append(s)
    return result
