"""Protected whole-document and selected operator restore over disposable PostgreSQL and Neo4j."""

import asyncio
from datetime import datetime
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory, TemporaryFile
from threading import Thread
from time import monotonic, sleep
from uuid import uuid4

from neo4j import GraphDatabase
from psycopg.conninfo import conninfo_to_dict
import pytest

from nexaweave_execution.budget import BudgetLedger, migrate as migrate_budget
from nexaweave_execution.native_owned_binding import _regular_bound_file
from nexaweave_execution.preparation_store import migrate as migrate_preparations
from nexaweave_knowledge.bindings import ScopeBindingStore
from nexaweave_knowledge.contracts import KnowledgeScope, Layer
from nexaweave_storage import ProjectStore, SourceStore
from nexaweave_storage.portable_ready_graph_rehydration import verify_ready_graph_reconstruction
from nexaweave_storage.research_bundle import canonical, decode, export_bundle
from nexaweave_storage.research_import import remap_id
from test_evidence_research_integration import factory, retained_graph
from test_portable_ready_bundle import ready, sha, uid
from test_portable_ready_connected import _settings
from test_portable_ready_episode_export import _owned_episode_export
from test_research_import_postgres import OWNER, target as make_target

pytestmark = [pytest.mark.postgres, pytest.mark.neo4j]


async def _operator_inputs(origin, connect, target):
    project = origin.project
    retained = export_bundle(ProjectStore(connect), SourceStore(connect), project.principal,
                             str(project.project_id), project.revision, [str(origin.revision)], schema_version=2)
    reconstruction = await origin.export()
    graph = dict(origin.inputs, reconstruction=reconstruction, reconstruction_sha256=sha(reconstruction))
    assert verify_ready_graph_reconstruction(reconstruction, sha(reconstruction), **origin.inputs)["episodes"][0]["uuid"] == origin.episode
    return _pin_operation(dict(target, retained=retained, retained_sha256=sha(retained), **graph))


def _pin_operation(arguments):
    from app.services.portable_ready_restore import portable_ready_restore_operation_id

    identity = {key: value for key, value in arguments.items() if key.endswith("_sha256")}
    identity.update({key: arguments[key] for key in (
        "principal", "display_graph_id", "target_scope", "expected_revision",
    )})
    return dict(arguments, operation_id=portable_ready_restore_operation_id(**identity))


def _artifacts(directory, receipt):
    assert {path.name for path in directory.iterdir()} == {pin["name"] for pin in receipt["files"]}
    blobs, manifest = {}, []
    for pin in receipt["files"]:
        raw = _regular_bound_file(directory, pin["name"], pin["size"])
        blobs[pin["name"]] = raw
        manifest.append(dict(name=pin["name"], size=len(raw), sha256=sha(raw)))
    assert manifest == receipt["files"]
    assert sha(canonical(dict(schema_version=1, files=manifest))) == receipt["artifact_sha256"]
    return blobs


