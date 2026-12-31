"""Owned multi-run plans. No alternate scheduler, ledger or model credentials."""
from collections import Counter, defaultdict
import os
from uuid import UUID

from .native_launch_client import NativeLaunchError, validate_payload
from .preparation_client import canonical, digest, integer, sha, uuid_string

MAX_REQUEST = 16384
MAX_RESPONSE = 2 * 1024 * 1024
_TERMINAL = {'failed', 'cancelled', 'completed'}
_FIELDS = {'seed': 'seed', 'population': 'actors', 'horizon': 'rounds'}
_QUERY = ('left', 'right', 'language', 'question', 'parent_revision')


def _require(condition, code='conflict'):
    if not condition:
        raise NativeLaunchError(code)


def _text(value, limit):
    if (type(value) is not str or not value or value.strip() != value or len(value) > limit
            or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in value)):
        raise ValueError
    value.encode('utf8')


def _design(value):
    _text(value['title'], 120)
    factor = _FIELDS[value['factor']]
    specs = value['members']
    if type(specs) is not list or not 2 <= len(specs) <= 16:
        raise ValueError
    blocks = defaultdict(Counter)
    for spec in specs:
        if type(spec) is not dict or set(spec) != {*_FIELDS.values(), 'model'}:
            raise ValueError
        integer(spec['actors'], 2, 8)
        integer(spec['rounds'], 1, 24)
        integer(spec['seed'], 0, 4294967295)
        _text(spec['model'], 128)
        for field in ('actors', 'rounds', 'model'):
            if field != factor and field != 'seed' and spec[field] != specs[0][field]:
                raise ValueError
        blocks[spec['seed']][spec[factor]] += 1
    if factor != 'seed':
        # Matched blocks require the same treatments and replicate counts.
        first = next(iter(blocks.values()))
        if len(first) < 2 or any(block != first for block in blocks.values()):
            raise ValueError
    validate_payload('plan', dict(schema_version=1, launch_id=value['experiment_id'],
                                  preparation=value['preparation']))


def validate(value):
    try:
        action = value['action']
        if action == 'list':
            if set(value) not in ({'action'}, {'action', 'offset'}):
                raise ValueError
            integer(value.get('offset', 0), 0, 1000000)
            return value
        uuid_string(value['experiment_id'])
        keys = {'action', 'experiment_id'}
        if action == 'plan':
            keys.update(('title', 'factor', 'preparation', 'members'))
            _design(value)
        elif action in ('advance', 'cancel'):
            keys.update(('ordinal', 'revision'))
            sha(value['revision'])
            integer(value['ordinal'], 0 if action == 'cancel' else 1, 16)
        elif action == 'report':
            keys.update(('revision', *_QUERY))
            sha(value['revision'])
            for key in ('left', 'right'):
                integer(value[key], 1, 16)
            if (value['left'] == value['right'] or value['language'] not in ('en', 'ms', 'zh')
                    or value['question'] not in ('summary', 'challenge', 'followup')):
                raise ValueError
            if value['question'] == 'summary':
                if value['parent_revision'] is not None:
                    raise ValueError
            else:
                sha(value['parent_revision'])
        elif action == 'read':
            keys.add('digest')
            sha(value['digest'])
        elif action != 'open':
            raise ValueError
        if set(value) != keys:
            raise ValueError
        return value
    except (TypeError, ValueError, KeyError, UnicodeError, RecursionError):
        raise NativeLaunchError('invalid_request') from None


def _ref(member):
    return dict(schema_version=1, launch_id=member['launch_id'], launch_sha256=member['launch_sha256'])


def _models(host):
    return [host.model_label] if host.authorization()['model_calls_enabled'] else []


