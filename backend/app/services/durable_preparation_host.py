"""Explicit trusted composition over PG, frozen graph and inherited generators.

No optional SDK/client/native engine is initialized by importing this module.
Only a trusted worker invokes generate(); HTTP start only schedules identifiers.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import csv
import hashlib
import io
import json
import math
import os
from pathlib import Path
import shutil
import tempfile
import threading
import time
from types import SimpleNamespace
from uuid import NAMESPACE_URL, UUID, uuid5
from nexaweave_execution.dynamic_bridge_contract import (
    DYNAMIC_BRIDGE, TRANSFER_FIELDS, dynamic_bridge_option, validate_dynamic_bridge_binding)
from nexaweave_execution.paired_checkpoint_options import (
    PAIRED_CHECKPOINT_ROUND, paired_checkpoint_option, validate_paired_checkpoint_binding)
from nexaweave_execution.preparation_contracts import (
    document_envelope, seed_ensemble_ids, selected_document_envelope, validate_preparation_sources,
    validate_selected_snapshots, validate_source_snapshots)
from nexaweave_execution.native_seed_contracts import (
    INFORMATION_BRIDGE, SEED_BRIDGE_DELAY, SEED_BRIDGE_INDEX,
    information_bridge_option, seed_bridge_delay, seed_bridge_index, validate_bridge_binding,
    validate_native_seed_plan)

from .preparation_client import (PreparationError, canonical, digest, encoded, file_names,
    labels, text, uuid_string, validate_payload, validate_receipt, validate_result)
from .prepared_profile_inspection import PreparationReadAuthority, _selected_graph


class BoundedChat:
    """One shared bound across inherited retries and parallel profile workers.

    The trusted client MUST honor timeout/max_tokens with SDK retries disabled.
    A late response is never accepted. The full ceiling remains accounted when
    provider billing or transport outcome is uncertain.
    """
    def __init__(self, client, *, checkpoint, first_call, deadline,
                 max_calls=104, max_tokens=4096, call_seconds=15):
        if (not callable(getattr(getattr(getattr(client, 'chat', None), 'completions', None), 'create', None))
                or type(max_calls) is not int or not 1 <= max_calls <= 304
                or type(max_tokens) is not int or not 1 <= max_tokens <= 8192
                or type(call_seconds) not in (int, float) or not math.isfinite(call_seconds)
                or not 0 < call_seconds <= 15):
            raise PreparationError('preparation_unavailable')
        self.client, self.checkpoint, self.first_call = client, checkpoint, first_call
        self.deadline, self.max_calls, self.max_tokens, self.call_seconds = deadline, max_calls, max_tokens, call_seconds
        self.calls = 0
        self.lock = threading.Lock()
        self.chat = SimpleNamespace(completions=self)

    def create(self, **kwargs):
        with self.lock:
            self.checkpoint()
            if self.calls >= self.max_calls or time.monotonic() >= self.deadline:
                raise PreparationError('preparation_uncertain')
            if len(encoded(kwargs.get('messages'))) > 262144:
                raise PreparationError('result_too_large')
            if self.calls == 0:
                self.first_call()
            self.calls += 1
        kwargs['timeout'] = min(self.call_seconds, max(0.001, self.deadline - time.monotonic()))
        kwargs['max_tokens'] = self.max_tokens
        self.checkpoint()
        if time.monotonic() >= self.deadline:
            raise PreparationError('preparation_uncertain')
        result = self.client.chat.completions.create(**kwargs)
        self.checkpoint()
        if time.monotonic() >= self.deadline:
            raise PreparationError('preparation_uncertain')
        return result


def validate_graph(graph, graph_id):
    """Detach bounded projected input, preserving complete neighbor evidence."""
    try:
        raw = encoded(graph)
        if len(raw) > 8 * 1024 * 1024:
            raise PreparationError('result_too_large')
        graph = json.loads(raw)
        if (type(graph) is not dict or set(graph) != {'graph_id', 'nodes', 'edges', 'node_count', 'edge_count'}
                or graph['graph_id'] != graph_id or type(graph['nodes']) is not list
                or type(graph['edges']) is not list or len(graph['nodes']) > 10000 or len(graph['edges']) > 20000
                or type(graph['node_count']) is not int or graph['node_count'] != len(graph['nodes'])
                or type(graph['edge_count']) is not int or graph['edge_count'] != len(graph['edges'])):
            raise ValueError
        nodes, edges = set(), set()
        for node in graph['nodes']:
            uid = uuid_string(node['uuid'])
            if uid in nodes:
                raise ValueError
            nodes.add(uid)
            text(node['name'], 1024)
            if type(node['summary']) is not str or len(node['summary']) > 32768 or type(node['attributes']) is not dict:
                raise ValueError
            if type(node['labels']) is not list or len(set(node['labels'])) != len(node['labels']):
                raise ValueError
            labels([v for v in node['labels'] if v not in {'Entity', 'Node'}])
            for key in ('episodes', 'evidence_ids'):
                if type(node[key]) is not list or len(node[key]) > 100:
                    raise ValueError
                for v in node[key]:
                    uuid_string(v)
        for edge in graph['edges']:
            uid = uuid_string(edge['uuid'])
            if uid in edges or edge['source_node_uuid'] not in nodes or edge['target_node_uuid'] not in nodes:
                raise ValueError
            edges.add(uid)
            if type(edge['fact']) is not str or len(edge['fact']) > 32768:
                raise ValueError
            for key in ('episodes', 'evidence_ids'):
                if type(edge[key]) is not list or len(edge[key]) > 100:
                    raise ValueError
                for v in edge[key]:
                    uuid_string(v)
        graph['nodes'].sort(key=lambda v: v['uuid'])
        graph['edges'].sort(key=lambda v: v['uuid'])
        return graph
    except PreparationError:
        raise
    except (KeyError, TypeError, ValueError, UnicodeError):
        raise PreparationError('invalid_reply') from None


class DurablePreparationHost(PreparationReadAuthority):
    def __init__(self, *, settings, connection_factory, read_facade, artifact_root,
                 account_id=None, ceiling_microusd=None, authorize=None,
                 chat_client_factory=None, model_name=None, base_url=None,
                 scheduler=None, generation_seconds=300):
        from nexaweave_execution.preparation_store import PreparationStore
        from nexaweave_execution.budget import BudgetLedger
        from nexaweave_knowledge.bindings import ScopeBindingStore
        from nexaweave_storage import ProjectStore, SourceStore
        from nexaweave_knowledge.contracts import KnowledgeScope
        if (not callable(connection_factory) or not Path(artifact_root).is_absolute()
                or type(generation_seconds) not in (int, float) or not math.isfinite(generation_seconds)
                or not 1 <= generation_seconds <= 600):
            raise PreparationError('preparation_unavailable')
        self.settings = settings
        self.principal, self.display_graph_id = settings.principal, settings.display_graph_id
        self.scope_dto = KnowledgeScope.model_validate_json(
            json.dumps(settings.scope, ensure_ascii=True, allow_nan=False)).model_dump(mode='json')
        if self.scope_dto['layer'] != 'source' or self.scope_dto['run_id'] is not None or self.scope_dto['branch_id'] is not None:
            raise PreparationError('unauthorized')
        if read_facade._settings.principal != self.principal or read_facade._settings.scope != self.scope_dto or read_facade._settings.display_graph_id != self.display_graph_id:
            raise PreparationError('preparation_unavailable')
        self.store, self.budget = PreparationStore(connection_factory), BudgetLedger(connection_factory)
        self.connect = connection_factory
        self.bindings, self.projects, self.sources = ScopeBindingStore(connection_factory), ProjectStore(connection_factory), SourceStore(connection_factory)
        self.reader, self.root = read_facade, Path(artifact_root)
        self.account_id, self.ceiling = account_id, ceiling_microusd
        self.authorize, self.client_factory = authorize, chat_client_factory
        self.model_name, self.base_url, self.scheduler = model_name, base_url, scheduler
        self.generation_seconds = generation_seconds
        self._cleanup_lock = threading.Lock()
        self._pending_cleanup = {}
        self._transport_owners = set()

    def _hosted_pin(self, plan_sha256):
        from .research_transport import FLASH_URL, hosted_terms
        if self.base_url != FLASH_URL.removesuffix('/chat/completions'):
            return None
        values = [plan_sha256, str(self.account_id), self.ceiling, self.model_name,
                  hosted_terms("PREPARATION", self.model_name)]
        return hashlib.sha256(json.dumps(values, separators=(',', ':')).encode()).hexdigest()

    def _put_plan(self, frozen):
        pin = self._hosted_pin(frozen['public']['plan_sha256'])
        if pin is None:
            return self.store.put(self.principal, frozen)
        return self.store.put(self.principal, frozen, hosted_terms=pin)

    def _route_matches(self, row):
        try:
            expected = self._hosted_pin(row.plan_sha256)
            lookup = getattr(self.store, "preparation_terms", None)
            if lookup is None:
                return expected is None
            return lookup(self.principal, row.operation_id, row.plan_sha256) == expected
        except Exception:
            return False

    def _new_client(self, attempt_id):
        with self._cleanup_lock:
            if attempt_id in self._transport_owners or len(self._transport_owners) >= 4:
                raise PreparationError('busy')
            self._transport_owners.add(attempt_id)
        try:
            return self.client_factory()
        except BaseException:
            with self._cleanup_lock:
                self._transport_owners.discard(attempt_id)
            raise

    def _bind_requests(self, client, row, bounded, cancelled):
        from .native_launch_models import ManagedPreparationChat
        from .native_metering import GenerationRequests

        if type(client) is not ManagedPreparationChat:
            # Existing operator-injected offline fixtures have no provider.
            # Do not turn arbitrary SDK clients into zero-price routes.
            if (self.model_name == 'scripted' and self.base_url == 'injected://fixture'
                    and getattr(getattr(client, 'chat', None), 'completions', None) is client
                    and all(getattr(client, name, None) is None for name in
                            ('_client', '_async_client', 'api_key', '_api_key', 'base_url', '_base_url'))):
                return
            raise PreparationError('model_calls_disabled')

        def active():
            return (not cancelled() and time.monotonic() < bounded.deadline
                    and self.authorization()['model_calls_enabled'])

        def allowed():
            bounded.checkpoint()
            self._owned_row(row, expected_revision=row.project_revision, deadline=bounded.deadline)
            return active() and self._route_matches(row)

        client.bind_requests(GenerationRequests(
            self.connect, self.principal, self.account_id, row.operation_id, row.budget_attempt_id,
            domain='preparation', endpoint=self.base_url, model=self.model_name,
            max_calls=bounded.max_calls, max_input_bytes=262144 + 4096,
            output_tokens=bounded.max_tokens, allowed=allowed, active=active, terms_sha256=client.terms_sha256,
        ))

    def _close_client(self, attempt_id, client):
        with self._cleanup_lock:
            if attempt_id not in self._transport_owners:
                return True
            if self._pending_cleanup.get(attempt_id, client) is not client:
                return False
            self._pending_cleanup[attempt_id] = client
            return self._close_pending_locked(attempt_id)

    def _close_pending_locked(self, attempt_id):
        try:
            close = getattr(self._pending_cleanup[attempt_id], 'close', None)
            if callable(close):
                close()
        except Exception:
            return False
        del self._pending_cleanup[attempt_id]
        self._transport_owners.discard(attempt_id)
        return True

    def cleanup_state(self, attempt_id: UUID) -> str:
        if type(attempt_id) is not UUID:
            return 'unknown'
        with self._cleanup_lock:
            if attempt_id in self._pending_cleanup:
                return 'pending'
            return 'active' if attempt_id in self._transport_owners else 'unknown'

    def retry_cleanup(self, attempt_id: UUID) -> bool:
        with self._cleanup_lock:
            return (type(attempt_id) is UUID and attempt_id in self._pending_cleanup
                    and self._close_pending_locked(attempt_id))

    def drain_cleanup(self):
        """Trusted operator retry for retained transports, never a model retry.

        Clients must implement prompt finite close. This returns false while
        cleanup remains unproven; the caller must retain this host for retry.
        """
        with self._cleanup_lock:
            pending = tuple(self._pending_cleanup)
        for attempt in pending:
            self.retry_cleanup(attempt)
        with self._cleanup_lock:
            return not self._transport_owners

    def authorization(self):
        try:
            enabled = (callable(self.authorize) and self.authorize() is True
                       and self.account_id is not None and type(self.ceiling) is int
                       and 1 <= self.ceiling <= 2**63 - 1 and callable(self.client_factory)
                       and type(self.model_name) is str and bool(self.model_name.strip())
                       and type(self.base_url) is str and bool(self.base_url.strip()))
        except Exception:
            enabled = False
        return {'model_calls_enabled': bool(enabled), 'ceiling_microusd': str(self.ceiling) if type(self.ceiling) is int and 1 <= self.ceiling <= 2**63-1 else None}

    def _dto(self, row, method, payload):
        data = json.loads(encoded(row.frozen['public']))
        origin = None
        if row.state == 'ready' and not row.model_calls_started:
            if method not in {'start', 'status'} or data['schema_version'] != 2:
                raise PreparationError('conflict')
            origin = self.store.restored_ready_origin(row, self.scope_dto)
            data['ready_origin'] = origin
        data.update(state=row.state, progress={'stage': row.stage, 'completed': row.completed, 'total': 100},
                    error_code=row.error_code, receipt=row.receipt,
                    authorization=self.authorization() if origin is None else
                    {'model_calls_enabled': False, 'ceiling_microusd': None},
                    graph_snapshot_atomic=False, model_calls_started=row.model_calls_started, simulation_executed=False)
        if row.state == 'planned' and hasattr(row, 'operation_id') and not self._route_matches(row):
            data['authorization']['model_calls_enabled'] = False
        return validate_result(data, self.display_graph_id, self.scope_dto, payload, method)

    def _whole_plan_sources(self, payload, check):
        snapshots = []
        characters = passage_count = 0

        def admit(scope, project, index, retained):
            nonlocal characters, passage_count
            revision = payload['source_revisions'][index]
            characters += len(retained.text); passage_count += len(retained.passages)
            if characters > 32768 or passage_count > 100:
                raise PreparationError('result_too_large')
            snapshot = self._source_snapshot(retained, check)
            if snapshot['source_revision'] != revision or retained.project_id != scope.project_id:
                raise PreparationError('conflict')
            snapshots.append(snapshot)

        # One ordered transaction, with fresh binding and revision checks on both
        # sides. Never retain a partial set or retry by dropping a document.
        _, project, _ = self._owned_sources(payload['source_revisions'], check=check, validate_record=admit)
        try:
            validate_source_snapshots(snapshots, check)
            source_text = document_envelope(snapshots)
        except (ValueError, TypeError, KeyError, UnicodeError):
            raise PreparationError('invalid_request') from None
        return project.revision, snapshots, source_text

    def _selected_plan_sources(self, payload, selection, check):
        snapshots = []

        def admit(_scope, _project, index, retained):
            snapshots.append(self._selected_source_snapshot(retained, selection['sources'][index]['evidence_ids'], check))

        _, project, _ = self._owned_sources(payload['source_revisions'], check=check,
                                          validate_record=admit, selected=True)
        try:
            validate_selected_snapshots(snapshots, selection, check)
            source_text = selected_document_envelope(snapshots)
        except (ValueError, TypeError, KeyError, UnicodeError):
            raise PreparationError('invalid_request') from None
        return project.revision, snapshots, source_text

    def _check_selected_model_context(self, frozen):
        public = frozen['public']
        if 'source_context' not in public['options']:
            return
        from .simulation_config_generator import SimulationConfigGenerator

        nodes = {node['uuid']: node for node in frozen['graph']['nodes']}
        # The strict configuration context builder uses these three entity values.
        entities = [SimpleNamespace(name=actor['name'], summary=nodes[actor['source_entity_uuid']]['summary'],
                    get_entity_type=lambda label=actor['labels'][0]: label) for actor in public['actors']]
        generator = SimulationConfigGenerator(chat_client=object(), model_name=self.model_name, base_url=self.base_url,
                                              strict_generation=True, require_complete_document=True,
                                              selected_passages=True)
        try:
            generator._build_context(public['options']['simulation_requirement'], frozen['source_text'], entities)
        except ValueError:
            raise PreparationError('result_too_large') from None

    @staticmethod
    def _check_selected_actors(options, selected):
        from .feed_policy import prepared_policy
        try:
            prepared_policy(options, len(selected))
            dynamic_bridge_option(options, len(selected))
            paired_checkpoint_option(options, len(selected))
        except ValueError:
            raise PreparationError('invalid_request') from None

    def _plan_sources(self, payload):
        from nexaweave_execution.preparation_contracts import PreparationAuthorityError
        from .knowledge_read_facade import KnowledgeReadFacade
        # The HTTP client waits 125 s. Preserve the 15 s source admission
        # limit, but don't charge graph interpreter startup to that limit.
        deadline = time.monotonic() + 105
        check = self._source_check(deadline)
        selection = payload['options'].get('source_context')
        if selection is None:
            project_revision, snapshots, source_text = self._whole_plan_sources(payload, check)
        else:
            project_revision, snapshots, source_text = self._selected_plan_sources(payload, selection, check)
        metadata = [{k: snapshot[k] for k in ('source_revision', 'source_name', 'source_sha256')} for snapshot in snapshots]
        check()
        try:
            prior = self.store.get(self.principal, payload['operation_id'])
        except PreparationAuthorityError as error:
            if error.code != 'not_found':
                raise
        else:
            if prior.request_sha256 != digest(payload) or prior.display_graph_id != self.display_graph_id:
                raise PreparationError('conflict')
            self._owned_row(prior, expected_revision=project_revision, check=check)
            result = self._dto(prior, 'plan', payload)
            self._owned_row(prior, expected_revision=project_revision, check=check)
            return result
        check()
        # Reuse imports for node and edge pages. Each page still reads live
        # authority. Revalidate every document after the independent graph read.
        with KnowledgeReadFacade.delivery_session(self.reader, 'read'):
            graph = validate_graph(self.reader.graph_data(self.display_graph_id), self.display_graph_id)
        check = self._source_check(deadline)
        check()
        if selection is not None:
            graph = _selected_graph(graph, snapshots, check)
        check()
        allowed = set(payload['options']['types'] or [])
        selected = []
        for node in graph['nodes']:
            check()
            if any(v not in {'Entity', 'Node'} and (not allowed or v in allowed) for v in node['labels']):
                selected.append(node)
                if len(selected) == payload['options']['max_agents']:
                    break
        if not selected:
            raise PreparationError('empty_selection')
        self._check_selected_actors(payload['options'], selected)
        from .native_reddit_preparation import reddit_checkpoint_option

        reddit = reddit_checkpoint_option(payload['options'])
        if reddit is not None and (len(selected) < 2 or reddit['seed_post']['poster_agent_id'] >= len(selected)):
            raise PreparationError('invalid_request')
        public = dict(schema_version=2, display_graph_id=self.display_graph_id, scope=self.scope_dto,
            project_revision=project_revision, operation_id=payload['operation_id'], source=metadata[0], sources=metadata,
            options=payload['options'], actors=[dict(source_entity_uuid=n['uuid'], name=n['name'],
                labels=[v for v in n['labels'] if v not in {'Entity', 'Node'}]) for n in selected],
            projection_sha256=digest(graph))
        identity = json.loads(encoded(public))
        public['plan_sha256'] = digest(identity)
        frozen = dict(public=public, plan_identity=identity, request=payload, source_text=source_text,
            graph=graph, sources=snapshots)
        self._check_selected_model_context(frozen)
        candidate = SimpleNamespace(frozen=frozen, project_revision=project_revision, state='planned', stage='planned',
            completed=0, model_calls_started=False, receipt=None, error_code=None)
        self._dto(candidate, 'plan', payload)
        self._owned_row(candidate, expected_revision=project_revision, check=check)
        row = self._put_plan(frozen)
        self._owned_row(row, expected_revision=project_revision, check=check)
        result = self._dto(row, 'plan', payload)
        self._owned_row(row, expected_revision=project_revision, check=check)
        return result

    def plan(self, payload):
        from nexaweave_execution.preparation_contracts import PreparationAuthorityError
        payload = validate_payload('plan', payload)
        if payload['schema_version'] == 2:
            return self._plan_sources(payload)
        # Existing request recovers its original snapshot; never silently reread.
        scope, project, retained = self._owned(payload['source_revision'])
        try:
            prior = self.store.get(self.principal, payload['operation_id'])
        except PreparationAuthorityError as error:
            if error.code != 'not_found':
                raise
        else:
            if (prior.request_sha256 != digest(payload) or prior.display_graph_id != self.display_graph_id
                    or prior.frozen['public']['scope'] != self.scope_dto):
                raise PreparationError('conflict')
            return self._dto(prior, 'plan', payload)
        graph = validate_graph(self.reader.graph_data(self.display_graph_id), self.display_graph_id)
        allowed = set(payload['options']['types'] or [])
        eligible = [n for n in graph['nodes'] if any(v not in {'Entity', 'Node'} and (not allowed or v in allowed) for v in n['labels'])]
        selected = eligible[:payload['options']['max_agents']]
        if not selected:
            raise PreparationError('empty_selection')
        self._check_selected_actors(payload['options'], selected)
        public = {'schema_version': 1, 'display_graph_id': self.display_graph_id, 'scope': self.scope_dto,
                  'project_revision': project.revision, 'operation_id': payload['operation_id'],
                  'source': {'source_revision': payload['source_revision'], 'source_name': retained.name, 'source_sha256': retained.text_sha256},
                  'options': payload['options'], 'actors': [{'source_entity_uuid': n['uuid'], 'name': n['name'], 'labels': [v for v in n['labels'] if v not in {'Entity', 'Node'}]} for n in selected],
                  'projection_sha256': digest(graph)}
        identity = json.loads(encoded(public))
        public['plan_sha256'] = digest(identity)
        frozen = {'public': public, 'plan_identity': identity, 'request': payload,
                  'source_text': retained.text, 'graph': graph}
        # A plan that cannot fit the public contract must not become an
        # inaccessible durable operation merely because PG can hold its input.
        self._dto(SimpleNamespace(frozen=frozen, state='planned', stage='planned', completed=0,
                   model_calls_started=False, receipt=None, error_code=None), 'plan', payload)
        row = self._put_plan(frozen)
        return self._dto(row, 'plan', payload)

    def start(self, payload):
        from nexaweave_execution.budget import ReservationState
        payload = validate_payload('start', payload)
        row = self._row(payload)
        scope, _, retained = self._owned_row(row, expected_revision=row.project_revision,
                                             historical_receipt=True)
        if retained.text_sha256 != row.frozen['public']['source']['source_sha256']:
            raise PreparationError('conflict')
        if row.state != 'planned':
            self._verify_generated_ready(row)
            return self._dto(row, 'start', payload)
        self._check_selected_model_context(row.frozen)
        if not self.authorization()['model_calls_enabled'] or not self._route_matches(row):
            raise PreparationError('model_calls_disabled')
        if not callable(self.scheduler):
            raise PreparationError('preparation_unavailable')
        if row.frozen['public']['schema_version'] == 2:
            self._owned_row(row, expected_revision=row.project_revision)
        reservation = self.budget.reserve_prepared(self.principal, self.account_id, scope,
                                                   row.operation_id, row.plan_sha256, self.ceiling)
        if reservation.state != ReservationState.reserved:
            current = self._row(payload)
            if current.state != 'planned' and current.budget_attempt_id == reservation.attempt_id:
                self._owned_row(current, expected_revision=current.project_revision)
                self._verify_generated_ready(current)
                return self._dto(current, 'start', payload)
            raise PreparationError('preparation_uncertain')
        queued, won = self.store.queue(self.principal, row.operation_id, row.plan_sha256, reservation.attempt_id)
        if won:
            # Scheduling ack is not model dispatch authority. Any lost ack leaves
            # a queued, fenced operation; subsequent requests only read it.
            try:
                self.scheduler(queued.dispatch.to_wire())
            except Exception:
                raise PreparationError('preparation_uncertain') from None
        current = self._row(payload)
        if current.state == 'ready':
            self._owned_row(current, expected_revision=current.project_revision)
            self._verify_generated_ready(current)
        return self._dto(current, 'start', payload)

    def _verify_generated_ready(self, row):
        if row.state == 'ready' and row.model_calls_started:
            try:
                if self._artifacts(row, self.root / ('sim_' + row.operation_id.hex)) != row.receipt:
                    raise ValueError
            except Exception:
                raise PreparationError('preparation_uncertain') from None

    def _recover_dispatch(self, row, payload, lookup):
        from nexaweave_execution.temporal_preparation_host import PreparationWorkflowRef

        # Acknowledgement is not stored in the frozen plan. Rebuild it directly
        # from the first execution every time, outside the database transaction.
        dispatch = row.dispatch
        status = None
        try:
            ref = lookup(dispatch.to_wire())
            if (type(ref) is PreparationWorkflowRef and ref.dispatch == dispatch
                    and ref.workflow_id == dispatch.workflow_id
                    and type(ref.temporal_run_id) is str and str(UUID(ref.temporal_run_id)) == ref.temporal_run_id):
                status = ref.status
        except Exception:
            pass
        current = self._row(payload)
        if (current.dispatch != dispatch or current.budget_attempt_id != row.budget_attempt_id
                or current.frozen != row.frozen):
            raise PreparationError('conflict')
        scope, _, retained = self._owned_row(current, expected_revision=current.project_revision)
        if retained.text_sha256 != current.frozen['public']['source']['source_sha256']:
            raise PreparationError('conflict')
        if current.state not in {'queued', 'preparing', 'uncertain'} or status == 'RUNNING':
            return current
        if (status in ('COMPLETED', 'FAILED') and current.model_calls_started
                and self.account_id is not None and self.cleanup_state(current.attempt_id) == 'unknown'):
            # The generator closes its transport and settles the exact manifest
            # before READY. A directory or workflow outcome alone proves neither.
            root = self.root / ('sim_' + current.operation_id.hex)
            try:
                return self.store.recover_publication(current, self.account_id, scope,
                                                      lambda: self._artifacts(current, root))
            except Exception:
                # A competing repair or the original READY write may have won.
                latest = self._row(payload)
                if latest.dispatch != dispatch or latest.budget_attempt_id != row.budget_attempt_id:
                    raise PreparationError('conflict') from None
                if latest.state in {'ready', 'failed', 'cancelled'}:
                    return latest
        # Project uncertainty without spending the one queued claim, releasing
        # its budget or invalidating a live worker on a transient lookup error.
        return replace(current, state='uncertain', stage='uncertain', error_code='preparation_uncertain')

    def status(self, payload):
        payload = validate_payload('status', payload)
        row = self._row(payload)
        _, project, _ = self._owned_row(row, historical_receipt=True)
        lookup = getattr(self.scheduler, 'recover', None)
        if row.state in {'queued', 'preparing', 'uncertain'} and callable(lookup):
            row = self._recover_dispatch(row, payload, lookup)
            _, project, _ = self._owned_row(row, expected_revision=row.project_revision)
        # Historical receipts remain readable after a revision change. Never
        # touch their files without current authority. Imported READY remains
        # under its own immutable provenance checks in _dto.
        if project.revision == row.project_revision:
            self._verify_generated_ready(row)
        result = self._dto(row, 'status', payload)
        if row.frozen['public']['schema_version'] == 2:
            revision = row.project_revision if 'ready_origin' in result else None
            self._owned_row(row, expected_revision=revision, historical_receipt=True)
        return result

    def seed_pair(self, payload):
        """Issue one detached READY alternate using only the settled donor's inputs."""
        return self._seed_variants('seed_pair', payload)

    def seed_ensemble(self, payload):
        """Publish both launchable members from the same settled donor."""
        return self._seed_variants('seed_ensemble', payload)

    def _seed_variants(self, method, payload):
        payload = validate_payload(method, payload)
        ensemble = method == 'seed_ensemble'
        seeds = payload['seeds'] if ensemble else [payload['alternate_seed']]
        donor = self._row(payload)
        if (donor.state != 'ready' or donor.stage != 'ready' or donor.completed != 100
                or donor.receipt is None or donor.error_code is not None or not donor.model_calls_started
                or donor.attempt_id is None or donor.budget_attempt_id is None or self.account_id is None):
            raise PreparationError('conflict')
        from .native_reddit_preparation import REDDIT_CHECKPOINT

        public = donor.frozen['public']
        donor_options = public['options']
        donor_seed = donor_options['seed']
        if REDDIT_CHECKPOINT in donor_options or donor_seed in seeds:
            raise PreparationError('conflict')
        try:
            validate_receipt(donor.receipt, str(donor.operation_id), public['options']['platforms'])
        except (KeyError, TypeError, ValueError):
            raise PreparationError('preparation_uncertain') from None

        deadline = time.monotonic() + 15
        check = self._source_check(deadline)

        def current_authority():
            check()
            scope, _, retained = self._owned_row(donor, expected_revision=donor.project_revision, check=check)
            if public['schema_version'] == 1 and (
                    retained.name != public['source']['source_name']
                    or retained.text_sha256 != public['source']['source_sha256']
                    or retained.text != donor.frozen['source_text']):
                raise PreparationError('conflict')
            check()
            return scope

        scope = current_authority()
        if ensemble:
            ensemble_id, ids = seed_ensemble_ids(donor.principal, donor.operation_id, payload['idempotency_key'])
        else:
            alternate_id = uuid5(NAMESPACE_URL, 'nexaweave:prepared-seed-pair:v1:' + digest({
                'principal': donor.principal, 'donor': str(donor.operation_id),
                'idempotency_key': payload['idempotency_key'],
            }))
            ids = ((alternate_id, None),)
        if donor.operation_id in {operation for operation, _ in ids}:
            raise PreparationError('conflict')
        members = tuple((self._seed_variant(donor, operation, seed, check), launch)
                        for (operation, launch), seed in zip(ids, seeds, strict=True))

        def publish(*, replay):
            if current_authority() != scope:
                raise PreparationError('conflict')
            ready = []
            for variant, launch in members:
                receipt = self._publish_seed_alternate(donor, variant, replay=replay, check=check)
                member = dict(operation_id=str(variant.operation_id), plan_sha256=variant.plan_sha256,
                              seed=variant.frozen['public']['options']['seed'], receipt=receipt)
                if ensemble:
                    member['launch_id'] = str(launch)
                ready.append(member)
            if current_authority() != scope:
                raise PreparationError('conflict')
            result = dict(schema_version=1, display_graph_id=self.display_graph_id, scope=self.scope_dto,
                project_revision=donor.project_revision, state='ready', idempotency_key=payload['idempotency_key'],
                platforms=public['options']['platforms'],
                donor=dict(operation_id=str(donor.operation_id), plan_sha256=donor.plan_sha256,
                           seed=donor_seed, artifact_sha256=donor.receipt['artifact_sha256']))
            if ensemble:
                result.update(ensemble_id=str(ensemble_id), members=ready)
            else:
                result['alternate'] = ready[0]
            return validate_result(result, self.display_graph_id, self.scope_dto, payload, method)

        if ensemble:
            return self.store.issue_seed_ensemble(donor, self.account_id, scope, payload, ensemble_id, members, publish)
        return self.store.issue_seed_pair(donor, self.account_id, scope, payload, members[0][0].frozen, publish)

    def _seed_variant(self, donor, operation_id, seed, check):
        frozen = deepcopy(donor.frozen)
        alternate_public, alternate_request = frozen['public'], frozen['request']
        alternate_public['operation_id'] = alternate_request['operation_id'] = str(operation_id)
        alternate_public['options']['seed'] = alternate_request['options']['seed'] = seed
        frozen['request'] = validate_payload('plan', alternate_request)
        frozen['plan_identity'] = {key: value for key, value in alternate_public.items() if key != 'plan_sha256'}
        alternate_public['plan_sha256'] = digest(frozen['plan_identity'])
        if alternate_public['schema_version'] == 2:
            try:
                validate_preparation_sources(frozen, check)
            except (KeyError, TypeError, ValueError, UnicodeError):
                raise PreparationError('preparation_uncertain') from None
        return replace(donor, operation_id=operation_id, plan_sha256=alternate_public['plan_sha256'],
                       request_sha256=digest(frozen['request']), frozen=frozen, receipt=None,
                       attempt_id=None, budget_attempt_id=None, model_calls_started=False)

    def _publish_seed_alternate(self, donor, alternate, *, replay, check, project_file=None):
        from nexaweave_execution.native_owned_binding import _regular_bound_file, _safe_ancestors

        if not _safe_ancestors(self.root) or self.root.resolve(strict=True) != self.root or not self.root.is_dir():
            raise PreparationError('preparation_unavailable')
        source = self.root / donor.receipt['simulation_id']
        simulation_id = 'sim_' + alternate.operation_id.hex
        destination = self.root / simulation_id
        if self._artifacts(donor, source) != donor.receipt:
            raise PreparationError('preparation_uncertain')
        contents = {}
        for item in donor.receipt['files']:
            check()
            name = item['name']
            raw = _regular_bound_file(source, name, 2097152)
            if len(raw) != item['size'] or hashlib.sha256(raw).hexdigest() != item['sha256']:
                raise PreparationError('preparation_uncertain')
            if project_file is not None:
                raw = project_file(alternate, name, raw)
                if not 1 <= len(raw) <= 2097152:
                    raise PreparationError('result_too_large')
            elif name in {'state.json', 'simulation_config.json'}:
                data = json.loads(raw)
                data['simulation_id'] = simulation_id
                raw = encoded(data)
                if not 1 <= len(raw) <= 2097152:
                    raise PreparationError('result_too_large')
            contents[name] = raw
        manifest = [dict(name=name, sha256=hashlib.sha256(raw).hexdigest(), size=len(raw))
                    for name, raw in contents.items()]
        receipt = dict(simulation_id=simulation_id, files=manifest,
                       artifact_sha256=digest(dict(schema_version=1, files=manifest)))
        check()
        if not os.path.lexists(destination):
            if replay:
                raise PreparationError('preparation_uncertain')
            with tempfile.TemporaryDirectory(prefix='.seed-pair-', dir=self.root) as staging:
                prepared = Path(staging) / simulation_id
                prepared.mkdir()
                for name, raw in contents.items():
                    check()
                    with (prepared / name).open('xb') as stream:
                        if stream.write(raw) != len(raw):
                            raise PreparationError('preparation_uncertain')
                        stream.flush()
                        os.fsync(stream.fileno())
                    (prepared / name).chmod(0o444)
                if self._artifacts(alternate, prepared) != receipt or os.path.lexists(destination):
                    raise PreparationError('preparation_uncertain')
                check()
                prepared.rename(destination)
        # A complete directory can outlive a rolled-back transaction. Accept it
        # only when all exact bytes and inherited artifact contracts agree.
        if self._artifacts(alternate, destination) != receipt:
            raise PreparationError('preparation_uncertain')
        if project_file is not None:
            # A rollback orphan must be cold. Only an already committed slot
            # can have acquired native output files since publication.
            if not replay and {path.name for path in destination.iterdir()} != set(contents):
                raise PreparationError('preparation_uncertain')
            for name in contents:
                details = (destination / name).lstat()
                if details.st_nlink != 1 or details.st_mode & 0o222:
                    raise PreparationError('preparation_uncertain')
        check()
        return receipt

    @staticmethod
    def _freeze_seed_bridge(root, opts):
        from nexaweave_execution.native_owned_binding import _regular_bound_file

        from .native_reddit_preparation import REDDIT_CHECKPOINT, freeze_reddit_checkpoint

        if not {*TRANSFER_FIELDS, REDDIT_CHECKPOINT, PAIRED_CHECKPOINT_ROUND, 'execution_controls'}.intersection(opts):
            return
        name = 'simulation_config.json'
        config = json.loads(_regular_bound_file(root, name, 2097152))
        if {*TRANSFER_FIELDS, PAIRED_CHECKPOINT_ROUND, 'execution_controls', 'feed_policy_version'}.intersection(config):
            raise PreparationError('preparation_failed')
        try:
            from .feed_policy import freeze
            freeze(opts, config)
            if PAIRED_CHECKPOINT_ROUND in opts:
                config[PAIRED_CHECKPOINT_ROUND] = paired_checkpoint_option(opts, len(config['agent_configs']))
            if DYNAMIC_BRIDGE in opts:
                config[DYNAMIC_BRIDGE] = dynamic_bridge_option(opts, len(config['agent_configs']))
            elif INFORMATION_BRIDGE in opts:
                config[INFORMATION_BRIDGE] = information_bridge_option(
                    opts, opts['platforms'], max_rounds=opts['max_rounds'])
            elif SEED_BRIDGE_INDEX in opts:
                config[SEED_BRIDGE_INDEX] = seed_bridge_index(
                    opts, opts['platforms'], len(validate_native_seed_plan(config)),
                )
            if SEED_BRIDGE_DELAY in opts:
                config[SEED_BRIDGE_DELAY] = seed_bridge_delay(
                    opts, opts['platforms'], max_rounds=opts['max_rounds'],
                )
            freeze_reddit_checkpoint(config, opts)
            validate_bridge_binding(opts, config)
            validate_dynamic_bridge_binding(opts, config)
            validate_paired_checkpoint_binding(opts, config)
        except (ValueError, KeyError, TypeError):
            raise PreparationError('preparation_failed') from None
        raw = encoded(config)
        if len(raw) > 2097152:
            raise PreparationError('preparation_failed')
        sibling = identity = None
        try:
            # Replace the directory entry without opening the old file for writing.
            with tempfile.NamedTemporaryFile(dir=root, prefix='.seed-bridge-', delete=False) as stream:
                sibling = Path(stream.name)
                identity = os.fstat(stream.fileno())
                if stream.write(raw) != len(raw):
                    raise PreparationError('preparation_failed')
            current = sibling.lstat()
            if not os.path.samestat(identity, current) or current.st_size != len(raw):
                raise PreparationError('preparation_failed')
            os.replace(sibling, root / name)
            sibling = None
        finally:
            if sibling is not None and identity is not None:
                try:
                    if os.path.samestat(identity, sibling.lstat()):
                        sibling.unlink()
                except OSError:
                    pass

    def _artifacts(self, row, root):
        from nexaweave_execution.native_owned_binding import _regular_bound_file, _manifest
        from .profile_loader_row import twitter_loader_row
        public = row.frozen['public']
        names = file_names(public['options']['platforms'])
        blobs = {n: _regular_bound_file(root, n, 2097152) for n in names}
        state, config, grounding = (json.loads(blobs[n]) for n in names[:3])
        opts = public['options']
        from .native_reddit_preparation import validate_reddit_checkpoint_config
        try:
            from .feed_policy import validate as validate_policy
            validate_policy(opts, config)
            validate_reddit_checkpoint_config(config, opts)
            validate_bridge_binding(opts, config)
            validate_dynamic_bridge_binding(opts, config)
            validate_paired_checkpoint_binding(opts, config)
        except (ValueError, TypeError, KeyError):
            raise PreparationError('preparation_failed') from None
        ids = [a['source_entity_uuid'] for a in public['actors']]
        sim = 'sim_' + row.operation_id.hex
        if (state.get('status') != 'ready' or state.get('simulation_id') != sim
                or state.get('project_id') != str(row.project_id) or state.get('graph_id') != self.display_graph_id
                or state.get('profiles_count') != len(ids) or state.get('entities_count') != len(ids)
                or state.get('profiles_generated') is not True or state.get('config_generated') is not True
                or config.get('simulation_id') != sim or config.get('project_id') != str(row.project_id)
                or config.get('graph_id') != self.display_graph_id or type(grounding) is not dict or set(grounding) != set(ids)
                or [a.get('entity_uuid') for a in config.get('agent_configs', [])] != ids
                or [a.get('agent_id') for a in config.get('agent_configs', [])] != list(range(len(ids)))
                or [p for p in ('twitter', 'reddit') if state.get('enable_' + p) is True] != public['options']['platforms']
                or any(bool(config.get(p + '_config')) != (p in public['options']['platforms']) for p in ('twitter', 'reddit'))):
            raise PreparationError('preparation_failed')
        nodes = {node['uuid']: node for node in row.frozen['graph']['nodes']}
        for uid in ids:
            node = nodes[uid]
            incident = [edge for edge in row.frozen['graph']['edges']
                        if uid in (edge['source_node_uuid'], edge['target_node_uuid'])]
            expected = {'source_entity_uuid': uid, 'labels': list(node['labels']),
                        'summary': node['summary'], 'attributes': node['attributes'],
                        'episode_ids': list(node['episodes']), 'evidence_ids': list(node['evidence_ids']),
                        'facts': [{'edge_uuid': e['uuid'], 'fact': e['fact'],
                                   'episode_ids': list(e['episodes']), 'evidence_ids': list(e['evidence_ids'])}
                                  for e in incident]}
            if grounding[uid] != expected:
                raise PreparationError('preparation_failed')
        profile_rows = {}
        twitter_header = ['user_id', 'name', 'username', 'user_char', 'description']
        for platform in public['options']['platforms']:
            if platform == 'twitter':
                try:
                    reader = csv.reader(io.StringIO(blobs['twitter_profiles.csv'].decode('utf-8'), newline=''), strict=True)
                    if next(reader, None) != twitter_header:
                        raise PreparationError('preparation_failed')
                    values = list(reader)
                    if any(len(item) != len(twitter_header) for item in values):
                        raise PreparationError('preparation_failed')
                    rows = [dict(zip(twitter_header, item)) for item in values]
                except (csv.Error, UnicodeError):
                    raise PreparationError('preparation_failed') from None
            else:
                rows = json.loads(blobs['reddit_profiles.json'])
            if (type(rows) is not list or any(type(item) is not dict for item in rows)
                    or len(rows) != len(ids) or [str(a.get('user_id')) for a in rows] != [str(i) for i in range(len(ids))]):
                raise PreparationError('preparation_failed')
            if [a.get('name') for a in rows] != [a['name'] for a in public['actors']]:
                raise PreparationError('preparation_failed')
            if (any(type(a.get('username')) is not str or not a['username'].strip() for a in rows)
                    or len({a['username'] for a in rows}) != len(rows)):
                raise PreparationError('preparation_failed')
            if platform == 'twitter' and (any(set(a) != {'user_id', 'name', 'username', 'user_char', 'description'} for a in rows)
                    or any(not a['user_char'].strip() or not a['description'].strip() for a in rows)):
                raise PreparationError('preparation_failed')
            if platform == 'reddit' and any(type(a.get('persona')) is not str or not a['persona'].strip()
                                          or type(a.get('bio')) is not str or not a['bio'].strip() for a in rows):
                raise PreparationError('preparation_failed')
            profile_rows[platform] = rows
        if set(profile_rows) == {'twitter', 'reddit'}:
            for index, (twitter, reddit) in enumerate(zip(profile_rows['twitter'], profile_rows['reddit'])):
                # Reuse the inherited writer's EXACT bio/persona joining and
                # CR/LF normalization; no alternative export format or coercion.
                profile = SimpleNamespace(name=reddit['name'], user_name=reddit['username'],
                                          bio=reddit['bio'], persona=reddit['persona'])
                expected = [str(value) for value in twitter_loader_row(profile, index)]
                if [twitter[key] for key in twitter_header] != expected:
                    raise PreparationError('preparation_failed')
        files = [{'name': n, 'sha256': hashlib.sha256(blobs[n]).hexdigest(), 'size': len(blobs[n])} for n in names]
        receipt = {'simulation_id': sim, 'artifact_sha256': _manifest(root, tuple(names), 2097152), 'files': files}
        validate_receipt(receipt, str(row.operation_id), public['options']['platforms'])
        return receipt

    def generate(self, wire, *, heartbeat=lambda: None, cancelled=lambda: False):
        """Synchronous trusted Temporal activity; cooperative finite client bounds.

        The worker executor owns this call. No detached job or provider SDK is
        created by HTTP. Injected transport must honor finite timeout/no retries.
        """
        from nexaweave_execution.preparation_contracts import PreparationDispatch
        from nexaweave_execution.native_owned_binding import _safe_ancestors
        from .preparation_dependencies import create_knowledge_preparation
        from .simulation_manager import SimulationManager
        dispatch = PreparationDispatch.from_wire(wire)
        if cancelled():
            raise PreparationError('preparation_uncertain')
        self._row(dispatch.to_wire())
        row = self.store.claim(self.principal, dispatch, account_id=self.account_id, ceiling=self.ceiling)
        deadline = time.monotonic() + self.generation_seconds
        client = None
        started = False

        def checkpoint():
            heartbeat()
            if cancelled() or time.monotonic() >= deadline:
                raise PreparationError('preparation_uncertain')
            current = self.store.get(self.principal, dispatch.operation_id, dispatch.plan_sha256)
            if (current.state != 'preparing' or current.attempt_id != dispatch.attempt_id
                    or current.budget_attempt_id != row.budget_attempt_id):
                raise PreparationError('preparation_uncertain')

        def first_call():
            nonlocal started
            if not self.authorization()['model_calls_enabled'] or not self._route_matches(row):
                raise PreparationError('model_calls_disabled')
            self._owned_row(row, expected_revision=row.project_revision, deadline=deadline)
            checkpoint()
            self.budget.start(self.principal, self.account_id, row.operation_id, row.budget_attempt_id)
            started = True
            self.store.update(self.principal, dispatch, stage='generating_profiles', completed=10, calls_started=True)
            if row.frozen['public']['schema_version'] == 2:
                self._owned_row(row, expected_revision=row.project_revision, deadline=deadline)

        try:
            scope, _, retained = self._owned_row(row, expected_revision=row.project_revision, deadline=deadline)
            if (row.frozen['public']['schema_version'] == 1 and retained.text != row.frozen['source_text']
                    or not self.authorization()['model_calls_enabled'] or not self._route_matches(row)):
                raise PreparationError('model_calls_disabled')
            self._check_selected_model_context(row.frozen)
            checkpoint()
            if not _safe_ancestors(self.root) or self.root.resolve(strict=True) != self.root or not self.root.is_dir():
                raise PreparationError('preparation_unavailable')
            attempt = self.root / '_attempts' / row.operation_id.hex / dispatch.attempt_id.hex
            for component in (self.root / '_attempts', self.root / '_attempts' / row.operation_id.hex, attempt):
                if component.exists():
                    if component == attempt or not _safe_ancestors(component) or not component.is_dir():
                        raise PreparationError('preparation_unavailable')
                else:
                    component.mkdir()
                if not _safe_ancestors(component):
                    raise PreparationError('preparation_unavailable')
            if row.frozen['public']['schema_version'] == 2:
                self._owned_row(row, expected_revision=row.project_revision, deadline=deadline)
            client = self._new_client(dispatch.attempt_id)
            bounded = BoundedChat(client, checkpoint=checkpoint, first_call=first_call,
                                  deadline=deadline, max_calls=len(row.frozen['public']['actors']) * 3 + 4)
            self._bind_requests(client, row, bounded, cancelled)
            dependencies = create_knowledge_preparation(self.reader, self.display_graph_id,
                chat_client=bounded, model_name=self.model_name, base_url=self.base_url,
                frozen_graph=validate_graph(row.frozen['graph'], self.display_graph_id),
                selected_entity_uuids=[a['source_entity_uuid'] for a in row.frozen['public']['actors']],
                require_complete_document=row.frozen['public']['schema_version'] == 2,
                selected_passages='source_context' in row.frozen['public']['options'])
            manager = SimulationManager(preparation=dependencies, simulation_data_dir=attempt)
            opts = row.frozen['public']['options']
            state = manager.create_simulation(str(row.project_id), self.display_graph_id,
                enable_twitter='twitter' in opts['platforms'], enable_reddit='reddit' in opts['platforms'],
                trusted_simulation_id='sim_' + row.operation_id.hex)

            def progress(stage, percent, *args, **kwargs):
                checkpoint()
                offsets = {'reading': (0, 10), 'generating_profiles': (10, 60), 'generating_config': (70, 20)}
                offset, span = offsets[stage]
                self.store.update(self.principal, dispatch, stage=stage, completed=offset + int(percent * span / 100))

            manager.prepare_simulation(state.simulation_id, opts['simulation_requirement'], row.frozen['source_text'],
                                       defined_entity_types=opts['types'], parallel_profile_count=1, progress_callback=progress)
            checkpoint()
            self.store.update(self.principal, dispatch, stage='publishing', completed=95)
            source = attempt / state.simulation_id
            self._freeze_seed_bridge(source, opts)
            if row.frozen['public']['schema_version'] == 2:
                self._owned_row(row, expected_revision=row.project_revision, deadline=deadline)
            receipt = self._artifacts(row, source)
            if row.frozen['public']['schema_version'] == 2:
                self._owned_row(row, expected_revision=row.project_revision, deadline=deadline)
            destination = self.root / state.simulation_id
            # Exclusive directory creation. Partial/orphan publication is never
            # authoritative; it is preserved and cannot be overwritten/retried.
            shutil.copytree(source, destination)
            for name in file_names(opts['platforms']):
                path = destination / name
                with path.open('rb+') as stream:
                    os.fsync(stream.fileno())
                path.chmod(0o444)
            if self._artifacts(row, destination) != receipt:
                raise PreparationError('preparation_uncertain')
            checkpoint()
            # Close the transport before READY; failure quarantines the result.
            requests = getattr(client, "_requests", None)
            closed = self._close_client(dispatch.attempt_id, client)
            client = None
            if not closed:
                raise PreparationError('preparation_uncertain')
            checkpoint()
            self._owned_row(row, expected_revision=row.project_revision, deadline=deadline)
            self.budget.settle_prepared(self.principal, self.account_id, scope, row.operation_id,
                row.budget_attempt_id, row.plan_sha256, receipt['artifact_sha256'])
            checkpoint()
            self._owned_row(row, expected_revision=row.project_revision, deadline=deadline)
            checkpoint()
            self.store.update(self.principal, dispatch, state='ready', stage='ready', completed=100, receipt=receipt)
            from .native_metering import GenerationRequests
            if type(requests) is GenerationRequests:
                requests.finish_paid(receipt['artifact_sha256'])
            return {'schema_version': 1, 'operation_id': str(row.operation_id),
                    'plan_sha256': row.plan_sha256, 'state': 'ready', 'artifact_sha256': receipt['artifact_sha256']}
        except BaseException:
            # Started uncertainty holds the full ceiling. Even if the activity
            # dies here, preparing+attempt fence blocks restart dispatch.
            try:
                if started:
                    self.budget.mark_uncertain(self.principal, self.account_id, row.operation_id,
                                                row.budget_attempt_id, 'dispatch_uncertain')
                else:
                    self.budget.release_undispatched(self.principal, self.account_id, row.operation_id, row.budget_attempt_id)
            except Exception:
                pass
            try:
                self.store.update(self.principal, dispatch, state='uncertain' if started else 'failed',
                                  stage='uncertain' if started else 'failed',
                                  error_code='preparation_uncertain' if started else 'preparation_failed')
            except Exception:
                pass
            raise PreparationError('preparation_uncertain' if started else 'preparation_failed') from None
        finally:
            if client is not None:
                self._close_client(dispatch.attempt_id, client)

    def bind_native(self, payload, *, run_id, runtime_sha256, model_factory):
        """Trusted only: reauthorize READY/project BEFORE inspecting any files."""
        from nexaweave_execution.native_owned_binding import NativeOwnedSessionFactory
        from nexaweave_execution.native_run_contracts import NativeRunRequest
        import pickle
        payload = validate_payload('status', payload)
        row = self._row(payload)
        self._owned_row(row, expected_revision=row.project_revision)
        if row.state != 'ready' or row.receipt is None:
            raise PreparationError('conflict')
        opts = row.frozen['public']['options']
        validate_receipt(row.receipt, str(row.operation_id), opts['platforms'])
        if opts['max_rounds'] > 24:
            raise PreparationError('conflict')
        request = NativeRunRequest.from_wire({'schema_version': 1, 'principal': self.principal,
            'project_id': str(row.project_id), 'project_revision': row.project_revision,
            'simulation_id': row.receipt['simulation_id'], 'run_id': str(run_id),
            'artifact_sha256': row.receipt['artifact_sha256'], 'runtime_sha256': runtime_sha256,
            'platforms': opts['platforms'], 'seed': opts['seed'], 'max_rounds': opts['max_rounds']})
        if not callable(model_factory) or len(pickle.dumps(model_factory)) > 65536:
            raise PreparationError('preparation_unavailable')
        root = self.root / ('sim_' + row.operation_id.hex)
        if self._artifacts(row, root) != row.receipt:
            raise PreparationError('preparation_uncertain')
        if row.frozen['public']['schema_version'] == 2:
            self._owned_row(row, expected_revision=row.project_revision)
        factory = NativeOwnedSessionFactory(str(root), self.display_graph_id, request.simulation_id,
            self.principal, str(row.project_id), row.project_revision, request.platforms,
            request.seed, request.max_rounds, runtime_sha256, model_factory)
        factory.validate(request)
        if row.frozen['public']['schema_version'] == 2:
            self._owned_row(row, expected_revision=row.project_revision)
        return request, factory
