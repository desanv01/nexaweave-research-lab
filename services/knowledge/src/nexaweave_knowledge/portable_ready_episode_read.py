"""Read exact document episodes under the live origin scope fence."""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime
from hashlib import sha256
from uuid import UUID

from nexaweave_storage.portable_ready_bundle import _selected_source_selector, _source_selector, _validate_sources
from nexaweave_storage.research_bundle import BundleError

from .operations import LedgerError, OperationState, _COLUMNS, _receipt, _row, _transaction
from .source_bridge import BridgeError, ProjectNotFound, ProjectStorageError, _retained_window


_EPISODE_BATCH = 16
_READ_EPISODES = """
UNWIND $episode_ids AS episode_id
MATCH (e:Episodic {uuid: episode_id}), (m:MiroFishIngest {uuid: episode_id})
RETURN e.uuid AS uuid, e.group_id AS episode_group, m.group_id AS marker_group,
       e.name AS name, e.source AS source_id, e.source_description AS content_sha256,
       CASE WHEN size(e.content) <= 32768 THEN e.content ELSE null END AS content,
       e.created_at AS created_at, e.valid_at AS valid_at,
       properties(m)['asserted_valid_at'] AS asserted_valid_at, m.sha256 AS marker_sha256,
       m.fingerprint AS fingerprint, m.status AS status, m.evidence_ids AS evidence_ids
LIMIT $limit
"""


def _completed_operations(ledger, scope, episode_ids):
    # Older markers do not store an operation ID. Use the completed ledger
    # receipt within this group and independently derive the episode ID.
    with _transaction(ledger._connect) as conn:
        rows = conn.execute(
            f"SELECT {_COLUMNS} FROM mf_knowledge.operations WHERE group_id = %s "
            "AND receipt->>'episode_id' = ANY(%s::text[]) LIMIT %s",
            (scope.group_id, episode_ids, len(episode_ids) + 1),
        ).fetchall()
    operations = {}
    for raw in rows:
        operation = _row(raw)
        if (operation.group_id != scope.group_id or operation.state is not OperationState.completed
                or operation.current_attempt is None or operation.error_code is not None):
            raise BundleError("bundle_denied")
        receipt = _receipt(operation.receipt, scope, operation.operation_id, operation.fingerprint)
        episode_id = str(receipt.episode_id)
        if episode_id in operations:
            raise BundleError("bundle_denied")
        operations[episode_id] = operation
    if operations.keys() != set(episode_ids):
        raise BundleError("bundle_denied")
    return operations


def _retained_sources(sources, principal, project_id, snapshots, selectors, select):
    records = []

    def validate_record(index, retained):
        if select(project_id, snapshots[index], retained) != selectors[index]:
            raise BundleError("bundle_denied")
        records.append(retained)

    sources.get_sources(principal, project_id, [item["source_revision"] for item in selectors],
                        validate_record=validate_record)
    if len(records) != len(selectors):
        raise BundleError("bundle_denied")
    return records


def _stored_clock(value):
    if hasattr(value, "to_native"):
        if value.nanosecond % 1000:
            raise BundleError("bundle_denied")
        value = value.to_native()
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise BundleError("bundle_denied")
    return value.isoformat()


def _episode_row(row, group_id, receipt, sources_by_evidence):
    evidence = [str(uid) for uid in receipt.evidence_ids]
    if (not evidence or row["episode_group"] != group_id or row["marker_group"] != group_id
            or row["status"] != "complete" or row["source_id"] != "text"
            or row["fingerprint"] != receipt.fingerprint or row["evidence_ids"] != evidence):
        raise BundleError("bundle_denied")
    retained = sources_by_evidence.get(evidence[0])
    if retained is None or any(sources_by_evidence.get(uid) is not retained for uid in evidence):
        raise BundleError("bundle_denied")
    revision = str(retained.source_revision)
    if retained.codepoint_length <= 32768:
        if evidence != [str(passage.evidence_id) for passage in retained.passages]:
            raise BundleError("bundle_denied")
        selector = {"kind": "whole", "source_revision": revision}
        content, content_sha256 = retained.text, retained.text_sha256
    else:
        if len(evidence) != 1:
            raise BundleError("bundle_denied")
        window, content = _retained_window(retained, UUID(evidence[0]))
        selector = {"kind": "passage", "source_revision": revision, "evidence_id": evidence[0],
                    "start": window.start, "end": window.end, "excerpt_sha256": window.sha256}
        content_sha256 = window.sha256
    if (row["name"] != retained.name or row["content"] != content
            or row["content_sha256"] != content_sha256 or row["marker_sha256"] != content_sha256
            or sha256(content.encode("utf-8")).hexdigest() != content_sha256):
        raise BundleError("bundle_denied")
    asserted = row["asserted_valid_at"]
    return {"uuid": row["uuid"], "name": row["name"], "source_id": row["source_id"],
            "source_revision": revision, "selector": selector, "content_sha256": content_sha256,
            "fingerprint": receipt.fingerprint, "evidence_ids": evidence,
            "created_at": _stored_clock(row["created_at"]), "valid_at": _stored_clock(row["valid_at"]),
            "asserted_valid_at": None if asserted is None else _stored_clock(asserted)}


@asynccontextmanager
async def read_ready_episodes(ledger, read_rows, sources, *, principal, scope, snapshots, selectors, episode_ids,
                              source_context=None):
    """Hold the existing shared source fence through export and source recheck.

    The trusted graph reader accepts the same fixed Cypher and parameter
    signature as the Graphiti adapter's read-only row method.
    """
    try:
        project_id = str(scope.project_id)
        select = _source_selector
        if source_context is not None:
            _validate_sources(selectors, source_context=source_context)
            select = _selected_source_selector
        with ledger.read_scope(scope):
            retained = _retained_sources(sources, principal, project_id, snapshots, selectors, select)
            by_evidence = {}
            for source, selector in zip(retained, selectors, strict=True):
                # Even when the owned record has other passages, only the
                # receipt's window IDs can support the exported episode.
                for passage in selector["passages"]:
                    key = passage["evidence_id"]
                    if key in by_evidence:
                        raise BundleError("bundle_denied")
                    by_evidence[key] = source
            operations = _completed_operations(ledger, scope, episode_ids) if episode_ids else {}
            found = {}
            async with asyncio.timeout(30):
                for start in range(0, len(episode_ids), _EPISODE_BATCH):
                    batch = episode_ids[start:start + _EPISODE_BATCH]
                    try:
                        rows = await read_rows(_READ_EPISODES, episode_ids=batch, limit=len(batch) + 1)
                    except Exception:
                        raise BundleError("bundle_denied") from None
                    if len(rows) != len(batch):
                        raise BundleError("bundle_denied")
                    for row in rows:
                        uid = row["uuid"]
                        if uid not in batch or uid in found:
                            raise BundleError("bundle_denied")
                        found[uid] = _episode_row(row, scope.group_id, operations[uid].receipt, by_evidence)
            yield [found[uid] for uid in episode_ids]
            if (_retained_sources(sources, principal, project_id, snapshots, selectors, select) != retained
                    or episode_ids and _completed_operations(ledger, scope, episode_ids) != operations):
                raise BundleError("bundle_denied")
    except BundleError:
        raise
    except (LedgerError, BridgeError, ProjectNotFound, ProjectStorageError, TimeoutError,
            TypeError, ValueError, KeyError, AttributeError, OverflowError):
        raise BundleError("bundle_denied") from None
