"""Read-only reports for an already authorized, sealed pair of native runs."""

from collections import Counter
from hashlib import sha256
from uuid import NAMESPACE_URL, uuid5

from .native_observations_client import NativeObservationsError
from .preparation_client import digest, encoded, integer, sha, uuid_string


# Only fixed copy, bounded identifiers, and typed counts enter Markdown.
# Never embed source payloads, simulated post text or provider output.
_COPY = {
    'summary': ('How did these two runs differ?', '这两次模拟有何差异？', 'Apakah perbezaan antara kedua-dua simulasi ini?'),
    'challenge': ('Did the intervention cause the difference?', '差异是否由干预造成？', 'Adakah intervensi menyebabkan perbezaan ini?'),
    'followup': ('Which simulated posts or comments differed?', '哪些模拟帖子或评论有差异？', 'Hantaran atau komen simulasi manakah yang berbeza?'),
    'control': ('Control', '对照组', 'Kawalan'),
    'fork': ('Fork', '分支', 'Cabang'),
    'parent': ('Parent run', '父运行', 'Simulasi asal'),
    'cut': ('Saved after round {n}', '保存于第 {n} 轮结束后', 'Disimpan selepas pusingan {n}'),
    'boundary': ('Counts cover only activity after the shared checkpoint.',
                 '统计仅涵盖共同检查点之后的活动。', 'Kiraan hanya meliputi aktiviti selepas titik semak bersama.'),
    'applied': ('The fork changed the selection.', '分支改变了选择结果。', 'Cabang mengubah pemilihan.'),
    'not_applied': ('The target was absent from the selection. The fork changed no turn.',
                    '目标角色未入选，分支没有取消任何回合。', 'Pelaku sasaran tidak terpilih. Tiada giliran digugurkan.'),
    'unknown': ('No verified intervention receipt is available.', '没有可核实的干预回执。', 'Tiada rekod intervensi yang disahkan.'),
    'swap_active_actor_v1': ('Swap the next poster', '更换下一位发帖人', 'Tukar pengarang hantaran seterusnya'),
    'replace_commenter_v1': ('Replace the commenter', '更换评论者', 'Tukar pengulas'),
    'withhold_turn_v1': ('Withhold one turn', '跳过一次行动', 'Gugurkan satu giliran'),
    'selection': ('Scheduled → effective', '原定 → 实际', 'Dijadualkan → sebenar'),
    'first': ('First differing record', '首条不同记录', 'Rekod pertama yang berbeza'),
    'same': ('No record differed at matching offsets after excluding recording timestamps.',
             '排除记录时间戳后，相同位置的记录均一致。', 'Rekod pada kedudukan yang sama sepadan selepas cap masa rakaman dikecualikan.'),
    'alignment': ('Records align by platform and offset. An inserted record can shift later positions.',
                  '按平台和偏移量对齐。插入记录可导致后续位置偏移。', 'Rekod dipadankan mengikut platform dan indeks. Sisipan boleh mengalih kedudukan seterusnya.'),
    'publication': ('Unmatched publications', '未匹配的发布记录', 'Penerbitan tanpa padanan'),
    'matching': ('Each committed post, comment, quote or repost counts once. Match by platform, round, actor, action, text and target. Examples show at most two per arm and platform.',
                 '每条已提交的帖子、评论、引用或转发只计一次。按平台、轮次、角色、操作、文本及目标匹配。每组每个平台最多列出两例。',
                 'Setiap hantaran, komen, petikan atau perkongsian semula yang disimpan dikira sekali. Padanan mengikut platform, pusingan, pelaku, tindakan, teks dan sasaran. Maksimum dua contoh bagi setiap kumpulan dan platform.'),
    'missing': ('Journal coverage is insufficient for a publication comparison.',
                '活动日志不足，无法比较发布记录。', 'Liputan jurnal tidak mencukupi untuk membandingkan penerbitan.'),
    'causality': ('A single pair cannot establish causality. Later decisions can vary independently. Simulated posts cannot confirm real events.',
                  '一组对照无法证明因果关系。后续决策也可能独立变化。模拟帖子不能证实现实事件。',
                  'Satu pasangan simulasi tidak membuktikan sebab dan akibat. Keputusan berikutnya boleh berubah secara bebas. Hantaran simulasi tidak mengesahkan kejadian sebenar.'),
    'assessment': ('Assessment of the causal claim', '因果主张评估', 'Penilaian dakwaan sebab dan akibat'),
    'metrics': ('Recorded activity', '记录的活动', 'Aktiviti yang direkodkan'),
    'platform': ('Platform', '平台', 'Platform'),
    'metric': ('Measure', '指标', 'Ukuran'),
    'actions': ('Actions', '操作', 'Tindakan'),
    'successes': ('Successful actions', '成功操作', 'Tindakan berjaya'),
    'failures': ('Failed actions', '失败操作', 'Tindakan gagal'),
    'actors': ('Distinct actors', '不同角色数', 'Pelaku unik'),
    'attempted': ('Attempts', '尝试次数', 'Percubaan'),
    'rejected': ('Rejected actions', '遭拒操作', 'Tindakan ditolak'),
    'abstained': ('Abstentions', '弃权次数', 'Berkecuali'),
    'committed': ('Committed actions', '已提交操作', 'Tindakan disimpan'),
    'journal_failures': ('Failed decisions', '失败决策', 'Keputusan gagal'),
    'selected_natural': ('Initially selected', '原始选中次数', 'Dipilih pada mulanya'),
    'eligible': ('Eligible turns', '符合条件的回合', 'Giliran layak'),
    'selected': ('Selected turns', '选中回合', 'Giliran terpilih'),
    'exposures': ('Recorded exposures', '已记录的曝光', 'Pendedahan direkodkan'),
    'transfers': ('Committed transfers', '已提交的传递', 'Pemindahan disimpan'),
    'graph_events': ('Verified graph events', '已核实的图事件', 'Peristiwa graf disahkan'),
    'charged_microusd': ('Confirmed cost (µUSD)', '已确认费用（微美元）', 'Kos disahkan (µUSD)'),
    'limits': ('Coverage and limits', '覆盖范围与限制', 'Liputan dan batasan'),
    'uncertainty': ('A dash means unavailable. Unconfirmed charges remain unknown. Snapshots cannot reconstruct every historical view.',
                    '短横线表示数据不可用。未确认的费用仍属未知。快照无法还原每个历史视图。',
                    'Sengkang menandakan data tiada. Caj yang belum disahkan kekal tidak diketahui. Petikan keadaan tidak merakam setiap paparan terdahulu.'),
    'graph': ('Verified graph receipts', '已核实的图回执', 'Resit graf disahkan'),
    'graph_gap': ('At least one graph could not be fully verified.', '至少有一张图无法完整核实。', 'Sekurang-kurangnya satu graf tidak dapat disahkan sepenuhnya.'),
    'records_gap': ('The recorded boundaries or round totals are incomplete.', '记录边界或轮次总数不完整。', 'Sempadan rekod atau jumlah pusingan tidak lengkap.'),
    'evidence': ('Evidence', '证据', 'Bukti'),
    'journal': ('Journal', '日志', 'Jurnal'),
    'recording': ('Recording', '录像记录', 'Rakaman'),
    'round': ('round', '轮次', 'pusingan'),
    'actor': ('actor', '角色', 'pelaku'),
    'index': ('index', '索引', 'indeks'),
    'comparison': ('Comparison digest', '比较摘要值', 'Ringkasan cincang perbandingan'),
    'prior': ('Reviewed report', '被审查的报告', 'Laporan disemak'),
}

