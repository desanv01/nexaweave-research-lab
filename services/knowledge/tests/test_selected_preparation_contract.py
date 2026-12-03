"""Pure proof of selected-passage preparation and legacy envelope compatibility."""

from copy import deepcopy
from hashlib import sha256
import json
from uuid import UUID

import pytest

from nexaweave_execution.preparation_contracts import (
    digest, document_envelope, selected_context, selected_document_envelope,
    validate_preparation_sources, validate_selected_snapshots,
)


def _pin(text):
    return sha256(text.encode("utf-8")).hexdigest()


def _passage(evidence_id, text, start, end, page=None):
    excerpt = text[start:end]
    return dict(evidence_id=evidence_id, start=start, end=end, page=page,
                excerpt=excerpt, excerpt_sha256=_pin(excerpt))


def _frozen(source, source_text, *, selection=None):
    operation, actor = str(UUID(int=11)), str(UUID(int=12))
    metadata = {key: source[key] for key in ("source_revision", "source_name", "source_sha256")}
    options = {"max_agents": 1}
    if selection is not None:
        options["source_context"] = selection
    graph = dict(graph_id="graph", nodes=[
        dict(uuid=actor, name="Mira", labels=["Entity", "Person"],
             evidence_ids=[item["evidence_id"] for item in source["passages"]]),
    ], edges=[])
    identity = dict(schema_version=2, display_graph_id="graph", scope={}, project_revision=1,
                    operation_id=operation, source=metadata, sources=[metadata], options=options,
                    actors=[dict(source_entity_uuid=actor, name="Mira", labels=["Person"])],
                    projection_sha256=digest(graph))
    request = dict(schema_version=2, operation_id=operation, source_revision=source["source_revision"],
                   source_revisions=[source["source_revision"]], options=deepcopy(options))
    return dict(public=dict(identity, plan_sha256=digest(identity)), plan_identity=identity,
                request=request, source_text=source_text, graph=graph, sources=[source])


def test_selected_passages_pin_order_unicode_windows_and_preserve_legacy_envelope():
    revision, early, late, other = (str(UUID(int=item)) for item in (1, 2, 3, 4))
    retained = "A猫😀" + "unselected text " * 2200 + "e\u0301終"
    assert len(retained) > 32768
    passages = [
        _passage(late, retained, len(retained) - 3, len(retained), 9),
        _passage(early, retained, 1, 3),
    ]
    source = dict(source_revision=revision, source_name="Owned selection", source_sha256=_pin(retained),
                  byte_length=len(retained.encode("utf-8")), codepoint_length=len(retained), passages=passages)
    selection = dict(schema_version=1, kind="selected_passages",
                     sources=[dict(source_revision=revision, evidence_ids=[late, early])])
    assert selected_context(selection, [revision]) == selection
    assert validate_selected_snapshots([source], selection) == [source]
    envelope = selected_document_envelope([source])
    assert json.loads(envelope) == {"schema_version": 2, "kind": "selected_passages", "sources": [source]}
    assert envelope == selected_document_envelope(deepcopy([source]))
    assert "猫😀" in envelope and "e\u0301終" in envelope and "unselected text" not in envelope
    frozen = _frozen(source, envelope, selection=selection)
    validate_preparation_sources(frozen)

    with pytest.raises(ValueError):
        selected_context(selection, [other])
    with pytest.raises(ValueError):
        selected_context(dict(selection, sources=[*selection["sources"],
                         dict(source_revision=other, evidence_ids=[early])]))
    for snapshot in (
        dict(source, passages=[passages[1], passages[0]]),
        dict(source, passages=[passages[0], dict(passages[1], excerpt="馬😀")]),
        dict(source, passages=[passages[0], dict(passages[1], end=4)]),
        dict(source, source_sha256="0" * 64),
        dict(source, byte_length=source["byte_length"] + 1),
        dict(source, text=retained),
    ):
        with pytest.raises(ValueError):
            validate_preparation_sources(dict(frozen, sources=[snapshot]))
    with pytest.raises(ValueError):
        validate_preparation_sources(dict(frozen, request=dict(frozen["request"], schema_version=1)))

    oversized = "a" * 32768 + "b"
    oversized_snapshot = dict(source, source_sha256=_pin(oversized), byte_length=len(oversized),
                              codepoint_length=len(oversized), passages=[_passage(early, oversized, 0, 32768)])
    with pytest.raises(ValueError):
        selected_document_envelope([oversized_snapshot])

    old_text = "旧😀"
    legacy = dict(source_revision=revision, source_name="Legacy", source_sha256=_pin(old_text),
                  text=old_text, passages=[_passage(early, old_text, 0, len(old_text))])
    expected = ('{"schema_version":1,"sources":[{"source_name":"Legacy",'
                f'"source_revision":"{revision}","source_sha256":"{_pin(old_text)}","text":"旧😀"' + '}]}')
    assert document_envelope([legacy]).encode("utf-8") == expected.encode("utf-8")
    validate_preparation_sources(_frozen(legacy, expected))
