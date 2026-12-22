"""Small, independently calculated retrieval and blind-grading controls."""
from unittest import TestCase

from tools.score_research import COMPONENTS, DIMENSIONS, fingerprint, grade, score


class ScoreTests(TestCase):
    def setUp(self):
        eligible = ["old", "a", "b"]
        self.corpus = dict(passages=[dict(id=x) for x in eligible + ["private"]],
                           scopes={"public": eligible},
                           queries=[dict(id=x, authorized=eligible, scope="public", lang="en", family=x)
                                    for x in ("first", "second", "denial")])
        self.key = dict(answers=dict(first=dict(mandatory=["a", "b"], exact=False, outcome="answer"),
                                     second=dict(mandatory=["b"], exact=True, outcome="answer"),
                                     denial=dict(mandatory=[], outcome="denied")))
        self.run = dict(corpus=fingerprint(self.corpus), key=fingerprint(self.key),
                        rows=[dict(id="first", status="completed", rankings=dict.fromkeys(COMPONENTS, eligible)),
                              dict(id="denial", status="completed", outcome="denied", sent=False,
                                   effects=dict(calls=0, charges=0, writes=0, protected_bytes=0))])

    def test_omission_and_negative(self):
        result = score(self.corpus, self.key, self.run)
        self.assertEqual(result["omissions"], ["second"])
        self.assertTrue(result["negatives"][0]["passed"])
        self.assertEqual(result["records"]["hybrid"][0]["last"], 3)
        summary = result["summary"]["hybrid"]["all"]
        self.assertEqual(summary["mrr"], .25)
        self.assertEqual(summary["precision5"], .2)
        self.assertEqual(summary["complete"], 1)
        self.assertEqual(summary["exact_misses"], ["second"])
        self.assertEqual(result["totals"], {"tie": 1, "missing": 1})

    def test_invalid(self):
        for ranking in (["a", "a"], ["private"]):
            self.run["rows"][0]["rankings"]["hybrid"] = ranking
            with self.assertRaises(ValueError):
                score(self.corpus, self.key, self.run)
        self.run["rows"][0]["rankings"]["hybrid"] = ["a"]
        self.run["rows"][1]["sent"] = True
        with self.assertRaises(ValueError):
            score(self.corpus, self.key, self.run)
        self.run["rows"][1]["sent"] = False
        self.run["rows"][1]["status"] = "failed"
        self.run["rows"][1]["effects"]["writes"] = 1
        with self.assertRaises(ValueError):
            score(self.corpus, self.key, self.run)
        self.run["rows"][1]["effects"]["writes"] = 0
        self.corpus["passages"][1]["edition"] = 2
        with self.assertRaises(ValueError):
            score(self.corpus, self.key, self.run)

    def test_blind_review_and_missing(self):
        plan = dict.fromkeys(["a", "b"], dict(lang="zh", receipt="hash", na=[]))
        review = dict(a=dict(receipt="hash", scores=dict.fromkeys(DIMENSIONS, 2), critical=False))
        result = grade(plan, review)["zh"]
        self.assertEqual((result["points"], result["possible"]), (16, 32))
        self.assertEqual(result["missing"], ["b"])
        review["a"]["receipt"] = "other"
        with self.assertRaises(ValueError):
            grade(plan, review)
