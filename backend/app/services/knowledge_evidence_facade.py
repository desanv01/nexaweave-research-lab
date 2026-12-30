"""Lazy app-shared admission for at most two owned evidence children."""
from collections import Counter
from datetime import datetime
from hashlib import sha256
import json
import math
import re
import threading
from uuid import UUID, uuid4

from .knowledge_evidence_client import (KnowledgeEvidenceProcessClient, RESULT_LIMITS,
    validate_payload)
from .knowledge_reader import KnowledgeReadError
from .knowledge_transport import KnowledgeBusy, _json_object

_ERRORS = {"invalid_request": "invalid_request", "result_too_large": "result_too_large",
    "research_busy": "busy", "dossier_busy": "busy", "research_deadline": "timeout",
    "dossier_deadline": "timeout", "research_unavailable": "evidence_unavailable",
    "dossier_unavailable": "evidence_unavailable", "invalid_configuration": "evidence_unavailable",
    "invalid_reply": "invalid_reply"}


# Mirror the installed wire DTO at the stdlib-only HTTP boundary. The Flask
# interpreter does not load the provider runtime or the knowledge package.
_HEX_DIGEST = re.compile(r"[0-9a-f]{64}")
_COVERAGE_LIMITS = {"pages": 5, "scanned": 500, "eligible": 500, "excluded": 500,
                    "unknown": 500, "returned": 100}
_EDGE_TIMESTAMPS = {"valid_at", "invalid_at", "expired_at", "created_at"}


def _exact_object(value, fields):
    if type(value) is not dict or set(value) != fields:
        raise ValueError


def _integer(value, lower, upper=None):
    return type(value) is int and value >= lower and (upper is None or value <= upper)


def _uuid_text(value):
    return type(value) is str and len(value) == 36 and value == str(UUID(value))


def _digest(value):
    return type(value) is str and _HEX_DIGEST.fullmatch(value) is not None


def _timestamp(value, *, aware=False):
    if type(value) is not str or len(value) > 64 or "T" not in value:
        raise ValueError
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if aware and parsed.utcoffset() is None:
        raise ValueError


def _check_citation(value):
    _exact_object(value, {"evidence_id", "project_id", "source_revision", "source_name",
        "source_sha256", "source_byte_length", "source_codepoint_length", "source_recorded_at",
        "start", "end", "offset_unit", "excerpt", "excerpt_sha256", "declared_page"})
    excerpt = value["excerpt"]
    if (not all(_uuid_text(value[key]) for key in ("evidence_id", "project_id", "source_revision"))
            or type(value["source_name"]) is not str or len(value["source_name"]) > 256
            or not _digest(value["source_sha256"]) or not _digest(value["excerpt_sha256"])
            or not _integer(value["source_byte_length"], 1, 1048576)
            or not _integer(value["source_codepoint_length"], 1, 1048576)
            or not _integer(value["end"], 1, value["source_codepoint_length"])
            or not _integer(value["start"], 0, value["end"] - 1)
            or value["offset_unit"] != "unicode_codepoint"
            or type(excerpt) is not str or not 1 <= len(excerpt) <= 32768
            or len(excerpt) != value["end"] - value["start"]
            or (value["declared_page"] is not None and not _integer(value["declared_page"], 1))):
        raise ValueError
    _timestamp(value["source_recorded_at"], aware=True)
    raw = excerpt.encode("utf-8")
    if len(raw) > 32768 or sha256(raw).hexdigest() != value["excerpt_sha256"]:
        raise ValueError


def _check_passage_coverage(value):
    _exact_object(value, {"project_id", "source_revision", "source_sha256",
        "retained_codepoints", "retrieved_codepoints", "retrieved_passage_fraction"})
    fraction = value["retrieved_passage_fraction"]
    if (not _uuid_text(value["project_id"]) or not _uuid_text(value["source_revision"])
            or not _digest(value["source_sha256"]) or not _integer(value["retained_codepoints"], 1)
            or not _integer(value["retrieved_codepoints"], 0)
            or type(fraction) not in (float, int) or not 0 <= fraction <= 1):
        raise ValueError


