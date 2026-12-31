"""Bounded eligible relationships. The caller holds the authorized scope guard."""
from collections import defaultdict
from datetime import UTC, datetime
from hashlib import sha256
from uuid import UUID

from . import activity_graph
from .contracts import GraphPageRequest, Layer
from .graph_page_provider import _native
from .graph_reads import GraphReadViolation, ResultTooLarge
from .operations import CompletionReceipt, _transaction
from .read_runtime import _DirectPageProvider


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def _iso(value):
    return None if value is None else value.astimezone(UTC).isoformat()


def _edge(fact, evidence, invalid=None, expired=None):
    return dict(provider_id=fact.provider_id, source_node_id=fact.source_node_id,
                target_node_id=fact.target_node_id, name=fact.name, fact=fact.fact,
                episode_ids=list(fact.episode_ids), evidence_ids=sorted(map(str, evidence)),
                created_at=_iso(fact.created_at), valid_at=_iso(fact.valid_at),
                invalid_at=_iso(invalid), expired_at=_iso(expired))


class _Pages(_DirectPageProvider):
    """Defer decoration to a batched provenance check, including incomplete markers."""
    async def _decorate_fact(self, scope, fact):
        return fact

    async def _rows(self, cypher, **params):
        rows = await super()._rows(cypher, **params)
        for row in rows:
            # The native projection stores an ISO string. Graphiti stores a
            # temporal value. Reject naive or malformed strings during admission.
            props = row.get('properties', {})
            if isinstance(props.get('created_at'), str):
                try:
                    props['created_at'] = datetime.fromisoformat(props['created_at'])
                except ValueError:
                    props['created_at'] = None
        return rows


_EPISODES = """
MATCH (e:Episodic {group_id:$group}), (m:MiroFishIngest {group_id:$group})
WHERE e.uuid IN $ids AND m.uuid=e.uuid
RETURN e.uuid AS id, e.created_at AS recorded, m.status AS status,
       m.evidence_ids AS evidence, m.fingerprint AS fingerprint,
       m.sha256 AS digest, e.source_description AS description,
       CASE WHEN m.sha256 IS NOT NULL THEN e.content END AS content
LIMIT $limit
"""


def _receipts(connection, scope, ids):
    with _transaction(connection) as conn:
        rows = conn.execute("""
            SELECT o.operation_id, o.fingerprint, o.receipt
            FROM mf_knowledge.operations o JOIN mf_knowledge.attempts a
              ON (a.group_id,a.operation_id,a.attempt_id)=(o.group_id,o.operation_id,o.current_attempt)
            WHERE o.group_id=%s AND o.receipt->>'episode_id'=ANY(%s)
              AND o.state='completed' AND o.error_code IS NULL
              AND a.outcome='completed' AND a.error_code IS NULL AND a.finished_at IS NOT NULL
            LIMIT %s""", (scope.group_id, ids, len(ids) + 1)).fetchall()
    found = {}
    for operation, fingerprint, receipt in rows:
        key = str(scope.episode_uuid(operation))
        if key in found or key != receipt['episode_id']:
            raise ValueError('ambiguous knowledge receipt')
        found[key] = (fingerprint, receipt)
    return found


def _marker(row, scope, receipt):
    ids = row['evidence']
    if (row['status'] != 'complete' or not _aware(_native(row['recorded']))
            or type(ids) is not list or not 1 <= len(ids) <= 100):
        return None
    try:
        evidence = tuple(UUID(item) for item in ids)
    except (TypeError, ValueError, AttributeError):
        return None
    if len(set(evidence)) != len(ids) or list(map(str, evidence)) != ids:
        return None
    fingerprint, digest = row['fingerprint'], row['digest']
    # Legacy retained edges can have only the marker and retained evidence.
    # An operation-backed episode must also agree with the durable receipt.
    if receipt or fingerprint is not None or digest is not None:
        expected = CompletionReceipt(scope.group_id, UUID(row['id']), fingerprint, evidence)
        if (receipt != (fingerprint, expected.json_value()) or not isinstance(row['content'], str)
                or digest != row['description'] or sha256(row['content'].encode()).hexdigest() != digest):
            return None
    return _native(row['recorded']), evidence, digest


