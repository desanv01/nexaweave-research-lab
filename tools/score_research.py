"""Offline scoring. No provider imports. Never put the independent key in an index."""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import statistics

COMPONENTS = ("lexical", "embedding", "graph", "hybrid")
NEGATIVE = ("missing", "denied", "broken")
DIMENSIONS = ("support", "contradiction", "citation", "reasoning", "numerical",
              "relevance", "uncertainty", "language")


def fingerprint(obj):
    return sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False,
                             separators=(",", ":")).encode()).hexdigest()


def _check(ok):
    if not ok:
        raise ValueError("inconsistent research measurement")


def _unique(items):
    values = list(items)
    _check(all(type(x) is str and x.strip() for x in values) and len(set(values)) == len(values))
    return values


def _index(rows):
    ids = _unique(row["id"] for row in rows)
    return dict(zip(ids, rows, strict=True))


def _summary(rows):
    def mean(key):
        return statistics.mean(r[key] for r in rows) if rows else None
    return dict(n=len(rows), complete=sum(r["complete"] for r in rows), mrr=mean("rr"),
                precision5=mean("precision5"), recall={str(k): mean(f"recall{k}") for k in (1, 3, 5, 10)},
                exact_misses=[r["id"] for r in rows if r["exact_miss"]])


def _positions(doc_ids, required, eligible, exact, row_id):
    _check(type(doc_ids) is list)
    found = _unique(doc_ids)
    _check(set(found) <= eligible)
    ranks = {key: n for n, key in enumerate(found, 1)}
    positions = [ranks.get(key, 0) for key in required]
    useful = [p for p in positions if p]
    counts = {k: sum(p <= k for p in useful) for k in (1, 3, 5, 10)}
    return dict(id=row_id, ranks=positions, top=found[:10],
                complete=counts[10] == len(required), last=max(positions) if counts[10] == len(required) else None,
                exact_miss=bool(exact and counts[3] != len(required)),
                rr=1/min(useful) if counts[10] else 0, precision5=counts[5]/5,
                **{f"recall{k}": n/len(required) for k, n in counts.items()})


def score(corpus, key, run):
    """Bind an immutable corpus and sealed key. Explicit errors remain misses."""
    _check(run["corpus"] == fingerprint(corpus) and run["key"] == fingerprint(key))
    questions, observed = _index(corpus["queries"]), _index(run["rows"])
    documents = set(_index(corpus["passages"]))
    answers = key["answers"]
    _check(questions and set(questions) == set(answers) and set(observed) <= set(questions))
    methods = COMPONENTS + (("reranked",) if run.get("reranker") else ())
    records = {method: [] for method in methods}
    omissions, negatives = [], []
    for identity, q in questions.items():
        gold = answers[identity]
        required = _unique(gold["mandatory"])
        eligible = set(_unique(q["authorized"]))
        _check(eligible <= documents and eligible == set(corpus["scopes"][q["scope"]]))
        _check(set(required) <= eligible)
        row = observed.get(identity)
        if row is not None and gold["outcome"] == "denied":
            # A blank ranking cannot disprove side effects or disclosure.
            # Validate the receipt even on failed and interrupted attempts.
            _check(set(row) <= {"id", "status", "outcome", "sent", "effects", "receipt"})
            _check(row.get("sent") is False)
            effects = row.get("effects")
            _check(type(effects) is dict and set(effects) == {"calls", "charges", "writes", "protected_bytes"}
                   and all(type(n) is int and n == 0 for n in effects.values()))
        if row is None or row["status"] != "completed":
            omissions.append(identity)
            if row is not None:
                _check(not row.get("rankings"))
            row = {}
        if gold["outcome"] in NEGATIVE:
            _check(not required)
            for ids in row.get("rankings", {}).values():
                _check(set(_unique(ids)) <= eligible)
            negatives.append(dict(id=identity, expected=gold["outcome"],
                                  passed=row.get("outcome") == gold["outcome"]))
            continue
        _check(required and gold["outcome"] == "answer")
        rankings = row.get("rankings", {})
        if row:
            _check(set(rankings) == set(methods))
            if "reranked" in rankings:
                _check(set(rankings["reranked"]) == set(rankings["hybrid"]))
        for method, entries in records.items():
            result = _positions(rankings.get(method, []), required, eligible, gold["exact"], identity)
            entries.append(dict(result, lang=q["lang"], family=q["family"]))
    summary = {}
    for method, entries in records.items():
        summary[method] = dict(all=_summary(entries), languages={
            lang: _summary([r for r in entries if r["lang"] == lang])
            for lang in sorted({q["lang"] for q in questions.values()})},
            categories={kind: _summary([r for r in entries if r["family"] in families])
                        for kind, families in key.get("queries", {}).items()},
            families={f: _summary([r for r in entries if r["family"] == f])
                      for f in sorted({r["family"] for r in entries})})
    def quality(r):
        return (r["complete"], sum(0 < p <= 10 for p in r["ranks"]),
                -r["last"] if r["complete"] else 0, r["rr"])
    comparisons = {}
    if records["hybrid"]:
        best = max(COMPONENTS[:3], key=lambda m: (summary[m]["all"]["complete"], summary[m]["all"]["mrr"]))
        for component in COMPONENTS[:3]:
            pairs = [dict(id=a["id"], family=a["family"], component=component,
                          outcome="missing" if a["id"] in omissions else
                          "win" if quality(a) > quality(b) else "tie" if quality(a) == quality(b) else "loss")
                     for a, b in zip(records["hybrid"], records[component], strict=True)]
            families = {}
            for family in sorted({p["family"] for p in pairs}):
                results = {p["outcome"] for p in pairs if p["family"] == family}
                families[family] = ("missing" if "missing" in results else
                                    "mixed" if len(results) > 1 else next(iter(results)))
            comparisons[component] = dict(pairs=pairs, families=families)
        differences = comparisons[best]["pairs"]
    else:
        differences = []
    return dict(summary=summary, records=records, omissions=omissions, negatives=negatives,
                comparisons=comparisons, differences=differences,
                totals=dict(Counter(x["outcome"] for x in differences)))


def grade(plan, reviews):
    """Missing expected reviews earn no points. Critical errors override mean scores."""
    _check(plan and set(reviews) <= set(plan))
    report = {}
    for identity, row in plan.items():
        applicable = set(DIMENSIONS) - set(row["na"])
        _check(applicable and set(row["na"]) <= set(DIMENSIONS))
        data = reviews.get(identity)
        if data is not None:
            _check(data["receipt"] == row["receipt"] and type(data["critical"]) is bool)
            points = data["scores"]
            _check(set(points) == applicable and all(type(x) is int and 0 <= x <= 2 for x in points.values()))
        for group in ("all", row["lang"]):
            totals = report.setdefault(group, dict(points=0, possible=0, missing=[], critical=[], dimensions={}))
            if data is None:
                totals["missing"].append(identity)
            elif data["critical"]:
                totals["critical"].append(identity)
            for dim in sorted(applicable):
                score = data["scores"][dim] if data else 0
                entry = totals["dimensions"].setdefault(dim, [0, 0])
                entry[0] += score
                entry[1] += 2
                totals["points"] += score
                totals["possible"] += 2
    return report


def _object(pairs):
    _check(len(dict(pairs)) == len(pairs))
    return dict(pairs)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("corpus", "key", "observations", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    result = score(*(json.loads(p.read_text("utf-8-sig"), object_pairs_hook=_object)
                     for p in (args.corpus, args.key, args.observations)))
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(result, file, indent=2, allow_nan=False)
