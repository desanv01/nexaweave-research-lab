"""Opt-in, process-local research measurements. Never launches a workload.

Wrap the operator action with 'with Measurement() as m', use opaque stage IDs
in 'with m.span("read")' and call m.mark("usable") only after inspection is
possible. Attach m.result() to the private attempt after exit, including on
failure. The caller owns workload identity, grading, receipts and cleanup.
All offsets are local to this measurement. UTC is for correlation only.
"""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import math
import re
import shutil
import statistics
import threading
import time
from uuid import uuid4


STATUSES = ("completed", "refused", "cancelled", "failed", "timed_out", "uncertain", "skipped")
FLOORS = {"elapsed_ms": 500, "journey_ms": 5000,
          "peak_bytes": 128 * 1024**2, "retained_bytes": 128 * 1024**2}
TARGETS_MS = {"acknowledged": 1000, "warm_search": 5000,
              "warm_saved_evidence": 5000, "small_verified_file": 10000}


def _identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,96}", value):
        raise ValueError("expected an opaque identifier")
    return value


def _number(value):
    return type(value) in (int, float) and 0 <= value <= 1e30 and math.isfinite(value)


def covered_ms(spans):
    """Duration of the union of local intervals, including nested checks once."""
    intervals = []
    clocks = set()
    for span in spans:
        clocks.add(_identifier(span["clock"]))
        start, end = span["start_ms"], span["end_ms"]
        if not (_number(start) and _number(end) and start <= end):
            raise ValueError("invalid interval")
        intervals.append((start, end))
    if len(clocks) > 1:
        raise ValueError("clock mismatch")
    total = edge = 0
    for start, end in sorted(intervals):
        total += max(0, end - max(start, edge))
        edge = max(edge, end)
    return total


def snapshot(disk_path="."):
    """Point sample for pre/post-store, model and cleanup boundaries.

    No command lines, paths, environment, process IDs or network endpoints.
    Tree totals exclude detached services. RSS can include shared mappings.
    Disk and swap counters are host cumulative, not attributed to the task.
    """
    row = {}
    try:
        row["free_bytes"] = shutil.disk_usage(disk_path).free
    except OSError:
        row["free_bytes"] = None
    try:
        import psutil
    except ImportError:
        return dict(row, psutil=False)
    row["psutil"] = True
    try:
        vm = psutil.virtual_memory()
        row.update(available_bytes=vm.available, total_bytes=vm.total)
        swap = psutil.swap_memory()
        row["swap_used_bytes"] = swap.used
        if not psutil.WINDOWS:
            row.update(swap_in_bytes=swap.sin, swap_out_bytes=swap.sout)
        cpu = psutil.cpu_times()
        row.update(cpu_user_s=cpu.user, cpu_system_s=cpu.system, cpu_idle_s=cpu.idle)
        io = psutil.disk_io_counters(nowrap=False)
        if io:
            row.update(read_bytes=io.read_bytes, written_bytes=io.write_bytes)
    except (OSError, psutil.Error, NotImplementedError):
        row["host_incomplete"] = True
    try:
        root = psutil.Process()
        processes = [root, *root.children(recursive=True)]
        memory = [p.memory_info() for p in processes]
        row.update(tree_count=len(processes), tree_rss_bytes=sum(m.rss for m in memory),
                   root_peak_rss_bytes=getattr(memory[0], "peak_wset", None))
        if all(hasattr(m, "private") for m in memory):
            row["tree_private_bytes"] = sum(m.private for m in memory)
    except (OSError, psutil.Error, NotImplementedError):
        row["tree_incomplete"] = True
    return row


def resource_summary(samples, interval_ms):
    """Surface gaps and unavailable readings, never replacing them with zero."""
    def extreme(key, fn):
        return fn((s[key] for s in samples if _number(s.get(key))), default=None)

    gaps = []
    for left, right in zip(samples, samples[1:]):
        delta = right["at_ms"] - left["at_ms"]
        if delta < 0:
            raise ValueError("reversed sampling clock")
        if delta > interval_ms * 1.5:
            gaps.append([left["at_ms"], right["at_ms"]])
    return dict(interval_ms=interval_ms, sample_count=len(samples), gaps_ms=gaps,
                missing_tree_samples=sum(not _number(s.get("tree_rss_bytes")) for s in samples),
                peak_approximate=True, peak_bytes=extreme("tree_rss_bytes", max),
                peak_private_bytes=extreme("tree_private_bytes", max),
                minimum_available_bytes=extreme("available_bytes", min),
                minimum_free_bytes=extreme("free_bytes", min))


def _utc(ns):
    return datetime.fromtimestamp(ns / 1e9, timezone.utc).isoformat()


