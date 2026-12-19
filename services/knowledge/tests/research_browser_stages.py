"""Closed stage orders and phase limits for the owned research browser."""
ONTOLOGY = ('ontology-review', 'ontology-plan', 'ontology-execute', 'ontology-recover')
PAIRED_STAGES = ('connect', *ONTOLOGY, 'preparation-plan', 'preparation-start', 'preparation-ready',
          'native-start', 'native-ready', 'report-start', 'report-read',
          'pdf-read-after-restart', 'close')
PAIRED_SECONDS = (60, 60, 60, 120, 60, 60, 60, 60, 60, 180, 180, 120, 60, 15)
FAILURE_PHASES = frozenset(('browser-launch', 'page-load', 'graph-connect',
    'source-catalog', 'source-inspect', 'pdf-metadata', 'pdf-download', 'protocol', 'close', *ONTOLOGY))
LAUNCH_ERRORS = frozenset(('launch-timeout', 'executable-missing', 'permission-refused',
    'sandbox-refused', 'browser-closed', 'context-create-failed', 'page-create-failed', 'launch-unknown',
    'namespace-refused', 'runtime-library-missing', 'crashpad-database-missing',
    'profile-lock-refused', 'runtime-resource-refused', 'browser-process-sigtrap',
    'browser-process-sigabrt', 'browser-process-exit1', 'cdp-protocol-refused'))
_SINGLE_STAGES = PAIRED_STAGES[:PAIRED_STAGES.index('report-start')] + ('close',)
_SINGLE_SECONDS = PAIRED_SECONDS[:PAIRED_STAGES.index('report-start')] + (PAIRED_SECONDS[-1],)


_FORK = ('native-fork-review', 'native-fork-start', 'native-fork-ready')
_PAIRED_CHECKPOINT = ('paired-capture-review', 'paired-capture-start', 'paired-capture-ready',
    'paired-continue-review', 'paired-continue-start', 'paired-continue-ready',
    'paired-inspect-twitter', 'paired-inspect-reddit')
_REDDIT_INSPECT = ('reddit-inspect', 'reddit-inspect-next')
_REDDIT_CHECKPOINT = ('reddit-capture-review', 'reddit-capture-start', 'reddit-capture-ready',
    'reddit-continue-review', 'reddit-continue-start', 'reddit-continue-ready', *_REDDIT_INSPECT)


def browser_stages(twitter_only, *, fork=False, paired=False, reddit_checkpoint=False):
    if reddit_checkpoint:
        return (_SINGLE_STAGES[:-3] + _REDDIT_CHECKPOINT + ('close',),
                _SINGLE_SECONDS[:-3] + (60,) * 6 + (30, 30, 15))
    if paired:
        return (_SINGLE_STAGES[:-3] + _PAIRED_CHECKPOINT + ('close',),
                _SINGLE_SECONDS[:-3] + (60,) * len(_PAIRED_CHECKPOINT) + (15,))
    if fork:
        return _SINGLE_STAGES[:-1] + _FORK + ('close',), _SINGLE_SECONDS[:-1] + (60, 60, 60, 15)
    return (_SINGLE_STAGES, _SINGLE_SECONDS) if twitter_only else (PAIRED_STAGES, PAIRED_SECONDS)


def configure_browser_mode(session, single_platform, fork, paired, reddit_checkpoint, require):
    require(single_platform in (None, 'twitter', 'reddit') and (not fork or single_platform == 'twitter'))
    require(not paired or single_platform is None)
    require(not reddit_checkpoint or (single_platform == 'reddit' and not fork and not paired))
    session.single_platform, session.fork, session.paired = single_platform, fork, paired
    session.reddit_checkpoint = reddit_checkpoint
    session.reddit_requests = set()
    session.stages, session.seconds = browser_stages(
        single_platform is not None, fork=fork, paired=paired, reddit_checkpoint=reddit_checkpoint)


def browser_args(session):
    if session.reddit_checkpoint:
        return ['--reddit-checkpoint']
    if session.paired:
        return ['--paired-checkpoint']
    if session.fork:
        return ['--twitter-fork']
    return [f'--{session.single_platform}-only'] if session.single_platform else []


def browser_route(session, stage):
    graph = session.prep.display_graph_id
    if stage in (*_PAIRED_CHECKPOINT, *_REDDIT_CHECKPOINT):
        if stage.startswith('paired-inspect-') or stage in _REDDIT_INSPECT:
            return '/api/native-observations/page/' + graph
        method = {'review': 'plan', 'start': 'start', 'ready': 'status'}[stage.rsplit('-', 1)[-1]]
        return '/api/native-launch/' + method + '/' + graph
    if stage == 'pdf-read-after-restart':
        return '/api/source/original/' + graph + '/' + session.selected.revisions[0]
    return {
        'ontology-review': '/api/source/ontology/' + graph,
        'ontology-plan': '/api/source/ingestion/plan/' + graph,
        'ontology-execute': '/api/source/ingestion/execute/' + graph,
        'ontology-recover': '/api/source/ingestion/operation/' + graph + '/' +
            (session.ontology_plan or {}).get('operation_id', ''),
        'preparation-plan': '/api/preparation/' + graph + '/plan',
        'preparation-start': '/api/preparation/' + graph + '/start',
        'preparation-ready': '/api/preparation/' + graph + '/status',
        'native-start': '/api/native-launch/start/' + graph,
        'native-ready': '/api/native-launch/status/' + graph,
        'native-fork-review': '/api/native-launch/plan/' + graph,
        'native-fork-start': '/api/native-launch/start/' + graph,
        'native-fork-ready': '/api/native-launch/status/' + graph,
        'report-start': '/api/connected-report/start/' + graph,
        'report-read': '/api/connected-report/read/' + graph,
    }.get(stage)