_OUTSIDE = object()


async def _markers(provider, connection, scope, facts, check, allowed):
    ids = sorted({key for fact in facts if len(fact.episode_ids) <= 100 for key in fact.episode_ids})
    return await _read_markers(provider, connection, scope, ids, check, allowed)


async def _read_markers(provider, connection, scope, ids, check, allowed):
    markers = {}
    for start in range(0, len(ids), 100):
        check()
        batch = ids[start:start + 100]
        rows = await provider._rows(_EPISODES, group=scope.group_id, ids=batch, limit=len(batch) + 1)
        if len(rows) > len(batch):
            continue
        receipts = _receipts(connection, scope, batch)
        for row in rows:
            key = row['id']
            if key in batch:
                markers[key] = None if key in markers else _marker(row, scope, receipts.get(key))
        if allowed is not None:
            # A durable receipt can prove a missing marker is outside
            # the selection. It cannot admit a missing marker as evidence.
            for key, (fingerprint, receipt) in receipts.items():
                if (receipt.get('group_id') == scope.group_id and receipt.get('fingerprint') == fingerprint
                        and receipt.get('evidence_ids') and not set(receipt['evidence_ids']) <= allowed):
                    markers[key] = _OUTSIDE
    return markers


async def source_passages(driver, connection, scope, known, allowed, resolve, check, coverage):
    """Read original text independently of whether extraction produced an edge.

    A completed, verified episode establishes membership in the guarded
    display today. Only the retained source's recording time establishes
    availability of the *text* at a cutoff. No edge, effective date, episode
    metadata or claim may be inferred from this separate reading list.
    """
    if scope.layer != Layer.source:
        return {}
    selected = None if allowed is None else sorted(allowed)
    with _transaction(connection) as conn:
        rows = conn.execute("""
            SELECT o.operation_id FROM mf_knowledge.operations o
            JOIN mf_knowledge.attempts a
              ON (a.group_id,a.operation_id,a.attempt_id)=(o.group_id,o.operation_id,o.current_attempt)
            WHERE o.group_id=%s AND o.state='completed' AND o.error_code IS NULL
              AND a.outcome='completed' AND a.error_code IS NULL AND a.finished_at IS NOT NULL
              AND EXISTS (
                  SELECT 1 FROM jsonb_array_elements_text(o.receipt->'evidence_ids') r(id)
                  JOIN mf_app.passage_evidence p ON p.evidence_id=r.id::uuid
                  JOIN mf_app.source_revisions s USING(project_id,source_revision)
                  WHERE p.project_id=%s AND s.recorded_at<=%s
                    AND (%s::text[] IS NULL OR r.id=ANY(%s::text[])))
            ORDER BY o.operation_id LIMIT 101""",
            (scope.group_id, scope.project_id, known, selected, selected)).fetchall()
    if len(rows) > 100:
        coverage['truncated'] = True
    episodes = [str(scope.episode_uuid(operation)) for operation, in rows[:100]]
    markers = await _read_markers(_Pages(driver), connection, scope, episodes, check, None)
    result = {}
    for key in episodes:
        check()
        marker = markers.get(key)
        if not marker or not marker[2]:
            coverage['unknown'] += 1
            continue
        _, ids, digest = marker
        for eid in ids:
            if allowed is not None and str(eid) not in allowed:
                continue
            if len(result) >= 1000:
                coverage['truncated'] = True
                return result
            check()
            item = resolve(eid)
            if (item is None or item.evidence_id != eid or item.project_id != scope.project_id
                    or not _aware(item.source_recorded_at)
                    or not (digest == item.source_sha256
                            or (len(ids) == 1 and digest == item.excerpt_sha256))):
                coverage['unknown'] += 1
            elif item.source_recorded_at <= known:
                result[str(eid)] = item.model_dump(mode='json')
    return result