_ARMS = ('control', 'fork')
_PUBLICATIONS = ('CREATE_POST', 'CREATE_COMMENT', 'QUOTE_POST', 'REPOST')


def _require(condition):
    if not condition:
        raise NativeObservationsError('evidence_invalid')


def _check_pair(comparison, sides):
    """Guard against accidentally combining a review with different loaded arms."""
    _require(comparison['digest'] == digest({k: v for k, v in comparison.items() if k != 'digest'}))
    parent, left, right = comparison['sources']
    parent_id = uuid_string(comparison['parent_id'])
    _require(parent['launch_id'] == parent_id and parent['revision'] == digest(parent['manifest'])
             and parent['manifest']['prefix_records'] == comparison['prefix_records']
             and parent['manifest']['cut'] == comparison['cut']
             and parent['manifest']['native_sha256'] == comparison['checkpoint_sha256']
             and len({parent_id, comparison['control_id'], comparison['fork_id']}) == 3)
    scope = sides['control']['_scope']
    _require(scope == sides['fork']['_scope'] and scope['layer'] == 'source'
             and scope['run_id'] is None and scope['branch_id'] is None)
    for field in ('workspace_id', 'project_id', 'graph_id'):
        uuid_string(scope[field])
    for arm, source in zip(_ARMS, (left, right), strict=True):
        side = sides[arm]
        manifest = side['manifest']
        _require(uuid_string(side['launch_id']) == comparison[arm + '_id'] == source['launch_id'] == manifest['launch_id']
                 and side['revision'] == source['revision'] == digest(manifest)
                 and manifest == source['manifest'] and side['graph'] == source['graph']
                 and manifest['parent_revision'] == parent['revision'] and side['parent_id'] == parent_id
                 and side['checkpoint_sha256'] == comparison['checkpoint_sha256']
                 and manifest['mode'] == ('continue' if arm == 'control' else 'fork')
                 and manifest['prefix_records'] == comparison['prefix_records']
                 and all(manifest[key] == parent['manifest'][key]
                         for key in ('artifact_sha256', 'runtime_sha256', 'project_revision', 'cut'))
                 and manifest['event_sha256'] == digest(side['_events'])
                 and manifest['journal_sha256'] == digest([
                     {k: v for k, v in row.items() if k != 'graph_state'} for row in side['_journal']]))
    _require(comparison['intervention'] == sides['fork']['intervention']
             and comparison['receipt'] == sides['fork']['receipt']
             and comparison['application'] == sides['fork']['application'])
    return str(uuid5(NAMESPACE_URL, 'mirofish:native-checkpoint:v1:' + parent_id))