@pytest.mark.asyncio
async def test_connected_protected_portable_ready_operator_restore(retained_graph, ready, tmp_path, monkeypatch):
    from app.services import portable_ready_restore as operator
    from app.services.durable_preparation_host import DurablePreparationHost
    from app.services.knowledge_preparation_facade import KnowledgePreparationFacade
    from app.services.knowledge_read_facade import KnowledgeReadFacade
    from app.services.portable_ready_target_mapping import target_graph_uuid
    from app.services.preparation_client import PreparationError

    connect, writer = retained_graph["factory"], retained_graph["writer"]
    project, _, current = make_target(connect)
    with connect() as conn:
        migrate_budget(conn)
        migrate_preparations(conn, restored_ready_reconstruction=True)
    scope = KnowledgeScope(workspace_id=current.workspace_id, project_id=project, graph_id=uuid4(), layer=Layer.source)
    scope_wire = scope.model_dump(mode="json")
    display = "ready_" + scope.graph_id.hex
    ScopeBindingStore(connect).bind(OWNER, display, scope)
    settings = _settings(monkeypatch, scope, display)
    target = dict(principal=OWNER, display_graph_id=display, target_scope=scope_wire, expected_revision=current.revision)
    budget, account = BudgetLedger(connect), uuid4()
    balance = budget.create_account(OWNER, project, account, 4)
    root = tmp_path / "target-artifacts"
    root.mkdir()
    provider = dict(model_name="target-model", base_url="https://target.invalid/v1")

    def forbidden(*args, **kwargs):
        pytest.fail("cold operator restoration reached provider dispatch or scheduling")

    def new_host():
        return DurablePreparationHost(
            settings=settings, connection_factory=connect, read_facade=KnowledgeReadFacade(settings),
            artifact_root=root, account_id=account, ceiling_microusd=1, authorize=lambda: False,
            chat_client_factory=forbidden, scheduler=forbidden, **provider,
        )

    def persisted():
        with connect() as conn:
            claim = conn.execute(
                "SELECT operation_id,graph_id,project_revision,retained_sha256,material_sha256,"
                "reconstruction_sha256,identity_sha256 FROM mf_preparation.restored_ready_reconstruction_claims "
                "WHERE project_id=%s", (project,),
            ).fetchall()
            retention = conn.execute(
                "SELECT artifact_sha256,imported_at,provenance_sha256 FROM mf_app.research_imports "
                "WHERE target_project_id=%s", (project,),
            ).fetchall()
            sources = conn.execute(
                "SELECT source_revision,text_sha256 FROM mf_app.source_revisions WHERE project_id=%s", (project,),
            ).fetchall()
            plans = conn.execute(
                "SELECT operation_id,plan_sha256 FROM mf_preparation.plans WHERE project_id=%s", (project,),
            ).fetchall()
            return claim, retention, sources, plans

    async def graph_counts():
        rows, _, _ = await writer.execute_query(
            "OPTIONAL MATCH (n {group_id:$group}) WITH count(n) AS nodes "
            "OPTIONAL MATCH (a {group_id:$group})-[r]->(b {group_id:$group}) "
            "RETURN nodes,count(r) AS edges",
            parameters_={"group": scope.group_id},
        )
        counts, = rows
        return counts["nodes"], counts["edges"]

    try:
        with GraphDatabase.driver("bolt://127.0.0.1:17687",
                                  auth=("neo4j", os.environ["KNOWLEDGE_TEST_PASSWORD"]),
                                  connection_timeout=3, connection_acquisition_timeout=3) as driver:
            async def restore(host, arguments):
                return await asyncio.to_thread(operator.restore_portable_ready, host, graph_driver=driver, **arguments)

            assert persisted() == ([], [], [], []) and await graph_counts() == (0, 0)
            async with _owned_episode_export(retained_graph, ready, tmp_path / "incompatible",
                                             persist_ready=True) as origin:
                incompatible = await _operator_inputs(origin, connect, target)
                with pytest.raises(PreparationError, match="^conflict$"):
                    await restore(new_host(), incompatible)
            assert persisted() == ([], [], [], []) and await graph_counts() == (0, 0)
            assert list(root.iterdir()) == []

            origin_attributes = {"role": "retained actor"}
            async with _owned_episode_export(retained_graph, ready, tmp_path / "origin",
                                             attributes=origin_attributes, persist_ready=True) as origin:
                arguments = await _operator_inputs(origin, connect, target)
                operation = arguments["operation_id"]
                interrupted_writes = []

                def interrupt(*args, **kwargs):
                    interrupted_writes.append(kwargs["operation_id"])
                    raise PreparationError("preparation_unavailable")

                with monkeypatch.context() as scoped:
                    scoped.setattr(operator, "write_target_ready_graph", interrupt)
                    with pytest.raises(PreparationError, match="^preparation_unavailable$"):
                        await restore(new_host(), arguments)
                assert interrupted_writes == [operation]
                partial = persisted()
                (claim,), (retention,), (source,), plans = partial
                assert claim[:6] == (
                    operation, scope.graph_id, current.revision, arguments["retained_sha256"],
                    arguments["material_sha256"], arguments["reconstruction_sha256"],
                )
                pins = {key: value for key, value in arguments.items() if key.endswith("_sha256")}
                assert claim[6] == sha(canonical(dict(
                    principal=OWNER, display_graph_id=display, scope=scope_wire,
                    expected_revision=current.revision, **pins,
                )))
                assert retention[0] == arguments["retained_sha256"] and source[1] == origin.source["source_sha256"]
                assert plans == [] and await graph_counts() == (0, 0) and list(root.iterdir()) == []

                changed_document = decode(arguments["reconstruction"])
                changed_document["payload"]["edge_clocks"][0]["valid_at"] = "2026-01-02T04:05:07.654321+00:00"
                changed_document["payload_sha256"] = sha(canonical(changed_document["payload"]))
                changed_reconstruction = canonical(changed_document)
                changed_pin = sha(changed_reconstruction)
                verify_ready_graph_reconstruction(changed_reconstruction, changed_pin, **origin.inputs)
                changed = _pin_operation(dict(arguments, reconstruction=changed_reconstruction,
                                              reconstruction_sha256=changed_pin))
                assert changed["operation_id"] != operation
                rejected_host = new_host()
                claim_method = rejected_host.store.claim_restored_ready_reconstruction
                refused = []

                def observe_claim(conn, **claim_inputs):
                    refused.append(claim_inputs["operation_id"])
                    return claim_method(conn, **claim_inputs)

                with monkeypatch.context() as scoped:
                    scoped.setattr(rejected_host.store, "claim_restored_ready_reconstruction", observe_claim)
                    with pytest.raises(PreparationError, match="^conflict$"):
                        await restore(rejected_host, changed)
                assert refused == [changed["operation_id"]]
                assert persisted() == partial and await graph_counts() == (0, 0)

                restored = await restore(new_host(), arguments)
                assert (restored.principal, restored.project_id, restored.project_revision, restored.operation_id) == (
                    OWNER, project, current.revision, operation,
                )
                assert restored.state == restored.stage == "ready" and restored.completed == 100
                assert restored.attempt_id is restored.budget_attempt_id is None and restored.model_calls_started is False
                simulation = "sim_" + operation.hex
                destination = root / simulation
                before = destination.stat()
                assert list(root.iterdir()) == [destination] and restored.receipt["simulation_id"] == simulation
                blobs = _artifacts(destination, restored.receipt)
                config = decode(blobs["simulation_config.json"])
                assert (config["project_id"], config["graph_id"], config["simulation_id"]) == (str(project), display, simulation)
                assert (config["llm_model"], config["llm_base_url"]) == (provider["model_name"], provider["base_url"])

                def mapped(kind, uid):
                    return target_graph_uuid(kind, uid, target_graph_id=scope.graph_id, proof_sha256=arguments["proof_sha256"])

                entity, neighbor, episode, edge = (
                    mapped("node", uid(7)), mapped("node", uid(9)), mapped("episode", origin.episode), mapped("edge", uid(10)),
                )
                expected_source = str(remap_id(project, "source", arguments["retained_sha256"], origin.revision))
                expected_evidence = [str(remap_id(project, "passage", arguments["retained_sha256"], evidence))
                                     for evidence in origin.evidence]
                assert restored.frozen["sources"][0]["source_revision"] == expected_source
                assert str(source[0]) == expected_source
                grounding = decode(blobs["source_grounding.json"])[entity]
                assert grounding["attributes"] == origin_attributes and grounding["episode_ids"] == [episode]
                assert grounding["evidence_ids"] == expected_evidence
                assert grounding["facts"] == [dict(edge_uuid=edge, fact="Direct support",
                                                    episode_ids=[episode], evidence_ids=expected_evidence)]
                assert await graph_counts() == (4, 3)

                reopened = new_host()
                graph = await asyncio.to_thread(reopened.reader.graph_data, display)
                assert {node["uuid"] for node in graph["nodes"]} == {entity, neighbor}
                directed, = graph["edges"]
                assert (directed["uuid"], directed["source_node_uuid"], directed["target_node_uuid"]) == (edge, neighbor, entity)
                assert directed["episodes"] == [episode] and directed["evidence_ids"] == expected_evidence
                assert datetime.fromisoformat(directed["created_at"]) == datetime.fromisoformat(origin.saved_at)
                assert datetime.fromisoformat(directed["valid_at"]) == datetime.fromisoformat(origin.valid_at)
                rows, _, _ = await writer.execute_query(
                    "MATCH (e:Episodic {uuid:$uuid,group_id:$group}), (m:MiroFishIngest {uuid:$uuid,group_id:$group}) "
                    "RETURN e.content AS content, e.created_at AS created_at, e.valid_at AS valid_at, "
                    "m.evidence_ids AS evidence_ids",
                    parameters_=dict(uuid=episode, group=scope.group_id),
                )
                actual, = rows
                assert actual["content"] == origin.source["text"] and actual["evidence_ids"] == expected_evidence
                assert actual["created_at"].to_native() == datetime.fromisoformat(origin.saved_at)
                assert actual["valid_at"].to_native() == datetime.fromisoformat(origin.valid_at)

                status = await asyncio.to_thread(
                    KnowledgePreparationFacade(settings, host=reopened).execute, "status", display,
                    dict(schema_version=1, operation_id=str(operation), plan_sha256=restored.plan_sha256),
                )
                assert status["state"] == "ready" and status["receipt"] == restored.receipt
                assert status["project_revision"] == current.revision
                assert status["model_calls_started"] is status["simulation_executed"] is False
                assert status["authorization"]["model_calls_enabled"] is False
                with connect() as conn:
                    authority, authority_pin = conn.execute(
                        "SELECT provenance,provenance_sha256 FROM mf_preparation.restored_ready WHERE operation_id=%s",
                        (operation,),
                    ).fetchone()
                    assert conn.execute(
                        "SELECT count(*) FROM mf_execution.reservations WHERE account_id=%s OR operation_id=%s",
                        (account, operation),
                    ).fetchone() == (0,)
                assert authority["schema_version"] == 2 and authority["reconstruction_sha256"] == claim[5]
                assert authority["retained_import_provenance_sha256"] == retention[2]
                assert authority["projection"]["target_artifact_sha256"] == restored.receipt["artifact_sha256"]
                assert authority_pin == sha(canonical(authority))
                assert reopened.store.restored_ready_origin(restored, scope_wire) == {
                    "kind": "portable_restore", "provenance_sha256": authority_pin,
                }

                replay = await restore(reopened, arguments)
                assert replay == restored and os.path.samestat(before, destination.stat())
                assert _artifacts(destination, replay.receipt) == blobs
                assert await asyncio.to_thread(reopened.reader.graph_data, display) == graph
                assert await graph_counts() == (4, 3)
                assert persisted() == (partial[0], partial[1], partial[2], [(operation, restored.plan_sha256)])
                assert budget.status(OWNER, account) == balance
    finally:
        await writer.execute_query("MATCH (n {group_id:$group}) DETACH DELETE n", parameters_={"group": scope.group_id})


