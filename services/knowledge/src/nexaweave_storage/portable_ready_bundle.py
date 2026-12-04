"""Portable receipts for owned READY preparations. The companion is inert."""
from __future__ import annotations

import hashlib
from uuid import UUID

from nexaweave_execution.preparation_contracts import validate_selected_snapshots

from .research_bundle import BundleError, _digest, _fields, _int, _uuid, canonical, decode
from .validation import HEX, InvalidProject, display_id, principal_id

KIND = "mirofish_ready_preparation_receipt"
SCHEMA_VERSION = 1
SELECTED_SCHEMA_VERSION = 2
SCOPE = "ready_preparation_receipt_only"
PLATFORMS = (["twitter"], ["reddit"], ["twitter", "reddit"])
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_SOURCE_CODEPOINTS = 32768
MAX_RETAINED_SOURCE_BYTES = 1024 * 1024
MAX_SELECTORS = 100


def _sha(value):
    if type(value) is not str or not HEX.fullmatch(value):
        raise BundleError()


def _validate_receipt(receipt, operation_id, platforms):
    _fields(receipt, "simulation_id artifact_sha256 files")
    if receipt["simulation_id"] != "sim_" + UUID(operation_id).hex:
        raise BundleError()
    # Exact preparation publication order. These are labels, never paths.
    names = ["state.json", "simulation_config.json", "source_grounding.json"]
    if "twitter" in platforms:
        names.append("twitter_profiles.csv")
    if "reddit" in platforms:
        names.append("reddit_profiles.json")
    files = receipt["files"]
    if type(files) is not list or len(files) != len(names):
        raise BundleError()
    for item, name in zip(files, names):
        _fields(item, "name sha256 size")
        if item["name"] != name:
            raise BundleError()
        _int(item["size"], 1, MAX_FILE_BYTES)
        _sha(item["sha256"])
    # Receipt keys and values are ASCII, so both existing canonical encoders
    # produce the same manifest bytes.
    _digest(receipt["artifact_sha256"], canonical({"schema_version": 1, "files": files}))


def _validate_sources(sources, *, source_context=None):
    selected = source_context is not None
    if selected:
        _fields(source_context, "schema_version kind")
        if (type(source_context["schema_version"]) is not int or source_context["schema_version"] != 1
                or source_context["kind"] != "selected_passages"):
            raise BundleError()
    if type(sources) is not list or not 1 <= len(sources) <= MAX_SELECTORS:
        raise BundleError()
    source_ids, evidence_ids = set(), set()
    codepoints = 0
    for source in sources:
        _fields(source, "source_revision text_sha256 byte_length codepoint_length passages")
        revision = _uuid(source["source_revision"])
        if revision in source_ids:
            raise BundleError()
        source_ids.add(revision)
        length = source["codepoint_length"]
        _int(length, 1, MAX_RETAINED_SOURCE_BYTES if selected else MAX_SOURCE_CODEPOINTS)
        byte_limit = min(4 * length, MAX_RETAINED_SOURCE_BYTES) if selected else 4 * length
        _int(source["byte_length"], length, byte_limit)
        _sha(source["text_sha256"])
        if not selected:
            codepoints += length
        passages = source["passages"]
        if codepoints > MAX_SOURCE_CODEPOINTS or type(passages) is not list or not 1 <= len(passages) <= MAX_SELECTORS:
            raise BundleError()
        for passage in passages:
            _fields(passage, "evidence_id start end page excerpt_sha256")
            evidence_id = _uuid(passage["evidence_id"])
            if evidence_id in evidence_ids or len(evidence_ids) >= MAX_SELECTORS:
                raise BundleError()
            evidence_ids.add(evidence_id)
            _int(passage["start"], 0, length - 1)
            _int(passage["end"], passage["start"] + 1, length)
            if selected:
                codepoints += passage["end"] - passage["start"]
                if codepoints > MAX_SOURCE_CODEPOINTS:
                    raise BundleError()
            if passage["page"] is not None:
                _int(passage["page"], 1, 2_147_483_647)
            _sha(passage["excerpt_sha256"])
    return len(evidence_ids)


