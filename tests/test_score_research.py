"""Small, independently calculated retrieval and blind-grading controls."""
from unittest import TestCase
from pathlib import Path
import json
import tempfile
from unittest.mock import patch
from types import ModuleType

from tools.score_research import COMPONENTS, DIMENSIONS, fingerprint, grade, score


class SnapshotTests(TestCase):
    def test_snapshot_binds_exact_population_and_keeps_failed_attempts(self):
        from tools.run_research_measurement import measure
        job = dict(id="first", question="seats", authorized=["p"], edges=[],
                   passages=[dict(evidence_id="p", excerpt="five")], vectors={"five": [1], "seats": [1]})
        snapshot = dict(version=1, jobs=[job, dict(job, id="duplicate", authorized=["p", "p"]),
                                        dict(job, id="missing", vectors={})])
        module = ModuleType("nexaweave_knowledge.investigation_rank")

        def compare(question, passages, edges, *, limit, check, embed):
            self.assertEqual(embed([question, passages[0]["excerpt"]]), [[1], [1]])
            return dict.fromkeys(COMPONENTS, passages)

        module.compare = compare
        with tempfile.TemporaryDirectory() as folder, patch.dict("sys.modules", {module.__name__: module}):
            output = Path(folder) / "results.jsonl"
            with self.assertRaises(ValueError):
                measure(snapshot, "0" * 64, output)
            self.assertFalse(output.exists())
            measure(snapshot, fingerprint(snapshot), output)
            rows = [json.loads(x) for x in output.read_text().splitlines()]
            self.assertEqual([r["status"] for r in rows], ["completed", "refused", "failed"])
            self.assertEqual(rows[0]["rankings"]["hybrid"], ["p"])
            self.assertNotIn("rankings", rows[1])
            self.assertNotIn("rankings", rows[2])
            with self.assertRaises(FileExistsError):
                measure(snapshot, fingerprint(snapshot), output)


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
