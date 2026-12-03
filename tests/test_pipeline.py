"""Offline integration checks: no HTTP server, browser, account, or paid API."""

from datetime import datetime
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import app
from domain import InputError, filter_sources, normalize_dataset
from pipeline import analyze, search
from model_client import OpenAICompatibleClient
from settings import SettingsStore
from zhihu import ModelOutputError, ZhihuClient, ZhihuError


SOURCE_QUOTE = "本次试验中实验组的平均通勤时间减少了十分钟。"
COMMENT_QUOTE = "样本只来自一个片区，无法直接推断其他城区的情况。"
EVIDENCE_QUOTE = "公开的完整统计表显示，实验组平均通勤时间下降十分钟。"


def source(**overrides):
    row = {
        "id": "s1", "title": "通勤试验讨论", "url": "https://www.zhihu.com/answer/123",
        "author": "待分析作者", "text": SOURCE_QUOTE, "content_scope": "full",
        "votes": 23, "comment_count": 1, "created_at": "2026-11-28T00:00:00+08:00",
        "comments": [{"id": "s1-c1", "text": COMMENT_QUOTE, "parent_id": None,
                      "votes": 42, "author": "评论作者"}], "comments_scope": "full",
    }
    row.update(overrides)
    return row


def evidence(**overrides):
    row = {"id": "e1", "title": "公开统计表", "url": "https://data.example.org/study",
           "text": EVIDENCE_QUOTE, "scope": "full", "published_at": "2026-11-28"}
    row.update(overrides)
    return row


def dataset(**overrides):
    value = {"event": "通勤试验", "sources": [source()], "evidence": [evidence()],
             "research": False}
    value.update(overrides)
    return value


def extraction(**overrides):
    row = {"id": "c1", "statement": "该试验的实验组通勤时间减少十分钟。", "kind": "fact",
           "source_refs": [{"source_id": "s1", "comment_id": None, "quote": SOURCE_QUOTE}],
           "support": "作者报告试验前后数据。", "opposition": "样本外适用性仍有限。"}
    row.update(overrides)
    return {"claims": [row]}


def evaluation(**overrides):
    row = {"id": "c1", "verification": "supported",
           "evidence_refs": [{"evidence_id": "e1", "quote": EVIDENCE_QUOTE, "relation": "supports"}],
           "scores": {name: {"level": 4, "reason": "在本次材料范围内论据充分。"}
                      for name in ("accuracy", "evidence", "reasoning", "depth", "uncertainty")}}
    row.update(overrides)
    return {"evaluations": [row], "summary": {"text": "试验中观察到通勤时间改善。", "claim_ids": ["c1"]},
            "consensus": [], "disagreements": [], "open_questions": []}


def fake_client(extract=None, evaluate=None):
    client = Mock()
    client.complete_json.side_effect = [extract or extraction(), evaluate or evaluation()]
    client.global_search.return_value = []
    client.search.return_value = []
    return client


def search_item(content_id="123", **overrides):
    value = {"ContentID": content_id, "ContentType": "Answer", "Title": "试验讨论",
             "Url": f"https://www.zhihu.com/answer/{content_id}", "ContentText": SOURCE_QUOTE,
             "VoteUpCount": 23, "CommentCount": 1, "AuthorName": "作者",
             "CreateTime": int(datetime.fromisoformat("2026-11-28T00:00:00+08:00").timestamp()),
             "CommentInfoList": [{"Content": COMMENT_QUOTE}]}
    value.update(overrides)
    return value