def _check_two_hop_edge(edge, source, target):
    _exact_object(edge, {"provider_id", "name", "fact", "source_node_id", "target_node_id",
        "episode_ids", "evidence_ids", "citations"} | _EDGE_TIMESTAMPS)
    episodes, evidence, citations = (edge[key] for key in ("episode_ids", "evidence_ids", "citations"))
    if ((edge["source_node_id"], edge["target_node_id"]) != (source, target)
            or type(edge["provider_id"]) is not str
            or (edge["name"] is not None and (type(edge["name"]) is not str or len(edge["name"]) > 256))
            or type(edge["fact"]) is not str or not 1 <= len(edge["fact"]) <= 32768
            or type(episodes) is not list or not 1 <= len(episodes) <= 100
            or any(type(episode) is not str for episode in episodes)
            or type(evidence) is not list or not 1 <= len(evidence) <= 100
            or any(not _uuid_text(identity) for identity in evidence)
            or type(citations) is not list or len(citations) != len(evidence)):
        raise ValueError
    for key in _EDGE_TIMESTAMPS:
        if edge[key] is not None:
            _timestamp(edge[key])
    for identity, citation in zip(evidence, citations, strict=True):
        _check_citation(citation)
        if citation["evidence_id"] != identity:
            raise ValueError


def _shared_predicate(name):
    # Mirror the knowledge service without importing its provider runtime.
    label = " ".join(re.findall(r"[^\W_]+", (name or "").casefold()))
    if label in {"works for", "works at", "employed by", "employed at", "employee of", "staff of",
                 "bekerja di", "bekerja untuk", "任职于", "受雇于"}:
        return "employment"
    return label


def _check_two_hop_result(data, payload, scope):
    _exact_object(data, {"schema_version", "operation", "source_node_id", "target_node_id", "path",
        "path_status", "scope_coverage", "passage_coverage", "historical", "historical_semantics", "rank_basis"})
    source, target = payload["source_node_id"], payload["target_node_id"]
    coverage, passages = data["scope_coverage"], data["passage_coverage"]
    rank_basis = data["rank_basis"]
    shared = payload.get("path_mode") == "shared_neighbor"
    prefix = "shared_neighbor" if shared else "directed_path"
    rank_valid = (rank_basis == prefix + "_edge_id_order"
                  or (rank_basis == prefix + "_lexical_token_overlap"
                      and payload.get("question") is not None and data["path_status"] == "found"))
    _exact_object(coverage, {"display_graph_id", "scope", "truncated"} | _COVERAGE_LIMITS.keys())
    if (not _integer(data["schema_version"], 2, 2) or data["operation"] != "two_hop"
            or (data["source_node_id"], data["target_node_id"]) != (source, target)
            or type(data["historical"]) is not bool
            or data["historical_semantics"] != "retained_edges_not_bitemporal_reconstruction"
            or not rank_valid
            or coverage["display_graph_id"] != payload["display_graph_id"]
            or json.dumps(coverage["scope"], sort_keys=True) != json.dumps(scope, sort_keys=True)
            or type(coverage["truncated"]) is not bool
            or any(not _integer(coverage[key], 0, limit) for key, limit in _COVERAGE_LIMITS.items())
            or type(passages) is not list or len(passages) > 200):
        raise ValueError
    path, status = data["path"], data["path_status"]
    if status in ("no_path_in_scan", "selected_path_evidence_unavailable"):
        if path is not None or passages or coverage["returned"] != 0:
            raise ValueError
        return
    if status != "found" or coverage["returned"] != 2:
        raise ValueError
    _exact_object(path, {"intermediate_node_id", "hops"})
    middle, hops = path["intermediate_node_id"], path["hops"]
    if type(middle) is not str or middle in (source, target) or type(hops) is not list or len(hops) != 2:
        raise ValueError
    _check_two_hop_edge(hops[0], source, middle)
    _check_two_hop_edge(hops[1], target if shared else middle, middle if shared else target)
    if shared:
        family = _shared_predicate(hops[0]["name"])
        if not family or family != _shared_predicate(hops[1]["name"]):
            raise ValueError
    if any(c["project_id"] != scope["project_id"] for hop in hops for c in hop["citations"]):
        raise ValueError
    if hops[0]["provider_id"] == hops[1]["provider_id"]:
        raise ValueError
    for passage in passages:
        _check_passage_coverage(passage)
        if passage["project_id"] != scope["project_id"]:
            raise ValueError


