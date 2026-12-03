import json
import unittest
from email.message import Message
from io import BytesIO
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import app
from article import analyze_article, normalize_article, prepare_links, read_public_article
from domain import InputError
from zhihu import ModelOutputError


ADDRESS = "https://zhuanlan.zhihu.com/p/123"
BODY = "作者认为试点应先限定预算并保留对照组。"
COMMENT = "团队的样本量太小，应补充不同场景。"


def payload(**patches):
    return {"url": ADDRESS, "title": "试点评估", "text": BODY, "comments": COMMENT, **patches}


class Response(BytesIO):
    def __init__(self, body):
        super().__init__(body.encode())
        self.headers = Message()
        self.headers["Content-Type"] = "text/html; charset=UTF-8"


class ArticleTests(unittest.TestCase):
    def test_batch_canonicalizes_and_preserves_invalid_line_number(self):
        results = prepare_links(f"\n{ADDRESS}?tracking=private\n\nfile:///invalid\n{ADDRESS}/#fragment\nhttps://example.com/doc?a=1")
        self.assertEqual(results, {"links": [ADDRESS, "https://example.com/doc?a=1"], "invalid_lines": [4], "duplicates": 1})
        with self.assertRaises(InputError):
            prepare_links("\n".join([ADDRESS] * 51))

    @patch("article._public_open")
    def test_public_read_requires_exact_supported_canonical_paths(self, opener):
        for target in ("https://example.com/article", "https://www.zhihu.com/question/123", "https://zhihu.com.evil.example/p/123",
                       "https://zhuanlan.zhihu.com:8443/p/123", "https://user:pass@zhuanlan.zhihu.com/p/123",
                       "https://zhuanlan.zhihu.com/p/123/../456", "https://127.0.0.1/p/123"):
            with self.subTest(target=target), self.assertRaises(InputError):
                read_public_article(target)
        opener.assert_not_called()

    @patch("article._public_open")
    def test_public_read_extracts_body_metadata_and_only_matching_comments(self, opener):
        def ld(data):
            return f'<script type="application/ld+json">{json.dumps(data, ensure_ascii=False)}</script>'
        other = ld({"@type": "Article", "url": ADDRESS + "4", "comment": {"text": "另一条讨论"}})
        match = ld({"@type": "Article", "url": ADDRESS, "headline": "试点评估", "comment": {"text": COMMENT}})
        opener.return_value = Response(other + match + '<div class="Post-RichText"><p>第一段 &amp; 保留</p><p>第二段</p>'
                                       '<style>omit</style><span aria-hidden="true">omit</span></div><p>站点导航</p>')
        result = read_public_article(ADDRESS + "?tracking=private#section")
        self.assertEqual((result["url"], result["title"], result["text"], result["comments"]),
                         (ADDRESS, "试点评估", "第一段 & 保留\n第二段", [COMMENT]))
        req = opener.call_args.args[0]
        self.assertEqual(req.full_url, ADDRESS)
        self.assertFalse(any(name.lower() in {"cookie", "authorization"} for name in req.headers))

    @patch("article._public_open")
    def test_answer_text_is_used_only_for_matching_answer(self, opener):
        answer = "https://www.zhihu.com/question/123/answer/456"
        rows = [{"@type": "Answer", "url": answer + "7", "text": "其他回答"},
                {"@type": "Answer", "url": answer, "text": BODY}]
        opener.return_value = Response(f'<script type="application/ld+json">{json.dumps(rows)}</script>')
        result = read_public_article("https://m.zhihu.com/question/123/answer/456?from=share")
        self.assertEqual((result["url"], result["text"], result["comments"]), (answer, BODY, []))

    @patch("article._public_open")
    def test_description_only_and_redirect_do_not_become_article_text(self, opener):
        opener.return_value = Response('<meta property="og:description" content="只有短描述">')
        with self.assertRaisesRegex(InputError, "未返回可识别的正文"):
            read_public_article(ADDRESS)
        opener.side_effect = HTTPError(ADDRESS, 302, "redirect", {}, BytesIO())
        with self.assertRaisesRegex(InputError, "跳转"):
            read_public_article(ADDRESS)
        self.assertEqual(opener.call_count, 2)

    def test_normalization_uses_per_line_ids_and_enforces_budgets(self):
        result = normalize_article(payload(comments=f"\n {COMMENT}\n\n  仅作参考  "))
        self.assertEqual(result["content_scope"], "excerpt")
        self.assertEqual(result["comments"], [{"id": "c1", "text": COMMENT}, {"id": "c2", "text": "仅作参考"}])
        for override in ({"comments": "x" * 2001}, {"comments": "x\n" * 101}, {"text": "x" * 30001},
                         {"text": "x" * 30000, "comments": "\n".join(["c" * 2000] * 21)}, {"content_scope": "guess"}):
            with self.subTest(fields=tuple(override)), self.assertRaises(InputError):
                normalize_article(payload(**override))

    def test_grounded_points_drop_fabricated_or_misattributed_quotes(self):
        client = Mock()
        client.complete_json.return_value = {"summary": "作者建议控制试点预算。", "points": [
            {"text": "应先设对照", "quote": BODY}, {"text": "伪造", "quote": "这句话不在正文材料中"}],
            "themes": [{"stance": "question", "text": "对样本代表性的疑问", "refs": [
                {"comment_id": "c1", "quote": COMMENT}, {"comment_id": "c99", "quote": COMMENT},
                {"comment_id": "c1", "quote": BODY}]},
                {"stance": "support", "text": "虚构支持", "refs": [{"comment_id": "c1", "quote": BODY}]}]}
        report = analyze_article(normalize_article(payload()), client, "fixture")
        self.assertEqual(len(report["points"]), 1)
        self.assertEqual(report["themes"], [{"stance": "question", "text": "对样本代表性的疑问",
                                             "refs": [{"comment_id": "c1", "quote": COMMENT}]}])
        user_message = json.loads(client.complete_json.call_args.args[0][1]["content"])
        self.assertNotIn("url", user_message)
        self.assertNotIn("80%", json.dumps(report))
        self.assertTrue(any("样本" in warning for warning in report["warnings"]))
        self.assertFalse(analyze_article(normalize_article(payload(comments="")), client, "fixture")["themes"])
        client.complete_json.return_value = {"themes": []}
        with self.assertRaises(ModelOutputError):
            analyze_article(normalize_article(payload()), client, "fixture")

    @patch("app._zhihu_client")
    @patch("app.OpenAICompatibleClient")
    @patch("app.SETTINGS")
    def test_custom_model_does_not_use_zhihu_and_report_excludes_api_key(self, settings, constructor, zhihu_client):
        settings.model_profile.return_value = {"id": "custom", "label": "自定义", "provider": "openai_compatible",
                                                "model": "fixture", "base_url": "https://example.com/v1", "api_key": "only-model-key"}
        constructor.return_value.complete_json.return_value = {"summary": "文章主旨"}
        response = app._analyze_article(payload(model="custom", secret="only-zhihu-key"))
        constructor.assert_called_once_with("https://example.com/v1", "only-model-key")
        zhihu_client.assert_not_called()
        serialized = json.dumps(response)
        self.assertNotIn("only-model-key", serialized)
        self.assertNotIn("only-zhihu-key", serialized)
        self.assertEqual(response["report"]["analysis_model"]["id"], "custom")