def _document(fact, markers, effective, known, allowed, citation):
    if not _aware(fact.created_at):
        return 'unknown'
    if fact.created_at > known:
        return 'excluded'
    valid, invalid, expired = fact.valid_at, fact.invalid_at, fact.expired_at
    if (not fact.fact or not fact.fact.strip() or not 1 <= len(fact.episode_ids) <= 100
            or len(set(fact.episode_ids)) != len(fact.episode_ids)
            or any(t is not None and not _aware(t) for t in (valid, invalid, expired))
            or (effective is not None and valid is None)
            or (invalid is not None and expired is None)
            or (expired is not None and expired < fact.created_at)):
        return 'unknown'
    if expired is not None and expired > known:
        invalid = expired = None
    if ((expired is not None and invalid is None)
            or (invalid is not None and valid is not None and invalid < valid)):
        return 'unknown'
    at = effective or known
    if (valid is not None and valid > at) or (invalid is not None and invalid <= at):
        return 'excluded'
    episodes = [markers.get(key) for key in fact.episode_ids]
    if _OUTSIDE in episodes:
        return 'excluded'
    if not all(episodes):
        return 'unknown'
    evidence = {eid for _, ids, _ in episodes for eid in ids}
    if not 1 <= len(evidence) <= 100:
        return 'unknown'
    if ((allowed is not None and not set(map(str, evidence)) <= allowed)
            or any(recorded > known for recorded, _, _ in episodes)):
        return 'excluded'
    for _, ids, digest in episodes:
        for eid in ids:
            item = citation(eid)
            if (item is None or item.evidence_id != eid or item.project_id != fact.scope.project_id
                    or not _aware(item.source_recorded_at)):
                return 'unknown'
            if item.source_recorded_at > known:
                return 'excluded'
            if digest and digest != item.source_sha256 and not (
                    len(ids) == 1 and digest == item.excerpt_sha256):
                return 'unknown'
    return _edge(fact, evidence, invalid, expired)


def _native_record(origin, proof):
    event = proof['event']
    actor_id = event['actor_id']
    actor = event['data'].get('actor_name') or (None if actor_id is None else str(actor_id))
    content = None
    if (event['outcome'] == 'committed'
            and event['action'] in ('CREATE_POST', 'CREATE_COMMENT', 'QUOTE_POST')):
        content = event['data']['content']
    return dict(id=event['event_id'], action=event['action'], actor=actor, actor_id=actor_id,
                platform=event['platform'], round=event['round'], evidence=proof['evidence_ids'][0],
                episode_id=proof['episode_id'], run_id=str(origin.scope.run_id),
                branch_id=str(origin.scope.branch_id) if origin.scope.branch_id else None,
                source_run_id=origin.source_run_id, checkpoint_sha256=origin.checkpoint_sha256,
                seq=event['seq'], native_id=event['native_id'], sha256=event['sha256'],
                graph_sha256=proof['graph_sha256'], kind=event['kind'], outcome=event['outcome'],
                recorded_at=event['recorded_at'], completed_at=proof['completed_at'], content=content)


def _matches(fact, model, event):
    if (fact.created_at != datetime.fromisoformat(event['recorded_at'])
            or any(x is not None for x in (fact.valid_at, fact.invalid_at, fact.expired_at))
            or fact.attributes.get('platform') != event['platform']):
        return False
    for edge in model.edges:
        props = edge['props']
        if edge['kind'] == 'RELATES_TO' and props['uuid'] == fact.provider_id:
            return (fact.source_node_id == model.nodes[edge['start']]['props']['uuid']
                    and fact.target_node_id == model.nodes[edge['end']]['props']['uuid']
                    and list(fact.episode_ids) == props['episodes']
                    and fact.fact == props['fact'] and fact.name == props['name'])
    return False