def browser_mutation(session, path):
    graph = session.prep.display_graph_id
    native = '/api/native-launch/'
    report = '/api/connected-report/'
    stage = session.active
    allowed = {
        'ontology-execute': (session._route('ontology-execute'),),
        'preparation-plan': (browser_route(session, 'preparation-plan'),),
        'preparation-start': (browser_route(session, 'preparation-start'),),
        'native-start': (native + 'plan/' + graph, native + 'start/' + graph),
        'report-start': (report + 'plan/' + graph, report + 'start/' + graph),
    }
    key = path
    if session.fork and path.startswith(native):
        # Each launch gets one Plan and one explicit Start, in separate stages.
        allowed.update({
            'native-fork-review': (native + 'fork-preview/' + graph, native + 'plan/' + graph),
            'native-fork-start': (native + 'start/' + graph,),
        })
        key = stage, path
    if (session.paired or session.reddit_checkpoint) and path.startswith(native):
        mode_stages = _PAIRED_CHECKPOINT if session.paired else _REDDIT_CHECKPOINT
        for checkpoint_stage in mode_stages:
            if checkpoint_stage.endswith(('-review', '-start')):
                allowed[checkpoint_stage] = (browser_route(session, checkpoint_stage),)
        key = stage, path
    session.mutations[key] = session.mutations.get(key, 0) + 1
    return path in allowed.get(stage, ()) and session.mutations[key] == 1


def checkpoint_request(session, request):
    if (not session.reddit_checkpoint or request.method == 'OPTIONS'
            or not request.path.startswith(('/api/native-launch/', '/api/native-observations/'))):
        return None
    with session.lock:
        stage = session.active
        if (stage in _REDDIT_CHECKPOINT and stage not in session.reddit_requests
                and request.method == 'POST' and request.path == browser_route(session, stage)
                and not request.query_string
                and request.headers.getlist('Authorization') == ['Bearer ' + session.token]):
            session.reddit_requests.add(stage)
            return None
    session._failure('research_browser_reddit_checkpoint_request_refused')
    return {'success': False, 'error': {'code': 'conflict'}}, 409


def fork_result(session, stage, events, reply, require):
    """Bind each driver reply to ordered responses from the protected Flask host."""

    prefix = '/api/native-launch/'
    graph = session.prep.display_graph_id
    native = [(path, value) for _, path, value in events if path.startswith(prefix)]
    route = browser_route(session, stage)
    values = [value for _, value in native]
    paths = [path for path, _ in native]
    if stage == 'native-fork-review':
        require(paths == [prefix + 'fork-preview/' + graph, route])
        declaration, plan = values
        parent = session.references['native-ready']
        require(declaration['schema_version'] == plan['schema_version'] == 3
                and plan['state'] == 'planned' and plan['receipt'] is None
                and plan['request']['run_id'] == declaration['launch_id'] != parent['launch_id']
                and plan['checkpoint'] == declaration['checkpoint']
                and plan['checkpoint']['source_run_id'] == parent['launch_id']
                and plan['checkpoint']['checkpoint_sha256'] == parent['evidence_sha256']
                and plan['checkpoint']['mode'] == 'fork'
                and plan['checkpoint']['intervention']['kind'] == 'swap_active_actor_v1'
                and all(plan['preparation'][key] == value for key, value in declaration['preparation'].items()))
        result = plan
    elif stage == 'native-fork-start':
        require(paths == [route] and reply['proof'] == {'dispatches': 1})
        result, = values
    else:
        require(stage == 'native-fork-ready' and paths == [route, route])
        result, parent = values
        known = session.references['native-ready']
        require(parent['request']['run_id'] == known['launch_id']
                and parent['launch_sha256'] == known['launch_sha256']
                and parent['receipt']['evidence_sha256'] == known['evidence_sha256'])
    session._reference(stage, result, reply)
    if stage != 'native-fork-review':
        require(session.references[stage] == session.references['native-fork-review'])
    return (result, parent) if stage == 'native-fork-ready' else result


