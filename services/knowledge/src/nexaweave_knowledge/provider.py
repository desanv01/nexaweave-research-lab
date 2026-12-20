"""Graphiti 0.30.2 adapter for a single Neo4j Community database.

This is a compatibility spike. The caller supplies an already authorized scope;
the group identifier is a partition key, not an access-control decision.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
import httpx

from .local_transport import LocalPolicyViolation, local_endpoint
from .provider_metering import MeteredTransport, QueryAdmission, check_ingestion, query_requests

from .contracts import FactResult, GraphPage, GraphPageRequest, IngestResult, KnowledgeScope, OntologySpec, SearchQuery, SearchResult, SourceEnvelope
from .operations import CompletionReceipt, request_fingerprint
from .ingestion_recovery import COMPLETION_QUERY, verified_completion

os.environ["GRAPHITI_TELEMETRY_ENABLED"] = "false"  # before any graphiti_core import

from graphiti_core import Graphiti
from graphiti_core.driver.neo4j_driver import Neo4jDriver
from graphiti_core.llm_client import LLMConfig
from graphiti_core.llm_client.openai_generic_client import OpenAIGenericClient
from graphiti_core.embedder.openai import OpenAIEmbedder, OpenAIEmbedderConfig
from graphiti_core.cross_encoder.openai_reranker_client import OpenAIRerankerClient
from graphiti_core.nodes import EpisodicNode, EpisodeType
from graphiti_core.search.search_config_recipes import COMBINED_HYBRID_SEARCH_RRF, COMBINED_HYBRID_SEARCH_CROSS_ENCODER
from graphiti_core.search.search_filters import ComparisonOperator, DateFilter, SearchFilters
import openai
from openai import AsyncOpenAI


from .provider_errors import (UnsupportedCapability, ReconciliationRequired,
                              OperationConflict, ScopeViolation)
from .graph_page_provider import GraphPageProvider, _native


class Endpoint(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)
    base_url: str
    model: str = Field(min_length=1)
    api_key: SecretStr = Field(repr=False)

    @field_validator("api_key")
    @classmethod
    def nonempty_key(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value():
            raise ValueError("API key is required")
        return value


class ProviderConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)
    operating_profile: Literal["hybrid", "local_only"] = "hybrid"
    neo4j_uri: str
    neo4j_user: str
    neo4j_password: SecretStr = Field(repr=False)
    llm: Endpoint
    explicit_generation: bool = Field(default=True, exclude=True, repr=False)
    embedding: Endpoint
    local_embedding: bool = False
    embedding_dimension: int = Field(ge=1, le=4096)
    reranker: Endpoint | None = None
    search_recipe: str = "hybrid_rrf"
    structured_output_mode: str = "json_object"
    call_timeout_seconds: float = Field(default=30, gt=0, le=300)
    max_tokens: int = Field(default=4096, ge=128, le=32768)
    max_coroutines: int = Field(default=4, ge=1, le=32)
    total_llm_call_budget: int = Field(default=32, ge=1, le=10000)

    @model_validator(mode="after")
    def local_admission(self):
        if self.local_embedding:
            local_endpoint(self.embedding.base_url)
        if self.operating_profile == "local_only":
            local_endpoint(self.neo4j_uri, bolt=True)
            for endpoint in (self.llm, self.embedding, self.reranker):
                if endpoint is not None:
                    local_endpoint(endpoint.base_url)
                    if not endpoint.model.strip():
                        raise LocalPolicyViolation("explicit local model required")
            if self.search_recipe == "hybrid_cross_encoder" and self.reranker is None:
                raise LocalPolicyViolation("explicit local reranker required")
        return self

    @field_validator("neo4j_password")
    @classmethod
    def nonempty_password(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value():
            raise ValueError("Neo4j password is required")
        return value

    @classmethod
    def from_env(cls) -> "ProviderConfig":
        return cls.from_mapping(os.environ)

    @classmethod
    def from_mapping(cls, values: Mapping[str, str]) -> "ProviderConfig":
        def required(name: str) -> str:
            value = values.get(name)
            if not value:
                raise ValueError(f"{name} is required; no implicit provider fallback")
            return value
        def setting(name: str, default: str, cast):
            raw = values.get(name, default)
            try:
                return cast(raw)
            except ValueError as exc:
                raise ValueError(f"{name} must be a valid {cast.__name__}") from exc

        profile = values.get("KNOWLEDGE_OPERATING_PROFILE", "hybrid")
        if profile not in {"hybrid", "local_only"}:
            raise ValueError("unsupported knowledge operating profile")
        local_embedding = values.get("KNOWLEDGE_LOCAL_EMBEDDING", "false")
        if local_embedding not in {"true", "false"}:
            raise ValueError("invalid knowledge embedding profile")
        local = profile == "local_only"
        return cls(
            operating_profile=profile,
            neo4j_uri=required("KNOWLEDGE_NEO4J_URI"),
            neo4j_user=required("KNOWLEDGE_NEO4J_USER"),
            neo4j_password=required("KNOWLEDGE_NEO4J_PASSWORD"),
            # Preserve the historic display defaults. Neither is a dispatch grant.
            explicit_generation=bool(values.get("KNOWLEDGE_LLM_BASE_URL") and values.get("KNOWLEDGE_LLM_MODEL")),
            llm=Endpoint(base_url=required("KNOWLEDGE_LLM_BASE_URL") if local else values.get("KNOWLEDGE_LLM_BASE_URL", "https://api.deepseek.com"), model=required("KNOWLEDGE_LLM_MODEL") if local else values.get("KNOWLEDGE_LLM_MODEL", "deepseek-flash"), api_key=required("KNOWLEDGE_LLM_API_KEY")),
            embedding=Endpoint(base_url=required("KNOWLEDGE_EMBEDDING_BASE_URL"), model=required("KNOWLEDGE_EMBEDDING_MODEL"), api_key=required("KNOWLEDGE_EMBEDDING_API_KEY")),
            local_embedding=local_embedding == "true",
            embedding_dimension=int(required("KNOWLEDGE_EMBEDDING_DIMENSION")),
            reranker=Endpoint(base_url=required("KNOWLEDGE_RERANKER_BASE_URL"), model=required("KNOWLEDGE_RERANKER_MODEL"), api_key=required("KNOWLEDGE_RERANKER_API_KEY")) if values.get("KNOWLEDGE_SEARCH_RECIPE") == "hybrid_cross_encoder" else None,
            search_recipe=values.get("KNOWLEDGE_SEARCH_RECIPE", "hybrid_rrf"),
            structured_output_mode=values.get("KNOWLEDGE_STRUCTURED_OUTPUT_MODE", "json_object"),
            call_timeout_seconds=setting("KNOWLEDGE_CALL_TIMEOUT_SECONDS", "30", float),
            max_tokens=setting("KNOWLEDGE_MAX_TOKENS", "4096", int),
            max_coroutines=setting("KNOWLEDGE_MAX_COROUTINES", "4", int),
            total_llm_call_budget=setting("KNOWLEDGE_TOTAL_LLM_CALL_BUDGET", "32", int),
        )


class BoundedGenericClient(OpenAIGenericClient):
    """One SDK attempt per Graphiti call, with parsed-schema validation and budget."""

    def __init__(self, *, budget: int, **kwargs: Any):
        client = kwargs.get("client")
        if client is None or (
            isinstance(client, openai.AsyncOpenAI)
            and not isinstance(getattr(client._client, "_transport", None), MeteredTransport)
        ):
            raise ValueError("explicit metered or scripted generation client required")
        super().__init__(**kwargs)
        self._remaining = budget
        self._budget_lock = asyncio.Lock()

    async def _generate_response_with_retry(self, messages, response_model=None, max_tokens=None, model_size=None):
        # Graphiti's edge extractor supplies its own, potentially larger, limit.
        max_tokens = self.max_tokens if max_tokens is None else min(max_tokens, self.max_tokens)
        async with self._budget_lock:
            if self._remaining <= 0:
                raise RuntimeError("LLM call budget exhausted")
            self._remaining -= 1
        result = await self._generate_response(messages, response_model, max_tokens=max_tokens, model_size=model_size)
        if response_model is not None:
            if not isinstance(result, Mapping):
                raise ValueError("LLM response must be a JSON object")
            return response_model.model_validate(result).model_dump(mode="json")
        return result


class CommunityGraphiti(Graphiti):
    """Keep every logical group on Neo4j Community's one physical database."""

    def _resolve_request_scope(self, group_id: str | None):
        if not group_id or not group_id.startswith("mf1_"):
            raise ValueError("application-derived group_id required")
        return group_id, self.driver, self.clients


