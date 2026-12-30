"""No database, model, user project or live configuration required."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from app.services import spending_review as review
from nexaweave_execution.budget import BudgetUncertain


class SpendingReviewTests(unittest.TestCase):
    def test_overlap_and_no_inventory(self):
        # A failed parent's entire ceiling covers every nested maximum.
        self.assertEqual(review._amounts("uncertain", 100, False, 24, 0),
                         dict(accounted="0", reserved="0", uncertain="100", released="0"))
        self.assertEqual(review._amounts("settled", 100, True, 24, 6),
                         dict(accounted="6", reserved="0", uncertain="24", released="70"))
        self.assertEqual(review._amounts("settled", 100, False, 0, 0)["accounted"], "100")
        self.assertEqual(review._amounts("started", 100, False, 24, 6)["reserved"], "70")
        self.assertEqual(review._amounts("released", 100, False, 0, 0)["released"], "100")
        with self.assertRaises(BudgetUncertain):
            review._amounts("started", 100, False, 99, 6)

    def test_reconstruct_ingestion_only_with_complete_matching_evidence(self):
        policy = dict(role="generation", provider="deepseek", model="deepseek-flash",
                      input_per_million=300000, output_per_million=1200000)
        calls = [(uuid4(), policy, "sent", 100, 3), (uuid4(), policy, "sent", 25000, 2),
                 (uuid4(), dict(role="embedding", provider="local", model="qwen3-embedding-0.6b-q8", free=True), "sent", 0, 1)]
        source, initial, changes = review._history("ingestion", 25100, True, 3, calls)
        self.assertEqual((source, initial), ("derived", "24653"))
        self.assertEqual(changes, [
            dict(call_id=str(calls[1][0]), before="24653", after="25000"),
            dict(call_id=str(calls[0][0]), before="25000", after="25100")])
        self.assertEqual(review._destination(calls[2][1]), "loopback")
        self.assertEqual(review._destination(dict(provider="local", free=True, role="generation",
                                                   model="scripted-actor-v1")), "scripted")
        self.assertEqual(review._destination(dict(provider="local", free=True, role="generation")), "unknown")
        self.assertEqual(review._destination(policy), "hosted")
        self.assertEqual(review._destination(dict(policy, model="other")), "unknown")
        for total, count, rows in [(25101, 3, calls), (25100, 4, calls), (25100, 3, [*calls[:2], calls[1]])]:
            self.assertEqual(review._history("ingestion", total, True, count, rows), ("unknown", None, []))

    def test_mismatched_or_disabled_hosts_never_supply_a_capability(self):
        owner = uuid4()
        fake = SimpleNamespace(account_id=uuid4(), authorize=lambda: True, model_name="deepseek-flash",
                               base_url="https://api.deepseek.com")
        with patch.dict(review.os.environ, {}, clear=True):
            view = review.capabilities(dict(preparation=fake), owner)
            self.assertEqual(view["preparation"], dict(state="conflict", routes=[]))
            self.assertEqual(view["ingestion"], dict(state="disabled", routes=[]))
            fake.account_id = owner
            fake.authorize = lambda: False
            self.assertEqual(review.capabilities(dict(preparation=fake), owner)["preparation"]["state"], "disabled")

    def test_reported_ledger_contributions(self):
        # Independent public amounts from the Round 2 gameplan, no project identifiers.
        rows = [
            (26610, 26610, 1618, 6), (27185, 27185, 3107, 16), (65055, 65055, 4042, 18),
            (50079744, 29950, 3416, 5), (1929216, 0, 0, 0), (1929216, 0, 0, 0), (1929216, 0, 0, 0),
            (50079744, 36045, 4174, 6), (1929216, 29268, 6888, 6), (10752, 2505, 494, 1),
            (21504, 5089, 925, 2), (21504, 2268, 413, 1), (10385856, None, 6877, 8),
            (1929216, 27685, 4241, 6), (1929216, 8905, 1266, 2), (50079744, 29950, 2854, 5),
            (1929216, 0, 0, 0), (50079744, 29949, 2874, 5), (1929216, 11237, 1822, 2),
            (10752, 1677, 198, 1), (10385856, None, 12157, 17), (10385856, 190781, 11176, 17),
            (5073104, 12479, 2654, 1)]
        amounts = [review._amounts("uncertain" if risk is None else "settled", ceiling,
                                   risk is not None and count > 0, risk if risk is not None else usage, 0)
                   for ceiling, risk, usage, count in rows]
        self.assertEqual([sum(int(op[k]) for op in amounts) for k in ("accounted", "reserved", "uncertain")],
                         [7716864, 0, 21308350])
        self.assertEqual((len(rows), sum(r[2] for r in rows), sum(r[3] for r in rows)), (23, 71196, 125))
