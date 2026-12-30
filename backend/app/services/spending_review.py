"""Read-only spending evidence for the Workbench. No dispatch or reconciliation rights."""
from __future__ import annotations

import os
import re
import time
from uuid import UUID

from nexaweave_execution.budget import BudgetUncertain

_FLASH = "deepseek-flash"
_DATA = {
    "ingestion": ["source", "ontology"],
    "preparation": ["instructions", "source"],
    "native": ["instructions", "profiles", "conversation"],
    "actor": ["question", "profiles", "memory", "conversation"],
    "report": ["instructions", "source", "simulation"],
    "followup": ["question", "report", "conversation", "evidence"],
}


def _route(kind, model, provider, destination, role="generation"):
    return dict(role=role, model=model, provider=provider, destination=destination,
                categories=["source", "evidence"] if role == "embedding" else _DATA[kind])


def _embedding(prefix):
    model = os.environ.get(prefix + "EMBEDDING_MODEL")
    endpoint = os.environ.get(prefix + "EMBEDDING_BASE_URL", "")
    if (model == "qwen3-embedding-0.6b-q8" and
            re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/v1/?", endpoint)
            and int(endpoint.split(":")[2].split("/")[0]) <= 65535):
        return _route("ingestion", model, "local", "loopback", "embedding")


def _ingestion(account):
    from .knowledge_ingestion_facade import execution_settings, require_execution
    from nexaweave_execution.metering import configured_policy
    values = execution_settings()
    if values.get("KNOWLEDGE_MODEL_CALLS_AUTHORIZED") != "true":
        return "disabled", []
    require_execution(values)
    embedding = _embedding("KNOWLEDGE_")
    if (values.get("KNOWLEDGE_OPERATING_PROFILE") != "hybrid"
            or values.get("KNOWLEDGE_INGESTION_ACCOUNT_ID") != str(account)
            or values.get("KNOWLEDGE_LLM_MODEL") != _FLASH
            or values.get("KNOWLEDGE_LLM_BASE_URL") != "https://api.deepseek.com"
            or values.get("KNOWLEDGE_LOCAL_EMBEDDING") != "true" or not embedding
            or values.get("KNOWLEDGE_SEARCH_RECIPE") == "hybrid_cross_encoder"
            or values.get("KNOWLEDGE_METER_HOSTED_ALLOWED") != "1"
            or int(values.get("KNOWLEDGE_METER_HOSTED_EXPIRES_UTC", "0")) <= time.time()
            or configured_policy("generation", _FLASH).provider != "deepseek"):
        return "conflict", []
    return "verified", [_route("ingestion", _FLASH, "deepseek", "hosted"), embedding]


def _capability(kind, host, account):
    if kind == "ingestion":
        return _ingestion(account)
    if not host or not callable(getattr(host, "authorize", None)) or host.authorize() is not True:
        return "disabled", []
    if host.account_id != account:
        return "conflict", []
    if kind == "actor":
        from .actor_allowance import terms
        policy, _ = terms(host)
        if policy.free and policy.model == "scripted-actor-v1":
            return "verified", [_route(kind, policy.model, "local", "scripted")]
        if policy.provider != "deepseek" or policy.model != _FLASH:
            return "conflict", []
    elif kind == "preparation":
        if host.model_name != _FLASH or host.base_url != "https://api.deepseek.com":
            return "unverified", []
    elif kind == "native":
        from .native_launch_models import ManagedHostedNativeBackend
        factory = host.model_factory
        if (factory.mode != "hosted" or type(factory.backend_factory) is not ManagedHostedNativeBackend
                or not factory.configured() or factory.backend_factory.model != host.model_label
                or host.model_label != _FLASH):
            return "unverified", []
    else:
        from .report_gateway import HostedReportTransportFactory
        factory = host.model_factory
        if (type(factory.transport_factory) is not HostedReportTransportFactory
                or not factory.configured() or factory.model_name != _FLASH or host.model_label != _FLASH):
            return "unverified", []
    return "verified", [_route(kind, _FLASH, "deepseek", "hosted")]


def capabilities(hosts, account):
    # A failed authorization check must not block an authorized history read.
    result = {}
    for kind in _DATA:
        try:
            state, routes = _capability(kind, hosts.get("native" if kind == "actor" else kind), account)
        except Exception:
            state, routes = "unverified", []
        result[kind] = dict(state=state, routes=routes)
    return result


