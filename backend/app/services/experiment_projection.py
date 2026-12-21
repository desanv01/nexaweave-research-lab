"""Replay typed activities into a private, content-addressed directed multigraph.

Only the ingestion marker's attempt_id (journal graph_attempt) is normalized
for the seal. It can be assigned after capture. The separate physical readback
checks that ID exactly, including on retries. Native attempt and instance stay
bound through the authenticated event fingerprint. No graph writes or repairs.
"""

from collections import Counter
from hashlib import sha256

from .native_observations_client import NativeObservationsError


_NODES = """
MATCH (n {group_id:$group})
RETURN elementId(n) AS id, labels(n) AS labels, properties(n) AS props
LIMIT $limit
"""
_EDGES = """
MATCH (a)-[r]->(b)
WHERE a.group_id=$group OR b.group_id=$group OR r.group_id=$group
RETURN elementId(a) AS start, elementId(b) AS end, type(r) AS kind, properties(r) AS props
LIMIT $limit
"""


def _require(condition):
    if not condition:
        raise NativeObservationsError("evidence_invalid")


def _hash(value):
    from nexaweave_knowledge.activity_graph import canonical

    return sha256(canonical(value).encode("utf-8")).digest()


def _edge(start, end, kind, props):
    return _hash([start.hex(), kind, end.hex(), props])


class _Projection:
    """Keep fixed-size hashes, never a second copy of all journal text."""

    def __init__(self):
        self.nodes = {}  # exact node digest -> logical digest
        self.edges = Counter()

    def add(self, model):
        # Local indices refer only to this episode. The ingest marker and the
        # episode share a UUID, so keying by UUID would conflate two nodes.
        local = []
        for node in model.nodes:
            labels, props = sorted(node["labels"]), node["props"]
            raw = logical = _hash([labels, props])
            if "NexaActivityReceipt" in labels:
                logical = _hash([labels, dict(props, attempt_id=None)])
            _require(raw not in self.nodes)
            self.nodes[raw] = logical
            local.append(logical)
        for edge in model.edges:
            start, end = edge["start"], edge["end"]
            _require(all(type(i) is int and 0 <= i < len(local) for i in (start, end)))
            self.edges[_edge(local[start], local[end], edge["kind"], edge["props"])] += 1

    def seal(self):
        # Counts frame the two ordered multisets of fixed-width SHA-256 values.
        digest = sha256(b"nexaweave:experiment:projection:v1\x00")
        for members in (self.nodes.values(), self.edges.elements()):
            ordered = sorted(members)
            digest.update(len(ordered).to_bytes(8, "big"))
            for key in ordered:
                digest.update(key)
        return dict(version=1, sha256=digest.hexdigest(), nodes=len(self.nodes), edges=self.edges.total())

    def compare(self, tx, group):
        # Consume the disposable graph while reading the original. This census
        # also finds stray group members and relationships crossing its boundary.
        mapping = {}
        for node in tx.run(_NODES, group=group, limit=len(self.nodes) + 1):
            key = _hash([sorted(node["labels"]), node["props"]])
            _require(key in self.nodes and node["id"] not in mapping)
            mapping[node["id"]] = self.nodes.pop(key)
        _require(not self.nodes)
        for edge in tx.run(_EDGES, group=group, limit=self.edges.total() + 1):
            key = _edge(mapping[edge["start"]], mapping[edge["end"]], edge["kind"], edge["props"])
            _require(self.edges[key] > 0)
            self.edges[key] -= 1
            if not self.edges[key]:
                del self.edges[key]
        _require(not self.edges)


def reconstruct(origin, rows, driver=None):
    """Rows are unpacked and authenticated by the journal. Supply a driver only
    for a fully delivered run, after the journal's prefix and receipt checks.
    """
    from nexaweave_knowledge import activity_graph as graph

    try:
        _require(len(rows) <= 20000)
        rebuilt = _Projection()
        offsets = Counter()
        for seq, (event, fingerprint, attempt) in enumerate(rows, 1):
            platform = event["platform"]
            _require(platform in ("twitter", "reddit") and type(event["seq"]) is int
                     and seq == event["seq"] and type(event["platform_index"]) is int
                     and event["platform_index"] == offsets[platform])
            _require(driver is None or (event["graph_state"] == "verified" and attempt is not None))
            offsets[platform] += 1
            rebuilt.add(graph.projection(origin, event, fingerprint, attempt))
        seal = rebuilt.seal()
        if driver is not None:
            with driver.session(default_access_mode="READ", fetch_size=128) as session:
                with session.begin_transaction(timeout=30) as tx:
                    rebuilt.compare(tx, origin.scope.group_id)
        return seal
    except (graph.GraphConflict, KeyError, IndexError, ValueError, TypeError, OverflowError, RecursionError):
        raise NativeObservationsError("evidence_invalid") from None