def _simulation(scope, connection, principal, facts, effective, known, round_number, platform,
                allowed, check, native_root, native_driver, result):
    from nexaweave_execution import activity_journal as journal
    from nexaweave_execution.native_launch_store import NativeLaunchStore

    coverage = result['coverage']
    if not scope.run_id or native_driver is None:
        coverage['unknown'] += len(facts)
        coverage['truncated'] = True
        return
    by_event = defaultdict(list)
    for fact in facts:
        operation = fact.attributes.get('operation_id')
        if type(operation) is str:
            by_event[operation].append(fact)
        else:
            coverage['unknown'] += 1

    # The journal is authoritative even when Neo4j has no relationship yet.
    # Read lag separately from the page so missing projections cannot look
    # like a complete empty result. Never open the graph dispatcher.
    with journal._transaction(connection, snapshot=True) as conn:
        launch = NativeLaunchStore._get(conn, principal, scope.run_id)
        request = launch.request
        source = launch.frozen['identity']['scope']
        origin = journal._authority(conn, request, source)
        if origin.scope != scope:
            raise journal.ActivityError('activity_denied')
        params = (scope.run_id, scope.group_id, min(known, effective or known),
                  platform, platform, round_number, round_number)
        selected = """e.run_id=%s AND e.group_id=%s AND e.recorded_at<=%s
            AND (%s::text IS NULL OR e.platform=%s)
            AND (%s::bigint IS NULL OR e.payload->'round'=to_jsonb(%s::bigint))"""
        coverage['pending'] = conn.execute(
            f"""SELECT count(*) FROM mf_activity.events e WHERE {selected}
                AND (e.graph_state<>'verified' OR e.completed_at>%s)""",
            (*params, known)).fetchone()[0]
        rows = conn.execute(
            f"""SELECT {journal._COLUMNS_EVENT} FROM mf_activity.events e
                WHERE e.run_id=%s AND e.group_id=%s AND e.event_id::text=ANY(%s)""",
            (scope.run_id, scope.group_id, list(by_event))).fetchall()
        if not coverage['truncated']:
            missing = conn.execute(
                f"""SELECT {journal._COLUMNS_EVENT} FROM mf_activity.events e
                    WHERE {selected} AND e.graph_state='verified' AND e.completed_at<=%s
                      AND NOT (e.event_id::text=ANY(%s)) ORDER BY e.seq LIMIT 501""",
                (*params, known, list(by_event))).fetchall()
            if len(missing) > 500:
                coverage['truncated'] = True
            for row in missing[:500]:
                check()
                event = journal._unpack(request, origin, row)
                receipt = origin.receipt(row[1], row[9])
                if allowed is not None and str(receipt.evidence_ids[0]) not in allowed:
                    continue
                model = activity_graph.projection(origin, event, row[9], row[10])
                if any(edge['kind'] == 'RELATES_TO' for edge in model.edges):
                    coverage['pending'] += 1

    reader = journal.ActivityJournal(connection, root=native_root)
    driver = native_driver()
    try:
        for row in sorted(rows, key=lambda row: row[0]):
            check()
            claims = by_event.pop(str(row[1]))
            try:
                event = journal._unpack(request, origin, row)
                evidence = origin.receipt(row[1], row[9]).evidence_ids
                if ((platform is not None and platform != event['platform'])
                        or (round_number is not None and round_number != event['round'])
                        or row[3] > min(known, effective or known)
                        or (allowed is not None and str(evidence[0]) not in allowed)):
                    coverage['excluded'] += len(claims)
                    continue
                if (row[4] != 'verified' or row[12] is None or not row[3] <= row[12] <= known
                        or (request.source_run_id and native_root is None)):
                    coverage['unknown'] += len(claims)
                    continue
                model = activity_graph.projection(origin, event, row[9], row[10])
                proof = reader.proof(request, source, driver, row[0])
                if (proof['event'] != event or proof['graph_sha256'] != model.checksum
                        or proof['completed_at'] != journal._iso(row[12])
                        or any(datetime.fromisoformat(parent['recorded_at']) > known
                               for parent in proof['dependencies'])
                        or any(not _matches(fact, model, event) for fact in claims)):
                    coverage['unknown'] += len(claims)
                    continue
                result['events'].append(_native_record(origin, proof))
                result['edges'].extend(_edge(fact, evidence) for fact in claims)
            except journal.ActivityError as exc:
                if exc.code in ('activity_unavailable', 'activity_denied', 'activity_busy'):
                    raise
                coverage['unknown'] += len(claims)
            except (activity_graph.GraphConflict, ImportError):
                coverage['unknown'] += len(claims)
        coverage['unknown'] += sum(map(len, by_event.values()))
    finally:
        driver.close()


