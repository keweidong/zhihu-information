import unittest

from demo import make_demo
from domain import normalize_dataset


class DemoTests(unittest.TestCase):
    def test_demo_has_explicit_provenance_and_expected_guarded_scores(self):
        data = make_demo()
        report = data["report"]
        self.assertTrue(report["demo"])
        self.assertTrue(all(s["provenance"] == "synthetic" for s in data["sources"] + data["evidence"]))
        self.assertEqual([81, None, None, None], [c["total_score"] for c in report["claims"]])
        self.assertEqual(["supported", "unverified", "not_applicable", "pending"],
                         [c["verification"] for c in report["claims"]])
        self.assertEqual(3, report["coverage"]["comment_count"])
        self.assertEqual(2, len(normalize_dataset(data)["sources"]))


if __name__ == "__main__":
    unittest.main()