def _amounts(state, ceiling, closed, risk, debit):
    """Mirror mf_spending's account_totals. A parent hold includes nested maxima."""
    accounted = ceiling - risk if not closed and state == "settled" else debit
    reserved = ceiling - debit - risk if not closed and state in ("reserved", "started") else 0
    held = risk if closed or state in ("started", "settled") else ceiling - debit if state == "uncertain" else 0
    released = ceiling - accounted - reserved - held
    if min(accounted, reserved, held, released) < 0:
        raise BudgetUncertain()
    return dict(accounted=str(accounted), reserved=str(reserved), uncertain=str(held), released=str(released))


def _history(kind, ceiling, personal, inventory, calls):
    # No old receipt contains the original window. Reconstruct the personal
    # launcher formula only from a complete, strictly ordered, matching tariff
    # inventory. Report the derivation explicitly and never invent a timestamp.
    if kind != "ingestion" or not personal:
        return ("fixed", str(ceiling), []) if kind else ("unknown", None, [])
    if len(calls) != inventory or not calls or any(c[2] == "released" for c in calls):
        return "unknown", None, []
    prices = [c[1] for c in calls if c[1].get("role") == "generation"]
    if (not prices or prices[0].get("provider") != "deepseek" or prices[0].get("model") != _FLASH
            or not all(p == prices[0] for p in prices) or len({c[4] for c in calls}) != inventory):
        return "unknown", None, []
    p = prices[0]
    initial = ((65536 + 256) * p["input_per_million"] + 4096 * p["output_per_million"] + 999999) // 1000000 + p.get("per_item", 0)
    held, allocated, changes = initial, 0, []
    for call, policy, _, maximum, _ in sorted(calls, key=lambda c: c[4]):
        allocated += maximum
        if allocated > held:
            if policy != p:
                return "unknown", None, []
            changes.append(dict(call_id=str(call), before=str(held), after=str(allocated)))
            held = allocated
    return ("derived", str(initial), changes) if held == ceiling else ("unknown", None, [])


def _destination(policy):
    if policy.get("provider") == "local" and policy.get("free") is True:
        if policy.get("model") == "scripted-actor-v1" and policy.get("role") == "generation":
            return "scripted"
        return "loopback" if policy.get("role") == "embedding" and policy.get("model") == "qwen3-embedding-0.6b-q8" else "unknown"
    if (policy.get("provider") == "deepseek" and policy.get("model") == _FLASH
            and policy.get("role") == "generation" and not policy.get("free")):
        return "hosted"
    return "unknown"


# Bounded rows for display. Monetary aggregates include even omitted calls.
# A draft in another domain can have the same operation UUID. Attribute only
# the funded attempt with the corresponding domain-specific ledger fingerprint.
_EVIDENCE = """
SELECT r.operation_id, o.closed_at IS NOT NULL, t.inventory, t.risk, t.sent,
    CASE
        WHEN EXISTS (SELECT 1 FROM mf_knowledge.operations k WHERE k.operation_id=r.operation_id
                     AND k.group_id=%(group)s AND k.fingerprint=r.fingerprint) THEN 'ingestion'
        WHEN EXISTS (SELECT 1 FROM mf_preparation.plans p WHERE p.operation_id=r.operation_id
                     AND p.principal=%(principal)s AND p.project_id=%(project)s
                     AND p.frozen#>'{public,scope}'=%(scope)s::jsonb AND p.budget_attempt_id=r.attempt_id
                     AND r.fingerprint=encode(sha256(convert_to('prepared_budget_v1:'||p.plan_sha256,'UTF8')),'hex')) THEN 'preparation'
        WHEN EXISTS (SELECT 1 FROM mf_native_launch.plans n WHERE n.run_id=r.operation_id
                     AND n.principal=%(principal)s AND n.project_id=%(project)s AND n.budget_attempt_id=r.attempt_id
                     AND n.frozen#>'{identity,scope}'=%(scope)s::jsonb AND n.frozen#>>'{configuration,account_id}'=r.account_id::text
                     AND r.fingerprint=encode(sha256(convert_to('{"kind":"native_run_budget_v1","launch_sha256":"'||n.launch_sha256||'"}','UTF8')),'hex')) THEN 'native'
        WHEN EXISTS (SELECT 1 FROM mf_report.plans p WHERE p.report_id=r.operation_id
                     AND p.principal=%(principal)s AND p.frozen#>'{identity,binding,scope}'=%(scope)s::jsonb
                     AND p.attempt_id=r.attempt_id AND p.frozen#>>'{configuration,account_id}'=r.account_id::text
                     AND r.fingerprint=encode(sha256(convert_to('connected_report_budget_v1:'||p.plan_sha256,'UTF8')),'hex')) THEN 'report'
        WHEN EXISTS (SELECT 1 FROM mf_followup.turns f WHERE f.turn_id=r.operation_id
                     AND f.principal=%(principal)s AND f.frozen#>'{identity,binding,scope}'=%(scope)s::jsonb
                     AND f.attempt_id=r.attempt_id AND f.frozen#>>'{configuration,account_id}'=r.account_id::text
                     AND r.fingerprint=encode(sha256(convert_to('connected_followup_budget_v1:'||f.plan_sha256,'UTF8')),'hex')) THEN 'followup'
        WHEN EXISTS (SELECT 1 FROM mf_actor.operations a WHERE a.operation_id=r.operation_id
                     AND a.principal=%(principal)s AND a.plan->>'account_id'=r.account_id::text AND a.attempt_id=r.attempt_id
                     AND a.scope_sha256=%(actor_scope)s
                     AND r.fingerprint=encode(sha256(convert_to('["actor-v1","'||a.plan_sha256||'"]','UTF8')),'hex')) THEN 'actor'
    END
FROM mf_execution.reservations r
LEFT JOIN mf_spending.operations o USING(account_id,operation_id)
CROSS JOIN LATERAL (
    SELECT count(*) AS inventory,
           coalesce(sum(maximum) FILTER (WHERE state IN ('possible','sent','uncertain')),0) AS risk,
           sum(maximum) FILTER (WHERE response_at IS NOT NULL OR confirmed IS NOT NULL) AS sent
    FROM mf_spending.calls WHERE account_id=r.account_id AND operation_id=r.operation_id
) t
WHERE r.account_id=%(account)s AND r.operation_id=ANY(%(ids)s::uuid[])
"""