class Measurement:
    """One action, one controlling thread. Sampling is confined to this scope."""

    def __init__(self, *, interval_ms=1000, disk_path=".", sample=True):
        if interval_ms not in (250, 1000):
            raise ValueError("use a 250 or 1000 ms sampling interval")
        self.interval_ms, self.disk_path, self.sample = interval_ms, disk_path, sample
        self.status, self.error_stage = "completed", None
        self.clock = uuid4().hex
        self.spans, self.samples, self.landmarks_ms = [], [], {}
        self._stack = []
        self._stop = threading.Event()
        self._started = self._ended = None

    def _elapsed(self):
        if self._started is None or self._ended is not None:
            raise RuntimeError("outside measurement")
        return (time.perf_counter_ns() - self._started) / 1e6

    def _take(self):
        start = time.perf_counter_ns()
        try:
            row = snapshot(self.disk_path)
        except Exception:
            # Instrumentation failure must not replace the workload failure.
            row = {"sample_failed": True}
        row["at_ms"] = (start - self._sample_origin) / 1e6
        row["capture_ms"] = (time.perf_counter_ns() - start) / 1e6
        self.samples.append(row)

    def _poll(self):
        interval = self.interval_ms / 1000
        due = time.perf_counter() + interval
        while not self._stop.wait(max(0, due - time.perf_counter())):
            self._take()
            due += interval
            if due < time.perf_counter():
                due = time.perf_counter() + interval

    def __enter__(self):
        if self._started is not None:
            raise RuntimeError("one measurement per attempt")
        if self.sample:
            self._sample_origin = time.perf_counter_ns()
            self._take()
            self._thread = threading.Thread(target=self._poll, daemon=True)
            self._thread.start()
        self._wall = time.time_ns()
        self._started = time.perf_counter_ns()
        return self

    def mark(self, name):
        if _identifier(name) in self.landmarks_ms:
            raise ValueError("landmark already recorded")
        self.landmarks_ms[name] = self._elapsed()

    @contextmanager
    def span(self, name):
        row = dict(clock=self.clock, id=len(self.spans), name=_identifier(name),
                   parent=self._stack[-1] if self._stack else None, start_ms=self._elapsed())
        self.spans.append(row)
        self._stack.append(row["id"])
        try:
            yield
        except BaseException:
            row["failed"] = True
            raise
        finally:
            row["end_ms"] = self._elapsed()
            self._stack.pop()

    def __exit__(self, exc_type, exc, tb):
        self._ended = time.perf_counter_ns()
        self._finish_wall = time.time_ns()
        if self.sample:
            self._stop.set()
            self._thread.join()
            self._take()
        if exc_type:
            if self.status == "completed":
                self.status = "timed_out" if issubclass(exc_type, TimeoutError) else "failed"
            if self.error_stage is None:
                self.error_stage = next((s["name"] for s in reversed(self.spans)
                                         if s.get("failed")), "action")

    def result(self):
        if self._ended is None:
            raise RuntimeError("measurement incomplete")
        if self.status not in STATUSES:
            raise ValueError("unknown attempt status")
        elapsed = (self._ended - self._started) / 1e6
        skew = (self._finish_wall - self._wall) / 1e6 - elapsed
        resources = resource_summary(self.samples, self.interval_ms)
        return dict(version=1, clock=self.clock, started_utc=_utc(self._wall),
                    ended_utc=_utc(self._finish_wall), utc_drift_ms=skew,
                    clock_ok=elapsed >= 0 and abs(skew) <= 100,
                    cross_process_uncertainty_ms=None, elapsed_ms=elapsed,
                    status=self.status, error_stage=_identifier(self.error_stage)
                    if self.error_stage is not None else None,
                    spans=self.spans, covered_ms=covered_ms(self.spans),
                    landmarks_ms=self.landmarks_ms, samples=self.samples,
                    sample_start_ms=(self._sample_origin - self._started) / 1e6
                    if self.sample else None,
                    resources=resources, peak_bytes=resources["peak_bytes"])


def balanced_order(cold=3, warm=5):
    """Paired build order and starting profile alternate across blocks."""
    block = 0
    for state, count in (("cold", cold), ("warm", warm)):
        for repeat in range(1, count + 1):
            profiles = ("confined", "hosted")
            for profile in profiles[::-1] if block % 2 else profiles:
                builds = ("baseline", "candidate")
                if block % 2:
                    builds = builds[::-1]
                for build in builds:
                    yield dict(state=state, repeat=repeat, profile=profile, build=build,
                               pair_id=f"{state}-{repeat}-{profile}")
            block += 1


def diagnostic_targets(landmarks_ms):
    """Only mark a target missed for a measured, applicable endpoint."""
    return {key: None if not _number(landmarks_ms.get(key)) else landmarks_ms[key] <= limit
            for key, limit in TARGETS_MS.items()}


