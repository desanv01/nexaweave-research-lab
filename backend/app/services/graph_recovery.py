"""Durable, prefix-only repair for owned legacy graph batches."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Callable

from zep_cloud import BatchAddItem

from ..utils.zep import call_zep_read_with_retry


class GraphConflict(RuntimeError):
    """A fixed public error. Provider exceptions and document text stay private."""


def require(condition, message="Graph evidence does not match the saved operation"):
    if not condition:
        raise GraphConflict(message)


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def fingerprint(value):
    return digest(json.dumps(value, ensure_ascii=True, allow_nan=False,
                             separators=(",", ":"), sort_keys=True))


def source_revision(project, text):
    return fingerprint([project.project_id, project.created_at, project.files, project.ontology, digest(text),
                        project.chunk_size, project.chunk_overlap])


def new_draft(graph_id, operation_id, chunks, revision, generation):
    hashes = [digest(chunk) for chunk in chunks]
    return dict(graph_id=graph_id, operation_id=operation_id, generation=generation,
                source_revision=revision, chunk_hashes=hashes, ordered_sha256=fingerprint(hashes),
                batch_id=None, sent_through=0, receipts=[], phase="planned")


def verify_input(builder, draft, chunks, revision, generation):
    require(type(generation) is int and generation >= 0 and type(draft["generation"]) is int)
    require(valid_id(draft["graph_id"]) and (draft["batch_id"] is None or valid_id(draft["batch_id"])))
    expected = new_draft(draft["graph_id"], builder.build_operation_id(draft["graph_id"], chunks),
                         chunks, revision, generation)
    for key in ("generation", "graph_id", "operation_id", "source_revision", "chunk_hashes", "ordered_sha256"):
        require(draft[key] == expected[key])
    sent = draft["sent_through"]
    require(type(sent) is int and type(draft["receipts"]) is list
            and len(draft["receipts"]) <= sent <= len(chunks))
    if draft["phase"] in {"planned", "creating_graph", "graph_created", "setting_ontology",
                          "initialized", "creating_batch"}:
        require(sent == 0 and draft["batch_id"] is None)
    elif draft["phase"] == "draft":
        require(sent == 0 and draft["batch_id"] is not None)
    elif draft["phase"] == "adding":
        require(sent > 0 and draft["batch_id"] is not None)
    else:
        require(draft["phase"] in {"processing", "verified"} and sent == len(chunks))
        require(draft["batch_id"] is not None or draft.get("legacy"))


def batch_metadata(draft):
    return dict(mirofish_operation_id=draft["operation_id"], graph_id=draft["graph_id"],
                chunk_count=len(draft["chunk_hashes"]), ordered_sha256=draft["ordered_sha256"],
                source_revision=draft["source_revision"])


def item_metadata(draft, index):
    return dict(mirofish_operation_id=draft["operation_id"], chunk_index=index,
                chunk_sha256=draft["chunk_hashes"][index])


def batch_items(draft, chunks, start, stop):
    return [
        BatchAddItem(type="graph_episode", graph_id=draft["graph_id"], data=chunks[index],
                     data_type="text", source_description="NexaWeave source document chunk",
                     metadata=item_metadata(draft, index))
        for index in range(start, stop)
    ]


def _matches(actual, expected):
    return isinstance(actual, dict) and all(
        type(actual.get(k)) is type(v) and actual[k] == v for k, v in expected.items()
    )


def verify_summary(summary, draft):
    require(summary.batch_id == draft["batch_id"])
    metadata = batch_metadata(draft)
    if draft.get("legacy"):
        del metadata["source_revision"], metadata["ordered_sha256"]
    require(_matches(getattr(summary, "metadata", None), metadata))
    require(type(summary.item_count) is int and 0 <= summary.item_count <= draft["sent_through"])
    require(summary.status in {"draft", "queued", "processing", "succeeded"},
            "Graph batch is not in a recoverable state")


def valid_id(value):
    return type(value) is str and re.fullmatch(r"[A-Za-z0-9_-]{1,256}", value) is not None


def check_content(item, draft, index):
    expected = item_metadata(draft, index)
    metadata = getattr(item, "metadata", None)
    if metadata is not None:
        require(_matches(metadata, expected))
    for key in ("data", "content"):
        content = getattr(item, key, None)
        if content is not None:
            require(type(content) is str and digest(content) == expected["chunk_sha256"])
    return metadata is not None


def verify_items(builder, draft, items, *, direct=False, terminal=False, start=0):
    """Bind each sequence slot to its exact add receipt or independent content proof."""
    previous = draft["receipts"]
    require(start <= len(previous) and start + len(items) <= draft["sent_through"])
    receipts = previous[:start]
    known_ids = {row["item_id"] for row in receipts}
    episodes = {row["episode_uuid"] for row in receipts}
    ordered = {}
    for item in items:
        position = getattr(item, "sequence_index", None)
        require(type(position) is int and start <= position < start + len(items) and position not in ordered)
        ordered[position] = item
    for index in range(start, start + len(items)):
        item = ordered[index]
        episode = getattr(item, "episode_uuid", None)
        item_id = getattr(item, "item_id", None)
        require(valid_id(episode) and valid_id(item_id) and item_id not in known_ids and episode not in episodes)
        require(getattr(item, "source_uuid", None) in (None, episode))
        require(getattr(item, "kind", None) in (None, "graph_episode"))
        require(getattr(item, "graph_id", None) in (None, draft["graph_id"]))
        require(getattr(item, "batch_id", None) in (None, draft["batch_id"]))
        status = getattr(item, "status", None)
        require(status == "succeeded" if terminal else status in {"pending", "queued", "processing", "succeeded"})
        expected = item_metadata(draft, index)
        metadata_proven = check_content(item, draft, index)
        receipt = dict(item_id=item_id, episode_uuid=episode, **expected)
        if index < len(previous):
            require(_matches(previous[index], receipt))
        # The SDK does not always echo metadata in list_items. An unacknowledged
        # item needs independent proof. Never infer a match from a prefix count.
        if not direct and (terminal or index >= len(previous)) and not metadata_proven:
            record = call_zep_read_with_retry(
                lambda: builder.client.graph.episode.get(uuid_=episode),
                operation_name="verify graph batch episode",
            )
            require(record.uuid_ == episode and _matches(record.metadata, expected))
            require(getattr(record, "graph_id", None) in (None, draft["graph_id"]))
            require(type(record.content) is str and digest(record.content) == expected["chunk_sha256"])
            if terminal:
                require(record.processed is True)
        receipts.append(receipt)
        known_ids.add(item_id)
        episodes.add(episode)
    require(len(receipts) >= len(previous))
    return receipts


def inspect_batch(builder, draft):
    """Read a consistent, scoped view. A missing observation is never proof of absence."""
    summary = builder.get_batch_summary(draft["batch_id"])
    verify_summary(summary, draft)
    items = builder._list_batch_items(draft["batch_id"])
    require(len(items) == summary.item_count)
    if summary.status == "draft":
        require(all(getattr(item, "status", None) == "pending" for item in items))
    receipts = verify_items(builder, draft, items, terminal=summary.status == "succeeded")
    if summary.status != "draft":
        require(len(receipts) == len(draft["chunk_hashes"]))
    return summary.status, receipts


def submit_draft(builder, draft, chunks, save: Callable, *, batch_size=350, progress=None):
    """Caller holds the project writer lease until the result is committed."""
    builder.validate_batch_chunks(chunks, batch_size=batch_size)
    total = len(chunks)
    if draft["phase"] == "initialized":
        draft["phase"] = "creating_batch"
        save()
        try:
            batch = builder.client.batch.create(metadata=batch_metadata(draft))
        except Exception:
            batch = builder._find_batch_by_operation_id(draft["graph_id"], draft["operation_id"])
            require(batch is not None, "Graph batch creation is unconfirmed")
        require(valid_id(batch.batch_id))
        draft["batch_id"] = batch.batch_id
        if getattr(batch, "metadata", None) is None:
            batch = builder.get_batch_summary(draft["batch_id"])
        verify_summary(batch, draft)
        draft["phase"] = "draft"
        save()
    elif draft["phase"] == "creating_batch":
        batch = builder._find_batch_by_operation_id(draft["graph_id"], draft["operation_id"])
        require(batch is not None and valid_id(batch.batch_id), "Graph batch creation is unconfirmed")
        draft["batch_id"] = batch.batch_id
        verify_summary(batch, draft)
        draft["phase"] = "draft"
        save()

    require(draft["phase"] in {"draft", "adding", "processing", "verified"})
    status, receipts = inspect_batch(builder, draft)
    draft["receipts"] = receipts
    save()
    if status != "draft":
        draft["phase"] = "processing"
        save()
        return

    require(draft["phase"] in {"draft", "adding"}, "Graph processing is unconfirmed")
    require(len(receipts) == draft["sent_through"], "Outstanding submissions may still arrive")
    # Only the never-attempted suffix is eligible. Before every POST persist
    # the entire intended range, even when its reply is later lost.
    while len(receipts) < total:
        start = len(receipts)
        end = min(start + batch_size, total)
        items = batch_items(draft, chunks, start, end)
        draft.update(phase="adding", sent_through=end)
        save()
        try:
            added = builder.client.batch.add(batch_id=draft["batch_id"], items=items)
        except Exception:
            added = None
        if type(added) is list and len(added) == len(items):
            receipts = verify_items(builder, draft, added, direct=True, start=start)
        else:
            status, receipts = inspect_batch(builder, draft)
            require(status == "draft")
        draft["receipts"] = receipts
        save()
        require(len(receipts) == end, "Outstanding submissions may still arrive")
        if progress:
            progress(end / total)
        # The provider must still own the same open draft and exact prefix.
        if end < total:
            summary = builder.get_batch_summary(draft["batch_id"])
            verify_summary(summary, draft)
            require(summary.status == "draft" and summary.item_count == end)

    status, receipts = inspect_batch(builder, draft)
    require(status == "draft" and len(receipts) == total)
    draft["phase"] = "processing"
    save()
    try:
        builder.client.batch.process(batch_id=draft["batch_id"])
    except Exception:
        status, _ = inspect_batch(builder, draft)
        require(status != "draft", "Graph processing is unconfirmed")
