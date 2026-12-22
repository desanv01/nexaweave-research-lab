"""Read a single, operator-pinned synthetic benchmark. Never start a workload here."""
from hashlib import sha256
import json
import math
from pathlib import Path
import re

LIMIT = 2 * 1024 * 1024
METRICS = frozenset("""
support_pct contradictions unsupported_claims abstentions recall_pct mrr precision_pct
usable_ms completion_ms delivery_ms peak_mib disk_mib graph_lag_ms connections calls
input_tokens output_tokens estimated_usd held_usd confirmed_usd
""".split())
OPERATIONS = "search import graph report followup save recovery question replay native".split()
OUTCOMES = "completed refused failed cancelled timeout uncertain skipped".split()
STATES = "improved regressed equivalent insufficient unavailable incomplete unsupported".split()
METHODS = ("lexical", "embedding", "graph", "hybrid")


def _require(condition):
    if not condition:
        raise ValueError("invalid quality record")


def _fields(row, names):
    _require(type(row) is dict and set(row) == set(names.split()))


def _hex(value, size=64):
    _require(type(value) is str and re.fullmatch("[0-9a-f]{%d}" % size, value))


def _number(value, maximum=2**53 - 1):
    if value is not None:
        _require(type(value) in (int, float) and 0 <= value <= maximum and math.isfinite(value))


def encode(value):
    return json.dumps(value, allow_nan=False, separators=(",", ":"), sort_keys=True).encode("ascii")


def digest(data):
    return sha256(data).hexdigest()


def validate(result):
    """Reject extensions, arbitrary strings, prompt data and ambiguous attempts."""
    _fields(result, "version workload baseline candidate hardware model profile metrics attempts sample")
    _require(type(result["version"]) is int and result["version"] == 1)
    _require((result["profile"], result["model"]) in
             (("local", None), ("hosted", "deepseek-flash")))
    for key in ("baseline", "candidate"):
        _hex(result[key], 40)
    for key in ("workload", "hardware"):
        _hex(result[key])
    metrics, attempts = result["metrics"], result["attempts"]
    _require(type(metrics) is list and 1 <= len(metrics) <= len(METRICS))
    _require(type(attempts) is list and 1 <= len(attempts) <= 5000)
    sample = result["sample"]
    _fields(sample, "positive complete_support")
    _require(all(type(n) is int and 0 <= n <= len(attempts) for n in sample.values()))
    _require(sample["complete_support"] <= sample["positive"])
    names = set()
    for row in metrics:
        _fields(row, "name baseline candidate status")
        name = row["name"]
        _require(name in METRICS and name not in names and row["status"] in STATES)
        names.add(name)
        for side in ("baseline", "candidate"):
            value = row[side]
            _number(value, 100 if name.endswith("_pct") else 1 if name == "mrr" else 2**53 - 1)
            if row["status"] in ("improved", "regressed", "equivalent"):
                _require(value is not None)
    identities = set()
    for row in attempts:
        fields = "operation attempt status elapsed_ms receipt ranks"
        if "evidence" in row:
            fields += " evidence"
            _fields(row["evidence"], "report decisive opposing")
            for label, value in row["evidence"].items():
                if label == "report" or value is not None:
                    _hex(value)
        _fields(row, fields)
        op, n = row["operation"], row["attempt"]
        _require(op in OPERATIONS and type(n) is int and 0 < n <= 2**31 - 1)
        _require((op, n) not in identities and row["status"] in OUTCOMES)
        identities.add((op, n))
        _number(row["elapsed_ms"])
        if row["receipt"] is not None:
            _hex(row["receipt"])
        ranks = row["ranks"]
        if ranks is not None:
            _fields(ranks, " ".join(METHODS))
            for positions in ranks.values():
                if positions is not None:
                    _require(type(positions) is list and len(positions) <= 100 and
                             all(type(i) is int and 0 <= i <= 1000000 for i in positions))
    _require(len(encode(result)) <= LIMIT)


def create_record(revision, result):
    """Pin the returned SHA-256 outside the file in the operator's server config."""
    _hex(revision)
    validate(result)
    data = encode(dict(revision=revision, result=result))
    _require(len(data) <= LIMIT)
    return data, digest(data)


def read_record(path, pin, revision):
    _hex(pin)
    path = Path(path)
    _require(path.is_absolute() and not path.is_symlink() and path.is_file())
    with path.open("rb") as stream:
        raw = stream.read(LIMIT + 1)
    _require(len(raw) <= LIMIT and digest(raw) == pin)
    record = json.loads(raw)
    _fields(record, "revision result")
    _require(encode(record) == raw and record["revision"] == revision)
    validate(record["result"])
    return record["result"]


def markdown(result):
    lines = ["# NexaWeave · Quality and cost", "", "Synthetic workload. Estimates and holds may overlap.",
             "", "Result SHA-256: " + digest(encode(result)), ""]
    for key in ("version", "workload", "hardware", "baseline", "candidate", "profile", "model"):
        lines.append(f"- {key}: {result[key] if result[key] is not None else '—'}")
    lines.append(f"- complete support: {result['sample']['complete_support']} / {result['sample']['positive']}")
    for section, fields in (("metrics", "name baseline candidate status"),
                            ("attempts", "operation attempt status elapsed_ms receipt ranks evidence")):
        keys = fields.split()
        lines += ["", "## " + section.capitalize(), "", " | ".join(keys), " | ".join(["---"] * len(keys))]
        for row in result[section]:
            lines.append(" | ".join("—" if row.get(k) is None else
                                    encode(row[k]).decode() if isinstance(row[k], dict) else str(row[k])
                                    for k in keys))
    raw = ("\n".join(lines) + "\n").encode()
    _require(len(raw) <= LIMIT)
    return raw


def register_quality(app, failure):
    from flask import Response, g, jsonify, request

    @app.get("/api/projects/quality")
    @app.get("/api/projects/quality/<fingerprint>/<kind>")
    def quality_results(fingerprint=None, kind=None):
        current = getattr(g, "project_binding", None)
        if current is None or request.headers.get("X-Project-Revision") != current["revision"]:
            return failure("source_denied", 403)
        if request.args or request.content_length not in (None, 0) or request.headers.get("Transfer-Encoding"):
            return failure("invalid_request", 400)
        path = app.config.get("NEXAWEAVE_QUALITY_FILE")
        pin = app.config.get("NEXAWEAVE_QUALITY_SHA256")
        if not path and not pin and fingerprint is None:
            return jsonify(success=True, data=None)
        try:
            result = read_record(path, pin, current["revision"])
            raw = encode(result)
            key = digest(raw)
            if fingerprint is None:
                # Keep exact bytes through JSON number conversions in the browser.
                response = jsonify(success=True, data=dict(digest=key, encoded=raw.decode("ascii"),
                                                           markdown_sha256=digest(markdown(result))))
                _require(response.calculate_content_length() <= LIMIT)
                return response
            if fingerprint != key or kind not in ("json", "markdown"):
                return failure("conflict", 409)
            if kind == "markdown":
                raw = markdown(result)
        except (OSError, ValueError, TypeError, OverflowError, RecursionError):
            return failure("evidence_unavailable", 503)
        suffix, mime = ("json", "application/json") if kind == "json" else ("md", "text/markdown")
        response = Response(raw, mimetype=mime)
        response.headers["Content-Disposition"] = f'attachment; filename="quality.{suffix}"'
        response.headers["X-Content-SHA256"] = digest(raw)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers.add("Access-Control-Expose-Headers", "Content-Disposition, X-Content-SHA256")
        return response