async def scan(*, scope, driver, connection, principal, effective, known, round_number, platform,
               allowed, resolve, check, native_root=None, native_driver=None, obsolete=None):
    """Resolve citations with UUIDs. None means unrestricted within this one guarded scope."""
    if (not _aware(known) or (effective is not None and not _aware(effective))
            or (round_number is not None and (type(round_number) is not int or round_number < 0))
            or platform not in (None, 'reddit', 'twitter')):
        raise ValueError('invalid investigation filters')
    coverage = dict(pages=0, scanned=0, eligible=0, excluded=0, unknown=0,
                    truncated=False, pending=0)
    result = dict(edges=[], events=[], coverage=coverage)
    provider = _Pages(driver)
    facts, cursor = [], None
    for _ in range(5):
        check()
        coverage['pages'] += 1
        try:
            page = await provider.page(scope, GraphPageRequest(kind='edge', cursor=cursor, limit=100))
        except (GraphReadViolation, ResultTooLarge):
            # No safe cursor past a malformed page.
            coverage['truncated'] = True
            break
        facts.extend(page.facts)
        cursor = page.next_cursor
        if not cursor:
            break
    coverage['truncated'] |= bool(cursor)
    coverage['scanned'] = len(facts)
    check()
    if scope.layer == Layer.simulation:
        _simulation(scope, connection, principal, facts, effective, known, round_number, platform,
                    allowed, check, native_root, native_driver, result)
    else:
        markers = await _markers(provider, connection, scope, facts, check, allowed)
        cache = {}

        def citation(eid):
            if eid not in cache:
                check()
                cache[eid] = resolve(eid)
            return cache[eid]

        # One marker can cover multiple claims. If only some apply to
        # this view, its shared text cannot prove the surviving claims.
        # A re-indexed copy of the same ended assertion can have a different
        # episode ID. Track these ranking exclusions separately from the frozen
        # scan so reopening historical investigations retains its original digest.
        def identity(fact):
            return (fact.source_node_id, fact.target_node_id, fact.name,
                    " ".join((fact.fact or "").casefold().split()).rstrip(".。"))

        mixed, superseded = set(), defaultdict(set)
        for fact in facts:
            if _aware(fact.created_at) and fact.created_at <= known:
                at = effective or known
                ended = (_aware(fact.expired_at) and fact.expired_at <= known
                         and _aware(fact.invalid_at) and fact.invalid_at <= at)
                if ended or (_aware(fact.valid_at) and fact.valid_at > at):
                    mixed.update(fact.episode_ids)
                if ended and obsolete is not None:
                    check()
                    episodes = [markers.get(key) for key in fact.episode_ids]
                    if episodes and all(m and m is not _OUTSIDE and m[0] <= known for m in episodes):
                        ids = {str(eid) for _, evidence, _ in episodes for eid in evidence}
                        if allowed is None or ids <= allowed:
                            superseded[identity(fact)].update(ids)
        for fact in facts:
            check()
            item = _document(fact, markers, effective, known, allowed, citation)
            if isinstance(item, dict) and not mixed.isdisjoint(fact.episode_ids):
                item = 'unknown'
            if isinstance(item, dict):
                result['edges'].append(item)
                if obsolete is not None and superseded:
                    stale = superseded.get(identity(fact), set())
                    obsolete.update((fact.provider_id, eid) for eid in item['evidence_ids'] if eid in stale)
            else:
                coverage[item] += 1
    coverage['eligible'] = len(result['edges'])
    check()
    return result
