"""Validate model citations and deterministically score sourced factual claims.

This module checks reference integrity, evidence scope, and score shape.  It
cannot establish that quoted evidence semantically supports a claim: the model
proposes that relationship and the reader must be able to inspect it.
"""

from __future__ import annotations

from copy import deepcopy
import re
import unicodedata
from urllib.parse import urlsplit, urlunsplit


WEIGHTS = {
    "accuracy": 30,
    "evidence": 25,
    "reasoning": 20,
    "depth": 15,
    "uncertainty": 10,
}

MIN_QUOTE_CHARS = 8
_DIMENSION_NAMES = {
    "accuracy": "事实准确性",
    "evidence": "证据质量",
    "reasoning": "推理质量",
    "depth": "认知深度",
    "uncertainty": "不确定性与适用边界",
}
_REQUIRED_RELATIONS = {
    "supported": {"supports"},
    "refuted": {"refutes"},
    "mixed": {"supports", "refutes"},
}
_STATUS_DETAILS = {
    "scored": "已按固定权重计算事实观点质量分；证据语义关系仍需人工复核。",
    "missing_source": "缺少可追溯的有效原文引文，暂不评分。",
    "excerpt_source": "原文仅有摘要或节选，无法评价完整观点质量。",
    "unverified": "缺少与核验结论方向匹配的有效外部证据，暂不评分。",
    "excerpt_evidence": "所需方向的证据仅有摘要或节选，事实核验仍待完成。",
    "invalid_scores": "分项评分缺失、格式无效或与核验状态矛盾，无法计算综合分。",
    "not_applicable": "价值主张不判定客观正确性，不与事实观点混排。",
    "prediction_pending": "预测尚不作为已核实事实评分，保留论证质量分项。",
    "invalid_claim_kind": "观点类型无效，无法选择评分规则。",
    "invalid_claim": "观点结构无效，暂不评分。",
}


def _normalized_text(value: object) -> str:
    return re.sub(r"\s+", " ", value).strip() if isinstance(value, str) else ""


def _valid_quote(quote: object, text: object) -> bool:
    """Use literal containment after whitespace folding, never fuzzy matching."""
    normalized = _normalized_text(quote)
    return (
        len(re.sub(r"\s", "", normalized)) >= MIN_QUOTE_CHARS
        and normalized in _normalized_text(text)
    )


def _unique_index(items: object) -> dict[str, dict]:
    """Ambiguous duplicate IDs are excluded instead of arbitrarily resolved."""
    result: dict[str, dict] = {}
    duplicates: set[str] = set()
    if not isinstance(items, list):
        return result
    for item in items:
        if not isinstance(item, dict):
            continue
        identifier = item.get("id")
        if not isinstance(identifier, str) or not identifier.strip():
            continue
        if identifier in result:
            duplicates.add(identifier)
        else:
            result[identifier] = item
    return {key: value for key, value in result.items() if key not in duplicates}


def _public_url_shape(value: object) -> bool:
    """Check URL syntax only; this does not fetch or endorse the destination."""
    if not isinstance(value, str):
        return False
    try:
        parsed = urlsplit(value)
        return parsed.scheme in {"http", "https"} and bool(parsed.hostname)
    except ValueError:
        return False


def _canonical_evidence_url(value: object) -> str:
    """Identify the same document without merging arbitrary query documents."""
    if not _public_url_shape(value):
        return ""
    parsed = urlsplit(value.strip())
    hostname = parsed.hostname.lower()
    is_zhihu = hostname == "zhihu.com" or hostname.endswith(".zhihu.com")
    if hostname in {"zhihu.com", "www.zhihu.com", "m.zhihu.com"}:
        hostname = "www.zhihu.com"
    try:
        port = parsed.port
    except ValueError:
        return ""
    netloc = hostname
    if port and not ((parsed.scheme == "http" and port == 80) or (parsed.scheme == "https" and port == 443)):
        netloc += f":{port}"
    return urlunsplit((
        "https" if is_zhihu else parsed.scheme.lower(),
        netloc,
        parsed.path.rstrip("/"),
        "" if is_zhihu else parsed.query,
        "",
    ))


def _document_fingerprint(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value))


def _source_identity_keys(sources: object) -> tuple[set[str], set[str]]:
    urls: set[str] = set()
    full_texts: set[str] = set()
    for source in sources if isinstance(sources, list) else []:
        if not isinstance(source, dict):
            continue
        canonical = _canonical_evidence_url(source.get("url"))
        if canonical:
            urls.add(canonical)
        if source.get("content_scope") == "full":
            fingerprint = _document_fingerprint(source.get("text"))
            if fingerprint:
                full_texts.add(fingerprint)
    return urls, full_texts