_OPERATOR_ENV = {
    "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "OS", "SYSTEMDRIVE", "LANG", "LC_ALL", "TZ",
    "HOME", "USERPROFILE", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "TMPDIR", "TMP", "TEMP",
    "PYTHON_DOTENV_DISABLED",
}
_READ_STORE_ENV = (
    "KNOWLEDGE_PG_HOST", "KNOWLEDGE_PG_PORT", "KNOWLEDGE_PG_DATABASE", "KNOWLEDGE_PG_USER",
    "KNOWLEDGE_PG_PASSWORD", "KNOWLEDGE_NEO4J_URI", "KNOWLEDGE_NEO4J_USER", "KNOWLEDGE_NEO4J_PASSWORD",
)
_INSTALLED_CATALOGS = [
    "mf_app", "mf_knowledge", "mf_execution", "mf_preparation",
    "mf_native_execution", "mf_native_launch", "mf_actor", "mf_activity", "mf_report", "mf_followup",
]


def _installed_restore_python():
    supplied = os.getenv("NEXAWEAVE_TEST_INSTALLED_RESTORE_PYTHON")
    if not supplied:
        pytest.fail("Main must supply a separate installed backend interpreter for restore", pytrace=False)
    python = Path(supplied)
    prefix = python.parent.parent
    reader = os.getenv("KNOWLEDGE_PYTHON")
    backend_module = Path("app/services/portable_ready_restore_cli.py")
    sites = [prefix / "Lib" / "site-packages", *prefix.glob("lib/python*/site-packages")]
    if (not python.is_absolute() or not python.is_file() or python.parent.name.casefold() not in {"bin", "scripts"}
            or not (prefix / "pyvenv.cfg").is_file() or not reader
            or prefix.resolve() == Path(reader).parent.parent.resolve()
            or not any((site / backend_module).is_file() and not (site / backend_module).is_symlink()
                       and (site / backend_module).resolve().is_relative_to(prefix.resolve()) for site in sites)):
        pytest.fail("A separate qualified backend installation with the operator CLI is required", pytrace=False)
    return python


def _installed_operator(python, parent, module, *args, environment, request=None, expected_rc=0,
                        program=None, on_parked=None):
    from app.utils.owned_process import OwnedProcess
    from tools.run_unit_tests import _unit_environment

    limit = 4096
    payload = b"" if request is None else canonical(request)
    assert len(payload) <= 32768
    directory = TemporaryDirectory(prefix="op-", dir=parent)
    owner = OwnedProcess()
    owner.bind_private_directory(directory)
    threads = []
    output = [None, None]

    def capture(index, stream):
        try:
            output[index] = stream.read(limit + 1)
        except (OSError, ValueError):
            output[index] = None

    try:
        cwd = Path(directory.name)
        env = {key: value for key, value in _unit_environment(cwd).items() if key in _OPERATOR_ENV}
        env.update(environment, GRAPHITI_TELEMETRY_ENABLED="false")
        with TemporaryFile(dir=cwd) as stdin:
            stdin.write(payload)
            stdin.seek(0)
            try:
                command = ["-m", module, *args] if program is None else ["-c", program]
                process = owner.start(
                    subprocess.Popen, [str(python), "-I", "-B", *command],
                    cwd=cwd, env=env, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    shell=False, close_fds=True,
                )
                for index, stream in enumerate((process.stdout, process.stderr)):
                    reader = Thread(target=capture, args=(index, stream), daemon=True)
                    threads.append(reader)
                    reader.start()
                if on_parked is None:
                    code = process.wait(timeout=45)
                else:
                    deadline = monotonic() + 35
                    while not (cwd / "before-target-graph").is_file():
                        assert process.poll() is None, "installed restore exited before the graph boundary"
                        assert monotonic() < deadline, "installed restore never reached the graph boundary"
                        sleep(0.025)
                    assert process.poll() is None
                    parked_state = on_parked()
                    assert process.poll() is None
                    process.kill()
                    code = process.wait(timeout=5)
            finally:
                owner.stop(threads)
    finally:
        owner.cleanup_private_directory(directory)
    assert owner.closed and process.poll() == code
    assert os.name != "nt" or owner.tree_empty
    assert process.stdout.closed and process.stderr.closed and not Path(directory.name).exists()
    stdout, stderr = output
    if on_parked is not None:
        assert code != 0 and stdout == stderr == b""
        assert all(not thread.is_alive() for thread in threads)
        return parked_state
    if not isinstance(stdout, bytes) or not 0 < len(stdout) <= limit or stderr != b"":
        pytest.fail(f"{module} emitted unexpected output (exit {code})", pytrace=False)
    value = decode(stdout)
    ending = os.linesep.encode("ascii") if module == "nexaweave_execution.operator_bootstrap" and program is None else b"\n"
    assert type(value) is dict and canonical(value) + ending == stdout
    if code != expected_rc:
        from app.services.portable_ready_restore_cli import _ERRORS

        category = value.get("error")
        if type(category) is not str or category not in _ERRORS:
            category = "unexpected_response"
        pytest.fail(f"{module} exited with {code} ({category})", pytrace=False)
    return value