class DomainTests(unittest.TestCase):
    def test_normalization_retains_comment_context_and_missing_counts(self):
        value = normalize_dataset(dataset(sources=[source(votes=None, comment_count=None,
            comments=[{"id": "c1", "text": COMMENT_QUOTE, "parent_id": "missing-parent"}])]))
        self.assertIsNone(value["sources"][0]["votes"])
        self.assertEqual(value["sources"][0]["comments"][0]["parent_id"], "missing-parent")
        self.assertTrue(any("父评论" in warning for warning in value["warnings"]))

    def test_import_duplicate_ids_and_invalid_fields_are_rejected(self):
        invalid = [None, [], {}, {"event": "x", "sources": {}},
                   dataset(sources=[source(), source()]),
                   dataset(sources=[source(votes=True)]),
                   dataset(sources=[source(comment_count=-1)]),
                   dataset(sources=[source(text="")]),
                   dataset(sources=[source(content_scope="unknown")]),
                   dataset(sources=[source(url="javascript:alert(1)")]),
                   dataset(sources=[source(url="https://user:password@example.com/")]),
                   dataset(evidence=[evidence(), evidence()]),
                   dataset(evidence=[evidence(scope="unknown")]),
                   dataset(sources=[source(comments=[{"id": "c", "text": "a"},
                                                     {"id": "c", "text": "b"}])])]
        for value in invalid:
            with self.subTest(value=value):
                with self.assertRaises(InputError):
                    normalize_dataset(value)

    def test_import_url_dedup_and_comment_completeness_downgrade(self):
        value = normalize_dataset(dataset(sources=[source(comment_count=999),
            source(id="s2", url="https://www.zhihu.com/answer/123?utm_source=other")]))
        self.assertEqual(len(value["sources"]), 1)
        self.assertEqual(value["sources"][0]["comments_scope"], "sample")
        self.assertTrue(any("去重" in warning for warning in value["warnings"]))

    def test_beijing_inclusive_day_and_unknown_date_filter(self):
        dates = ["2026-11-27T15:59:59Z", "2026-11-27T16:00:00Z",
                 "2026-11-28T23:59:59+08:00", "2026-11-28T16:00:00Z", "", "invalid"]
        sources = normalize_dataset(dataset(sources=[
            source(id=f"s{i}", url=f"https://example.com/{i}", created_at=date)
            for i, date in enumerate(dates)]))["sources"]
        selected = filter_sources(sources, start_date="2026-11-28", end_date="2026-11-28")
        self.assertEqual([row["id"] for row in selected], ["s1", "s2"])
        self.assertEqual(len(filter_sources(sources)), len(dates))
        with self.assertRaises(InputError):
            filter_sources(sources, start_date="2026-11-29", end_date="2026-11-28")

    def test_unknown_interaction_counts_only_excluded_when_filter_enabled(self):
        rows = normalize_dataset(dataset(sources=[source(votes=None, comment_count=None)]))["sources"]
        self.assertEqual(len(filter_sources(rows)), 1)
        self.assertEqual(filter_sources(rows, min_votes=1), [])
        self.assertEqual(filter_sources(rows, min_comments=1), [])


class SearchTests(unittest.TestCase):
    def test_three_sampling_sorts_query_dedup_filter_and_excerpt_scope(self):
        client = fake_client()
        client.search.return_value = [search_item(), search_item("2", VoteUpCount=2),
                                      search_item("3", ContentType="Question")]
        result = search({"event": "通勤试验", "queries": ["通勤试验", "别名"], "min_votes": 10,
                         "start_date": "2026-11-28", "end_date": "2026-11-28"}, client)
        self.assertEqual(len(client.search.call_args_list), 6)
        self.assertEqual([call.args[1] for call in client.search.call_args_list[:3]],
                         ["VoteUpCount:desc", "CommentCount:desc", "CreateTime:desc"])
        self.assertEqual(len(result["sources"]), 1)
        self.assertEqual(result["retrieved_count"], 2)
        self.assertEqual(result["sources"][0]["content_scope"], "excerpt")
        self.assertEqual(result["sources"][0]["comments_scope"], "sample")

    def test_same_content_id_with_different_answer_routes_is_deduplicated(self):
        client = fake_client()
        client.search.side_effect = [[search_item()],
            [search_item(Url="https://www.zhihu.com/question/456/answer/123")], []]
        result = search({"event": "通勤试验"}, client)
        self.assertEqual(len(result["sources"]), 1)

    def test_bad_filter_is_rejected_before_billable_call(self):
        for fields in ({"min_votes": True}, {"min_comments": -1},
                       {"start_date": "2026-12-01", "end_date": "2026-11-28"}):
            client = fake_client()
            with self.assertRaises(InputError):
                search({"event": "通勤试验", **fields}, client)
            client.search.assert_not_called()

    def test_partial_search_failure_preserves_sample_and_warns(self):
        client = fake_client()
        client.search.side_effect = [[search_item()], ZhihuError("upstream unavailable")]
        result = search({"event": "通勤试验"}, client)
        self.assertEqual(len(result["sources"]), 1)
        self.assertTrue(any("覆盖不完整" in warning for warning in result["warnings"]))


