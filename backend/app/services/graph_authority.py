"""Role-specific graph grants for the installed backend's private children."""
import os
import re


URI, USER, PASSWORD = ("KNOWLEDGE_NEO4J_" + key for key in ("URI", "USER", "PASSWORD"))
_KEY = re.compile(r"[a-f0-9]{64}")
_ENDPOINT = re.compile(r"bolt://127\.0\.0\.1:([1-9][0-9]{3,4})")
_GRANTS = {"execute": ("nw_ingest", "NEXAWEAVE_GRAPH_INGEST_KEY"),
           "verify_graph": ("nw_verify", "NEXAWEAVE_GRAPH_VERIFY_KEY")}


def restricted_graph(read):
    """A partial managed configuration must never select a direct driver."""
    if read.get(USER) != "nw_read":
        if ("NEXAWEAVE_MANAGED_PG_OWNER" in os.environ
                or read.get(USER) in {"nw_observe", "nw_ingest", "nw_verify"}):
            raise ValueError("managed graph read grant required")
        return False
    endpoint = _ENDPOINT.fullmatch(read.get(URI, ""))
    if (not endpoint or not 1024 <= int(endpoint[1]) <= 65535
            or not _KEY.fullmatch(read.get(PASSWORD, ""))):
        raise ValueError("invalid managed graph read grant")
    return True


def same_graph_authority(read, events):
    if not restricted_graph(read):
        return all(read[key] == events[key] for key in (URI, USER, PASSWORD))
    return (events.get(URI) == read[URI] and events.get(USER) == "nw_observe"
            and bool(_KEY.fullmatch(events.get(PASSWORD, "")))
            and events[PASSWORD] != read[PASSWORD])


def ingestion_grant(read, method):
    role, name = _GRANTS[method]
    key = os.environ.get(name, "")
    if (not restricted_graph(read) or not _KEY.fullmatch(key) or key == read[PASSWORD]
            or key == os.environ.get("NEXAWEAVE_OBSERVATION_NEO4J_PASSWORD")
            or any(key == os.environ.get(other) for _, other in _GRANTS.values() if other != name)):
        raise ValueError("distinct graph operation grant required")
    return {URI: read[URI], USER: role, PASSWORD: key}