def _inspect_ready_bundle(raw, expected_sha256):
    value = decode(raw)
    _fields(value, "schema_version kind payload payload_sha256")
    version = value["schema_version"]
    if type(version) is not int or version not in (SCHEMA_VERSION, SELECTED_SCHEMA_VERSION) or value["kind"] != KIND:
        raise BundleError()
    if expected_sha256 is not None:
        _digest(expected_sha256, raw)
    payload = value["payload"]
    selected = version == SELECTED_SCHEMA_VERSION
    _fields(payload, "scope project preparation sources receipt" + (" source_context" if selected else ""))
    if selected and payload["source_context"] is None:
        raise BundleError()
    if payload["scope"] != SCOPE:
        raise BundleError()
    project = payload["project"]
    _fields(project, "workspace_id project_id revision graph_id display_graph_id project_sha256")
    for key in ("workspace_id", "project_id", "graph_id"):
        _uuid(project[key])
    display_id(project["display_graph_id"])
    _int(project["revision"], 1, 2_147_483_647)
    _sha(project["project_sha256"])
    preparation = payload["preparation"]
    _fields(preparation, "operation_id plan_sha256 projection_sha256 state platforms seed max_rounds")
    operation = _uuid(preparation["operation_id"])
    _sha(preparation["plan_sha256"])
    _sha(preparation["projection_sha256"])
    if preparation["state"] != "ready" or preparation["platforms"] not in PLATFORMS:
        raise BundleError()
    _int(preparation["seed"], 0, 4_294_967_295)
    _int(preparation["max_rounds"], 1, 24)
    passage_count = _validate_sources(payload["sources"], source_context=payload.get("source_context"))
    receipt = payload["receipt"]
    _validate_receipt(receipt, operation, preparation["platforms"])
    _digest(value["payload_sha256"], canonical(payload))
    return {"kind": KIND, "schema_version": version, "scope": SCOPE,
            "project_id": project["project_id"], "project_revision": project["revision"],
            "operation_id": operation, "source_count": len(payload["sources"]),
            "passage_count": passage_count, "file_count": len(receipt["files"]),
            "preparation_artifact_sha256": receipt["artifact_sha256"],
            "payload_sha256": value["payload_sha256"],
            "artifact_sha256": hashlib.sha256(raw).hexdigest(), "artifact_byte_length": len(raw),
            "artifact_file_bytes_included": False, "publisher_authenticated": False}