def _check_passage_result(data, payload, scope):
    _exact_object(data, {"schema_version", "operation", "display_graph_id", "scope",
                         "top_k", "rank_basis", "ranker_id", "sources", "hits", "truncated"})
    lexical = data["rank_basis"] == "lexical_bm25"
    if (not _integer(data["schema_version"], 3, 3) or data["operation"] != "passage_search"
            or data["display_graph_id"] != payload["display_graph_id"]
            or data["scope"] != scope or scope["layer"] != "source"
            or not _integer(data["scope"]["schema_version"], 1, 1)
            or scope.get("run_id") is not None or scope.get("branch_id") is not None
            or data["rank_basis"] != payload.get("rank_basis", "lexical_bm25")
            or type(data["ranker_id"]) is not str or not 1 <= len(data["ranker_id"].strip()) <= 256
            or lexical and data["ranker_id"] != "bm25-nfkc-v1"
            or not _integer(data["top_k"], 1, 100) or data["top_k"] != payload.get("top_k", 10)
            or data["truncated"] is not False or type(data["sources"]) is not list
            or type(data["hits"]) is not list or len(data["hits"]) > data["top_k"]):
        raise ValueError
    allowed, scans, returned = {}, {}, Counter()
    limits = {}
    for scan, requested in zip(data["sources"], payload["sources"], strict=True):
        _exact_object(scan, {"source_revision", "source_sha256", "retained_passages", "admitted_passages",
                             "matched_passages", "returned_passages", "retained_codepoints",
                             "admitted_codepoints", "uncovered_codepoints"})
        ids = requested["evidence_ids"]
        ranges = requested.get("intervals")
        if ranges is not None:
            limits[scan["source_revision"]] = {(key, a, b) for key, (a, b) in zip(ids, ranges, strict=True)}
            if scan["admitted_codepoints"] != sum(b-a for a, b in ranges):
                raise ValueError
        if (scan["source_revision"] != requested["source_revision"] or scan["source_sha256"] != requested["source_sha256"]
                or not _integer(scan["retained_passages"], 1, 100)
                or not _integer(scan["admitted_passages"], 1, 100 if ranges else scan["retained_passages"])
                or scan["admitted_passages"] != (len(ids) if ids is not None else scan["retained_passages"])
                or not _integer(scan["matched_passages"], 0, scan["admitted_passages"])
                or not lexical and scan["matched_passages"] != scan["admitted_passages"]
                or not _integer(scan["returned_passages"], 0, scan["matched_passages"])
                or not _integer(scan["retained_codepoints"], 1, 1048576)
                or not _integer(scan["admitted_codepoints"], 1, scan["retained_codepoints"])
                or not _integer(scan["uncovered_codepoints"], 0, scan["retained_codepoints"] - scan["admitted_codepoints"])):
            raise ValueError
        allowed[scan["source_revision"]] = ids
        scans[scan["source_revision"]] = scan
    seen, previous = set(), math.inf
    for rank, hit in enumerate(data["hits"], 1):
        _exact_object(hit, {"rank", "score", "citation"})
        citation, score = hit["citation"], hit["score"]
        _check_citation(citation)
        revision, uid = citation["source_revision"], citation["evidence_id"]
        identity = (uid, citation["start"], citation["end"]) if revision in limits else uid
        if (not _integer(hit["rank"], rank, rank) or type(score) not in (float, int) or not math.isfinite(score)
                or score > previous or (score <= 0 if lexical else not -1 <= score <= 1)
                or citation["project_id"] != scope["project_id"] or revision not in allowed
                or citation["source_sha256"] != scans[revision]["source_sha256"]
                or citation["source_codepoint_length"] != scans[revision]["retained_codepoints"]
                or revision in limits and identity not in limits[revision]
                or identity in seen or allowed[revision] is not None and uid not in allowed[revision]):
            raise ValueError
        seen.add(identity)
        returned[revision] += 1
        previous = score
    if (any(scan["returned_passages"] != returned[revision] for revision, scan in scans.items())
            or len(seen) != min(data["top_k"], sum(scan["matched_passages"] for scan in scans.values()))):
        raise ValueError