def _source_refs(
    refs: object, sources: dict[str, dict], warnings: list[str]
) -> tuple[list[dict], bool]:
    valid: list[dict] = []
    has_full_source = False
    if not isinstance(refs, list):
        warnings.append("原文引用必须为列表，已清除无效引用。")
        return valid, has_full_source
    for position, ref in enumerate(refs, start=1):
        prefix = f"原文引用 {position}"
        if not isinstance(ref, dict):
            warnings.append(f"{prefix}结构无效，已移除。")
            continue
        source_id = ref.get("source_id")
        source = sources.get(source_id) if isinstance(source_id, str) else None
        if source is None:
            warnings.append(f"{prefix}的来源 ID 不存在或不唯一，已移除。")
            continue
        comment_id = ref.get("comment_id")
        if comment_id is None:
            quoted_text = source.get("text")
        elif isinstance(comment_id, str) and comment_id.strip():
            comment = _unique_index(source.get("comments", [])).get(comment_id)
            if comment is None:
                warnings.append(f"{prefix}的评论 ID 不存在或不唯一，已移除。")
                continue
            quoted_text = comment.get("text")
        else:
            warnings.append(f"{prefix}的评论 ID 无效，已移除。")
            continue
        quote = ref.get("quote")
        if not _valid_quote(quote, quoted_text):
            warnings.append(
                f"{prefix}不是对应正文或评论的真实引文，或少于 "
                f"{MIN_QUOTE_CHARS} 个非空白字符，已移除。"
            )
            continue
        cleaned = {
            "source_id": source_id,
            "comment_id": comment_id,
            "quote": quote.strip(),
        }
        if cleaned not in valid:
            valid.append(cleaned)
        has_full_source |= source.get("content_scope") == "full"
    return valid, has_full_source


def _evidence_refs(
    refs: object,
    evidence: dict[str, dict],
    warnings: list[str],
    source_urls: set[str],
    source_full_texts: set[str],
) -> tuple[list[dict], set[str], set[str]]:
    valid: list[dict] = []
    all_relations: set[str] = set()
    full_relations: set[str] = set()
    if not isinstance(refs, list):
        warnings.append("证据引用必须为列表，已清除无效引用。")
        return valid, all_relations, full_relations
    for position, ref in enumerate(refs, start=1):
        prefix = f"证据引用 {position}"
        if not isinstance(ref, dict):
            warnings.append(f"{prefix}结构无效，已移除。")
            continue
        evidence_id = ref.get("evidence_id")
        item = evidence.get(evidence_id) if isinstance(evidence_id, str) else None
        if item is None:
            warnings.append(f"{prefix}的证据 ID 不存在或不唯一，已移除。")
            continue
        if not _public_url_shape(item.get("url")):
            warnings.append(f"{prefix}缺少有效 HTTP(S) 来源地址，已移除。")
            continue
        if _canonical_evidence_url(item.get("url")) in source_urls:
            warnings.append(f"{prefix}与原文是同一链接（已消除知乎跟踪参数等变体），不能充当独立外部证据，已移除。")
            continue
        if _document_fingerprint(item.get("text")) in source_full_texts:
            warnings.append(f"{prefix}与已有原文全文在标准化后相同，不能以转载或重复正文完成独立核验，已移除。")
            continue
        relation = ref.get("relation")
        if not isinstance(relation, str) or relation not in {"supports", "refutes", "context"}:
            warnings.append(f"{prefix}的证据方向无效，已移除。")
            continue
        quote = ref.get("quote")
        if not _valid_quote(quote, item.get("text")):
            warnings.append(
                f"{prefix}不是对应证据的真实引文，或少于 "
                f"{MIN_QUOTE_CHARS} 个非空白字符，已移除。"
            )
            continue
        cleaned = {"evidence_id": evidence_id, "quote": quote.strip(), "relation": relation}
        if cleaned not in valid:
            valid.append(cleaned)
        all_relations.add(relation)
        if item.get("scope") == "full":
            full_relations.add(relation)
    return valid, all_relations, full_relations


def _validated_scores(scores: object, kind: object, warnings: list[str]) -> tuple[dict, bool]:
    cleaned: dict[str, dict] = {}
    all_valid = True
    score_map = scores if isinstance(scores, dict) else {}
    for dimension in WEIGHTS:
        entry = score_map.get(dimension)
        entry = entry if isinstance(entry, dict) else {}
        level = entry.get("level")
        reason = entry.get("reason")
        reason = reason.strip() if isinstance(reason, str) else ""
        if dimension == "accuracy" and isinstance(kind, str) and kind in {"value", "prediction"}:
            cleaned[dimension] = {
                "level": None,
                "reason": "价值主张不适用事实准确性评分。" if kind == "value" else "预测结果尚不适用事实准确性评分。",
            }
            continue
        valid = type(level) is int and 0 <= level <= 4 and bool(reason)
        cleaned[dimension] = {"level": level if valid else None, "reason": reason}
        if not valid:
            all_valid = False
            warnings.append(
                f"{_DIMENSION_NAMES[dimension]}分项无效：level 必须为 0–4 的整数且 reason 非空；未作钳制或补分。"
            )
    return cleaned, all_valid