_INSTALLED_RESTORE_PARK = r"""
from pathlib import Path
import sys
from sysconfig import get_path
from threading import Event

from app.services import portable_ready_restore, portable_ready_restore_cli

site = Path(get_path("purelib")).resolve(strict=True)
assert sys.flags.isolated and site.is_relative_to(Path(sys.prefix).resolve(strict=True))
for module in (portable_ready_restore, portable_ready_restore_cli):
    installed = site / "app" / "services" / (module.__name__.rsplit(".", 1)[1] + ".py")
    assert Path(module.__file__).resolve(strict=True) == installed


def park_before_graph(*args, **kwargs):
    with Path("before-target-graph").open("xb"):
        pass
    Event().wait()
    raise AssertionError("parked restore resumed")


portable_ready_restore.write_target_ready_graph = park_before_graph
raise SystemExit(portable_ready_restore_cli.main())
"""


_INSTALLED_READY_HTTP = r"""
import hashlib
from http.client import HTTPConnection
import os
from pathlib import Path
import sys
from sysconfig import get_path
from threading import Thread
from uuid import uuid4

from werkzeug.serving import WSGIRequestHandler, make_server

from app import create_app
from app.services.durable_preparation_host import DurablePreparationHost
from app.services.knowledge_preparation_facade import KnowledgePreparationFacade
from app.services.knowledge_read_facade import KnowledgeReadFacade, ReadHostSettings
from app.services.portable_ready_restore_cli import _local_store
from app.services.preparation_client import RESULT_BYTES
from nexaweave_storage.research_bundle import canonical, decode

site = Path(get_path("purelib")).resolve(strict=True)
assert sys.flags.isolated and site.is_relative_to(Path(sys.prefix).resolve(strict=True))
for module, installed_path in (
    ("app", "app/__init__.py"),
    ("app.services.portable_ready_restore_cli", "app/services/portable_ready_restore_cli.py"),
    ("nexaweave_storage.research_bundle", "nexaweave_storage/research_bundle.py"),
):
    assert Path(sys.modules[module].__file__).resolve(strict=True) == site / installed_path
request = decode(sys.stdin.buffer.read(32769))
assert set(request) == {"reference", "stale"} and type(request["stale"]) is bool
reference = request["reference"]
settings = ReadHostSettings.from_config({})
reader = KnowledgeReadFacade(settings)
host = DurablePreparationHost(
    settings=settings, connection_factory=_local_store(settings), read_facade=reader,
    artifact_root=Path(os.environ["KNOWLEDGE_PREPARATION_ARTIFACT_ROOT"]),
    model_name=os.environ["KNOWLEDGE_PREPARATION_MODEL"],
    base_url=os.environ["KNOWLEDGE_PREPARATION_BASE_URL"],
)
app = create_app(read_facade=reader, preparation_facade=KnowledgePreparationFacade(settings, host=host))


class QuietHandler(WSGIRequestHandler):
    def log_request(self, *args, **kwargs):
        pass


server = make_server("127.0.0.1", 0, app, request_handler=QuietHandler)
listener = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
listener.start()
prefix = f"/api/preparation/{settings.display_graph_id}/"
auth = {"Authorization": "Bearer " + settings.token}


def post(method, payload=reference, headers=auth):
    connection = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    try:
        connection.request("POST", prefix + method, body=canonical(payload),
                           headers={"Content-Type": "application/json", **headers})
        response = connection.getresponse()
        raw = response.read(RESULT_BYTES + 1)
        assert len(raw) <= RESULT_BYTES and response.getheader("Cache-Control") == "no-store"
        return response.status, decode(raw)
    finally:
        connection.close()


def refuse(method, status, code, **kwargs):
    assert post(method, **kwargs) == (status, {"success": False, "error": {"code": code}})


try:
    if request["stale"]:
        for method in ("status", "start"):
            refuse(method, 409, "conflict")
        result = {"stale_status": 409, "stale_start": 409}
    else:
        for method in ("status", "start"):
            refuse(method, 401, "unauthorized", headers={})
            refuse(method, 403, "origin_denied", headers={**auth, "Origin": "https://foreign.invalid"})
            refuse(method, 404, "not_found", payload=dict(reference, operation_id=str(uuid4())))
            refuse(method, 409, "conflict", payload=dict(reference, plan_sha256="0" * 64))
        status_code, status = post("status")
        assert status_code == 200 and status["success"] is True and post("start") == (200, status)
        result = {"ready_sha256": hashlib.sha256(canonical(status["data"])).hexdigest()}
finally:
    server.shutdown()
    server.server_close()
    listener.join(timeout=3)
assert not listener.is_alive() and server.socket.fileno() == -1
sys.stdout.buffer.write(canonical(result) + b"\n")
"""


def _target_restore_state(connect, project):
    with connect() as conn:
        return tuple(conn.execute(query, (project,)).fetchall() for query in (
            "SELECT operation_id,graph_id,project_revision,retained_sha256,material_sha256,"
            "reconstruction_sha256,identity_sha256 FROM mf_preparation.restored_ready_reconstruction_claims "
            "WHERE project_id=%s ORDER BY operation_id",
            "SELECT artifact_sha256,imported_at,provenance_sha256 FROM mf_app.research_imports "
            "WHERE target_project_id=%s ORDER BY artifact_sha256",
            "SELECT source_revision,text_sha256 FROM mf_app.source_revisions WHERE project_id=%s ORDER BY source_revision",
            "SELECT operation_id,plan_sha256,receipt FROM mf_preparation.plans WHERE project_id=%s ORDER BY operation_id",
            "SELECT operation_id,provenance,provenance_sha256 FROM mf_preparation.restored_ready "
            "WHERE project_id=%s ORDER BY operation_id",
        ))