def _create(host, store, conn, value):
    from .experiment_variants import prepare
    _require(os.environ.get('NEXAWEAVE_DISABLE_EXPERIMENTS') != '1', 'model_calls_disabled')
    key = value['experiment_id']
    donor, _ = host._preparation(value['preparation'])
    public = donor.frozen['public']
    specs = value['members']
    _require(all(spec['rounds'] <= public['options']['max_rounds'] for spec in specs), 'invalid_request')
    available = _models(host)
    _require(all(item['model'] in available for item in specs), 'model_calls_disabled')
    payloads = prepare(host, donor, key, specs)
    _require(len(payloads) == len(specs))
    roster, seen = [], Counter()
    for index, (spec, payload) in enumerate(zip(specs, payloads, strict=True), 1):
        dto = host.plan(payload)
        req = dto['request']
        _require(req['seed'] == spec['seed'] and req['max_rounds'] == spec['rounds']
                 and req['project_revision'] == donor.project_revision
                 and req['project_id'] == str(donor.project_id)
                 and req['platforms'] == public['options']['platforms']
                 and dto['model_label'] == spec['model'] and dto['ceiling_microusd']
                 and dto['authorization']['model_calls_enabled'], 'model_calls_disabled')
        seen[digest(spec)] += 1
        roster.append(dict(**spec, ordinal=index, replicate=seen[digest(spec)],
                           launch_id=payload['launch_id'], launch_sha256=dto['launch_sha256'],
                           artifact_sha256=req['artifact_sha256'], ceiling_microusd=dto['ceiling_microusd']))
    _require(len({m['launch_id'] for m in roster}) == len(roster))
    total = sum(int(m['ceiling_microusd']) for m in roster)
    _require(total <= 2**63-1, 'budget_denied')
    return store.save(conn, dict(version=1, experiment_id=key, title=value['title'], factor=value['factor'],
        project_id=str(donor.project_id), project_revision=donor.project_revision, scope_sha256=store.binding[2],
        preparation=value['preparation'], source_sha256=digest(public), runtime_sha256=host.runtime_sha256,
        platforms=public['options']['platforms'], account_id=str(host.account_id), request_sha256=digest(value),
        members=roster, ceiling_microusd=str(total), limits=host.limits))


def _authority(host, body):
    donor, _ = host._preparation(body['preparation'])
    _require(str(donor.project_id) == body['project_id'] and donor.project_revision == body['project_revision']
             and digest(donor.frozen['public']) == body['source_sha256']
             and (host.account_id is None or str(host.account_id) == body['account_id']), 'not_found')
    return donor


def _row(host, body, member):
    row = host._row(_ref(member))
    req = row.request
    identity = row.frozen['identity']
    _require(str(req.project_id) == body['project_id'] and req.project_revision == body['project_revision']
             and req.seed == member['seed'] and req.max_rounds == member['rounds']
             and list(req.platforms) == body['platforms'] and req.runtime_sha256 == body['runtime_sha256']
             and req.artifact_sha256 == member['artifact_sha256'] and req.source_run_id is None
             and identity['model_label'] == member['model'] and identity['limits'] == body['limits']
             and identity['ceiling_microusd'] == member['ceiling_microusd']
             and row.frozen['configuration']['account_id'] == body['account_id'])
    return row


