"""Version four is opt-in. Versions 1–3 remain read-compatible."""
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from .contracts import StrictModel, _aware
from nexaweave_storage.validation import display_id


class Investigation(StrictModel):
    schema_version: Literal[4]
    operation: Literal["catalogue", "investigate", "reopen"]
    display_graph_id: str
    operation_id: UUID | None = None
    project_revision: int | None = Field(None, ge=1)
    text: str | None = Field(None, min_length=1, max_length=2000)
    displays: tuple[str, ...] = Field((), max_length=5)
    method: Literal["lexical", "embedding", "hybrid", "graph", "reranked"] = "lexical"
    top_k: int = Field(10, ge=1, le=20)
    valid_at: datetime | None = None
    recorded_before: datetime | None = None
    round_number: int | None = Field(None, ge=0, le=2147483647)
    platform: Literal["twitter", "reddit"] | None = None
    source_node_id: UUID | None = None
    target_node_id: UUID | None = None
    evidence_ids: tuple[UUID, ...] | None = Field(None, min_length=1, max_length=100)

    @model_validator(mode="after")
    def validate_scope(self):
        display_id(self.display_graph_id)
        base = {"schema_version", "operation", "display_graph_id"}
        if self.operation == "catalogue":
            if self.model_fields_set != base:
                raise ValueError("unexpected catalogue options")
            return self
        if self.operation_id is None:
            raise ValueError("missing operation identity")
        if self.operation == "reopen":
            if self.model_fields_set != base | {"operation_id"}:
                raise ValueError("immutable research")
            return self
        if not self.text or not self.text.strip() or not self.project_revision or not self.displays:
            raise ValueError("incomplete investigation")
        if len(set(self.displays)) != len(self.displays):
            raise ValueError("repeated display")
        for name in self.displays:
            display_id(name)
        for stamp in (self.valid_at, self.recorded_before):
            if stamp is not None:
                _aware(stamp)
        if self.evidence_ids and len(set(self.evidence_ids)) != len(self.evidence_ids):
            raise ValueError("duplicate selection")
        if self.source_node_id is not None or self.target_node_id is not None:
            if not self.source_node_id or not self.target_node_id or self.source_node_id == self.target_node_id:
                raise ValueError("distinct endpoints required")
        return self

    def canonical(self):
        return self.model_dump(mode="json", exclude_none=True)