@pytest.mark.asyncio
async def test_installed_protected_portable_ready_operator_restore(retained_graph, ready, tmp_path, monkeypatch):
    await _run_installed_ready_operator_restore(retained_graph, ready, tmp_path, monkeypatch, selected_windows=False)


@pytest.mark.asyncio
async def test_installed_selected_ready_operator_restore(retained_graph, ready, tmp_path, monkeypatch):
    await _run_installed_ready_operator_restore(retained_graph, ready, tmp_path, monkeypatch, selected_windows=True)


@pytest.mark.asyncio
async def test_installed_abrupt_portable_ready_operator_restore(retained_graph, ready, tmp_path, monkeypatch):
    await _run_installed_ready_operator_restore(
        retained_graph, ready, tmp_path, monkeypatch, selected_windows=False, abrupt=True,
    )


def _assert_installed_cli_source(python, tracked, module):
    prefix = python.parent.parent.resolve()
    sites = [prefix / "Lib" / "site-packages", *prefix.glob("lib/python*/site-packages")]
    installed, = (site / module for site in sites if (site / module).is_file())
    assert not installed.is_symlink() and installed.resolve().is_relative_to(prefix)
    assert installed.read_bytes() == tracked.read_bytes()


async def _installed_selected_exports(python, private, origin, origin_root, inputs, environment, dsn):
    ready = decode(origin.inputs["material"])["payload"]["ready"]["payload"]
    authorized = dict(
        principal=origin.project.principal, project_id=str(origin.project.project_id),
        revision=origin.project.revision, operation_id=ready["preparation"]["operation_id"],
        plan_sha256=ready["preparation"]["plan_sha256"], artifact_sha256=ready["receipt"]["artifact_sha256"],
    )
    env = dict(
        environment, NEXAWEAVE_APPSTORE_DSN=dsn, KNOWLEDGE_PRINCIPAL=authorized["principal"],
        KNOWLEDGE_DISPLAY_GRAPH_ID=ready["project"]["display_graph_id"],
        KNOWLEDGE_BOUND_SCOPE_JSON=origin.scope.model_dump_json(),
        KNOWLEDGE_PREPARATION_ARTIFACT_ROOT=str(origin_root),
    )

    async def export(name, operation, authority, **options):
        path = inputs / (name + ".json")
        response = await asyncio.to_thread(
            _installed_operator, python, private, "nexaweave_storage.research_bundle_cli", environment=env,
            request=dict(authority, operation=operation, output=str(path), **options),
        )
        assert set(response) == {"ok", "result"} and response["ok"] is True
        summary = response["result"]
        raw = _regular_bound_file(inputs, path.name, summary["artifact_byte_length"])
        assert (len(raw), sha(raw)) == (summary["artifact_byte_length"], summary["artifact_sha256"])
        return raw

    retained = await export("retained", "export", {key: authorized[key] for key in
                            ("principal", "project_id", "revision")},
                            schema_version=4, source_revisions=[str(origin.revision)])
    bundle = decode(retained)
    assert bundle["schema_version"] == 4
    retained_source, = bundle["payload"]["sources"]
    assert (retained_source["text"], retained_source["text_sha256"]) == (
        origin.source["text"], origin.source["source_sha256"],
    )
    assert bundle["payload"]["evidence_links"] == [
        dict(source_revision=str(origin.revision), evidence_id=passage["evidence_id"],
             text_sha256=origin.source["source_sha256"], excerpt_sha256=passage["excerpt_sha256"])
        for passage in origin.source["passages"]
    ]
    assert len(bundle["payload"]["evidence_links"]) > len(origin.evidence) == 2
    receipt = await export("ready", "export_ready", authorized)
    assert decode(receipt) == decode(origin.inputs["material"])["payload"]["ready"]
    artifacts = dict(retained=retained, retained_sha256=sha(retained))
    dependencies = {}
    for name, operation in (("material", "export_ready_material"), ("proof", "export_ready_graph_proof"),
                            ("attributes", "export_ready_graph_attributes"),
                            ("reconstruction", "export_ready_graph_reconstruction")):
        options = dict(artifact_root=str(origin_root)) if name == "material" else dependencies
        raw = await export(name, operation, authorized, **options)
        if name in origin.inputs:
            assert raw == origin.inputs[name]
        else:
            rebuilt = verify_ready_graph_reconstruction(raw, sha(raw), **origin.inputs)
            assert {row["uuid"] for row in rebuilt["episodes"]} == {row["episode"] for row in origin.completed}
        artifacts.update({name: raw, name + "_sha256": sha(raw)})
        dependencies.update({name: str(inputs / (name + ".json")), name + "_sha256": sha(raw)})
    return artifacts


