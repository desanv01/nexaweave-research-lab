"""Synthetic observation metadata only. No product or provider traffic."""
from __future__ import annotations

import contextlib
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.release import disposition as policy


NOW = datetime(2026, 12, 22, 12, tzinfo=timezone.utc)
REFRESH = "2026-12-21T12:00:00Z"
FINDING = "F-000001"


def h(name):
    return hashlib.sha256(name.encode()).hexdigest()


def candidate():
    rows = [
        dict(id=h("app"), kind="payload", rule_sha256=h("patch"), delivered=h("original"),
             installed=h("patched"), running=h("patched")),
        dict(id=h("db"), kind="external", rule_sha256=h("prereq"), delivered=None,
             installed=h("service"), running=h("service")),
        dict(id=h("log"), kind="generated", rule_sha256=h("producer"), delivered=None,
             installed=h("generated"), running=None),
        dict(id=h("compiler"), kind="build", rule_sha256=h("build input"), delivered=h("tool"),
             installed=None, running=None),
        dict(id=h("arm"), kind="excluded", rule_sha256=h("architecture"), delivered=None,
             installed=None, running=None),
    ]
    lists = {"expected": dict(receipt_sha256=h("expected"), rows=rows)}
    for stage in ("delivered", "installed", "running"):
        lists[stage] = dict(receipt_sha256=h(stage), rows=[
            dict(id=row["id"], sha256=row[stage]) for row in rows if row[stage]
        ])
    feeds = {key: dict(status="verified", receipt_sha256=h(key), finding_ids=[],
                       published_at="2026-12-07T00:00:00Z", refreshed_at=REFRESH)
             for key in ("osv", "vendor", "distribution", "kev")}
    controls = {key: dict(status="verified", receipt_sha256=h(key), finding_ids=[])
                for key in ("secrets", "permissions", "network", "access", "rights", "notices",
                            "source", "sbom", "coverage", "reproducibility", "rollback", "cleanup")}
    controls["secrets"].update(redacted=True, marker_detected=True, exposed=False)
    pin = h(json.dumps(sorted(rows, key=lambda row: row["id"]), sort_keys=True, separators=(",", ":")))
    return dict(schema=1, profile="confined", transition="clean", artifact_sha256=h("artifact"),
                inventory_sha256=pin, lists=lists, controls=controls, feeds=feeds, findings=[])


def add_finding(ledger):
    row = dict(id=FINDING, component=h("app"), category="advisory", severity="low",
               owner_sha256=h("owner"), reviewed_at=REFRESH, expires_at="2027-01-01T00:00:00Z",
               record_sha256=h("record"), decision="open", proof={})
    ledger["feeds"]["osv"]["finding_ids"].append(FINDING)
    ledger["findings"].append(row)
    return row