def _request_fingerprint(scope: KnowledgeScope, source: SourceEnvelope, ontology: OntologySpec) -> str:
    payload = {
        "scope": scope.model_dump(mode="json"),
        "source": source.model_dump(mode="json"),
        "ontology": ontology.model_dump(mode="json"),
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _node_labels(value: object) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or len(value) > 64:
        raise ValueError("invalid graph node labels")
    return tuple(value)


def _fact(scope: KnowledgeScope, kind: str, value: Any, *, score: float | None = None, evidence_ids=()) -> FactResult:
    if value.group_id != scope.group_id:
        raise ScopeViolation(f"{kind} outside authorized group")
    attributes = _native(getattr(value, "attributes", None) or {})
    attributes = {key: item for key, item in attributes.items()
                  if key not in {"labels", "summary", "expired_at"} and "embedding" not in key.lower()}
    return FactResult(
        provider_id=str(value.uuid), scope=scope, kind=kind,
        name=getattr(value, "name", None), fact=getattr(value, "fact", None),
        source_node_id=getattr(value, "source_node_uuid", None), target_node_id=getattr(value, "target_node_uuid", None),
        episode_ids=tuple(getattr(value, "episodes", None) or ()), evidence_ids=tuple(evidence_ids),
        labels=_node_labels(getattr(value, "labels", ())) if kind == "node" else (),
        summary=getattr(value, "summary", None) if kind == "node" else None,
        valid_at=_native(getattr(value, "valid_at", None)), invalid_at=_native(getattr(value, "invalid_at", None)),
        expired_at=_native(getattr(value, "expired_at", None)) if kind == "edge" else None,
        created_at=_native(getattr(value, "created_at", None)), attributes=attributes, score=score,
    )


class GraphitiKnowledgeProvider(GraphPageProvider):
    def __init__(self, config: ProviderConfig | None = None, *, graphiti: Any = None):
        self.config = config
        self.graphiti = graphiti
        self._owned_clients: list[AsyncOpenAI] = []
        self._owned_http_clients: list[httpx.AsyncClient] = []
        self._owned_transports: list[MeteredTransport] = []
        self._closed = False
        self._owned_driver: Any = None
        if graphiti is not None and config is not None and config.operating_profile == "local_only":
            raise LocalPolicyViolation("injected graph client denied in local knowledge profile")
        if graphiti is not None:
            # Only deterministic adapters are supported at this constructor
            # seam. A prebuilt Graphiti can otherwise carry default SDK clients.
            clients = getattr(graphiti, "clients", None)
            for name in ("llm_client", "embedder", "cross_encoder"):
                client = getattr(clients, name, None)
                if isinstance(getattr(client, "client", None), openai.AsyncOpenAI):
                    raise ValueError("injected model transport denied")

    async def initialize(self) -> None:
        if self._closed:
            raise RuntimeError("provider is closed")
        try:
            await self._initialize()
        except BaseException:
            try:
                await self.close()
            except BaseException:
                pass  # Preserve the original initialization failure.
            raise

    async def _initialize(self) -> None:
        if self.graphiti is not None:
            if ((self.config and self.config.operating_profile == "local_only")
                    or (self.config is None and os.getenv("KNOWLEDGE_OPERATING_PROFILE") == "local_only")):
                raise LocalPolicyViolation("injected graph client denied in local knowledge profile")
            await self.graphiti.build_indices_and_constraints()
            return
        config = self.config or ProviderConfig.from_env()
        self.config = config
        if config.search_recipe not in {"hybrid_rrf", "hybrid_cross_encoder"}:
            raise ValueError("unsupported search recipe")
        if config.structured_output_mode not in {"json_object", "json_schema"}:
            raise ValueError("unsupported structured output mode")
        if config.search_recipe == "hybrid_cross_encoder" and config.reranker is None:
            raise ValueError("reranker endpoint required for cross encoder recipe")

        local = config.operating_profile == "local_only"

        def client(role: str, endpoint: Endpoint, *, enabled=True) -> AsyncOpenAI:
            unbilled = local or (role == "embedding" and config.local_embedding)
            transport = MeteredTransport(role, endpoint, local=unbilled, enabled=enabled,
                                         max_tokens=1 if role == "reranking" else config.max_tokens)
            self._owned_transports.append(transport)
            http_client = httpx.AsyncClient(transport=transport, trust_env=False,
                                           follow_redirects=False, timeout=config.call_timeout_seconds)
            self._owned_http_clients.append(http_client)
            instance = AsyncOpenAI(api_key=endpoint.api_key.get_secret_value(), base_url=endpoint.base_url,
                                   timeout=config.call_timeout_seconds, max_retries=0, http_client=http_client)
            self._owned_clients.append(instance)
            return instance

        llm = BoundedGenericClient(
            config=LLMConfig(api_key=config.llm.api_key.get_secret_value(), base_url=config.llm.base_url, model=config.llm.model, small_model=config.llm.model, temperature=0, max_tokens=config.max_tokens),
            client=client("generation", config.llm, enabled=config.explicit_generation), max_tokens=config.max_tokens,
            structured_output_mode=config.structured_output_mode, budget=config.total_llm_call_budget,
        )
        embedder = OpenAIEmbedder(
            config=OpenAIEmbedderConfig(api_key=config.embedding.api_key.get_secret_value(), base_url=config.embedding.base_url, embedding_model=config.embedding.model, embedding_dim=config.embedding_dimension),
            client=client("embedding", config.embedding),
        )
        # Omission creates a default OpenAI client. Preserve the local RRF
        # compatibility client, but never lend a hosted generation route to it.
        rerank_endpoint = config.reranker or config.llm
        reranker = OpenAIRerankerClient(
            config=LLMConfig(api_key=rerank_endpoint.api_key.get_secret_value(), base_url=rerank_endpoint.base_url, model=rerank_endpoint.model, small_model=rerank_endpoint.model if config.operating_profile == "local_only" else None),
            client=client("reranking", rerank_endpoint, enabled=local or config.reranker is not None),
        )
        graph_options = {}
        if config.operating_profile == "local_only":
            self._owned_driver = Neo4jDriver(config.neo4j_uri, config.neo4j_user,
                                            config.neo4j_password.get_secret_value())
            graph_options["graph_driver"] = self._owned_driver
        self.graphiti = CommunityGraphiti(
            uri=config.neo4j_uri, user=config.neo4j_user, password=config.neo4j_password.get_secret_value(),
            llm_client=llm, embedder=embedder, cross_encoder=reranker,
            max_coroutines=config.max_coroutines,
            **graph_options,
        )
        await self.graphiti.build_indices_and_constraints()

    @property
    def _driver(self):
        if self.graphiti is None:
            raise RuntimeError("initialize() required")
        return self.graphiti.driver

    async def _rows(self, cypher: str, **params):
        # All Cypher is fixed in this module. No caller text enters the query string.
        records, _, _ = await self._driver.execute_query(cypher, params=params, routing_="r")
        return records

    async def ingest(self, scope: KnowledgeScope, source: SourceEnvelope, ontology: OntologySpec) -> IngestResult:
        if source.ontology_revision != ontology.revision:
            raise ValueError("ontology revision mismatch")
        episode_id = str(scope.episode_uuid(source.operation_id))
        fingerprint = _request_fingerprint(scope, source, ontology)
        rows = await self._rows(
            "MATCH (e:Episodic {uuid: $uuid}) RETURN e.group_id AS group_id, e.content AS content, e.source_description AS sha256",
            uuid=episode_id,
        )
        if rows:
            row = rows[0]
            if row["group_id"] != scope.group_id:
                raise OperationConflict("operation ID exists with a different scope")
            if row["sha256"] != source.source_sha256 or row["content"] != source.content:
                raise OperationConflict("operation ID exists with different request input")
            markers = await self._rows("MATCH (o:MiroFishIngest {uuid: $uuid}) RETURN o.group_id AS group_id, o.fingerprint AS fingerprint, o.status AS status", uuid=episode_id)
            if not markers:
                raise ReconciliationRequired("episode exists without a request marker")
            marker = markers[0]
            if marker["group_id"] != scope.group_id or marker["fingerprint"] != fingerprint:
                raise OperationConflict("operation ID exists with different request metadata")
            if marker["status"] == "complete":
                return IngestResult(episode_id=episode_id, already_exists=True, facts=())
            raise ReconciliationRequired("episode exists but completion is not proven")

        marker = await self._rows("MATCH (o:MiroFishIngest {uuid: $uuid}) RETURN o.uuid AS uuid", uuid=episode_id)
        if marker:
            raise ReconciliationRequired("completion marker exists without its episode")

        # Check the active source and prices before precreating the episode.
        # A completed replay above still works when provider access is disabled.
        check_ingestion(scope, fingerprint)
        for transport in self._owned_transports:
            if transport.role != "reranking" or transport.enabled:
                transport.policy()

        # Pinned Graphiti add_episode(uuid=...) looks up an existing episode first.
        # Precreate that exact episode, then mark success separately. A failure
        # after this mutation is deliberately classified as uncertain.
        episode = EpisodicNode(
            uuid=episode_id, name=source.source_name, group_id=scope.group_id,
            labels=[], source=EpisodeType.text if source.source_kind == "document" else EpisodeType.message,
            content=source.content, source_description=source.source_sha256,
            created_at=source.recorded_at, valid_at=source.asserted_valid_at or source.recorded_at,
        )
        entity_types, edge_types, edge_type_map = ontology.graphiti_types()
        try:
            await episode.save(self._driver)
            await self._driver.execute_query(
                "MERGE (o:MiroFishIngest {uuid: $uuid}) SET o.group_id = $group_id, o.sha256 = $sha256, o.fingerprint = $fingerprint, o.status = 'pending'",
                params={"uuid": episode_id, "group_id": scope.group_id, "sha256": source.source_sha256, "fingerprint": fingerprint},
            )
            result = await self.graphiti.add_episode(
                name=source.source_name, episode_body=source.content, source_description=source.source_sha256,
                reference_time=source.asserted_valid_at or source.recorded_at,
                source=episode.source, group_id=scope.group_id, uuid=episode_id,
                entity_types=entity_types, edge_types=edge_types, edge_type_map=edge_type_map,
                update_communities=False,
            )
            check_ingestion(scope, fingerprint)
            if result.episode.uuid != episode_id or result.episode.group_id != scope.group_id:
                raise ScopeViolation("Graphiti returned an unexpected episode identity or scope")
            raw_facts = ([_fact(scope, "episode", result.episode)]
                         + [_fact(scope, "node", node) for node in result.nodes]
                         + [_fact(scope, "edge", edge) for edge in result.edges])
            facts = tuple([
                await self._decorate_fact(scope, fact, pending_episode=episode_id,
                                          pending_evidence=source.evidence_ids,
                                          pending_valid_at=source.asserted_valid_at)
                for fact in raw_facts
            ])
            await self._driver.execute_query(
                "MERGE (o:MiroFishIngest {uuid: $uuid}) SET o.group_id = $group_id, o.sha256 = $sha256, o.fingerprint = $fingerprint, o.status = 'complete', o.evidence_ids = $evidence_ids, o.asserted_valid_at = $asserted_valid_at",
                params={"uuid": episode_id, "group_id": scope.group_id, "sha256": source.source_sha256, "fingerprint": fingerprint, "evidence_ids": [str(item) for item in source.evidence_ids], "asserted_valid_at": source.asserted_valid_at},
            )
            # Graphiti returns historical invalidations alongside the current write.
            # They keep their own provenance and belong in graph reads.
            receipt_facts = tuple(
                fact for fact in facts
                if not (
                    fact.kind == "edge"
                    and fact.episode_ids
                    and episode_id not in fact.episode_ids
                    and fact.invalid_at is not None
                    and fact.expired_at is not None
                )
            )
            return IngestResult(episode_id=episode_id, already_exists=False, facts=receipt_facts)
        except Exception as exc:
            raise ReconciliationRequired(f"ingestion outcome uncertain for {episode_id}") from exc

    async def completion_proof(self, scope: KnowledgeScope, source: SourceEnvelope,
                               ontology: OntologySpec) -> CompletionReceipt:
        """Read back the exact completed episode and marker; never dispatch work."""
        try:
            scope = KnowledgeScope.model_validate(scope.model_dump())
            source = SourceEnvelope.model_validate(source.model_dump())
            ontology = OntologySpec.model_validate(ontology.model_dump())
            fingerprint = request_fingerprint(scope, source, ontology)
            if len(set(source.evidence_ids)) != len(source.evidence_ids):
                raise ValueError
        except (AttributeError, TypeError, ValueError) as exc:
            raise ValueError("invalid knowledge proof request") from None
        expected = CompletionReceipt(scope.group_id, scope.episode_uuid(source.operation_id),
                                     fingerprint, source.evidence_ids)
        rows = await self._rows(COMPLETION_QUERY, uuid=str(expected.episode_id))
        return verified_completion(rows, expected, source.content, source.source_sha256)

    async def search(self, scope: KnowledgeScope, query: SearchQuery, *,
                     admission: QueryAdmission | None = None) -> SearchResult:
        if query.recorded_before is not None:
            raise UnsupportedCapability("recorded_before requires retained evidence research")
        async with query_requests(admission, scope, query, self.config):
            for transport in self._owned_transports:
                if (transport.role == "embedding" or
                        (transport.role == "reranking" and self.config.search_recipe == "hybrid_cross_encoder")):
                    transport.policy()
            return await self._search(scope, query)

    async def _search(self, scope: KnowledgeScope, query: SearchQuery) -> SearchResult:
        config = self.config
        recipe = COMBINED_HYBRID_SEARCH_CROSS_ENCODER if config and config.search_recipe == "hybrid_cross_encoder" else COMBINED_HYBRID_SEARCH_RRF
        cutoff = query.valid_at
        if cutoff is None:
            results = await self.graphiti.search_(query.text, config=recipe.model_copy(update={"limit": query.top_k}), group_ids=[scope.group_id])
        else:
            cutoff = cutoff.astimezone(timezone.utc)
            edge_recipe = recipe.model_copy(update={
                "limit": query.top_k, "node_config": None, "episode_config": None, "community_config": None,
            })
            search_filter = SearchFilters(
                valid_at=[[DateFilter(date=cutoff, comparison_operator=ComparisonOperator.less_than_equal)]],
                invalid_at=[
                    [DateFilter(comparison_operator=ComparisonOperator.is_null)],
                    [DateFilter(date=cutoff, comparison_operator=ComparisonOperator.greater_than)],
                ],
                created_at=[[DateFilter(
                    date=datetime.now(timezone.utc), comparison_operator=ComparisonOperator.less_than_equal,
                )]],
            )
            results = await self.graphiti.search_(
                query.text, config=edge_recipe, group_ids=[scope.group_id], search_filter=search_filter,
            )
        facts: list[FactResult] = []
        for kind, values, scores in (
            ("edge", results.edges, results.edge_reranker_scores),
            ("node", results.nodes, results.node_reranker_scores),
            ("episode", results.episodes, results.episode_reranker_scores),
        ):
            for index, value in enumerate(values):
                fact = _fact(scope, kind, value, score=scores[index] if index < len(scores) else None)
                facts.append(await self._decorate_fact(scope, fact))
        return SearchResult(facts=tuple(facts))

    async def entity(self, scope: KnowledgeScope, provider_id: str) -> SearchResult:
        UUID(provider_id)  # reject arbitrary values before database access
        rows = await self._rows(
            "MATCH (n:Entity {uuid: $uuid, group_id: $group_id}) RETURN properties(n) AS properties, labels(n) AS labels",
            uuid=provider_id, group_id=scope.group_id,
        )
        if not rows:
            return SearchResult(facts=())
        data = _native(dict(rows[0]["properties"]))
        facts = [await self._decorate_fact(scope, FactResult(provider_id=data["uuid"], scope=scope, kind="node", name=data.get("name"),
                            labels=_node_labels(rows[0]["labels"]), summary=data.get("summary"),
                            created_at=data.get("created_at"), attributes={k: v for k, v in data.items() if k not in {"uuid", "group_id", "name", "labels", "summary", "expired_at", "created_at"} and "embedding" not in k.lower()}))]
        relations = await self._rows(
            "MATCH (a:Entity)-[r:RELATES_TO]-(b:Entity) WHERE a.uuid = $uuid AND a.group_id = $group_id AND b.group_id = $group_id AND r.group_id = $group_id RETURN properties(r) AS properties, startNode(r).uuid AS source_id, endNode(r).uuid AS target_id LIMIT 100",
            uuid=provider_id, group_id=scope.group_id,
        )
        for row in relations:
            edge = _native(dict(row["properties"]))
            ids = tuple(edge.get("episodes") or ())
            facts.append(await self._decorate_fact(scope, FactResult(provider_id=edge["uuid"], scope=scope, kind="edge", name=edge.get("name"), fact=edge.get("fact"), source_node_id=row["source_id"], target_node_id=row["target_id"], episode_ids=ids, valid_at=edge.get("valid_at"), invalid_at=edge.get("invalid_at"), expired_at=edge.get("expired_at"), created_at=edge.get("created_at"), attributes={k: v for k, v in edge.items() if k not in {"uuid", "group_id", "name", "fact", "episodes", "labels", "summary", "valid_at", "invalid_at", "expired_at", "created_at"} and "embedding" not in k.lower()})))
        return SearchResult(facts=tuple(facts))

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        graphiti, self.graphiti = self.graphiti, None
        clients, self._owned_clients = self._owned_clients, []
        http_clients, self._owned_http_clients = self._owned_http_clients, []
        transports, self._owned_transports = self._owned_transports, []
        driver, self._owned_driver = self._owned_driver, None
        errors = []
        if graphiti is not None:
            try:
                await graphiti.close()
                driver = None  # Graphiti owns the driver's successful close.
            except BaseException as exc:
                errors.append(exc)
        for resource, method in ([(driver, "close")] if driver is not None else []) + [(c, "close") for c in clients] + [(c, "aclose") for c in http_clients] + [(t, "aclose") for t in transports]:
            try:
                await getattr(resource, method)()
            except BaseException as exc:
                errors.append(exc)
        if errors:
            raise errors[0]