def _stats(values):
    if not values:
        return None
    return dict(minimum=min(values), maximum=max(values), mean=statistics.mean(values),
                median=statistics.median(values),
                sample_sd=statistics.stdev(values) if len(values) > 1 else None)


def _index(rows):
    result = {}
    for row in rows:
        key = _identifier(row["pair_id"])
        if key in result:
            raise ValueError("duplicate attempt, use a separate retry ID")
        if row.get("status") not in STATUSES:
            raise ValueError("unknown attempt status")
        result[key] = row
    return result


def _counts(index, planned):
    counts = Counter(row["status"] for row in index.values())
    return dict(planned=planned, missing=planned - len(index),
                attempted=len(index) - counts["skipped"],
                **{k: counts[k] for k in STATUSES})


def _pins(row):
    # JSON canonicalization distinguishes e.g. a boolean from an integer.
    pins = row.get("pins")
    if not isinstance(pins, dict) or not pins or any(v in ("", None) for v in pins.values()):
        return None
    return json.dumps(pins, sort_keys=True, allow_nan=False, separators=(",", ":"))


def _reason(a, b, metric):
    if a is None or b is None:
        return "missing"
    if not _pins(a) or _pins(a) != _pins(b):
        return "unmatched_inputs"
    if any(r.get("clock_ok") is not True for r in (a, b)):
        return "suspect_clock"
    if a["status"] != "completed" or b["status"] != "completed":
        return "incomplete"
    if any(r.get("correct") is not True or r.get("critical_miss") for r in (a, b)):
        return "incorrect"
    if any(not _number(r.get(metric)) for r in (a, b)):
        return "unmeasured"
    if metric == "peak_bytes":
        for row in (a, b):
            resources = row.get("resources", {})
            if (resources.get("sample_count", 0) < 2 or resources.get("gaps_ms") != []
                    or resources.get("missing_tree_samples") != 0):
                return "incomplete_sampling"
    return None


def paired_summary(baseline, candidate, *, metric="elapsed_ms", planned=None, reproduction=False):
    """Compare one matched task/profile/state at a time.

    Supply the frozen list of planned pair IDs to detect rows absent on BOTH
    sides. Each row must include pair_id, status, clock_ok, metric and a nonempty
    pins dict containing all shared input identities. Build-specific identities
    belong outside pins. Use distinct IDs for retries. The returned descriptive
    statistics cover valid pairs only. A partial block has no regression verdict.
    Set reproduction only for the three fresh pairs following a flagged block.
    This is a timing comparison, never an independent correctness grade.
    """
    if metric not in FLOORS:
        raise ValueError("unknown metric")
    a, b = _index(baseline), _index(candidate)
    keys = sorted(a.keys() | b.keys()) if planned is None else [_identifier(k) for k in planned]
    if len(keys) != len(set(keys)) or (a.keys() | b.keys()) - set(keys):
        raise ValueError("duplicate or unplanned pair")
    if reproduction and len(keys) != 3:
        raise ValueError("expected three fresh pairs")
    pairs, excluded, alerts = [], [], []
    for key in keys:
        left, right = a.get(key), b.get(key)
        if right:
            for field in ("duplicate_effect", "extra_call", "critical_miss", "leaked_resource"):
                if right.get(field):
                    alerts.append(dict(pair_id=key, reason=field))
            if right["status"] == "timed_out" and (left or {}).get("status") != "timed_out":
                alerts.append(dict(pair_id=key, reason="timeout"))
        reason = _reason(left, right, metric)
        if reason:
            excluded.append(dict(pair_id=key, reason=reason))
            continue
        x, y = left[metric], right[metric]
        pairs.append(dict(pair_id=key, baseline=x, candidate=y, delta=y - x,
                          material=y - x >= FLOORS[metric] and y * 100 > x * 115))
    graded = bool(pairs) and not excluded
    result = dict(metric=metric, graded=graded, matched=len(pairs), pairs=pairs,
                  excluded=excluded, alerts=alerts, baseline_counts=_counts(a, len(keys)),
                  candidate_counts=_counts(b, len(keys)), median_regression=None, reproduced=None,
                  material_pairs=sum(p["material"] for p in pairs),
                  ties=sum(p["delta"] == 0 for p in pairs))
    for column in ("baseline", "candidate", "delta"):
        result[column] = _stats([p[column] for p in pairs])
    if pairs:
        result["slowest"] = max(pairs, key=lambda p: p["candidate"])["pair_id"]
        result["largest_difference"] = max(pairs, key=lambda p: abs(p["delta"]))["pair_id"]
    if graded:
        x, y = result["baseline"]["median"], result["candidate"]["median"]
        result["median_regression"] = y - x >= FLOORS[metric] and y * 100 > x * 115
        if reproduction:
            result["reproduced"] = result["material_pairs"] >= 2
    return result