def score_claims(claims: list, sources: list, evidence: list) -> list:
    """Return independent copies with sanitized citations and a guarded score.

    Ratings are integer levels 0..4.  Factual totals are the fixed weighted
    sum, converted to 0..100 and rounded using Python's ``round``.  Invalid or
    incomplete inputs never cause weight renormalization or default scores.
    Likes and comment counts are intentionally not read.

    ``confidence`` is only ``low`` or ``medium`` and describes evidence
    coverage, not a statistical probability or an independent fact check.
    """
    if not isinstance(claims, list):
        raise TypeError("claims 必须为列表")
    source_index = _unique_index(sources)
    evidence_index = _unique_index(evidence)
    source_urls, source_full_texts = _source_identity_keys(sources)
    results: list[dict] = []
    for raw_claim in claims:
        claim = deepcopy(raw_claim) if isinstance(raw_claim, dict) else {}
        warnings: list[str] = []
        claim["total_score"] = None
        claim["confidence"] = "low"
        claim["confidence_reason"] = "证据覆盖不足；这是 AI 辅助评估的证据充分程度，并非统计概率。"
        kind = claim.get("kind")
        source_refs, has_full_source = _source_refs(claim.get("source_refs", []), source_index, warnings)
        evidence_refs, relations, full_relations = _evidence_refs(
            claim.get("evidence_refs", []), evidence_index, warnings, source_urls, source_full_texts
        )
        claim["source_refs"] = source_refs
        claim["evidence_refs"] = evidence_refs
        claim["scores"], valid_scores = _validated_scores(claim.get("scores"), kind, warnings)

        required = _REQUIRED_RELATIONS.get(claim.get("verification")) if isinstance(claim.get("verification"), str) else None
        evidence_status = None
        if kind == "fact":
            if required is None or not required.issubset(relations):
                claim["verification"] = "unverified"
                evidence_status = "unverified"
                warnings.append("事实核验结论缺少相应方向的有效外部证据，已标记为待核验。")
            elif not required.issubset(full_relations):
                claim["verification"] = "unverified"
                evidence_status = "excerpt_evidence"
                warnings.append("摘要或节选证据不能完成事实核验，已标记为待核验。")
            else:
                warnings.append("程序仅验证引文存在和证据方向字段；语义支持关系由 AI 判断，仍需人工复核。")
        elif kind == "value":
            claim["verification"] = "not_applicable"
        elif kind == "prediction":
            claim["verification"] = "pending"

        if kind == "fact" and claim.get("verification") == "unverified":
            claim["scores"]["accuracy"] = {
                "level": None,
                "reason": "事实仍待核验，现有独立全文证据不足以支持准确性评分。",
            }
        elif kind == "fact" and claim.get("verification") == "refuted":
            accuracy_level = claim["scores"]["accuracy"]["level"]
            if type(accuracy_level) is int and accuracy_level > 1:
                valid_scores = False
                warnings.append("核验状态为 refuted，却给出大于 1 的准确性等级，评分相互矛盾；已拒绝该分项和综合分，未作钳制。")
                claim["scores"]["accuracy"] = {
                    "level": None,
                    "reason": "准确性评分与 refuted 核验状态矛盾，需重新评估。",
                }

        if not isinstance(raw_claim, dict):
            status = "invalid_claim"
        elif not isinstance(kind, str) or kind not in {"fact", "value", "prediction"}:
            status = "invalid_claim_kind"
        elif not source_refs:
            status = "missing_source"
            warnings.append("无有效原文引用，无法追溯观点，综合分为空。")
        elif not has_full_source:
            status = "excerpt_source"
            warnings.append("有效原文引用均来自摘要或节选，置信等级为低，综合分为空。")
        elif kind == "value":
            status = "not_applicable"
        elif kind == "prediction":
            status = "prediction_pending"
        elif evidence_status:
            status = evidence_status
        elif not valid_scores:
            status = "invalid_scores"
        else:
            status = "scored"
            claim["total_score"] = round(
                sum(WEIGHTS[key] * claim["scores"][key]["level"] for key in WEIGHTS) / 4
            )
            claim["confidence"] = "medium"
            claim["confidence_reason"] = (
                "有全文原文及所需方向的全文证据；引文真实性已检查，语义关系由 AI 辅助判断，"
                "独立性和事实结论仍需复核，因此不标为高置信，也不代表统计概率。"
            )
        claim["score_status"] = status
        claim["score_status_detail"] = _STATUS_DETAILS[status]
        claim["warnings"] = warnings
        results.append(claim)
    return results