class KnowledgeEvidenceFacade:
    def __init__(self, settings, *, client_factory=None):
        self._settings = settings
        self._factory = client_factory
        self._admission = threading.BoundedSemaphore(2)

    def execute(self, method, graph_id, payload):
        if graph_id != self._settings.display_graph_id:
            raise KnowledgeReadError("not_found")
        validate_payload(method, payload, graph_id)
        if not self._admission.acquire(blocking=False):
            raise KnowledgeBusy()
        try:
            client = self._factory() if self._factory else KnowledgeEvidenceProcessClient(self._settings)
            request_id = str(uuid4())
            raw = json.dumps({"version": 1, "request_id": request_id, "method": method,
                "scope": self._settings.scope, "payload": payload}, ensure_ascii=False,
                allow_nan=False, separators=(",", ":")).encode()
            response = client.call(raw)
            # Also validate injected clients; never trust an uncorrelated completion.
            KnowledgeEvidenceProcessClient._validate_reply(client, response, request_id)
            result = _json_object(response)
            if not result["ok"]:
                raise KnowledgeReadError(_ERRORS[result["error"]["code"]])
            data = result["result"]
            try:
                encoded = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
            except (ValueError, TypeError, OverflowError):
                if method == "two_hop":
                    raise KnowledgeReadError("invalid_reply") from None
                raise
            if len(encoded) > RESULT_LIMITS[method]:
                raise KnowledgeReadError("result_too_large")
            if method == "research" and payload.get("schema_version") == 4:
                from .investigation_validation import validate_reply
                try:
                    validate_reply(data, payload, self._settings.scope)
                except (ValueError, TypeError, KeyError, OverflowError, AttributeError):
                    raise KnowledgeReadError("invalid_reply") from None
                return data
            if method == "research" and payload.get("schema_version") == 3:
                try:
                    _check_passage_result(data, payload, self._settings.scope)
                except (ValueError, TypeError, OverflowError, KeyError):
                    raise KnowledgeReadError("invalid_reply") from None
                return data
            if method == "two_hop":
                try:
                    _check_two_hop_result(data, payload, self._settings.scope)
                except (ValueError, TypeError, OverflowError):
                    raise KnowledgeReadError("invalid_reply") from None
                return data
            if data.get("schema_version") != 1 or type(data.get("schema_version")) is not int:
                raise KnowledgeReadError("invalid_reply")
            if method == "research":
                if "matching_source_indices" in data or "query" in data:
                    matches = data.get("matching_source_indices")
                    claims = data.get("source_claims")
                    if (data.get("query") != payload["text"] or type(claims) is not list
                            or type(matches) is not list or len(matches) > 100
                            or any(type(i) is not int or not 0 <= i < len(claims) for i in matches)
                            or matches != sorted(set(matches))):
                        raise KnowledgeReadError("invalid_reply")
                if (data.get("historical_semantics") != "retained_edges_not_bitemporal_reconstruction"
                        or data.get("rank_basis") != "lexical_token_overlap"
                        or [s.get("display_graph_id") for s in data.get("scopes", [])] != payload["display_graph_ids"]):
                    raise KnowledgeReadError("invalid_reply")
            elif (data.get("model_generated") is not False or data.get("semantic_judge_used") is not False
                    or data.get("claim_support_status") != "not_reviewed"
                    or data.get("mode") != "model_free_evidence_dossier"
                    or data.get("request", {}).get("display_graph_ids") != payload["display_graph_ids"]):
                raise KnowledgeReadError("invalid_reply")
            return data
        finally:
            self._admission.release()
