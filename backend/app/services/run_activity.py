"""Authenticated observation snapshots and the managed graph dispatcher.

The HTTP surface never initiates a graph write. Only the managed owner drains
the durable outbox, including work left by a prior process.
"""
from __future__ import annotations

from contextlib import contextmanager
from threading import Event, Thread

from .graph_authority import PASSWORD, URI, restricted_graph, same_graph_authority
from .native_observations_client import (
    NativeObservationsError, RESULT_BYTES, encoded, integer, sha, uuid_string,
)


def validate_activity(value):
    try:
        if type(value) is not dict or set(value) != {
            'schema_version', 'launch_id', 'launch_sha256', 'after', 'limit'
        }:
            raise ValueError
        integer(value['schema_version'], 1, 5)
        uuid_string(value['launch_id'])
        sha(value['launch_sha256'])
        integer(value['after'], 0, 2**31-1)
        integer(value['limit'], 1, 50)
        return dict(value)
    except (TypeError, ValueError, KeyError, OverflowError):
        raise NativeObservationsError('invalid_request') from None


def _authorized(launch, ref):
    row = launch._row(ref)
    if row.request.runtime_sha256 != launch.runtime_sha256:
        raise NativeObservationsError('conflict')
    prep, _ = launch._current(row)
    _, _, source = launch.preparation._owned_row(prep, expected_revision=prep.project_revision)
    if source.text_sha256 != prep.frozen['public']['source']['source_sha256']:
        raise NativeObservationsError('conflict')
    return row


def snapshot(host, payload):
    from nexaweave_execution.activity_journal import ActivityJournal
    launch = host.launch
    ref = {k: payload[k] for k in ('schema_version', 'launch_id', 'launch_sha256')}
    row = _authorized(launch, ref)
    journal = ActivityJournal(launch.connect, root=launch.preparation.root)
    after, limit = payload['after'], payload['limit']
    page = journal.page(row.request, after, limit)
    if after > page['latest']:
        raise NativeObservationsError('conflict')
    current = _authorized(launch, ref)
    if current.request != row.request:
        raise NativeObservationsError('conflict')
    state = current.state
    # A recovered monitor may outlive the launch poller. Read the independent
    # native result without settling a reservation or granting report access.
    if state in ('starting', 'queued', 'running') and page['latest']:
        native = launch.native.get(launch.principal, current.run_id)
        if native.request != current.request or native.fingerprint != current.request.fingerprint:
            raise NativeObservationsError('conflict')
        if native.state.value == 'uncertain':
            state = 'uncertain'
        elif native.receipt is not None and native.lease_until is None:
            if (native.child is None or native.child.instance_id != native.receipt.instance_id
                    or native.attempt_id != native.receipt.attempt_id
                    or native.state.value != native.receipt.outcome):
                raise NativeObservationsError('conflict')
            state = native.receipt.outcome
        elif native.state.value in ('starting', 'running'):
            state = native.state.value
    result = dict(payload, state=state, platforms=list(row.request.platforms), **page)
    # Return a smaller whole page rather than truncating an event or advancing
    # past a record that the user did not receive.
    while len(encoded(result)) > RESULT_BYTES and len(result['events']) > 1:
        result['events'].pop()
        result['next'] = result['events'][-1]['seq']
    return result


def _project_activity(observe, row):
    from nexaweave_knowledge.graph_channel import call
    from .preparation_client import canonical
    endpoint, token = observe
    raw = canonical(dict(run_id=uuid_string(str(row.run_id)), launch_sha256=sha(row.launch_sha256),
                         runtime_sha256=sha(row.request.runtime_sha256)))
    # Keep the transport deadline inside the drain thread's shutdown budget.
    result = call(endpoint, 'observe', token, 'activity', raw, timeout=15)
    if type(result) is not bytes or result not in {str(n).encode('ascii') for n in range(17)}:
        raise NativeObservationsError('invalid_reply')
    return int(result)