def enrich(conn, params, summary, hosts, focused):
    """Reuse the ledger's authority snapshot and account lock. Never write."""
    account, observed, count = conn.execute(
        "SELECT a.account_id, transaction_timestamp(), "
        "(SELECT count(*) FROM mf_execution.reservations r WHERE r.account_id=a.account_id) "
        "FROM mf_execution.accounts a WHERE a.principal=%(principal)s AND a.project_id=%(project)s",
        params).fetchone()
    rows = {UUID(op["operation_id"]): op for op in summary["operations"]}
    import json
    from nexaweave_execution.actor_contracts import owner
    args = dict(params, account=account, ids=list(rows),
                actor_scope=owner(params["principal"], json.loads(params["scope"]))[1])
    inventories = {key: [] for key in rows}
    calls = conn.execute("""
        SELECT r.id,c.call_id,c.policy,c.state,c.maximum,c.created_at
        FROM unnest(%(ids)s::uuid[]) r(id) CROSS JOIN LATERAL (
            SELECT call_id,policy,state,maximum,created_at FROM mf_spending.calls
            WHERE account_id=%(account)s AND operation_id=r.id
            ORDER BY created_at DESC,call_id LIMIT 50
        ) c ORDER BY r.id,c.created_at DESC,c.call_id
    """, args).fetchall()
    for key, *call in calls:
        inventories[key].append(call)
    for key, closed, inventory, risk, sent, kind in conn.execute(_EVIDENCE, args).fetchall():
        op, calls = rows[key], inventories[key]
        ceiling = int(op["ceiling"])
        source, initial, changes = _history(kind, ceiling, summary["cap"] is None, inventory, calls)
        op.update(kind=kind, initial=initial, initial_source=source, changes=changes,
                  sent_maximum=None if sent is None else str(int(sent)), request_count=inventory, closed=closed,
                  **_amounts(op["state"], ceiling, closed, int(risk), int(op["confirmed"] or 0)))
        for req, (call_id, policy, state, maximum, _) in zip(op["requests"], calls, strict=True):
            if req["call_id"] != str(call_id) or req["state"] != state or req["maximum"] != str(maximum):
                raise BudgetUncertain()
            destination = _destination(policy)
            req.update(provider=policy["provider"] if destination != "unknown" else None, destination=destination)
    if not focused and count == len(rows):
        for field in ("accounted", "reserved", "uncertain", "confirmed", "calculated"):
            if sum(int(op[field] or 0) for op in rows.values()) != int(summary[field] or 0):
                raise BudgetUncertain()
    routes = capabilities(hosts, account)
    initial = os.environ.get("KNOWLEDGE_INGESTION_CEILING_MICROUSD") if routes["ingestion"]["state"] == "verified" else None
    summary.update(schema_version=2, ingestion_initial=initial, project_id=str(params["project"]), project_revision=params["revision"],
                   observed_at=observed.isoformat(), operation_count=count,
                   capabilities=routes, embedding=_embedding("KNOWLEDGE_RESEARCH_"))
    return summary