def _view(host, store, conn, body):
    from nexaweave_execution.budget import BudgetLedger
    _authority(host, body)
    members = []
    account = UUID(body['account_id'])
    for member in body['members']:
        row = _row(host, body, member)
        prior = BudgetLedger._row(conn, account, row.run_id)
        if row.dispatch_claimed and (row.state not in _TERMINAL or row.workflow is None
                                     or (row.receipt and prior and prior.state.value == 'started')):
            host.status(_ref(member))
            row = _row(host, body, member)
        state = row.state
        if row.dispatch_claimed and row.workflow is None and state not in ('failed', 'cancelled'):
            state = 'uncertain'
        budget = BudgetLedger._row(conn, account, row.run_id)
        charge = 'none'
        if budget:
            _require(budget.ceiling_microusd == int(member['ceiling_microusd']))
            charge = {'started': 'reserved', 'uncertain': 'held'}.get(budget.state.value, budget.state.value)
        if row.receipt is not None:
            _require(budget is not None and row.budget_attempt_id == budget.attempt_id)
        cleanup = host.local_cleanup_state(row.run_id) if row.dispatch_claimed else 'unknown'
        started = False
        if row.dispatch_claimed:
            from nexaweave_execution.native_run_contracts import NativeRunDenied
            try:
                native = host.native.get(host.principal, row.run_id)
                _require(native.request == row.request)
                started = native.child is not None
            except NativeRunDenied:
                _require(row.receipt is None)
                started = None
        progress, graph = {}, 'unknown'
        if started and getattr(host, 'activity', None) is not None:
            positions = host.activity.journal.progress(row.request)
            progress = {p: positions[p] for p in row.request.platforms}
            if any(v['blocked'] for v in progress.values()):
                graph = 'blocked'
            elif any(v['pending'] for v in progress.values()):
                graph = 'pending'
            elif all(v['latest'] and v['verified'] == v['latest'] for v in progress.values()):
                graph = 'verified'
        members.append(dict(member, state=state, charge=charge, cancel_requested=row.cancel_requested,
                            admitted=row.dispatch_claimed, started=started,
                            cleanup_pending=cleanup in ('pending', 'running'), graph=graph, progress=progress))
    from nexaweave_execution.spending import account_totals
    from nexaweave_execution.budget import personal_flash
    cap = BudgetLedger._account(conn, host.principal, account)[3]
    uncapped = personal_flash(account)
    accounted, reserved, held, confirmed, _ = account_totals(conn, account)
    _require(uncapped or accounted + reserved + held <= cap, 'budget_denied')
    reports = store.reports(conn, body['experiment_id'])
    return dict({k: v for k, v in body.items() if k not in ('account_id', 'request_sha256')},
                members=members, reports=reports[:100], more_reports=len(reports) > 100,
                available_microusd=None if uncapped else str(cap - accounted - reserved - held), reserved_microusd=str(reserved),
                confirmed_microusd=str(confirmed) if confirmed is not None else None, held_microusd=str(held))


def _mutate(host, store, conn, body, value):
    plan = _view(host, store, conn, body)
    ordinal = value['ordinal']
    _require(ordinal <= len(plan['members']), 'invalid_request')
    if value['action'] == 'cancel':
        for member in plan['members']:
            if ordinal in (0, member['ordinal']) and member['state'] not in _TERMINAL:
                host.cancel(_ref(member))
    else:
        member = plan['members'][ordinal - 1]
        if member['state'] != 'planned':
            return plan
        _require(os.environ.get('NEXAWEAVE_DISABLE_EXPERIMENTS') != '1', 'model_calls_disabled')
        _require(all(item['state'] in _TERMINAL and not item['cleanup_pending']
                     and item['charge'] in ('none', 'released', 'settled')
                     for item in plan['members'][:ordinal - 1]), 'busy')
        _require(member['model'] == host.model_label, 'model_calls_disabled')
        # Each immutable slot has exactly one launch and fixed ceiling. The native
        # ledger claims the allocation inside the shared project transaction.
        host.start(_ref(member), controlled=True)
    return _view(host, store, conn, body)


def _projection(side):
    return dict(graph=side['graph'], coverage=side['coverage'],
                states=[event['graph_state'] for event in side['_journal']])


def _restore_projection(side, history):
    """Never upgrade an old native-only report as the graph catches up."""
    if history['graph']['state'] == 'verified':
        _require(_projection(side) == history)
    else:
        _require(history['graph']['total'] == side['graph']['total'])
        for event, old in zip(side['_journal'], history['states'], strict=True):
            _require(old != 'verified' or event['graph_state'] == 'verified')
            event['graph_state'] = old
        side['graph'] = history['graph']
        side['coverage'] = history['coverage']