class AnalyzeTests(unittest.TestCase):
    def test_custom_model_handles_both_calls_and_zhihu_only_researches(self):
        researcher = fake_client()
        model = fake_client()
        report = analyze(dataset(research=True, model="saved-profile-id"), researcher,
                         model_client=model, model_name="provider/custom-model")
        self.assertEqual(model.complete_json.call_count, 2)
        self.assertEqual([call.args[1] for call in model.complete_json.call_args_list],
                         ["provider/custom-model"] * 2)
        researcher.complete_json.assert_not_called()
        researcher.global_search.assert_called_once()
        model.global_search.assert_not_called()
        self.assertEqual(report["methodology"]["model"], "provider/custom-model")

    def test_custom_model_can_analyze_imports_without_zhihu(self):
        model = fake_client()
        report = analyze(dataset(), None, model_client=model, model_name="local-model")
        self.assertEqual(report["methodology"]["model"], "local-model")
        self.assertEqual(model.complete_json.call_count, 2)
        model.global_search.assert_not_called()

    def test_missing_research_client_and_invalid_model_stop_before_model_call(self):
        model = fake_client()
        with self.assertRaises(InputError):
            analyze(dataset(research=True), None, model_client=model, model_name="custom-model")
        for name in (None, "", "model name", "model\nheader", "x" * 201):
            with self.subTest(name=name), self.assertRaises(InputError):
                analyze(dataset(), None, model_client=model, model_name=name)
        model.complete_json.assert_not_called()

    def test_legacy_analysis_keeps_builtin_model_validation(self):
        client = fake_client()
        with self.assertRaises(InputError):
            analyze(dataset(model="unknown-model"), client)
        client.complete_json.assert_not_called()
        with self.assertRaises(InputError):
            analyze(dataset(), None)

    @patch("model_client.urlopen")
    @patch("zhihu.urlopen")
    def test_search_and_model_credentials_remain_separate(self, search_open, model_open):
        zhihu_secret, model_key = "fake-zhihu-key-only", "fake-custom-key-only"
        search_open.return_value = io.BytesIO(b'{"Code":0,"Data":{"Items":[]}}')
        answers = ["结果如下：\n```JSON\n" + json.dumps(result, ensure_ascii=False) + "\n```"
                   for result in (extraction(), evaluation())]
        model_open.side_effect = [io.BytesIO(json.dumps({"choices": [{"message": {
            "content": answer}, "finish_reason": "stop"}]}, ensure_ascii=False).encode("utf-8"))
            for answer in answers]
        report = analyze(dataset(research=True, secret=zhihu_secret), ZhihuClient(zhihu_secret),
                         model_client=OpenAICompatibleClient("https://custom.example.org/v1", model_key),
                         model_name="custom-model")
        self.assertEqual(report["claims"][0]["total_score"], 100)
        self.assertEqual(search_open.call_args.args[0].get_header("Authorization"),
                         "Bearer " + zhihu_secret)
        self.assertEqual(model_open.call_count, 2)
        for call in model_open.call_args_list:
            request = call.args[0]
            self.assertEqual(request.get_header("Authorization"), "Bearer " + model_key)
            self.assertNotIn(zhihu_secret, str(request.header_items()))
            self.assertNotIn(zhihu_secret, request.data.decode("utf-8"))
            self.assertNotIn(zhihu_secret, request.full_url)

    def test_valid_report_and_deterministic_fixed_weights(self):
        report = analyze(dataset(), fake_client())
        self.assertEqual(report["claims"][0]["total_score"], 100)
        self.assertEqual(report["coverage"]["scored_count"], 1)
        self.assertEqual(report["methodology"]["weights"], {
            "accuracy": 30, "evidence": 25, "reasoning": 20, "depth": 15, "uncertainty": 10})
        self.assertFalse(report["demo"])

    def test_popularity_and_author_identity_are_not_in_model_inputs(self):
        client = fake_client()
        report = analyze(dataset(), client)
        for call in client.complete_json.call_args_list:
            body = json.loads(call.args[0][1]["content"])
            for row in body["sources"]:
                self.assertTrue({"votes", "comment_count", "author"}.isdisjoint(row))
                for comment in row["comments"]:
                    self.assertTrue({"votes", "author"}.isdisjoint(comment))
        alternate = dataset(sources=[source(votes=999999, comment_count=100000)])
        other_report = analyze(alternate, fake_client())
        self.assertEqual(report["claims"][0]["total_score"], other_report["claims"][0]["total_score"])

    def test_empty_related_claims_stop_before_research_or_second_model_call(self):
        client = fake_client(extract={"claims": []})
        with self.assertRaises(InputError):
            analyze(dataset(research=True), client)
        self.assertEqual(client.complete_json.call_count, 1)
        client.global_search.assert_not_called()

    @patch("zhihu.urlopen")
    def test_model_output_error_shows_failed_stage_and_does_not_retry(self, opening):
        def answer(content, finish_reason="stop"):
            return io.BytesIO(json.dumps({"choices": [{"message": {"content": content},
                                                      "finish_reason": finish_reason}]}).encode("utf-8"))

        for step, earlier_responses, finish_reason, expected in (
            ("观点提炼", [], "stop", "完整 JSON 对象"),
            ("证据核验", [answer(json.dumps(extraction()))], "length", "长度上限"),
        ):
            with self.subTest(step=step):
                opening.reset_mock()
                opening.side_effect = [*earlier_responses, answer("test-only-model-output", finish_reason)]
                with self.assertRaisesRegex(ModelOutputError, step + ".*" + expected) as caught:
                    analyze(dataset(), ZhihuClient("test-only-key"))
                self.assertNotIn("test-only-model-output", str(caught.exception))
                self.assertEqual(opening.call_count, len(earlier_responses) + 1)

    def test_fabricated_sources_comments_and_quotes_cannot_be_used(self):
        invalid_refs = [
            [{"source_id": "invented", "comment_id": None, "quote": SOURCE_QUOTE}],
            [{"source_id": "s1", "comment_id": "invented", "quote": COMMENT_QUOTE}],
            [{"source_id": "s1", "comment_id": None, "quote": "这段话未曾出现于任何原文材料之中。"}],
            [{"source_id": "s1", "comment_id": "s1-c1", "quote": SOURCE_QUOTE}],
        ]
        for refs in invalid_refs:
            with self.subTest(refs=refs):
                client = fake_client(extract=extraction(source_refs=refs))
                with self.assertRaises(ZhihuError):
                    analyze(dataset(research=True), client)
                self.assertEqual(client.complete_json.call_count, 1)
                client.global_search.assert_not_called()

    def test_exact_comment_quote_keeps_comment_attribution(self):
        refs = [{"source_id": "s1", "comment_id": "s1-c1", "quote": COMMENT_QUOTE}]
        report = analyze(dataset(), fake_client(extract=extraction(source_refs=refs)))
        self.assertEqual(report["claims"][0]["source_refs"], refs)

    def test_synthetic_sources_or_evidence_cannot_enter_real_analysis(self):
        for payload in (dataset(sources=[source(provenance="synthetic")]),
                        dataset(evidence=[evidence(provenance="synthetic")])):
            client = fake_client()
            with self.assertRaises(InputError):
                analyze(payload, client)
            client.complete_json.assert_not_called()
            client.global_search.assert_not_called()

    def test_second_model_cannot_rewrite_extracted_claim_or_inject_total(self):
        altered = evaluation(statement="被改写的观点", kind="value", source_refs=[],
                             support="新支持", opposition="新反对", total_score=999)
        report = analyze(dataset(), fake_client(evaluate=altered))
        claim = report["claims"][0]
        original = extraction()["claims"][0]
        for key in ("statement", "kind", "source_refs", "support", "opposition"):
            self.assertEqual(claim[key], original[key])
        self.assertEqual(claim["total_score"], 100)

    def test_second_model_must_return_exact_unique_claim_ids(self):
        for evaluations in ([], [evaluation()["evaluations"][0]] * 2,
                            [{**evaluation()["evaluations"][0], "id": "invented"}]):
            client = fake_client(evaluate={"evaluations": evaluations})
            with self.assertRaises(ZhihuError):
                analyze(dataset(), client)

    def test_fabricated_evidence_downgrades_verification_and_clears_accuracy(self):
        for refs in ([{"evidence_id": "invented", "quote": EVIDENCE_QUOTE, "relation": "supports"}],
                     [{"evidence_id": "e1", "quote": "这是一句从未出现在证据中的伪造引文。", "relation": "supports"}]):
            report = analyze(dataset(), fake_client(evaluate=evaluation(evidence_refs=refs)))
            claim = report["claims"][0]
            self.assertEqual(claim["verification"], "unverified")
            self.assertIsNone(claim["total_score"])
            self.assertIsNone(claim["scores"]["accuracy"]["level"])

    def test_failed_external_research_preserves_report_without_unsupported_score(self):
        client = fake_client()
        client.global_search.side_effect = ZhihuError("network unavailable")
        report = analyze(dataset(evidence=[], research=True), client)
        self.assertTrue(any("外部检索未完成" in warning for warning in report["warnings"]))
        self.assertEqual(report["claims"][0]["verification"], "unverified")
        self.assertIsNone(report["claims"][0]["total_score"])
        self.assertEqual(client.complete_json.call_count, 2)

    def test_researched_content_is_always_excerpt_even_if_model_claims_verified(self):
        evaluated = evaluation(evidence_refs=[
            {"evidence_id": "web-1", "quote": EVIDENCE_QUOTE, "relation": "supports"}])
        client = fake_client(evaluate=evaluated)
        client.global_search.return_value = [evidence(scope="full")]
        report = analyze(dataset(evidence=[], research=True), client)
        self.assertEqual(report["evidence"][0]["scope"], "excerpt")
        self.assertEqual(report["claims"][0]["verification"], "unverified")
        self.assertIsNone(report["claims"][0]["total_score"])

    def test_invalid_summary_references_are_removed(self):
        evaluated = evaluation()
        evaluated["summary"] = {"text": "untraceable invented summary", "claim_ids": ["made-up"]}
        evaluated["consensus"] = [{"text": "invented consensus", "claim_ids": ["made-up"]}]
        report = analyze(dataset(), fake_client(evaluate=evaluated))
        self.assertNotIn("invented", report["summary"])
        self.assertEqual(report["consensus"], [])

    def test_research_append_respects_evidence_count_budget(self):
        imported = [evidence(id=f"e{i}", url=f"https://data.example.org/{i}") for i in range(1, 61)]
        client = fake_client()
        client.global_search.return_value = [evidence(url="https://new.example.org/61")]
        report = analyze(dataset(evidence=imported, research=True), client)
        self.assertEqual(len(report["evidence"]), 60)
        self.assertTrue(any("预算" in warning for warning in report["warnings"]))

    def test_research_append_respects_combined_text_budget(self):
        first = source(text=SOURCE_QUOTE + "甲" * (30000 - len(SOURCE_QUOTE)),
                       comments=[], comment_count=0)
        second = source(id="s2", url="https://www.zhihu.com/answer/234",
                        text="乙" * 30000, comments=[], comment_count=0)
        imported = evidence(text=EVIDENCE_QUOTE + "丙" * (9900 - len(EVIDENCE_QUOTE)))
        client = fake_client()
        client.global_search.return_value = [evidence(url="https://new.example.org/extra", text="丁" * 3000)]
        report = analyze(dataset(sources=[first, second], evidence=[imported], research=True), client)
        self.assertEqual(len(report["evidence"]), 1)
        final_size = sum(len(s["text"]) for s in report["sources"]) + sum(len(e["text"]) for e in report["evidence"])
        self.assertLessEqual(final_size, 70000)
        self.assertTrue(any("预算" in warning for warning in report["warnings"]))

    def test_research_flag_must_be_boolean_before_any_model_or_search_call(self):
        for invalid in ("false", "true", 1, [], {}):
            client = fake_client()
            with self.assertRaises(InputError):
                analyze(dataset(research=invalid), client)
            client.complete_json.assert_not_called()
            client.global_search.assert_not_called()


class LocalHandlerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        store = SettingsStore(Path(directory.name) / "settings.json")
        self.addCleanup(patch.stopall)
        patch("app.SETTINGS", store).start()
        patch.dict(app.os.environ, {"ZHIHU_ACCESS_SECRET": ""}).start()

    def handler(self, path="/api/import", payload=None):
        handler = object.__new__(app.Handler)
        handler.server = SimpleNamespace(server_port=8765)
        handler.path = path
        body = json.dumps(payload or {"dataset": dataset()}, ensure_ascii=False).encode("utf-8")
        handler.headers = {"Host": "127.0.0.1:8765", "Origin": "http://127.0.0.1:8765",
                           "Content-Type": "application/json", "Content-Length": str(len(body))}
        handler.rfile = io.BytesIO(body)
        handler.connection = Mock()
        handler._send = Mock()
        return handler

    def test_valid_import_works_without_secret_or_real_server(self):
        handler = self.handler()
        handler.do_POST()
        self.assertEqual(handler._send.call_args.args[0]["event"], "通勤试验")
        self.assertEqual(len(handler._send.call_args.args[0]["sources"]), 1)

    def test_cross_origin_and_rebound_host_rejected(self):
        for key, value in (("Host", "attacker.example:8765"), ("Origin", "https://attacker.example")):
            handler = self.handler()
            handler.headers[key] = value
            handler.do_POST()
            self.assertEqual(handler._send.call_args.args[1], 403)

    def test_non_json_or_oversized_body_rejected_before_parsing(self):
        for key, value, status in (("Content-Type", "text/plain", 415),
                                   ("Content-Length", str(app.MAX_BODY + 1), 413)):
            handler = self.handler()
            handler.headers[key] = value
            handler.rfile = Mock()
            handler.do_POST()
            self.assertEqual(handler._send.call_args.args[1], status)
            handler.rfile.read.assert_not_called()

    def test_config_only_exposes_secret_presence(self):
        handler = self.handler(path="/api/config")
        with patch.dict(app.os.environ, {"ZHIHU_ACCESS_SECRET": "fake-local-secret"}):
            handler.do_GET()
        result = handler._send.call_args.args[0]
        self.assertTrue(result["has_secret"])
        self.assertFalse(result["saved_secret"])
        self.assertEqual(result["secret_source"], "environment")
        self.assertEqual(result["default_model"], "zhida-thinking-1p5")
        self.assertEqual(len(result["models"]), 2)
        self.assertNotIn("secret", result)
        self.assertNotIn("encrypted", json.dumps(result))
        self.assertNotIn("fake-local-secret", str(handler._send.call_args))

    def test_invalid_import_does_not_leak_secret(self):
        handler = self.handler(payload={"dataset": [], "secret": "fake-request-secret"})
        handler.do_POST()
        self.assertEqual(handler._send.call_args.args[1], 400)
        self.assertNotIn("fake-request-secret", str(handler._send.call_args))

    def test_semaphore_is_released_after_failure(self):
        handler = self.handler(payload={"dataset": []})
        handler.do_POST()
        self.assertTrue(app.ACTIVE.acquire(blocking=False))
        app.ACTIVE.release()

    def test_missing_secret_fails_before_creating_upstream_client(self):
        handler = self.handler(path="/api/analyze", payload=dataset())
        with patch.dict(app.os.environ, {"ZHIHU_ACCESS_SECRET": ""}), patch("app.ZhihuClient") as client:
            handler.do_POST()
        self.assertEqual(handler._send.call_args.args[1], 400)
        client.assert_not_called()

    def test_connect_requires_secret_and_never_calls_business_apis(self):
        handler = self.handler(path="/api/connect", payload={})
        with patch.dict(app.os.environ, {"ZHIHU_ACCESS_SECRET": ""}), patch("app.ZhihuClient") as client:
            handler.do_POST()
        self.assertEqual(handler._send.call_args.args[1], 400)
        client.assert_not_called()
        handler = self.handler(path="/api/connect", payload={"secret": "local-test-only"})
        with patch("app.ZhihuClient") as client, patch("app.search") as search_mock, patch("app.analyze") as analyze_mock:
            client.return_value.quotas.return_value = []
            handler.do_POST()
        client.assert_called_once_with("local-test-only")
        client.return_value.quotas.assert_called_once_with()
        search_mock.assert_not_called()
        analyze_mock.assert_not_called()
        result = handler._send.call_args.args[0]
        self.assertTrue(result["connected"])
        self.assertEqual(result["quotas"], [])
        self.assertEqual(result["capabilities"], {"authentication": "verified", "search": "not_checked",
                                                 "analysis": "not_checked", "research": "not_checked"})
        self.assertNotIn("local-test-only", json.dumps(result))

    def test_connect_uses_env_key_without_echo_and_preserves_failure(self):
        for failure in (ZhihuError("知乎鉴权失败"), RuntimeError("env-test-only")):
            handler = self.handler(path="/api/connect", payload={"secret": ""})
            with patch.dict(app.os.environ, {"ZHIHU_ACCESS_SECRET": "env-test-only"}), patch("app.ZhihuClient") as client:
                client.return_value.quotas.side_effect = failure
                handler.do_POST()
            client.assert_called_once_with("env-test-only")
            result = handler._send.call_args.args
            self.assertEqual(result[1], 502 if isinstance(failure, ZhihuError) else 500)
            self.assertNotIn("connected", result[0])
            self.assertNotIn("env-test-only", str(result))

    def test_bad_json_and_unexpected_exception_are_sanitized(self):
        handler = self.handler()
        handler.rfile = io.BytesIO(b'{"fake-local-secret":')
        handler.do_POST()
        self.assertEqual(handler._send.call_args.args[1], 400)
        self.assertNotIn("fake-local-secret", str(handler._send.call_args))
        handler = self.handler()
        with patch("app.normalize_dataset", side_effect=RuntimeError("fake-local-secret")):
            handler.do_POST()
        self.assertEqual(handler._send.call_args.args[1], 500)
        self.assertNotIn("fake-local-secret", str(handler._send.call_args))

    def test_busy_server_rejects_extra_request_without_reading_body(self):
        handler = self.handler()
        handler.rfile = Mock()
        busy = Mock()
        busy.acquire.return_value = False
        with patch("app.ACTIVE", busy):
            handler.do_POST()
        self.assertEqual(handler._send.call_args.args[1], 409)
        handler.rfile.read.assert_not_called()
        busy.release.assert_not_called()


if __name__ == "__main__":
    unittest.main()
