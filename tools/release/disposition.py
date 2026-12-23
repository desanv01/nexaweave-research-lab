"""Offline disposition of one artifact, profile and transition. No release authority.

Consume redacted metadata only. A trusted operator verifies the independent
receipts, their provenance, coverage and binding to this scope before admission.
This tool checks consistency and policy. It cannot authenticate attestations,
inspect the underlying evidence, or prove the independence of collectors.

Example schema 1 ledger (Python, synthetic pending case, H is a SHA256 digest)

    H = "a" * 64
    rows = [dict(id=H, kind="payload", rule_sha256=H,
                 delivered=H, installed=H, running=H)]
    ledger = dict(schema=1, artifact_sha256=H, inventory_sha256=inventory_digest(rows),
                  profile="confined", transition="clean",
                  lists=dict(expected=dict(receipt_sha256=H, rows=rows)),
                  controls={}, feeds={}, findings=[])
    # Missing evidence blocks this observation. See tests for a complete fixture.

Supply the artifact and inventory pins independently of the ledger. Inventory
is the expected rows sorted by id, compact sorted-key UTF-8 JSON, no newline.
An id hashes a unique component instance including location. Each projection
is a digest or null. rule_sha256 references the approved selection, exclusion,
transformation or producer and reason for every omitted projection. Additional
lists delivered, installed, running each carry receipt_sha256 and rows of
{id, sha256}. Each collector has a distinct receipt.

Each named FEEDS and CONTROLS entry contains status (verified, pending or
blocked), receipt_sha256 and finding_ids. Feeds add published_at and refreshed_at
(UTC YYYY-MM-DDTHH:MM:SSZ). Verified means integrity, upstream currency, revision
and coverage have been independently checked, including for quiet feeds. Unknown
dates or receipts may be null and cannot pass. Secrets also requires redacted,
marker_detected and exposed booleans from a synthetic positive control and review.

Each finding contains id (F-000001 etc.), component (instance id), category,
severity, owner_sha256, reviewed_at, expires_at, record_sha256, decision and proof.
The private record binds affected bytes, scope, location, evidence, relevance,
rationale, action, retest, residual consequences, alternatives and expiry triggers.
Proof is {} for open, method and evidence_sha256 for unaffected advisories,
the FIX digests for remediated findings, or mitigation_sha256 and consent_sha256
for residual risk. Supply approval_digest(ledger, finding) independently only
after an explicit owner decision. Never derive approvals from untrusted input.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import sys


FEEDS = ("osv", "vendor", "distribution", "kev")
CONTROLS = ("secrets", "permissions", "network", "access", "rights", "notices", "source",
            "sbom", "coverage", "reproducibility", "rollback", "cleanup")
STAGES = ("delivered", "installed", "running")
SCOPE = ("artifact_sha256", "inventory_sha256", "profile", "transition")
FIX = ("before_artifact_sha256", "before_inventory_sha256", "rebuild_sha256",
       "diff_sha256", "retest_sha256", "adjacent_sha256", "rollback_sha256")
MAX_BYTES = 256 << 20


class LedgerError(ValueError):
    """Malformed input. No caller-provided details cross the output boundary."""


def require(condition):
    if not condition:
        raise LedgerError("invalid_ledger")


def fields(value, *names):
    require(type(value) is dict and value.keys() == set(names))


def digest(value):
    require(type(value) is str and re.fullmatch("[0-9a-f]{64}", value))
    return value


def canonical_hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode()).hexdigest()


def inventory_digest(rows):
    return canonical_hash(sorted(rows, key=lambda row: row["id"]))


def approval_digest(ledger, finding):
    return canonical_hash({"scope": {k: ledger[k] for k in SCOPE}, "finding": finding})


def instant(value):
    require(type(value) is str and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value))
    try:
        return datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        raise LedgerError("invalid_ledger") from None


def index_lists(lists, pin, issues):
    require(type(lists) is dict and lists.keys() <= {"expected", *STAGES})
    indices = {}
    receipts = set()
    for name in ("expected", *STAGES):
        index = indices[name] = {}
        if name not in lists:
            issues.append(("missing", name))
            continue
        entry = lists[name]
        fields(entry, "receipt_sha256", "rows")
        receipt = entry["receipt_sha256"]
        if receipt is None:
            issues.append(("pending", name))
        elif digest(receipt) in receipts:
            issues.append(("reused", name))
        else:
            receipts.add(receipt)
        rows = entry["rows"]
        require(type(rows) is list)
        if not rows:
            issues.append(("missing", name))
        for row in rows:
            if name == "expected":
                fields(row, "id", "kind", "rule_sha256", *STAGES)
                digest(row["rule_sha256"])
                for stage in STAGES:
                    if row[stage] is not None:
                        digest(row[stage])
                kind = row["kind"]
                require(kind in ("payload", "external", "generated", "build", "excluded"))
                require((row["delivered"] is not None) == (kind in ("payload", "build")))
                require((row["installed"] is not None) == (kind in ("payload", "external", "generated")))
                require(row["running"] is None or row["running"] == row["installed"])
            else:
                fields(row, "id", "sha256")
                digest(row["sha256"])
            key = digest(row["id"])
            if key in index:
                issues.append(("duplicate", name, key))
            index[key] = row
        if name == "expected" and inventory_digest(rows) != pin:
            issues.append(("changed", "inventory_sha256"))

    expected = indices["expected"]
    declared = lists.get("expected", {}).get("rows", [])
    counts = Counter(row["kind"] for row in declared)
    if not counts["payload"]:
        issues.append(("missing", "payload"))
    counts.update(declared=len(declared), selected=len(declared) - counts["excluded"])
    for stage in STAGES:
        observed = indices[stage]
        counts[stage] = len(lists.get(stage, {}).get("rows", []))
        for key, row in expected.items():
            target = row[stage]
            if target is not None and key not in observed:
                issues.append(("missing", stage, key))
            elif target is not None and target != observed[key]["sha256"]:
                issues.append(("changed", stage, key))
        for key in observed:
            if key not in expected or expected[key][stage] is None:
                issues.append(("unexpected", stage, key))
    return expected, counts


def finding_id(value):
    require(type(value) is str and re.fullmatch(r"F-[0-9]{6}", value))
    return value


def review_entries(entries, names, now, references, issues):
    require(type(entries) is dict and entries.keys() <= set(names))
    for name in names:
        if name not in entries:
            issues.append(("missing", name))
            continue
        row = entries[name]
        extra = ()
        if name in FEEDS:
            extra = ("published_at", "refreshed_at")
        if name == "secrets":
            extra = ("redacted", "marker_detected", "exposed")
        fields(row, "status", "receipt_sha256", "finding_ids", *extra)
        require(row["status"] in ("pending", "blocked", "verified"))
        if row["status"] != "verified":
            issues.append((row["status"], name))
        if row["receipt_sha256"] is None:
            issues.append(("pending", name))
        else:
            digest(row["receipt_sha256"])
        ids = row["finding_ids"]
        require(type(ids) is list)
        for key in ids:
            sources = references.setdefault(finding_id(key), set())
            require(name not in sources)
            sources.add(name)
        if name == "secrets":
            require(all(type(row[k]) is bool for k in extra))
            if not row["redacted"] or not row["marker_detected"] or row["exposed"]:
                issues.append(("blocked", name))
        if name in FEEDS:
            published, refreshed = (instant(row[k]) if row[k] is not None else None for k in extra)
            if not published or not refreshed:
                issues.append(("pending", name))
            elif not published <= refreshed <= now or now - refreshed > timedelta(hours=24):
                issues.append(("stale", name))


def review_finding(row, sources, component, ledger, approvals, now, issues):
    key = row["id"]
    category = row["category"]
    require(category in (*CONTROLS, "advisory", "exploited", "integrity", "unknown"))
    require(row["severity"] in ("low", "medium", "high", "critical", "unknown"))
    digest(row["record_sha256"])
    digest(row["owner_sha256"])
    reviewed, expires = instant(row["reviewed_at"]), instant(row["expires_at"])
    if not reviewed <= now < expires:
        issues.append(("expired", key))
    proof = row["proof"]
    decision = row["decision"]
    if decision == "open":
        fields(proof)
        issues.append(("blocked", key))
    elif decision == "remediated":
        fields(proof, *FIX)
        for value in proof.values():
            digest(value)
        rollback = ledger["controls"].get("rollback", {}).get("receipt_sha256")
        if (len(set(proof.values())) != len(FIX)
                or proof["before_artifact_sha256"] == ledger["artifact_sha256"]
                or proof["before_inventory_sha256"] == ledger["inventory_sha256"]
                or proof["rollback_sha256"] != rollback):
            issues.append(("retest", key))
    elif decision == "unaffected":
        fields(proof, "method", "evidence_sha256")
        digest(proof["evidence_sha256"])
        require(proof["method"] in ("platform", "absent", "vendor_fix", "isolated"))
        if (category not in ("advisory", "exploited") or not sources <= set(FEEDS)
                or (proof["method"] == "absent" and component.get("kind") != "excluded")):
            issues.append(("blocked", key))
    elif decision == "residual":
        fields(proof, "mitigation_sha256", "consent_sha256")
        digest(proof["mitigation_sha256"])
        digest(proof["consent_sha256"])
        if (category != "advisory" or not sources <= {"osv", "vendor", "distribution"}
                or row["severity"] not in ("low", "medium")
                or approval_digest(ledger, row) not in approvals):
            issues.append(("blocked", key))
    else:
        raise LedgerError("invalid_ledger")


def evaluate(ledger, *, artifact_sha256, inventory_sha256, now=None, approvals=()):
    """Return a safe observation report or raise LedgerError on malformed metadata."""
    fields(ledger, "schema", *SCOPE, "lists", "feeds", "controls", "findings")
    require(type(ledger["schema"]) is int and ledger["schema"] == 1)
    require(ledger["profile"] in ("confined", "hosted-inactive"))
    require(ledger["transition"] in ("clean", "populated"))
    if now is None:
        now = datetime.now(timezone.utc)
    require(isinstance(now, datetime) and now.utcoffset() is not None)
    approved = {digest(pin) for pin in approvals}
    issues = []
    for key, pin in (("artifact_sha256", artifact_sha256), ("inventory_sha256", inventory_sha256)):
        if digest(ledger[key]) != digest(pin):
            issues.append(("changed", key))
    expected, counts = index_lists(ledger["lists"], inventory_sha256, issues)
    references = {}
    review_entries(ledger["feeds"], FEEDS, now, references, issues)
    review_entries(ledger["controls"], CONTROLS, now, references, issues)
    require(type(ledger["findings"]) is list)
    seen = set()
    for row in ledger["findings"]:
        fields(row, "id", "component", "category", "severity", "owner_sha256", "reviewed_at",
               "expires_at", "record_sha256", "decision", "proof")
        key = finding_id(row["id"])
        if key in seen:
            issues.append(("duplicate", key))
        seen.add(key)
        component = expected.get(digest(row["component"]), {})
        if not component or key not in references:
            issues.append(("unexpected", key))
        review_finding(row, references.get(key, set()), component, ledger, approved, now, issues)
    for key in sorted(references.keys() - seen):
        issues.append(("missing", key))
    counts["findings"] = len(seen)
    for name in ("payload", "build", "external", "generated", "excluded"):
        counts.setdefault(name, 0)
    return {
        **{key: ledger[key] for key in SCOPE},
        "status": "blocked" if issues else "verified",
        "release_authorized": False,
        "counts": dict(sorted(counts.items())),
        "issues": [list(issue) for issue in sorted(set(issues))],
    }


LABEL = {
    "verified": ("Evidence verified for this observation only. Release not authorized.",
                 "仅此观察的证据已核实。未授权发布。",
                 "Bukti disahkan untuk pemerhatian ini sahaja. Tiada kebenaran untuk menerbitkan."),
    "blocked": ("Blocked. Withhold delivery and review the evidence.",
                "已阻止。暂停交付并复核证据。", "Disekat. Tangguhkan penghantaran dan semak bukti."),
    "missing": ("Missing. Supply evidence.", "缺失。请补充证据。", "Tiada. Sediakan bukti."),
    "changed": ("Changed. Compare with trusted inputs.", "已更改。请对照可信输入。",
                "Berubah. Bandingkan dengan input yang dipercayai."),
    "unexpected": ("Unexpected. Check ownership.", "意外项目。请核对归属。",
                   "Tidak dijangka. Semak pemilikan."),
    "pending": ("Pending. Complete the review.", "待核实。请完成审核。", "Belum selesai. Lengkapkan semakan."),
    "reused": ("Repeated receipt. Collect independently.", "凭据重复。请独立采集。",
               "Resit berulang. Kumpulkan bukti secara berasingan."),
    "duplicate": ("Duplicate. Resolve identity.", "重复。请核实身份。", "Pendua. Sahkan identiti."),
    "expired": ("Review date invalid or expired. Reassess.", "审核日期无效或已过期。请重新评估。",
                "Tarikh semakan tidak sah atau tamat tempoh. Nilai semula."),
    "stale": ("Invalid feed dates. Refresh and verify.", "数据源日期无效。请更新并验证。",
              "Tarikh sumber tidak sah. Kemas kini dan sahkan."),
    "retest": ("Incomplete fix evidence. Repeat checks and rollback.",
               "修复证据不完整。请重新检查并验证回滚。",
               "Bukti pembaikan tidak lengkap. Ulangi semakan dan pemulihan."),
    "confined": ("Confined", "受限模式", "Terhad"),
    "hosted-inactive": ("Hosted, inactive", "托管服务未启用", "Perkhidmatan dihoskan tidak aktif"),
    "clean": ("clean installation", "全新安装", "pemasangan baharu"),
    "populated": ("populated upgrade", "带数据升级", "naik taraf dengan data"),
    "expected": ("Expected", "预期", "Dijangka"),
    "declared": ("Declared", "声明", "Diisytiharkan"),
    "selected": ("Selected", "已选择", "Dipilih"),
    "delivered": ("Delivered", "已交付", "Dihantar"),
    "installed": ("Installed", "已安装", "Dipasang"),
    "running": ("Loaded", "已加载", "Dimuatkan"),
    "payload": ("Payload", "交付内容", "Kandungan"),
    "build": ("Build", "构建", "Binaan"),
    "external": ("Required separately", "另行提供", "Diperlukan secara berasingan"),
    "generated": ("Generated", "已生成", "Dijana"),
    "excluded": ("Excluded", "已排除", "Dikecualikan"),
    "findings": ("Findings", "发现项", "Penemuan"),
    "artifact_sha256": ("Artifact SHA256", "制品 SHA256", "Artifak SHA256"),
    "inventory_sha256": ("Inventory SHA256", "清单 SHA256", "Inventori SHA256"),
    "secrets": ("Secrets", "敏感信息", "Rahsia"),
    "permissions": ("Permissions", "权限", "Kebenaran"),
    "network": ("Network", "网络", "Rangkaian"),
    "access": ("Access", "访问", "Akses"),
    "rights": ("Rights", "权利", "Hak"),
    "notices": ("Notices", "声明文件", "Notis"),
    "source": ("Corresponding source", "对应源代码", "Sumber sepadan"),
    "coverage": ("Coverage", "覆盖范围", "Liputan"),
    "reproducibility": ("Reproducibility", "可重现性", "Kebolehulangan"),
    "rollback": ("Rollback", "回滚", "Pemulihan"),
    "cleanup": ("Cleanup", "清理", "Pembersihan"),
    "vendor": ("Vendor", "供应商", "Pembekal"),
    "distribution": ("Distribution", "发行版", "Pengedaran"),
}


def summary(result, language="en"):
    column = ("en", "zh", "ms").index(language)

    def label(key):
        return LABEL[key][column] if key in LABEL else key

    lines = [label(result["status"]), f'{label(result["profile"])} / {label(result["transition"])}']
    lines.extend(f"{label(key)}  {result[key]}" for key in SCOPE[:2])
    lines.extend(f"{label(key)}  {count}" for key, count in result["counts"].items())
    for issue in result["issues"]:
        lines.append("  ".join(label(key) for key in issue))
    return "\n".join(lines)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result)
        result[key] = value
    return result


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally echoes arbitrary arguments and their values.
        raise LedgerError("invalid_arguments")


def main(argv=None):
    parser = Parser(description="Check a redacted observation. This does not authorize release.",
                    allow_abbrev=False)
    parser.add_argument("ledger", type=Path)
    parser.add_argument("--artifact-sha256", required=True)
    parser.add_argument("--inventory-sha256", required=True)
    parser.add_argument("--approved-sha256", action="append", default=[])
    parser.add_argument("--lang", choices=("en", "zh", "ms", "json"), default="en")
    try:
        args = parser.parse_args(argv)
        size = args.ledger.stat().st_size
        require(args.ledger.is_file() and 0 < size <= MAX_BYTES)
        with args.ledger.open("rb") as stream:
            raw = stream.read(size + 1)
        require(len(raw) == size)
        ledger = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
        result = evaluate(ledger, artifact_sha256=args.artifact_sha256,
                          inventory_sha256=args.inventory_sha256, approvals=args.approved_sha256)
        output = json.dumps(result, sort_keys=True) if args.lang == "json" else summary(result, args.lang)
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
        print(output)
        return int(result["status"] != "verified")
    except (OSError, ValueError, RecursionError):
        print("disposition_refused invalid_or_unavailable_input", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