async def _run_installed_ready_operator_restore(retained_graph, ready, tmp_path, monkeypatch, *,
                                                selected_windows, abrupt=False):
    from app.services.durable_preparation_host import DurablePreparationHost
    from app.services.knowledge_preparation_facade import KnowledgePreparationFacade
    from app.services.knowledge_read_facade import KnowledgeReadFacade
    from app.services.portable_ready_target_mapping import target_graph_uuid
    from nexaweave_knowledge.operations import Ledger

    python = _installed_restore_python()
    if selected_windows:
        reader_python = Path(os.environ["KNOWLEDGE_PYTHON"])
        checkout = Path(__file__).resolve().parents[3]
        backend_cli = Path("app/services/portable_ready_restore_cli.py")
        bundle_cli = Path("nexaweave_storage/research_bundle_cli.py")
        installed_source_root = Path(os.environ.get("NEXAWEAVE_TEST_INSTALLED_SOURCE_ROOT", checkout))
        _assert_installed_cli_source(python, installed_source_root / "backend" / backend_cli, backend_cli)
        _assert_installed_cli_source(reader_python, installed_source_root / "services/knowledge/src" / bundle_cli, bundle_cli)
    private = tmp_path.resolve()
    root = private / "target-artifacts"
    root.mkdir()
    connect, writer = retained_graph["factory"], retained_graph["writer"]
    dsn = os.environ["PROJECT_STORE_POSTGRES_TEST_DSN"]
    pg = conninfo_to_dict(dsn)
    bootstrap = await asyncio.to_thread(
        _installed_operator, python, private, "nexaweave_execution.operator_bootstrap",
        "migrate", "--database", pg["dbname"], "--owner-role", pg["user"], "--restored-ready-reconstruction",
        environment={"NEXAWEAVE_APPSTORE_DSN": dsn},
    )
    assert bootstrap == {"schema_version": 1, "status": "ready", "catalogs": _INSTALLED_CATALOGS}
    with connect() as conn:
        assert conn.execute(
            "SELECT version FROM mf_preparation.schema_migrations ORDER BY version"
        ).fetchall() == [(1,), (2,), (3,), (4,), (5,), (6,), (7,), (8,)]

    project, _, current = make_target(connect)
    scope = KnowledgeScope(workspace_id=current.workspace_id, project_id=project, graph_id=uuid4(), layer=Layer.source)
    scope_wire, display = scope.model_dump(mode="json"), "ready_" + scope.graph_id.hex
    ScopeBindingStore(connect).bind(OWNER, display, scope)
    settings = _settings(monkeypatch, scope, display)
    model, base_url = "installed-restore-fixture", "http://127.0.0.1:9/v1"
    environment = {key: settings.child_environment[key] for key in _READ_STORE_ENV}
    environment.update(
        KNOWLEDGE_PYTHON=str(settings.python), KNOWLEDGE_BOOTSTRAP_SCRIPT=str(settings.bootstrap),
        KNOWLEDGE_READ_TOKEN="0123456789abcdef" * 4, KNOWLEDGE_PRINCIPAL=OWNER,
        KNOWLEDGE_DISPLAY_GRAPH_ID=display, KNOWLEDGE_BOUND_SCOPE_JSON=scope.model_dump_json(),
        KNOWLEDGE_PREPARATION_ARTIFACT_ROOT=str(root), KNOWLEDGE_PREPARATION_MODEL=model,
        KNOWLEDGE_PREPARATION_BASE_URL=base_url,
    )

    restore_attempt = 0
    if abrupt:
        account = uuid4()
        budget = BudgetLedger(connect)
        budget.create_account(OWNER, project, account, 10)
        balance = budget.status(OWNER, account)

    def assert_no_budget_effect(operation):
        assert budget.status(OWNER, account) == balance
        with connect() as conn:
            assert conn.execute(
                "SELECT count(*) FROM mf_execution.reservations WHERE account_id=%s OR operation_id=%s",
                (account, operation),
            ).fetchone() == (0,)

    async def physical_graph():
        rows, _, _ = await writer.execute_query(
            "MATCH (node {group_id:$group}) OPTIONAL MATCH (node)-[edge]->() "
            "RETURN collect(DISTINCT elementId(node)) AS nodes, collect(elementId(edge)) AS edges",
            parameters_={"group": scope.group_id},
        )
        row, = rows
        return tuple(sorted(row["nodes"])), tuple(sorted(row["edges"]))

    async def command(request, *, offline=False, expected_rc=0):
        nonlocal restore_attempt
        env = dict(environment, KNOWLEDGE_PG_PORT="9", KNOWLEDGE_NEO4J_URI="bolt://127.0.0.1:9") if offline else environment
        if request["operation"] == "restore":
            restore_attempt += 1
        try:
            return await asyncio.to_thread(
                _installed_operator, python, private, "app.services.portable_ready_restore_cli",
                environment=env, request=request, expected_rc=expected_rc,
            )
        except pytest.fail.Exception:
            if request["operation"] == "restore":
                counts = tuple(map(len, _target_restore_state(connect, project)))
                rows, _, _ = await writer.execute_query(
                    "OPTIONAL MATCH (n {group_id:$group}) WITH count(n) AS nodes "
                    "OPTIONAL MATCH (a {group_id:$group})-[r]->(b {group_id:$group}) "
                    "RETURN nodes,count(r) AS edges",
                    parameters_={"group": scope.group_id},
                )
                row, = rows
                print(f"installed_restore_attempt={restore_attempt} store_counts={counts} "
                      f"graph_nodes={row['nodes']} graph_edges={row['edges']} "
                      f"artifact_entries={sum(1 for _ in root.iterdir())}")
            raise

    try:
        origin_dir = private / "origin"
        async with _owned_episode_export(retained_graph, ready, origin_dir,
                                         attributes={"role": "retained actor"}, persist_ready=True,
                                         selected_windows=selected_windows) as origin:
            target = dict(principal=OWNER, display_graph_id=display, target_scope=scope_wire,
                          expected_revision=current.revision)
            request = dict(operation="plan", principal=OWNER, display_graph_id=display,
                           target_project_id=str(project), expected_revision=current.revision)
            inputs = private / "inputs"
            inputs.mkdir()
            if selected_windows:
                exported = await _installed_selected_exports(
                    reader_python, private, origin, origin_dir / "owned", inputs, environment, dsn,
                )
                artifacts = _pin_operation(dict(target, **exported))
            else:
                artifacts = await _operator_inputs(origin, connect, target)
            for name in ("retained", "material", "proof", "attributes", "reconstruction"):
                path = inputs / (name + ".json")
                if not selected_windows:
                    path.write_bytes(artifacts[name])
                request[name] = str(path)
                request[name + "_sha256"] = artifacts[name + "_sha256"]
            operation = artifacts["operation_id"]
            empty = ([], [], [], [], [])
            assert _target_restore_state(connect, project) == empty and not list(root.iterdir())
            assert await command(request, offline=True) == {"ok": True, "result": {"operation_id": str(operation)}}
            assert _target_restore_state(connect, project) == empty and not list(root.iterdir())

            restore = dict(request, operation="restore", operation_id=str(operation))
            if selected_windows:
                changed = decode(artifacts["reconstruction"])
                changed["payload"]["episodes"][0]["selector"]["start"] += 1
                changed["payload_sha256"] = sha(canonical(changed["payload"]))
                raw = canonical(changed)
                path = inputs / "changed-selector.json"
                path.write_bytes(raw)
                pin = sha(raw)
                refused = _pin_operation(dict(artifacts, reconstruction_sha256=pin))
                assert refused["operation_id"] != operation
                rejection = await command(dict(restore, reconstruction=str(path), reconstruction_sha256=pin,
                                               operation_id=str(refused["operation_id"])), expected_rc=2)
                assert rejection["ok"] is False and rejection["error"] in {
                    "invalid_bundle", "invalid_request", "bundle_denied", "conflict",
                }
                assert _target_restore_state(connect, project) == empty and not list(root.iterdir())
                nodes, _, _ = await writer.execute_query(
                    "MATCH (n {group_id:$group}) RETURN count(n) AS count", parameters_={"group": scope.group_id},
                )
                assert nodes[0]["count"] == 0
            elif abrupt:
                source_id = remap_id(project, "source", request["retained_sha256"], origin.revision)
                pins = {key: value for key, value in request.items() if key.endswith("_sha256")}
                identity = canonical(dict(principal=OWNER, display_graph_id=display, scope=scope_wire,
                                          expected_revision=current.revision, **pins))
                loop = asyncio.get_running_loop()

                def observe_parked_restore():
                    partial = _target_restore_state(connect, project)
                    (claim,), (retention,), (source,), plans, authorities = partial
                    assert claim == (operation, scope.graph_id, current.revision, request["retained_sha256"],
                                     request["material_sha256"], request["reconstruction_sha256"], sha(identity))
                    assert retention[0] == request["retained_sha256"]
                    assert source == (source_id, origin.source["source_sha256"])
                    retained = SourceStore(connect).get_source(OWNER, project, source_id)
                    assert retained.text == origin.source["text"]
                    assert not plans and not authorities and not list(root.iterdir())
                    assert_no_budget_effect(operation)
                    graph_check = asyncio.run_coroutine_threadsafe(physical_graph(), loop)
                    try:
                        assert graph_check.result(timeout=8) == ((), ())
                    finally:
                        graph_check.cancel()
                    return partial

                interrupted = await asyncio.to_thread(
                    _installed_operator, python, private, "parked installed restore",
                    environment=environment, request=restore, program=_INSTALLED_RESTORE_PARK,
                    on_parked=observe_parked_restore,
                )
                assert _target_restore_state(connect, project) == interrupted
                assert await physical_graph() == ((), ()) and not list(root.iterdir())
                assert_no_budget_effect(operation)
            else:
                # Hold the ordinary reader fence while the installed CLI reaches the graph write.
                # The retained import and operation claim can commit under the compatible read fence.
                with Ledger(connect).read_scope(scope):
                    assert await command(restore, expected_rc=2) == {"ok": False, "error": "conflict"}
                interrupted = _target_restore_state(connect, project)
                assert tuple(map(len, interrupted)) == (1, 1, 1, 0, 0)
                assert interrupted[0][0][:6] == (operation, scope.graph_id, current.revision, request["retained_sha256"],
                                                 request["material_sha256"], request["reconstruction_sha256"])
                assert interrupted[1][0][0] == request["retained_sha256"]
                nodes, _, _ = await writer.execute_query(
                    "MATCH (node {group_id:$group}) RETURN count(node) AS total", parameters_={"group": scope.group_id},
                )
                assert [row["total"] for row in nodes] == [0] and not list(root.iterdir())

            published = await command(restore)
            assert set(published) == {"ok", "result"} and published["ok"] is True
            result = published["result"]
            assert set(result) == {"operation_id", "plan_sha256", "artifact_sha256"}
            assert result["operation_id"] == str(operation)
            state = _target_restore_state(connect, project)
            if not selected_windows:
                assert state[:3] == interrupted[:3]
            (claim,), (retention,), (source,), (plan,), (authority,) = state
            assert claim[:6] == (operation, scope.graph_id, current.revision, request["retained_sha256"],
                                 request["material_sha256"], request["reconstruction_sha256"])
            assert retention[0] == request["retained_sha256"] and source[1] == origin.source["source_sha256"]
            simulation = "sim_" + operation.hex
            destination = root / simulation
            assert list(root.iterdir()) == [destination]
            before = destination.stat()
            if not abrupt:
                assert await command(restore) == published
                assert _target_restore_state(connect, project) == state
                assert os.path.samestat(before, destination.stat())

            host = DurablePreparationHost(
                settings=settings, connection_factory=connect, read_facade=KnowledgeReadFacade(settings),
                artifact_root=root, model_name=model, base_url=base_url,
            )
            status = await asyncio.to_thread(
                KnowledgePreparationFacade(settings, host=host).execute, "status", display,
                dict(schema_version=1, operation_id=str(operation), plan_sha256=result["plan_sha256"]),
            )
            assert status["state"] == "ready" and status["project_revision"] == current.revision
            assert status["model_calls_started"] is status["simulation_executed"] is False
            assert status["authorization"]["model_calls_enabled"] is False
            assert status["receipt"] == plan[2] and status["receipt"]["simulation_id"] == simulation
            assert plan[:2] == (operation, result["plan_sha256"])
            assert status["receipt"]["artifact_sha256"] == result["artifact_sha256"]
            if not selected_windows:
                reference = dict(schema_version=1, operation_id=str(operation), plan_sha256=result["plan_sha256"])

                async def cold_http(*, stale=False):
                    return await asyncio.to_thread(
                        _installed_operator, python, private, "installed protected preparation HTTP",
                        environment=dict(environment, NEXAWEAVE_APP_MODE="research_local", FLASK_SKIP_DOTENV="1"),
                        request={"reference": reference, "stale": stale}, program=_INSTALLED_READY_HTTP,
                    )

                assert await cold_http() == {"ready_sha256": sha(canonical(status))}
                assert _target_restore_state(connect, project) == state
            blobs = _artifacts(destination, status["receipt"])
            row = host.store.get(OWNER, operation, result["plan_sha256"])
            assert row.attempt_id is row.budget_attempt_id is None
            assert authority[0] == operation and authority[1]["schema_version"] == 2
            assert authority[1]["reconstruction_sha256"] == request["reconstruction_sha256"]
            assert authority[2] == sha(canonical(authority[1]))
            assert host.store.restored_ready_origin(row, scope_wire) == {
                "kind": "portable_restore", "provenance_sha256": authority[2],
            }

            graph = await asyncio.to_thread(host.reader.graph_data, display)

            def mapped(kind, uid):
                return target_graph_uuid(kind, uid, target_graph_id=scope.graph_id, proof_sha256=request["proof_sha256"])

            actor, neighbor, edge = mapped("node", uid(7)), mapped("node", uid(9)), mapped("edge", uid(10))
            evidence = [str(remap_id(project, "passage", request["retained_sha256"], item)) for item in origin.evidence]
            assert {node["uuid"] for node in graph["nodes"]} == {actor, neighbor}
            directed, = graph["edges"]
            assert (directed["uuid"], directed["source_node_uuid"], directed["target_node_uuid"]) == (edge, neighbor, actor)
            assert datetime.fromisoformat(directed["valid_at"]) == datetime.fromisoformat(origin.valid_at)
            grounding = decode(blobs["source_grounding.json"])[actor]
            if selected_windows:
                await _assert_installed_selected_result(
                    origin, scope, writer, connect, project, request["retained_sha256"], mapped,
                    evidence, row, status, authority[1], directed, grounding,
                )
            else:
                episode = mapped("episode", origin.episode)
                assert directed["episodes"] == [episode] and directed["evidence_ids"] == evidence
                assert grounding["episode_ids"] == [episode] and grounding["evidence_ids"] == evidence

            if abrupt:
                rebuilt_graph = await physical_graph()
                assert rebuilt_graph[0] and rebuilt_graph[1]
                assert_no_budget_effect(operation)
                assert await command(restore) == published
                assert _target_restore_state(connect, project) == state
                assert await physical_graph() == rebuilt_graph
                assert await asyncio.to_thread(host.reader.graph_data, display) == graph
                assert list(root.iterdir()) == [destination] and os.path.samestat(before, destination.stat())
                assert _artifacts(destination, status["receipt"]) == blobs
                assert await cold_http() == {"ready_sha256": sha(canonical(status))}
                assert_no_budget_effect(operation)

            changed = decode(artifacts["reconstruction"])
            changed["payload"]["edge_clocks"][0]["valid_at"] = "2026-01-02T04:05:07.654321+00:00"
            changed["payload_sha256"] = sha(canonical(changed["payload"]))
            raw = canonical(changed)
            changed_pin = sha(raw)
            verify_ready_graph_reconstruction(raw, changed_pin, **origin.inputs)
            changed_path = inputs / "changed-reconstruction.json"
            changed_path.write_bytes(raw)
            assert await command(dict(restore, reconstruction=str(changed_path), reconstruction_sha256=changed_pin),
                                 expected_rc=2) == {"ok": False, "error": "conflict"}
            assert _target_restore_state(connect, project) == state
            assert _artifacts(destination, status["receipt"]) == blobs
            assert os.path.samestat(before, destination.stat())
            assert await asyncio.to_thread(host.reader.graph_data, display) == graph

            if not selected_windows:
                project_store = ProjectStore(connect)
                snapshot = current.snapshot
                snapshot["name"] = "advanced cold restore target revision"
                advanced = project_store.update(OWNER, project, current.revision, snapshot, current.evidence)
                assert advanced.revision == current.revision + 1
                assert await cold_http(stale=True) == {"stale_status": 409, "stale_start": 409}
                assert _target_restore_state(connect, project) == state
                assert _artifacts(destination, status["receipt"]) == blobs
                with connect() as conn:
                    assert conn.execute("SELECT count(*) FROM mf_execution.reservations WHERE operation_id=%s",
                                        (operation,)).fetchone() == (0,)
    finally:
        await writer.execute_query("MATCH (n {group_id:$group}) DETACH DELETE n", parameters_={"group": scope.group_id})