def _publications(side, platform):
    for event in side['_journal']:
        if (event['platform'] == platform and event['kind'] == 'action'
                and event['outcome'] == 'committed' and event['action'] in _PUBLICATIONS
                and not event['data'].get('inherited')):
            yield event


def _signature(event):
    data = event['data']
    target = (data.get('post_id') if event['action'] == 'CREATE_COMMENT'
              else data.get('original_post_id') if event['action'] in ('REPOST', 'QUOTE_POST') else None)
    return (event['round'], event['actor_id'], event['action'], data.get('content'), target)


def _unmatched(rows, other):
    """Cancel equal occurrences once each without collapsing repeated posts."""
    remaining = Counter(map(_signature, other))
    for event in rows:
        key = _signature(event)
        if remaining[key]:
            remaining[key] -= 1
        else:
            yield event


def _number(n):
    return '—' if n is None else str(n)


def build_report(comparison, control, fork, *, language, question, parent_revision=None):
    """The caller authorizes both recordings and resolves the previous report."""
    try:
        column = ('en', 'zh', 'ms').index(language)
        if question == 'summary':
            if parent_revision is not None:
                raise ValueError
        elif question in ('challenge', 'followup'):
            sha(parent_revision)
        else:
            raise ValueError
    except (TypeError, ValueError):
        raise NativeObservationsError('invalid_request') from None

    try:
        report = _compose(comparison, {'control': control, 'fork': fork}, column, question, parent_revision)
        report.update(version=1, language=language, question=question, parent_digest=comparison['digest'],
                      parent_revision=parent_revision)
        report['revision'] = digest(report)
        if len(encoded(report)) > 60000:
            raise NativeObservationsError('result_too_large')
        return report
    except (KeyError, TypeError, ValueError, IndexError, OverflowError, RecursionError):
        raise NativeObservationsError('evidence_invalid') from None