class ActivityService:
    def __init__(self, launch, driver, *, observe=None):
        from nexaweave_execution.activity_journal import ActivityJournal
        self.launch = launch
        self.journal = ActivityJournal(launch.connect, root=launch.preparation.root)
        self.driver = driver
        self.observe = observe
        self.stopping = Event()

    def authorize(self, row):
        if self.stopping.is_set():
            raise NativeObservationsError('busy')
        current = _authorized(self.launch, dict(
            schema_version=row.frozen['identity']['schema_version'],
            launch_id=str(row.run_id), launch_sha256=row.launch_sha256))
        if current.request != row.request or not current.dispatch_claimed:
            raise NativeObservationsError('conflict')

    def drain(self):
        import logging
        failures = 0
        while not self.stopping.is_set():
            worked = 0
            try:
                for run in self.journal.pending_runs(self.launch.principal, scope=self.launch.scope_dto):
                    if self.stopping.is_set():
                        return
                    try:
                        row = self.launch.store.get(self.launch.principal, run)
                        self.authorize(row)
                        def active():
                            # Journal projection itself locks the principal, source and
                            # revision in its transaction. Do not re-enter its row locks.
                            if self.stopping.is_set() or row.request.runtime_sha256 != self.launch.runtime_sha256:
                                raise NativeObservationsError('busy')
                        if self.observe is not None:
                            active()
                            worked += _project_activity(self.observe, row)
                        else:
                            worked += self.journal.project(
                                row.request, self.launch.scope_dto, self.driver, limit=16,
                                authorize=active)
                    except Exception as exc:
                        # A foreign or revoked item cannot grant access to another run.
                        if not failures:
                            logging.getLogger(__name__).warning(
                                'Activity projection pending (%s)', type(exc).__name__)
                        failures += 1
                if worked:
                    failures = 0
            except Exception as exc:
                if not failures:
                    logging.getLogger(__name__).warning(
                        'Activity outbox unavailable (%s)', type(exc).__name__)
                failures += 1
            self.stopping.wait(0.05 if worked else min(10, 1 + failures))


@contextmanager
def managed_activity(launch, settings, events):
    """Require explicit matching local write authority for automatic projection."""
    from .native_observations_host import NativeObservationsHost
    from .native_observations_facade import NativeObservationsFacade
    from .native_observations_event_runtime import EventRuntime
    with launch.connect() as conn:
        installed, = conn.execute(
            "SELECT pg_catalog.to_regnamespace('mf_activity') IS NOT NULL").fetchone()
    if not installed:
        # Previous installations remain readable until the operator runs migrate.
        yield None
        return
    events = events or EventRuntime.capture(settings)
    driver = None
    observe = None
    if events is not None:
        if (events.root != launch.preparation.root or events.runtime_sha256 != launch.runtime_sha256
                or not same_graph_authority(settings.child_environment, events.environment)):
            raise ValueError('activity graph authority mismatch')
        events._check_script()
        env = events.environment
        if restricted_graph(settings.child_environment):
            observe = (env[URI], env[PASSWORD])
        else:
            from neo4j import GraphDatabase
            driver = GraphDatabase.driver(env['KNOWLEDGE_NEO4J_URI'],
                auth=(env['KNOWLEDGE_NEO4J_USER'], env['KNOWLEDGE_NEO4J_PASSWORD']),
                connection_timeout=3, connection_acquisition_timeout=5, max_transaction_retry_time=0)
    thread = None
    try:
        service = ActivityService(launch, driver, observe=observe)
        launch.activity = service
        if driver is not None or observe is not None:
            thread = Thread(target=service.drain, name='activity-graph', daemon=True)
            thread.start()
        host = NativeObservationsHost(launch_host=launch,
            event_writer=events.write if events else None, event_verifier=events.verify if events else None,
            completed_event_reader=events.read_completed if events else None)
        yield NativeObservationsFacade(settings, host=host)
    finally:
        launch.activity = None
        if thread is not None:
            service.stopping.set()
            thread.join(20)
        if driver is not None:
            driver.close()
        if thread is not None and thread.is_alive():
            raise RuntimeError('activity graph drain incomplete')
