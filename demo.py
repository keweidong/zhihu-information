"""Wholly fictional, prewritten example. Never invokes AI or the network."""
from domain import normalize_dataset, now
from scoring import score_claims


def make_demo():
    data = normalize_dataset({
        "event": "虚构示例：示例市夜间公交试点",
        "sources": [
            {"id": "s1", "title": "试点到底有没有延长末班车？（虚构）", "url": "https://example.com/demo/discussion-1",
             "author": "示例作者甲", "kind": "answer", "provenance": "synthetic", "votes": 1280,
             "comment_count": 2, "created_at": "2026-11-01T08:00:00+08:00", "content_scope": "full",
             "text": "试点中的A线末班车由22点延长至23点。这个变化只覆盖A线，不能说全市线路都延长了。公告足以核实末班车变化，但是否方便居民，还需要看实际班次、换乘和使用情况。",
             "comments_scope": "full", "comments": [
                 {"id": "s1-c1", "text": "即使客流不高，基本公共服务也应优先照顾夜班工作者。", "author": "示例评论者", "votes": 56},
                 {"id": "s1-c2", "parent_id": "s1-c1", "text": "赞同照顾夜班工作者，但还需要比较夜班公交与其他交通补贴的成本。", "votes": 12}]},
            {"id": "s2", "title": "对夜间公交成本的担忧（虚构）", "url": "https://example.com/demo/discussion-2",
             "author": "示例作者乙", "kind": "article", "provenance": "synthetic", "votes": 86,
             "comment_count": 18, "created_at": "2026-11-02T09:00:00+08:00", "content_scope": "full",
             "text": "夜间公交试点的运营成本已经增加了一倍。这个数字来自群聊，我还没有找到预算或运营方资料，不能拿它直接作决策。我的预测是试点结束后会扩展到其他线路，但这取决于评估结果。",
             "comments_scope": "sample", "comments": [
                 {"id": "s2-c1", "text": "先把成本数据的统计范围说清楚，单条线路和整个公交系统不是一个口径。", "votes": 8}]}],
        "evidence": [{"id": "e1", "title": "虚构试点公告（用于离线演示）", "url": "https://example.com/demo/notice",
                      "text": "示例市交通服务中心公告：本次试点仅在A线实施，末班车由22点延长至23点。试点期限为30天，结束后进行评估；本公告未披露运营成本或扩展计划。",
                      "scope": "full", "published_at": "2026-11-01", "provenance": "synthetic"}]})
    def scores(a, e, r, d, u):
        return {k: {"level": v, "reason": reason} for k, v, reason in [
            ("accuracy", a, "演示公告直接支持这一范围明确的事实。" if a is not None else "缺乏可核验的成本数据。"),
            ("evidence", e, "按所提供材料的来源与直接支持程度评价。"),
            ("reasoning", r, "检查结论是否超出其前提。"),
            ("depth", d, "检查是否说明作用机制、反例及取舍。"),
            ("uncertainty", u, "检查是否明确未知及适用范围。")]}
    claims = [
        {"id": "c1", "statement": "试点仅将A线末班车从22点延长到23点。", "kind": "fact",
         "source_refs": [{"source_id": "s1", "comment_id": None, "quote": "试点中的A线末班车由22点延长至23点。"}],
         "support": "演示公告明确列出了线路和时刻。", "opposition": "材料中未发现针对该时刻变化的反证。",
         "verification": "supported", "evidence_refs": [{"evidence_id": "e1", "quote": "本次试点仅在A线实施，末班车由22点延长至23点。", "relation": "supports"}],
         "scores": scores(4, 3, 3, 2, 4)},
        {"id": "c2", "statement": "夜间公交试点运营成本已增加一倍。", "kind": "fact",
         "source_refs": [{"source_id": "s2", "comment_id": None, "quote": "夜间公交试点的运营成本已经增加了一倍。"}],
         "support": "作者只提及群聊传闻。", "opposition": "缺少预算、基期及运营方资料；现有公告不能核实成本。",
         "verification": "unverified", "evidence_refs": [], "scores": scores(None, 0, 1, 1, 3)},
        {"id": "c3", "statement": "即使客流不高，也应优先保障夜班工作者的公共交通。", "kind": "value",
         "source_refs": [{"source_id": "s1", "comment_id": "s1-c1", "quote": "即使客流不高，基本公共服务也应优先照顾夜班工作者。"}],
         "support": "评论强调基本服务和公平。", "opposition": "回复提出应比较其他交通补贴的成本。",
         "verification": "not_applicable", "evidence_refs": [], "scores": scores(None, 1, 2, 2, 2)},
        {"id": "c4", "statement": "试点评估后可能扩展到其他线路。", "kind": "prediction",
         "source_refs": [{"source_id": "s2", "comment_id": None, "quote": "我的预测是试点结束后会扩展到其他线路，但这取决于评估结果。"}],
         "support": "提出了取决于评估的条件。", "opposition": "公告没有给出扩展承诺或具体判定标准。",
         "verification": "pending", "evidence_refs": [], "scores": scores(None, 1, 2, 1, 2)}]
    scored = score_claims(claims, data["sources"], data["evidence"])
    report = {"event": data["event"], "generated_at": now(), "demo": True,
              "summary": "这是预先编写的虚构示例，展示可核验事实、缺证断言、价值取舍和未来预测如何分别处理。未调用知乎或AI。",
              "consensus": [], "disagreements": ["评论对公共服务公平与成本效率的优先级存在不同考虑。[c3]"],
              "open_questions": ["成本究竟增加多少，尚缺预算和统计口径。[c2]", "试点是否扩展，需要等待评估和后续决定。[c4]"],
              "warnings": ["所有事件、作者、材料、证据、互动量和评分均为演示构造，链接为占位地址，不能用作真实事件结论。"] + data["warnings"],
              "sources": data["sources"], "evidence": data["evidence"], "claims": scored,
              "coverage": {"source_count": 2, "full_text_count": 2, "comment_count": 3,
                           "claim_count": 4, "scored_count": sum(c["total_score"] is not None for c in scored)}}
    return dict(data, report=report)