def _compose(comparison, sides, column, question, parent_revision):
    branch = _check_pair(comparison, sides)
    parent_id = comparison['parent_id']
    cut = integer(comparison['cut'], 0, 23)
    evidence, claims, references = [], [], {}
    prefix = comparison['prefix_records']
    platforms = [p for p in ('twitter', 'reddit') if p in prefix]
    _require(platforms and len(platforms) == len(prefix))

    def t(key):
        return _COPY[key][column]

    def cite(arm, event, stream='journal'):
        side = sides[arm]
        platform = event['platform']
        _require(platform in platforms)
        journal = stream == 'journal'
        index = integer(event['platform_index' if journal else 'index'], 0, 20000)
        seq = integer(event['seq'], 1, 20000) if journal else None
        if journal:
            _require(event == side['_journal'][seq - 1] and not event['data'].get('inherited'))
        else:
            _require(index >= prefix[platform] and event == side['_lanes'][platform][index]
                     and event in side['_events'])
        key = (arm, stream, platform, index)
        if key not in references:
            ref = arm[0].upper() + str(1 + sum(c['arm'] == arm for c in evidence))
            references[key] = ref
            m = side['manifest']
            item = dict(id=ref, arm=arm, stream=stream, segment='suffix',
                        run_id=side['launch_id'], branch_id=branch, parent_id=parent_id,
                        scope=dict(side['_scope'], layer='simulation', run_id=side['launch_id'], branch_id=branch),
                        project_revision=m['project_revision'], recording_revision=side['revision'],
                        parent_recording_revision=m['parent_revision'], launch_sha256=m['launch_sha256'],
                        attempt_id=m['attempt_id'], instance_id=m['instance_id'], platform=platform,
                        index=index, seq=seq, event_id=uuid_string(event['event_id']) if journal else None,
                        actor_id=event['actor_id'], round=event['round'], sha256=sha(event['sha256']),
                        kind=event['kind'], action=event.get('action'), native_id=event.get('native_id'),
                        outcome=event.get('outcome'), success=event.get('success'),
                        graph_state=event.get('graph_state'),
                        projection_sha256=side['graph']['projection_sha256'] if journal else None)
            for field in ('actor_id', 'round'):
                if item[field] is not None:
                    integer(item[field], 0, 2**53 - 1)
            if journal and event['action'] in _PUBLICATIONS:
                data = event['data']
                item['target_post_id'] = _signature(event)[-1]
                item['post_id'] = data.get('new_post_id', data.get('post_id'))
                item['comment_id'] = data.get('comment_id')
                if 'content' in data:
                    item['content_sha256'] = sha256(data['content'].encode('utf-8')).hexdigest()
            evidence.append(item)
        return references[key]

    def claim(area, text, refs, **facts):
        claims.append(dict(area=area, text=text, citations=refs, **facts))
        return text + ''.join(' [' + ref + ']' for ref in refs)

    lines = ['# ' + t(question), '', f"{t('parent')} {parent_id} · {t('cut').format(n=cut)}",
             *[f"{t(arm)} {sides[arm]['launch_id']}" for arm in _ARMS], '', t('boundary')]
    if parent_revision is not None:
        lines.extend(['', t('prior') + ' ' + parent_revision])
    # Use actual application evidence, never infer success from a requested change.
    receipt = comparison['receipt']
    status = comparison['application']
    refs = []
    decision = t(comparison['intervention']['kind']) + ' · ' + t(status)
    if receipt is not None:
        data = receipt['data']
        _require(data['status'] == status and data['intervention'] == comparison['intervention'])
        before, after = ([str(integer(v, 0, 7)) for v in data[field]]
                         for field in ('natural_selection', 'effective_selection'))
        _require(status == ('applied' if before != after else 'not_applied'))
        refs.append(cite('fork', receipt))
        decision += f" {t('selection')} ({', '.join(before)}) → ({', '.join(after)})"
    else:
        _require(status == 'unknown')
    decision = claim('intervention', decision, refs, status=status)

    diff = comparison['first_difference']
    refs = []
    if diff is not None:
        for arm in _ARMS:
            event = diff[arm]
            if event is not None:
                _require(event['platform'] == diff['platform'] and event['index'] == diff['index'])
                refs.append(cite(arm, event, 'recording'))
        _require(refs)
        difference = claim('first_difference', f"{t('first')} · {diff['platform']} · {t('index')} {diff['index']}",
                           refs, platform=diff['platform'], index=diff['index'])
    else:
        difference = claim('first_difference', t('same'), [], index=None, platform=None)

    publications = ['## ' + t('publication'), '', t('matching')]
    for platform in platforms:
        rows = {arm: list(_publications(sides[arm], platform)) for arm in _ARMS}
        if any(not any(e['platform'] == platform and not e['data'].get('inherited')
                       for e in side['_journal']) for side in sides.values()):
            publications.append(claim('publications', f"{platform} · {t('missing')}", [],
                                      platform=platform, control=None, fork=None))
            continue
        counts, samples, arm_lines = {}, [], []
        for arm, other in (('control', 'fork'), ('fork', 'control')):
            only = list(_unmatched(rows[arm], rows[other]))
            counts[arm] = len(only)
            sample = [cite(arm, e) for e in only[:2]]
            samples.extend(sample)
            arm_lines.append(f"{t(arm)} {len(only)}")
        publications.append(claim('publications', platform + ' · ' + ' · '.join(arm_lines), samples,
                                  platform=platform, **counts, omitted=sum(counts.values()) - len(samples)))

    table = ['## ' + t('metrics'), '',
             f"| {t('platform')} | {t('metric')} | {t('control')} | {t('fork')} | {t('fork')} − {t('control')} |",
             '|---|---|---:|---:|---:|']
    for row in comparison['metrics']:
        a, b = row['control'], row['fork']
        for n in (a, b):
            if n is not None:
                integer(n, 0, 2**63 - 1)
        delta = b - a if a is not None and b is not None else None
        _require(row['platform'] in platforms and delta == row['delta'])
        signed = '—' if delta is None else f'{delta:+d}' if delta else '0'
        table.append(f"| {row['platform']} | {t(row['metric'])} | {_number(a)} | {_number(b)} | {signed} |")

    # Anchor the denominator on each arm even for equal outcomes, an empty
    # round, or a legacy recording without a journal.
    anchors = []
    for arm, side in sides.items():
        for p in platforms:
            lane = side['_lanes'][p]
            start = integer(prefix[p], 0, len(lane))
            if start < len(lane):
                event = next((e for e in lane[start:] if e['success'] is not None), lane[start])
                anchors.append(cite(arm, event, 'recording'))
    table.extend(['', claim('counts', t('boundary'), anchors, metrics=comparison['metrics'])])
    assessment = ['## ' + t('assessment'), '',
                  claim('causality', t('causality'), list(dict.fromkeys(refs + anchors)),
                        verdict='unsupported', disputed_claim='intervention_caused_difference')]
    observations = [decision, '', difference, t('alignment')]
    groups = {'summary': (observations, table, publications, assessment),
              'challenge': (assessment, observations, publications, table),
              'followup': (publications, observations, table, assessment)}
    for group in groups[question]:
        lines.extend(['', *group])
    lines.extend(['', '## ' + t('limits'), '', t('uncertainty')])
    if any(s['graph']['state'] != 'verified' for s in comparison['sources']):
        lines.append(t('graph_gap'))
    if {'missing_boundary', 'unverified_totals'} & set(comparison['coverage']):
        lines.append(t('records_gap'))
    for arm, side in sides.items():
        graph = side['graph']
        lines.append(f"- {t(arm)} · {t('graph')} {graph['verified']}/{graph['total']}")
    lines.extend(['', '## ' + t('evidence'), ''])
    for e in evidence:
        label = e['action'] or e['kind']
        if not (type(label) is str and label.isascii() and len(label) <= 48 and label.replace('_', '').isalnum()):
            label = '—'
        lines.append(f"- [{e['id']}] {t(e['arm'])} · {e['platform']} · {label} · "
                     f"{t('round')} {_number(e['round'])} · {t('actor')} {_number(e['actor_id'])} · "
                     f"{t(e['stream'])} {t('index')} {e['index']} · {e['sha256']}")
    lines.extend(['', t('comparison') + ' ' + comparison['digest']])
    return dict(parent_id=parent_id, control_id=comparison['control_id'], fork_id=comparison['fork_id'],
                checkpoint_sha256=comparison['checkpoint_sha256'], cut=cut, coverage=comparison['coverage'],
                sources=[dict(arm=arm, run_id=src['launch_id'], recording_revision=src['revision'],
                              graph=src['graph']) for arm, src in zip(('parent', *_ARMS), comparison['sources'], strict=True)],
                claims=claims, evidence=evidence, markdown='\n'.join(lines) + '\n')
