"""Regression tests for reference safety and deterministic score gates."""

from copy import deepcopy
from pathlib import Path
import sys
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scoring import WEIGHTS, score_claims  # noqa: E402


class ScoringTests(unittest.TestCase):
    def setUp(self):
        self.sources = [{
            "id": "s1",
            "url": "https://www.zhihu.com/question/100/answer/200",
            "text": "这是原文中能够核实的完整观点，引文必须真实存在。",
            "content_scope": "full",
            "likes": 100,
            "comment_count": 5,
            "comments": [{"id": "c1", "text": "这是评论中表达的不同看法，需要保留评论上下文。"}],
        }]
        self.evidence = [{
            "id": "e1",
            "url": "https://example.org/report",
            "text": "外部资料对这个事实提供了直接的支持证据。",
            "scope": "full",
        }, {
            "id": "e2",
            "url": "https://example.org/correction",
            "text": "另一份资料提供了相反证据，显示结论仍然存在争议。",
            "scope": "full",
        }]
        self.claim = {
            "id": "claim1",
            "statement": "这个事实需要外部核验。",
            "kind": "fact",
            "source_refs": [{"source_id": "s1", "comment_id": None, "quote": "这是原文中能够核实的完整观点"}],
            "support": "文章给出的支持理由。",
            "opposition": "存在不同意见。",
            "verification": "supported",
            "evidence_refs": [{"evidence_id": "e1", "quote": "外部资料对这个事实提供了直接的支持证据", "relation": "supports"}],
            "scores": {key: {"level": 3, "reason": "给出本维度的评分依据。"} for key in WEIGHTS},
            "extra_field": {"keep": True},
        }

    def score(self, claim=None):
        return score_claims([claim if claim is not None else self.claim], self.sources, self.evidence)[0]

    def test_weighted_score_preserves_fields_without_mutating_input(self):
        original = deepcopy(self.claim)
        self.claim["scores"]["accuracy"]["level"] = 4
        result = self.score()
        self.assertEqual(result["total_score"], 82)
        self.assertEqual(result["score_status"], "scored")
        self.assertEqual(result["confidence"], "medium")
        self.assertEqual(result["extra_field"], {"keep": True})
        self.assertNotIn("total_score", self.claim)
        result["extra_field"]["keep"] = False
        self.assertTrue(self.claim["extra_field"]["keep"])
        self.assertEqual(self.claim["source_refs"], original["source_refs"])

    def test_fabricated_source_quote_is_removed_and_blocks_score(self):
        self.claim["source_refs"][0]["quote"] = "这句话其实从来没有出现在任何原文中"
        result = self.score()
        self.assertIsNone(result["total_score"])
        self.assertEqual(result["source_refs"], [])
        self.assertEqual(result["score_status"], "missing_source")
        self.assertTrue(result["warnings"])

    def test_fabricated_reference_ids_are_not_displayed(self):
        self.claim["source_refs"][0]["source_id"] = "invented"
        self.claim["evidence_refs"][0]["evidence_id"] = "invented"
        result = self.score()
        self.assertEqual(result["source_refs"], [])
        self.assertEqual(result["evidence_refs"], [])
        self.assertEqual(result["verification"], "unverified")

    def test_comment_reference_matches_only_selected_comment(self):
        self.claim["source_refs"][0]["comment_id"] = "c1"
        result = self.score()
        self.assertEqual(result["source_refs"], [])
        self.claim["source_refs"][0]["quote"] = "这是评论中表达的不同看法"
        result = self.score()
        self.assertEqual(result["source_refs"][0]["comment_id"], "c1")
        self.assertEqual(result["total_score"], 75)
        self.claim["source_refs"][0]["comment_id"] = None
        self.assertEqual(self.score()["source_refs"], [])

    def test_short_and_empty_quotes_are_rejected(self):
        for quote in ("", "   ", "这是原文", "这是\n原文"):
            with self.subTest(quote=quote):
                self.claim["source_refs"][0]["quote"] = quote
                self.assertEqual(self.score()["source_refs"], [])

    def test_whitespace_folding_preserves_literal_match(self):
        self.sources[0]["text"] = "This is a\nreal\t\tquoted paragraph in the source."
        self.claim["source_refs"][0]["quote"] = "This is a real quoted paragraph"
        self.assertEqual(self.score()["total_score"], 75)

    def test_missing_evidence_cannot_establish_fact(self):
        self.claim["evidence_refs"] = []
        result = self.score()
        self.assertIsNone(result["total_score"])
        self.assertEqual(result["verification"], "unverified")
        self.assertEqual(result["score_status"], "unverified")
        self.assertIsNone(result["scores"]["accuracy"]["level"])
        self.assertIn("待核验", result["scores"]["accuracy"]["reason"])

    def test_fabricated_evidence_quote_is_removed(self):
        self.claim["evidence_refs"][0]["quote"] = "这个证据中没有包含这样的文本内容"
        result = self.score()
        self.assertEqual(result["evidence_refs"], [])
        self.assertEqual(result["verification"], "unverified")
        self.assertIsNone(result["total_score"])

    def test_excerpt_evidence_is_traceable_but_cannot_verify(self):
        self.evidence[0]["scope"] = "excerpt"
        result = self.score()
        self.assertEqual(len(result["evidence_refs"]), 1)
        self.assertEqual(result["verification"], "unverified")
        self.assertEqual(result["score_status"], "excerpt_evidence")
        self.assertEqual(result["confidence"], "low")
        self.assertIsNone(result["total_score"])

    def test_excerpt_source_does_not_receive_overall_quality_score(self):
        self.sources[0]["content_scope"] = "excerpt"
        result = self.score()
        self.assertEqual(result["score_status"], "excerpt_source")
        self.assertEqual(result["confidence"], "low")
        self.assertIsNone(result["total_score"])

    def test_unknown_scope_is_never_assumed_full(self):
        del self.evidence[0]["scope"]
        self.assertIsNone(self.score()["total_score"])
        self.evidence[0]["scope"] = "full"
        del self.sources[0]["content_scope"]
        self.assertIsNone(self.score()["total_score"])

    def test_value_and_prediction_keep_depth_without_comparable_total(self):
        for kind, status, verification in (
            ("value", "not_applicable", "not_applicable"),
            ("prediction", "prediction_pending", "pending"),
        ):
            with self.subTest(kind=kind):
                self.claim["kind"] = kind
                result = self.score()
                self.assertIsNone(result["total_score"])
                self.assertIsNone(result["scores"]["accuracy"]["level"])
                self.assertEqual(result["scores"]["depth"]["level"], 3)
                self.assertEqual(result["score_status"], status)
                self.assertEqual(result["verification"], verification)

    def test_irrelevant_or_opposite_direction_does_not_support_claim(self):
        for relation in ("context", "refutes"):
            with self.subTest(relation=relation):
                self.claim["evidence_refs"][0]["relation"] = relation
                result = self.score()
                self.assertEqual(result["verification"], "unverified")
                self.assertIsNone(result["total_score"])

    def test_mixed_requires_both_directions_with_full_evidence(self):
        self.claim["verification"] = "mixed"
        self.assertIsNone(self.score()["total_score"])
        self.claim["evidence_refs"].append({
            "evidence_id": "e2",
            "quote": "另一份资料提供了相反证据",
            "relation": "refutes",
        })
        self.assertEqual(self.score()["total_score"], 75)
        self.evidence[1]["scope"] = "excerpt"
        result = self.score()
        self.assertIsNone(result["total_score"])
        self.assertEqual(result["score_status"], "excerpt_evidence")

    def test_refuted_claim_uses_refuting_evidence(self):
        self.claim["verification"] = "refuted"
        self.claim["evidence_refs"][0]["relation"] = "refutes"
        self.claim["scores"]["accuracy"]["level"] = 0
        self.assertEqual(self.score()["total_score"], 52)

    def test_refuted_with_high_accuracy_is_rejected_without_clamping(self):
        self.claim["verification"] = "refuted"
        self.claim["evidence_refs"][0]["relation"] = "refutes"
        for level in (2, 3, 4):
            with self.subTest(level=level):
                self.claim["scores"]["accuracy"]["level"] = level
                result = self.score()
                self.assertEqual(result["verification"], "refuted")
                self.assertEqual(result["score_status"], "invalid_scores")
                self.assertIsNone(result["total_score"])
                self.assertIsNone(result["scores"]["accuracy"]["level"])
                self.assertTrue(any("矛盾" in warning for warning in result["warnings"]))

    def test_unverified_cannot_display_full_accuracy(self):
        self.claim["scores"]["accuracy"]["level"] = 4
        for verification in ("supported", "refuted", "mixed", "unverified", "pending", "made_up"):
            with self.subTest(verification=verification):
                self.claim["verification"] = verification
                result = score_claims([self.claim], self.sources, [])[0]
                self.assertEqual(result["verification"], "unverified")
                self.assertIsNone(result["scores"]["accuracy"]["level"])
                self.assertIn("待核验", result["scores"]["accuracy"]["reason"])

    def test_same_source_url_is_not_independent_evidence(self):
        for url in (
            "https://www.zhihu.com/question/100/answer/200",
            "https://www.zhihu.com/question/100/answer/200/?utm_source=share&utm_medium=copy#comment",
            "http://m.zhihu.com/question/100/answer/200?utm_source=copy",
        ):
            with self.subTest(url=url):
                self.evidence[0]["url"] = url
                result = self.score()
                self.assertEqual(result["evidence_refs"], [])
                self.assertEqual(result["verification"], "unverified")
                self.assertIsNone(result["total_score"])
                self.assertTrue(any("独立外部证据" in warning for warning in result["warnings"]))

    def test_same_url_as_uncited_source_is_also_not_independent(self):
        self.sources.append({
            "id": "s2",
            "url": self.evidence[0]["url"],
            "text": "另一个在输入中存在但没有被该观点引用的来源。",
            "content_scope": "full",
            "comments": [],
        })
        self.assertEqual(self.score()["evidence_refs"], [])

    def test_republished_full_text_is_not_independent_evidence(self):
        self.evidence[0]["text"] = "  这是原文中能够核实的完整观点，\n引文必须真实存在。\t"
        self.claim["evidence_refs"][0]["quote"] = "这是原文中能够核实的完整观点"
        result = self.score()
        self.assertEqual(result["evidence_refs"], [])
        self.assertIsNone(result["total_score"])
        self.assertTrue(any("标准化后相同" in warning for warning in result["warnings"]))

    def test_external_query_document_ids_are_not_collapsed(self):
        self.sources[0]["url"] = "https://example.org/report?id=one"
        self.evidence[0]["url"] = "https://example.org/report?id=two"
        self.assertEqual(self.score()["total_score"], 75)

    def test_preliminary_reference_check_can_be_evaluated_again(self):
        extracted = {key: value for key, value in self.claim.items()
                     if key not in {"scores", "verification", "evidence_refs"}}
        preliminary = score_claims([extracted], self.sources, [])[0]
        self.assertEqual(preliminary["source_refs"], self.claim["source_refs"])
        self.assertEqual(preliminary["verification"], "unverified")
        self.assertIsNone(preliminary["scores"]["accuracy"]["level"])
        preliminary.update({key: self.claim[key] for key in ("scores", "verification", "evidence_refs")})
        reevaluated = self.score(preliminary)
        self.assertEqual(reevaluated["score_status"], "scored")
        self.assertEqual(reevaluated["total_score"], 75)
        self.assertEqual(reevaluated["verification"], "supported")
        self.assertFalse(any("分项无效" in warning for warning in reevaluated["warnings"]))

    def test_bad_levels_block_total_instead_of_clamping(self):
        for level in (None, True, False, -1, 5, 1.5, 3.0, "3", [], {}):
            with self.subTest(level=level):
                self.claim["scores"]["depth"]["level"] = level
                result = self.score()
                self.assertIsNone(result["total_score"])
                self.assertIsNone(result["scores"]["depth"]["level"])
                self.assertEqual(result["score_status"], "invalid_scores")

    def test_missing_dimension_or_empty_reason_blocks_total(self):
        del self.claim["scores"]["evidence"]
        self.assertEqual(self.score()["score_status"], "invalid_scores")
        self.claim["scores"]["evidence"] = {"level": 3, "reason": "  "}
        self.assertEqual(self.score()["score_status"], "invalid_scores")

    def test_popularity_does_not_change_score(self):
        first = self.score()
        self.sources[0]["likes"] = 10000000
        self.sources[0]["comment_count"] = 999999
        self.claim["likes"] = 888888
        self.claim["comment_count"] = 666666
        second = self.score()
        self.assertEqual(first["total_score"], second["total_score"])
        self.assertEqual(first["confidence"], second["confidence"])

    def test_equal_popularity_does_not_force_equal_quality(self):
        lower = deepcopy(self.claim)
        lower["scores"]["reasoning"]["level"] = 0
        first, second = score_claims([self.claim, lower], self.sources, self.evidence)
        self.assertNotEqual(first["total_score"], second["total_score"])

    def test_duplicate_ids_do_not_resolve_arbitrarily(self):
        self.sources.append(deepcopy(self.sources[0]))
        self.assertEqual(self.score()["source_refs"], [])

    def test_invalid_url_drops_evidence(self):
        self.evidence[0]["url"] = "javascript:alert(1)"
        self.assertEqual(self.score()["evidence_refs"], [])

    def test_invalid_claim_structures_are_safe(self):
        result = score_claims([None, {"kind": []}], self.sources, self.evidence)
        self.assertEqual(result[0]["score_status"], "invalid_claim")
        self.assertEqual(result[1]["score_status"], "invalid_claim_kind")
        self.assertTrue(all(item["total_score"] is None for item in result))


if __name__ == "__main__":
    unittest.main()