def _report(host, store, conn, body, value):
    from .controlled_report import build_report
    from .experiment_recording import _load
    from .native_observations_client import NativeObservationsError
    key = body['experiment_id']
    saved = None
    if value['action'] == 'read':
        saved = store.read(conn, key, value['digest'])
        _require(saved is not None, 'not_found')
        snapshot, raw = saved
        query = snapshot['query']
    else:
        query = {k: value[k] for k in _QUERY}
    _require(max(query['left'], query['right']) <= len(body['members']), 'invalid_request')
    parent = None
    if query['parent_revision']:
        parent = store.read(conn, key, query['parent_revision'])
        _require(parent is not None and parent[0]['query'] == dict(query, question='summary', parent_revision=None))
    if not saved and not parent:
        plan = _view(host, store, conn, body)
        for name in ('reports', 'more_reports', 'available_microusd', 'held_microusd',
                     'reserved_microusd', 'confirmed_microusd'):
            plan.pop(name)
        snapshot = dict(query=query, plan=plan, projections={})
    else:
        if not saved:
            snapshot = dict(parent[0], query=query)
        plan = snapshot['plan']
        _require(plan['revision'] == body['revision'] and plan['experiment_id'] == key)
    # Historical omissions stay omitted even after a new run finishes. No new
    # evidence is allowed to enter the revision through follow-up or reopen.
    _authority(host, body)
    sides, checked = {}, []
    try:
        for slot, pinned in zip(body['members'], plan['members'], strict=True):
            _require(all(pinned[k] == v for k, v in slot.items()))
            row = _row(host, body, slot)
            host._current(row)
            checked.append(row)
            if pinned['state'] == 'completed':
                _require(row.state == 'completed' and row.workflow is not None)
                side = _load(host, row, verify=True, persist=saved is None and parent is None)
                _require(side['manifest']['artifact_sha256'] == slot['artifact_sha256'])
                sides[slot['ordinal']] = side
                if saved or parent:
                    _require(pinned['recording_revision'] == side['revision'])
                    _restore_projection(side, snapshot['projections'][str(slot['ordinal'])])
                else:
                    snapshot['projections'][str(slot['ordinal'])] = _projection(side)
                    pinned.update(recording_revision=side['revision'], graph=side['graph']['state'])
            elif pinned['state'] in _TERMINAL or not (saved or parent):
                _require(row.state == pinned['state'] or pinned['state'] == 'uncertain')
        result = build_report(plan, sides, **query)
    except NativeObservationsError as error:
        raise NativeLaunchError('result_too_large' if error.code == 'result_too_large' else 'conflict') from None
    _require(result['digest'] == digest({k: v for k, v in result.items() if k != 'digest'}))
    encoded = canonical(result)
    _require(len(encoded) + 64 <= MAX_RESPONSE, 'result_too_large')
    if saved:
        _require(result['digest'] == value['digest'] and encoded == raw)
    else:
        if parent:
            _require(parent[0]['plan'] == plan)
        store.publish(conn, key, result['digest'], snapshot, encoded)
    # Refuse a mixed snapshot on a concurrent status update or change of access.
    from nexaweave_execution import activity_journal as journal
    _authority(host, body)
    for slot, original in zip(body['members'], checked, strict=True):
        _require(_row(host, body, slot) == original)
        if original.dispatch_claimed:
            try:
                origin = journal._authority(conn, original.request, host.scope_dto)
                state = conn.execute('SELECT tombstoned FROM mf_knowledge.scopes '
                                     'WHERE group_id=%s FOR SHARE', (origin.scope.group_id,)).fetchone()
                _require(state is None or state == (False,), 'not_found')
            except journal.ActivityError:
                raise NativeLaunchError('not_found') from None
    return result


def execute(host, value):
    from nexaweave_execution.controlled_store import ExperimentStore
    store = ExperimentStore(host.connect, host.principal, host.scope_dto, host.display_graph_id)
    action = value['action']
    key = value.get('experiment_id')
    try:
        with store.session(key if action in ('plan', 'advance', 'cancel') else None) as conn:
            if action == 'list':
                plans = []
                rows = store.history(conn, value.get('offset', 0))
                for ident, in rows[:50]:
                    body = store.find(conn, ident)
                    try:
                        _authority(host, body)
                    except Exception:
                        # Do not return a historical name if its source is no longer authorized.
                        continue
                    plans.append({k: body[k] for k in ('experiment_id', 'title', 'revision')})
                return dict(plans=plans, models=_models(host), more=len(rows) > 50)
            body = store.find(conn, key)
            if action == 'plan':
                if body is None:
                    body = _create(host, store, conn, value)
                else:
                    _require(body['request_sha256'] == digest(value))
            _require(body is not None, 'not_found')
            _require(value.get('revision', body['revision']) == body['revision'])
            _authority(host, body)
            if action in ('advance', 'cancel'):
                return _mutate(host, store, conn, body, value)
            if action in ('report', 'read'):
                return _report(host, store, conn, body, value)
            return _view(host, store, conn, body)
    except BlockingIOError:
        raise NativeLaunchError('busy') from None
    except ValueError:
        raise NativeLaunchError('conflict') from None