def paired_result(session, stage, events, reply, require):
    """Bind the browser's selected run and rendered page to the Flask witness."""
    witnessed = [(path, data) for _, path, data in events
                 if path.startswith(('/api/native-launch/', '/api/native-observations/'))]
    mode, version, platforms, rounds = ('reddit', 4, ['reddit'], 1) if session.reddit_checkpoint else (
        'paired', 5, ['twitter', 'reddit'], getattr(session, 'paired_checkpoint_rounds', 2))
    require(rounds in ((1,) if session.reddit_checkpoint else (2, 3)))
    route = browser_route(session, stage)
    if stage == 'paired-continue-review' and rounds == 3:
        expected = ['/api/native-launch/' + key + '/' + session.prep.display_graph_id
                    for key in ('history', 'reopen', 'plan')]
        require([path for path, _ in witnessed] == expected)
        require(reply['proof'] == {'rediscovered': session.references['paired-capture-ready']})
        require(witnessed[1][1]['continuation'] is None)
        _, data = witnessed[-1]
    elif stage.startswith('paired-inspect-'):
        require(1 <= len(witnessed) <= 4 and all(path == route for path, _ in witnessed))
        _, data = witnessed[0]
        total = data['total_records']
        require(type(total) is int and 1 <= total <= 64)
        offset = 0
        for _, page in witnessed:
            count = min(20, total - offset)
            require(0 < count == len(page['records']) and page['offset'] == offset
                    and page['limit'] == 20 and page['platform'] == data['platform']
                    and page['schema_version'] == version and page['total_records'] == total
                    and page['manifest'] == data['manifest'] and page['counts'] == data['counts']
                    and all(page['launch'][key] == data['launch'][key] for key in
                            ('request', 'launch_sha256', 'preparation', 'workflow', 'receipt'))
                    and [r['index'] for r in page['records']] == list(range(offset, offset + count)))
            offset += count
            require(page['next_offset'] == (offset if offset < total else None))
        require(offset == total)
    else:
        require(len(witnessed) == 1 and witnessed[0][0] == route)
        _, data = witnessed[0]
    inspecting = stage in _REDDIT_INSPECT or stage.startswith('paired-inspect-')
    launch = data['launch'] if inspecting else data
    wire = launch['request']
    continuing = inspecting or stage.startswith(mode + '-continue-')
    require(launch['schema_version'] == version and wire['schema_version'] == (version if continuing else 1)
            and wire['platforms'] == platforms and wire['seed'] == 7 and wire['max_rounds'] == rounds
            and launch['preparation'] == session.references['preparation-ready'])
    reference = dict(launch_id=wire['run_id'], launch_sha256=launch['launch_sha256'])
    lineage = {'mode': 'capture'}
    if continuing:
        capture = session.references[mode + '-capture-ready']
        lineage = dict(mode='continue', source_run_id=capture['launch_id'],
                       checkpoint_sha256=capture['evidence_sha256'])
        require(wire['run_id'] != capture['launch_id'] and wire['source_run_id'] == lineage['source_run_id']
                and wire['checkpoint_sha256'] == lineage['checkpoint_sha256'])
    require(launch['checkpoint'] == lineage)
    if not stage.endswith('-review'):
        reviewed = mode + ('-continue-review' if continuing else '-capture-review')
        require(reference == session.references[reviewed])
    proof = reply['proof']
    if stage.endswith('-review'):
        require(launch['state'] == 'planned' and launch['workflow'] is None and launch['receipt'] is None)
    elif stage.endswith('-start'):
        require(proof == {'dispatches': 1} and launch['workflow'] is not None)
    else:
        receipt = launch['receipt']
        require(launch['state'] == receipt['outcome'] == 'completed' and launch['workflow'] is not None
                and not launch['cancel_requested'] and receipt['run_id'] == wire['run_id'])
        reference['evidence_sha256'] = receipt['evidence_sha256']
        if continuing:
            require(reference['evidence_sha256'] != lineage['checkpoint_sha256'])
    if stage in _REDDIT_INSPECT:
        settled = session.references['reddit-continue-ready']
        offset, count, next_offset = (0, 3, 3) if stage == _REDDIT_INSPECT[0] else (3, 1, None)
        selector = dict(schema_version=4, launch_id=settled['launch_id'], launch_sha256=settled['launch_sha256'],
                        platform='reddit', offset=offset, limit=3)
        require(reference == settled and all(data[key] == selector[key]
                    for key in ('schema_version', 'platform', 'offset', 'limit'))
                and data['total_records'] == 4 and data['next_offset'] == next_offset
                and data['evidence']['kind'] == 'reddit_sqlite_trace_v1'
                and data['evidence']['file']['sha256'] == settled['evidence_sha256']
                and len(data['records']) == count and proof == dict(selector=selector, rendered=count))
    elif inspecting:
        platform = stage.rsplit('-', 1)[-1]
        settled = session.references[mode + '-continue-ready']
        selector = dict(schema_version=version, launch_id=settled['launch_id'], launch_sha256=settled['launch_sha256'],
                        platform=platform, offset=0, limit=20)
        require(reference == settled and all(data[key] == selector[key]
                    for key in ('schema_version', 'platform', 'offset', 'limit'))
                and proof == dict(selector=selector, rendered=len(data['records'])) and len(data['records']) > 0)
    require(reply['reference'] == reference)
    session.references[stage] = reference
    return data