def inspect_ready_bundle(raw, expected_sha256=None):
    """Validate locally with no store, artifact directory, or execution access."""
    try:
        return _inspect_ready_bundle(raw, expected_sha256)
    except (InvalidProject, ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
        raise BundleError() from None


def _assert_project(project, principal, project_id, revision):
    if (project.principal != principal or str(project.project_id) != project_id
            or project.revision != revision):
        raise BundleError("bundle_denied")


def _current_binding(bindings, principal, graph, scope):
    binding = bindings.resolve(principal, graph)
    if (binding.principal != principal or binding.display_graph_id != graph
            or binding.scope.model_dump(mode="json") != scope):
        raise BundleError("bundle_denied")
    return binding


def _source_selector(project_id, snapshot, retained):
    passages = [
        {"evidence_id": str(p.evidence_id), "start": p.start, "end": p.end, "page": p.page,
         "excerpt": p.excerpt, "excerpt_sha256": p.excerpt_sha256}
        for p in retained.passages
    ]
    if (str(retained.project_id) != project_id
            or any(str(p.project_id) != project_id or p.source_revision != retained.source_revision
                   for p in retained.passages)
            or snapshot != {"source_revision": str(retained.source_revision),
                            "source_name": retained.name, "source_sha256": retained.text_sha256,
                            "text": retained.text, "passages": passages}):
        raise BundleError("bundle_denied")
    return {"source_revision": str(retained.source_revision), "text_sha256": retained.text_sha256,
            "byte_length": retained.byte_length, "codepoint_length": retained.codepoint_length,
            "passages": [{key: value for key, value in passage.items() if key != "excerpt"}
                         for passage in passages]}


def _selected_source_selector(project_id, snapshot, retained):
    metadata = {"source_revision": str(retained.source_revision), "source_name": retained.name,
                "source_sha256": retained.text_sha256, "byte_length": retained.byte_length,
                "codepoint_length": retained.codepoint_length}
    if (str(retained.project_id) != project_id
            or any(snapshot[key] != value for key, value in metadata.items())):
        raise BundleError("bundle_denied")
    by_id = {str(passage.evidence_id): passage for passage in retained.passages}
    if len(by_id) != len(retained.passages):
        raise BundleError("bundle_denied")
    selectors = []
    for passage in snapshot["passages"]:
        saved = by_id.get(passage["evidence_id"])
        if (saved is None or str(saved.project_id) != project_id or saved.source_revision != retained.source_revision
                or passage != {"evidence_id": str(saved.evidence_id), "start": saved.start, "end": saved.end,
                                "page": saved.page, "excerpt": saved.excerpt, "excerpt_sha256": saved.excerpt_sha256}
                or retained.text[saved.start:saved.end] != saved.excerpt):
            raise BundleError("bundle_denied")
        selectors.append({key: value for key, value in passage.items() if key != "excerpt"})
    return {"source_revision": metadata["source_revision"], "text_sha256": metadata["source_sha256"],
            "byte_length": metadata["byte_length"], "codepoint_length": metadata["codepoint_length"],
            "passages": selectors}


def _ready_export_inputs(preparations, projects, sources, bindings, *, principal, project_id,
                         revision, operation_id, plan_sha256, artifact_sha256):
    principal = principal_id(principal)
    project_id, operation_id = _uuid(project_id), _uuid(operation_id)
    _int(revision, 1, 2_147_483_647)
    _sha(plan_sha256)
    _sha(artifact_sha256)
    project = projects.get(principal, project_id)
    _assert_project(project, principal, project_id, revision)
    row = preparations.get(principal, operation_id, plan_sha256)
    if (row.principal != principal or str(row.project_id) != project_id or row.project_revision != revision
            or str(row.operation_id) != operation_id or row.plan_sha256 != plan_sha256
            or row.state != "ready" or row.stage != "ready" or row.completed != 100
            or row.model_calls_started is not True or row.receipt is None
            or row.receipt.get("artifact_sha256") != artifact_sha256):
        raise BundleError("bundle_denied")
    public = row.frozen["public"]
    scope = public["scope"]
    if (type(public["schema_version"]) is not int or public["schema_version"] != 2
            or scope["layer"] != "source" or scope["run_id"] is not None or scope["branch_id"] is not None
            or scope["project_id"] != project_id or scope["workspace_id"] != str(project.workspace_id)):
        raise BundleError("bundle_denied")
    graph = display_id(row.display_graph_id)
    binding = _current_binding(bindings, principal, graph, scope)
    options = public["options"]
    platforms = options["platforms"]
    if platforms not in PLATFORMS:
        raise BundleError("bundle_denied")
    _validate_receipt(row.receipt, operation_id, platforms)

    # PreparationStore.get validates the V2 frozen plan and snapshots. Use the
    # bounded owned batch reader to compare each snapshot with immutable storage.
    frozen = row.frozen["sources"]
    source_context = None
    selector = _source_selector
    if "source_context" in options:
        selection = options["source_context"]
        try:
            validate_selected_snapshots(frozen, selection)
        except (ValueError, TypeError, KeyError, UnicodeError):
            raise BundleError("bundle_denied") from None
        source_context = {"schema_version": selection["schema_version"], "kind": selection["kind"]}
        selector = _selected_source_selector
    selected = []

    def validate_record(index, record):
        selected.append(selector(project_id, frozen[index], record))

    sources.get_sources(principal, project_id, [item["source_revision"] for item in frozen],
                        validate_record=validate_record)
    if len(selected) != len(frozen):
        raise BundleError("bundle_denied")

    payload = {"scope": SCOPE, "project": {
        "workspace_id": str(project.workspace_id), "project_id": project_id, "revision": revision,
        "graph_id": scope["graph_id"], "display_graph_id": graph, "project_sha256": project.digest},
        "preparation": {"operation_id": operation_id, "plan_sha256": plan_sha256,
                        "projection_sha256": public["projection_sha256"], "state": row.state,
                        "platforms": platforms, "seed": options["seed"], "max_rounds": options["max_rounds"]},
        "sources": selected, "receipt": row.receipt}
    if source_context is not None:
        payload["source_context"] = source_context
    return payload, (project, row, binding)


def _recheck_ready_export(preparations, projects, bindings, payload, authority):
    project, row, binding = authority
    principal = project.principal
    operation = payload["preparation"]
    if (preparations.get(principal, operation["operation_id"], operation["plan_sha256"]) != row
            or projects.get(principal, payload["project"]["project_id"]) != project
            or _current_binding(bindings, principal, payload["project"]["display_graph_id"],
                                row.frozen["public"]["scope"]) != binding):
        raise BundleError("bundle_denied")


def export_ready_bundle(preparations, projects, sources, bindings, *, principal, project_id,
                        revision, operation_id, plan_sha256, artifact_sha256):
    """Read a persisted owned READY receipt with exact frozen source evidence.

    The caller is the trusted local operator, as with retained-source export.
    Store readers enforce principal ownership. No preparation file is opened.
    """
    payload, authority = _ready_export_inputs(
        preparations, projects, sources, bindings, principal=principal, project_id=project_id,
        revision=revision, operation_id=operation_id, plan_sha256=plan_sha256, artifact_sha256=artifact_sha256,
    )
    _recheck_ready_export(preparations, projects, bindings, payload, authority)
    version = SELECTED_SCHEMA_VERSION if "source_context" in payload else SCHEMA_VERSION
    raw = canonical({"kind": KIND, "schema_version": version, "payload": payload,
                     "payload_sha256": hashlib.sha256(canonical(payload)).hexdigest()})
    inspect_ready_bundle(raw)
    return raw