async def _assert_installed_selected_result(origin, scope, writer, connect, project, retained_pin, mapped,
                                            evidence, row, status, authority, directed, grounding):
    source_id = str(remap_id(project, "source", retained_pin, origin.revision))
    captured, = origin.snapshots
    assert [window["excerpt"] for window in captured["passages"]] == ["e\u0301終", "猫😀"]
    assert captured["codepoint_length"] > 32768
    windows = [dict(window, evidence_id=evidence_id)
               for window, evidence_id in zip(captured["passages"], evidence, strict=True)]
    snapshots = [dict(captured, source_revision=source_id, passages=windows)]
    assert row.frozen["sources"] == snapshots
    assert decode(row.frozen["source_text"].encode("utf-8")) == dict(
        schema_version=2, kind="selected_passages", sources=snapshots,
    )
    marker = dict(schema_version=1, kind="selected_passages")
    selection = dict(marker, sources=[dict(source_revision=source_id, evidence_ids=evidence)])
    assert status["options"]["source_context"] == row.frozen["request"]["options"]["source_context"] == selection
    assert authority["projection"]["schema_version"] == 2 and authority["projection"]["source_context"] == marker

    stored = SourceStore(connect).get_source(OWNER, project, source_id)
    assert (stored.text, stored.text_sha256, stored.byte_length, stored.codepoint_length) == (
        origin.source["text"], captured["source_sha256"], captured["byte_length"], captured["codepoint_length"],
    )
    assert [(str(item.evidence_id), item.start, item.end, item.page, item.excerpt, item.excerpt_sha256)
            for item in stored.passages] == [
        (str(remap_id(project, "passage", retained_pin, item["evidence_id"])), item["start"], item["end"],
         item["page"], item["excerpt"], item["excerpt_sha256"])
        for item in origin.source["passages"]
    ]

    episodes = {mapped("episode", item["episode"]): item for item in origin.completed}
    assert sorted(directed["episodes"]) == sorted(grounding["episode_ids"]) == sorted(episodes)
    assert sorted(directed["evidence_ids"]) == sorted(grounding["evidence_ids"]) == sorted(evidence)
    fact, = grounding["facts"]
    assert (fact["edge_uuid"], fact["fact"]) == (directed["uuid"], directed["fact"])
    assert sorted(fact["episode_ids"]) == sorted(episodes)
    assert sorted(fact["evidence_ids"]) == sorted(evidence)
    assert datetime.fromisoformat(directed["created_at"]) == datetime.fromisoformat(origin.saved_at)
    rows, _, _ = await writer.execute_query(
        "MATCH (e:Episodic {group_id:$group}), (m:MiroFishIngest {group_id:$group}) WHERE m.uuid = e.uuid "
        "RETURN e.uuid AS id, e.content AS content, e.created_at AS created_at, e.valid_at AS valid_at, "
        "m.evidence_ids AS evidence_ids", parameters_={"group": scope.group_id},
    )
    assert sorted(item["id"] for item in rows) == sorted(episodes)
    remapped_evidence = dict(zip(origin.evidence, evidence, strict=True))
    for item in rows:
        original = episodes[item["id"]]
        assert item["content"] == original["text"]
        assert item["evidence_ids"] == [remapped_evidence[old] for old in original["evidence"]]
        assert item["created_at"].to_native() == datetime.fromisoformat(origin.saved_at)
        assert item["valid_at"].to_native() == datetime.fromisoformat(origin.valid_at)
