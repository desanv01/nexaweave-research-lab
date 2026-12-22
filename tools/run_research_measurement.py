"""Measure an approved local ranking snapshot or seal a synthetic Workbench result.

The measurement adapter consumes already-authorized snapshots, never credentials,
live grants or arbitrary commands. Run from the repository using python -m tools.run_research_measurement.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from tools.measure_research import Measurement
from tools.score_research import _object, fingerprint


def _read(path):
    return json.loads(path.read_text("utf-8-sig"), object_pairs_hook=_object)


def _write(path, data):
    with path.open("xb") as stream:
        stream.write(data)


def attempt(operation, index, timing, receipt=None, ranks=None):
    status = timing["status"]
    return dict(operation=operation, attempt=index, status="timeout" if status == "timed_out" else status,
                elapsed_ms=timing["elapsed_ms"] if timing.get("clock_ok") else None,
                receipt=receipt, ranks=ranks)


def measure(snapshot, pin, output):
    """Replay ranking from materialized vectors. No model start or network access."""
    from nexaweave_knowledge.investigation_rank import compare

    if fingerprint(snapshot) != pin or snapshot.get("version") != 1:
        raise ValueError("snapshot changed")
    jobs = snapshot["jobs"]
    if not jobs or len(jobs) > 1000 or len({job["id"] for job in jobs}) != len(jobs):
        raise ValueError("ambiguous workload")
    with output.open("x", encoding="utf-8") as out:
        for job in jobs:
            record = dict(id=job["id"], pin=pin)
            timing = Measurement(disk_path=output.parent)
            try:
                with timing:
                    authorized = set(job["authorized"])
                    ids = {p["evidence_id"] for p in job["passages"]}
                    if (ids != authorized or not ids or len(ids) != len(job["passages"]) or
                            len(authorized) != len(job["authorized"]) or
                            any(not set(e["evidence_ids"]) <= ids for e in job["edges"])):
                        timing.status = "refused"
                    else:
                        with timing.span("rank"):
                            result = compare(job["question"], job["passages"], job["edges"],
                                             limit=1000, check=lambda: None,
                                             embed=lambda texts: [job["vectors"][text] for text in texts])
                        record["rankings"] = {k: [x["evidence_id"] for x in rows] for k, rows in result.items()}
                        timing.mark("usable")
                        timing.mark("settled")
            except (ValueError, TypeError, KeyError, ArithmeticError) as error:
                record["error"] = type(error).__name__
            finally:
                record["meter"] = timing.result()
                record["status"] = record["meter"]["status"]
                out.write(json.dumps(record, allow_nan=False, sort_keys=True) + "\n")
                out.flush()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action, arg in (("rank", "snapshot_sha256"), ("seal", "project_revision")):
        command = commands.add_parser(action)
        command.add_argument("input", type=Path)
        command.add_argument(arg)
        command.add_argument("output", type=Path)
    args = parser.parse_args()
    data = _read(args.input)
    if args.action == "rank":
        measure(data, args.snapshot_sha256, args.output)
    else:
        # Load only the dependency-free schema. Do not bootstrap Flask, load
        # .env or mount the user's application to seal an offline artifact.
        from importlib.util import module_from_spec, spec_from_file_location
        path = Path(__file__).resolve().parents[1] / "backend/app/services/quality_results.py"
        spec = spec_from_file_location("quality_results", path)
        module = module_from_spec(spec)
        spec.loader.exec_module(module)
        raw, pin = module.create_record(args.project_revision, data)
        _write(args.output, raw)
        print(f"NEXAWEAVE_QUALITY_SHA256={pin}")


if __name__ == "__main__":
    main()