class DispositionTests(unittest.TestCase):
    def setUp(self):
        self.ledger = candidate()
        self.pins = {name: self.ledger[name] for name in ("inventory_sha256", "artifact_sha256")}

    def report(self, ledger=None, approvals=()):
        return policy.evaluate(self.ledger if ledger is None else ledger, now=NOW,
                               approvals=approvals, **self.pins)

    def test_four_observations_are_scoped_and_preserve_denominators(self):
        for profile in ("confined", "hosted-inactive"):
            for transition in ("clean", "populated"):
                self.ledger.update(profile=profile, transition=transition)
                self.ledger["lists"]["expected"]["rows"].reverse()
                result = self.report()
                self.assertEqual(result["status"], "verified")
                self.assertFalse(result["release_authorized"])
                self.assertEqual(result["counts"], dict(declared=5, selected=4, delivered=2,
                                 installed=3, running=2, generated=1, excluded=1, payload=1,
                                 external=1, build=1, findings=0))
                for lang, text in (("en", "Release not authorized"), ("zh", "未授权发布"),
                                   ("ms", "Tiada kebenaran")):
                    self.assertIn(text, policy.summary(result, lang))

    def test_independent_pins_and_omissions(self):
        for name in self.pins:
            self.assertIn(["changed", name], self.report(dict(self.ledger, **{name: h("other")}))["issues"])
        for value in self.ledger["lists"].values():
            value["rows"].pop(0)
        self.assertIn(["changed", "inventory_sha256"], self.report()["issues"])

    def test_component_reconciliation_and_collector_reuse(self):
        lists = self.ledger["lists"]
        lists["running"]["receipt_sha256"] = lists["installed"]["receipt_sha256"]
        lists["running"]["rows"].pop(0)
        lists["delivered"]["rows"][0]["sha256"] = h("drift")
        lists["installed"]["rows"].append(dict(id=h("arm"), sha256=h("unexpected")))
        lists["installed"]["rows"].append(lists["installed"]["rows"][0])
        issues = self.report()["issues"]
        self.assertEqual(self.report()["counts"]["installed"], 5)
        for issue in (["reused", "running"], ["missing", "running", h("app")],
                      ["changed", "delivered", h("app")], ["unexpected", "installed", h("arm")],
                      ["duplicate", "installed", h("app")]):
            self.assertIn(issue, issues)

    def test_empty_or_partial_evidence_is_blocked(self):
        for group in ("lists", "controls", "feeds"):
            for key in self.ledger[group]:
                ledger = candidate()
                del ledger[group][key]
                self.assertIn(["missing", key], self.report(ledger)["issues"])
        for key in ("rollback", "cleanup", "rights", "notices", "source", "coverage"):
            ledger = candidate()
            ledger["controls"][key].update(status="pending", receipt_sha256=None)
            self.assertIn(["pending", key], self.report(ledger)["issues"])

    def test_each_feed_requires_current_verified_snapshot(self):
        for key in self.ledger["feeds"]:
            for change in (dict(refreshed_at="2026-12-21T11:59:59Z"),
                           dict(refreshed_at="2026-12-22T12:00:01Z"),
                           dict(published_at="2026-12-21T13:00:00Z"),
                           dict(published_at=None), dict(receipt_sha256=None), dict(status="pending")):
                ledger = candidate()
                ledger["feeds"][key].update(change)
                self.assertEqual(self.report(ledger)["status"], "blocked")

    def test_secret_review_requires_redaction_and_positive_control(self):
        for key in ("redacted", "marker_detected", "exposed"):
            ledger = candidate()
            ledger["controls"]["secrets"][key] = key == "exposed"
            self.assertIn(["blocked", "secrets"], self.report(ledger)["issues"])
            ledger["controls"]["secrets"][key] = 1
            with self.assertRaises(policy.LedgerError):
                self.report(ledger)

    def test_findings_cannot_be_dropped_duplicated_or_unowned(self):
        row = add_finding(self.ledger)
        self.assertIn(["blocked", FINDING], self.report()["issues"])
        self.ledger["findings"].clear()
        self.assertIn(["missing", FINDING], self.report()["issues"])
        self.ledger["findings"].extend([row, row])
        self.assertIn(["duplicate", FINDING], self.report()["issues"])
        self.ledger["findings"].pop()
        self.ledger["feeds"]["osv"]["finding_ids"].clear()
        self.assertIn(["unexpected", FINDING], self.report()["issues"])
        row["owner_sha256"] = None
        with self.assertRaises(policy.LedgerError):
            self.report()

    def test_unaffected_is_limited_to_advisories_with_proof(self):
        row = add_finding(self.ledger)
        row.update(decision="unaffected", proof=dict(method="vendor_fix", evidence_sha256=h("fix")))
        self.assertEqual(self.report()["status"], "verified")
        row["proof"]["method"] = "absent"
        self.assertEqual(self.report()["status"], "blocked")
        row["component"] = h("arm")
        self.assertEqual(self.report()["status"], "verified")
        self.ledger["controls"]["access"]["finding_ids"].append(FINDING)
        self.assertEqual(self.report()["status"], "blocked")
        row["proof"]["method"] = "not_observed"
        with self.assertRaises(policy.LedgerError):
            self.report()

    def test_owner_acceptance_is_scoped_and_expires(self):
        row = add_finding(self.ledger)
        row.update(decision="residual", proof=dict(mitigation_sha256=h("bound"), consent_sha256=h("yes")))
        approval = [policy.approval_digest(self.ledger, row)]
        self.assertEqual(self.report()["status"], "blocked")
        self.assertEqual(self.report(approvals=approval)["status"], "verified")
        self.ledger["transition"] = "populated"
        self.assertEqual(self.report(approvals=approval)["status"], "blocked")
        row["expires_at"] = "2026-12-22T12:00:00Z"
        self.assertIn(["expired", FINDING], self.report(
            approvals=[policy.approval_digest(self.ledger, row)])["issues"])

    def test_owner_cannot_waive_blockers(self):
        row = add_finding(self.ledger)
        row.update(decision="residual", proof=dict(mitigation_sha256=h("bound"), consent_sha256=h("yes")))
        for category, severity in (("exploited", "low"), ("advisory", "high"), ("advisory", "unknown"),
                                   ("secrets", "low"), ("rights", "low"), ("unknown", "low")):
            row.update(category=category, severity=severity)
            approval = [policy.approval_digest(self.ledger, row)]
            self.assertEqual(self.report(approvals=approval)["status"], "blocked")
        row.update(category="advisory", severity="low")
        self.ledger["feeds"]["kev"]["finding_ids"].append(FINDING)
        self.assertEqual(self.report(approvals=[policy.approval_digest(self.ledger, row)])["status"], "blocked")

    def test_remediation_requires_rebuild_retest_and_matching_rollback(self):
        row = add_finding(self.ledger)
        proof = {name: h(name) for name in policy.FIX}
        proof["rollback_sha256"] = h("rollback")
        row.update(decision="remediated", severity="critical", proof=proof)
        self.assertEqual(self.report()["status"], "verified")
        for key in policy.FIX:
            original = proof.pop(key)
            with self.assertRaises(policy.LedgerError):
                self.report()
            proof[key] = original
        for key, bad in (("rollback_sha256", h("unrelated")), ("before_artifact_sha256", h("artifact")),
                         ("before_inventory_sha256", self.pins["inventory_sha256"]),
                         ("retest_sha256", h("adjacent_sha256"))):
            original, proof[key] = proof[key], bad
            self.assertIn(["retest", FINDING], self.report()["issues"])
            proof[key] = original
        self.ledger["controls"]["rollback"]["status"] = "blocked"
        self.assertEqual(self.report()["status"], "blocked")

    def test_cli_rejects_arbitrary_fields_and_duplicate_keys_without_echo(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "private.json"
            args = [str(path), "--artifact-sha256", self.pins["artifact_sha256"],
                    "--inventory-sha256", self.pins["inventory_sha256"], "--lang", "json"]

            def invoke(raw, expected, extra=()):
                path.write_text(raw, encoding="utf-8")
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    self.assertEqual(policy.main([*args, *extra]), expected)
                self.assertNotIn("SYNTHETIC-MARKER", out.getvalue() + err.getvalue())
                self.assertNotIn(str(path), out.getvalue() + err.getvalue())
                return out.getvalue()

            class Clock(datetime):
                @classmethod
                def now(cls, tz):
                    return cls.fromtimestamp(NOW.timestamp(), tz)

            raw = json.dumps(self.ledger)
            with patch.object(policy, "datetime", Clock):
                self.assertFalse(json.loads(invoke(raw, 0))["release_authorized"])
            invoke(json.dumps(dict(self.ledger, feeds={})), 1)
            invoke('{"schema":"SYNTHETIC-MARKER",' + raw[1:], 2)
            invoke(raw, 2, ["--SYNTHETIC-MARKER"])
            self.ledger["controls"]["secrets"]["raw"] = "SYNTHETIC-MARKER"
            self.assertEqual(invoke(json.dumps(self.ledger), 2), "")


if __name__ == "__main__":
    unittest.main()
