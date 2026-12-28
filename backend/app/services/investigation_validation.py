"""Bound the v4 investigation request before starting a child. Check scope on reply."""
from datetime import datetime
from hashlib import sha256
import json
import re
from uuid import UUID


def require(condition):
    if not condition:
        raise ValueError("invalid investigation")


def identity(value):
    require(type(value) is str and str(UUID(value)) == value)


def stamp(value):
    require(type(value) is str and 15 <= len(value) <= 64 and "T" in value)
    dt = datetime.fromisoformat(value.replace("Z","+00:00"))
    require(dt.utcoffset() is not None)
    return dt


def validate_request(v, graph):
    common = {"schema_version","operation","display_graph_id"}
    require(type(v["schema_version"]) is int and v["schema_version"] == 4 and v["display_graph_id"] == graph)
    if v["operation"] == "catalogue":
        require(set(v) == common)
        return
    identity(v["operation_id"])
    common.add("operation_id")
    if v["operation"] == "reopen":
        require(set(v) == common)
        return
    require(v["operation"] == "investigate" and common | {"project_revision","text","displays"} <= set(v)
            <= common | {"project_revision","text","displays","method","top_k","valid_at","recorded_before",
                         "round_number","platform","source_node_id","target_node_id","evidence_ids"})
    require(type(v["text"]) is str and v["text"].strip() and len(v["text"]) <= 2000)
    require(type(v["project_revision"]) is int and 1 <= v["project_revision"] <= 2147483647)
    require(type(v.get("top_k",10)) is int and 1 <= v.get("top_k",10) <= 20)
    require(v.get("method","lexical") in ("graph","lexical","embedding","hybrid","reranked"))
    require(v.get("platform") in (None,"twitter","reddit"))
    number = v.get("round_number")
    require(number is None or type(number) is int and 0 <= number <= 2147483647)
    names = v["displays"]
    require(type(names) is list and 1 <= len(names) <= 5 and len(set(names)) == len(names)
            and all(type(n) is str and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}",n) for n in names))
    for key in ("valid_at","recorded_before"):
        if v.get(key) is not None:
            stamp(v[key])
    if v.get("source_node_id") is not None or v.get("target_node_id") is not None:
        identity(v["source_node_id"])
        identity(v["target_node_id"])
        require(v["source_node_id"] != v["target_node_id"])
    ids = v.get("evidence_ids")
    if ids is not None:
        require(type(ids) is list and 1 <= len(ids) <= 100 and len(set(ids)) == len(ids))
        for uid in ids:
            identity(uid)


def validate_reply(data, payload, scope):
    graph = payload["display_graph_id"]
    require(data["schema_version"] == 4 and data["display_graph_id"] == graph
            and data["project_id"] == str(scope["project_id"]) and type(data["project_revision"]) is int)
    if payload["operation"] == "catalogue":
        require(data["operation"] == "catalogue" and len(data["layers"]) <= 100 and len(data["saved"]) <= 50)
        require(any(x["display_graph_id"] == graph and x["layer"] == scope["layer"] for x in data["layers"]))
        return
    req = data["request"]
    validate_request(req,graph)
    require(data["operation"] == req["operation"] == "investigate"
            and payload["operation_id"] == req["operation_id"] == data["operation_id"]
            and req["project_revision"] == data["project_revision"])
    canonical = json.dumps({k:v for k,v in data.items() if k != "digest"},sort_keys=True,
                           allow_nan=False,separators=(",",":"))
    require(sha256(canonical.encode()).hexdigest() == data["digest"])
    if payload["operation"] == "investigate":
        expected = {"method":"lexical", "top_k":10, **{k:v for k,v in payload.items() if v is not None}}
        for key in ("valid_at","recorded_before"):
            if key in expected:
                require(stamp(req[key]) == stamp(expected[key]))
                expected[key] = req[key]
        require(expected == req)
    known = stamp(data["known"])
    require(known <= stamp(data["created_at"]))
    require([r["display_graph_id"] for r in data["coverage"]] == req["displays"])
    require(len(data["hits"]) <= req["top_k"])
    refs = {}
    originals = data.get("source_history", [])
    if "source_history" in data:
        require(type(originals) is list and len(originals) <= req["top_k"]
                and (req.get("valid_at") or req.get("recorded_before"))
                and not req.get("source_node_id") and all(c["layer"] == "source" for c in data["coverage"]))
    for row in data["citations"] + originals:
        key = row["evidence_id"]
        identity(key)
        require(key not in refs and row["project_id"] == data["project_id"]
                and stamp(row["source_recorded_at"]) <= known
                and (not req.get("evidence_ids") or key in req["evidence_ids"])
                and sha256(row["excerpt"].encode()).hexdigest() == row["excerpt_sha256"])
        refs[key] = row
    for row in originals:
        del refs[row["evidence_id"]]
    for i,hit in enumerate(data["hits"],1):
        require(hit["rank"] == i and refs[hit["evidence_id"]] == hit["citation"])
    for edge in data["edges"]:
        require(edge["display_graph_id"] in req["displays"] and stamp(edge["created_at"]) <= known)
        if edge["layer"] != "simulation":
            require(edge["evidence_ids"] and set(edge["evidence_ids"]) <= refs.keys())
        if edge["expired_at"] is not None:
            require(stamp(edge["expired_at"]) <= known)
    for event in data["events"]:
        require(event["display_graph_id"] in req["displays"] and stamp(event["recorded_at"]) <= known)
        if req.get("round_number") is not None:
            require(event["round"] == req["round_number"])
        if req.get("platform") is not None:
            require(event["platform"] == req["platform"])
