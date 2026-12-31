# Investigating changing knowledge in the Workbench

Open the local research Workbench with the authorized project graph. Use the investigation panel to load available layers and recent investigations. Choose one or more layers, a method and a question. A source-only selection is the default. The graph display is a routing identifier. Server-side scope bindings, project revision, principal and evidence checks govern every read.

## Comparing evidence

- Start with the measured hybrid method when a local embedding endpoint is configured. Expand the details on each hit to inspect component ranks. Switch methods to compare the same question, selection and both UTC cutoffs. Save each result separately. A source match is a candidate, never a factual verdict.
- Lexical search uses BM25 over admitted excerpts. The graph method votes for cited relationships by term and predicate overlap. Embeddings rank by cosine similarity. Fusion sums each available weight divided by three plus the one-based rank. The weights are 2 for embeddings, 1 for text and 0.5 for relationships. Evidence IDs break ties. The optional local reranker consumes the eligible fused list. The provider must return one finite score per input. No production reranker is included.
- When only embeddings return matches and the question contains no digits, hybrid search gives other passages a chance to appear before repeated log entries. A block must have at least three lines with distinct leading counters and identical messages. The best match keeps its score. Later blocks of the same template have their score divided by one plus the eligible passage count. Every occurrence remains available with its original ID and component ranks. A changed quantity or status counts as a different message.
- This view reads a bounded live graph and verifies episode and source provenance. It does not query an unconstrained global index. It scores graph-backed evidence, not every retained document. Use the Source Library and existing passage reader for unindexed originals. Selecting passage IDs can only narrow an investigation. Changes to evidence can invalidate a saved result.
- The graph limit is five pages of 100 edges per display. Select up to five displays, up to 100 evidence IDs and up to 20 results. Truncation, missing provenance or lag must be resolved before using a result for a hosted answer. Try a narrower authorized graph. A failed model request does not silently switch to another method.
- Enter two distinct entity IDs to check directed two-link paths. Inspect the intermediate entity, each source quotation and the competing paths. A list of alternatives or a shared noun does not decide which claim is true. A reversed link is not supporting evidence. Each path stays within its own display and claim class.
- Use the effective date for the time a claim applies and the recorded date for the information available to the researcher. A single cutoff supplies both. With neither, the server fixes the current time once. Start times are inclusive and end times exclusive. Later corrections stay hidden from earlier knowledge views. Compare a saved predecessor with the newly applicable claim. The comparison aligns passage positions for navigation only. It does not infer that two editions replace each other.
- Retained graph history has limits. An earlier deleted claim cannot be reconstructed from a later assertion. Records with missing time provenance, unproved mixed-validity passages or broken links cannot supply a complete historical result. Claim observations record what was read. They cannot authenticate an unobserved earlier version. Existing versions 1–3 retain their original behavior.
- For simulation, choose the precise display, run, round and platform. Inspect the event, actor, branch, checkpoint and journal receipts. Pending or unverified projections cannot be promoted to evidence. Simulation, inference and assumptions stay distinct from sources.

## Reports, access and costs

Use the evidence export for a provider-free report. The JSON record preserves the request, clocks, model label, scores, hits, relationships, citations, coverage, events and displayed turns. Reopening, comparing and exporting recheck the live evidence. An expired session requires reconnection. Downloaded files remain the operator’s responsibility.

An explicit question about a complete, unambiguous source result may use the managed DeepSeek Flash route. This sends the question, permitted excerpts and applicable history to the hosted provider. The first turn requires the report role and a follow-up requires both managed roles. Keep the existing account, pinned route, tariff, expiry, per-call ceiling and recovery guard. A graph-only or unmanaged reader cannot originate a paid request. The service shows full referenced passages to preserve surrounding qualifications. Check their meaning before relying on them.

A request UUID identifies an intent. Retry the identical intent to recover its saved result. A changed request under that identity is refused. An unresolved dispatch stays fenced and its spending ceiling stays held. Estimated usage is not an invoice. Do not start a replacement operation to recover a response. History reads do not need the provider. The latest 50 saved investigations are listed per authorized display and project revision. Conversation history returns up to 50 turns within the response limit and permits at most 32 turns in a parent chain.

## Local configuration and upgrades

The authenticated local research route accepts schema version 4 on the existing graph research POST. Operations are catalogue, investigate, reopen, discuss and discussion. Keep the bearer token and all service settings out of source control. Configure only the server environment.

| Variable | Purpose |
| --- | --- |
| `KNOWLEDGE_RESEARCH_EMBEDDING_BASE_URL` | Trusted literal loopback API root including port and any version prefix. The service appends /embeddings. |
| `KNOWLEDGE_RESEARCH_EMBEDDING_MODEL` | Locally served embedding model alias. |
| `KNOWLEDGE_RESEARCH_EMBEDDING_DIMENSION` | Expected vector dimension from 1 through 4096. |
| `KNOWLEDGE_RESEARCH_RERANKER_BASE_URL` and `KNOWLEDGE_RESEARCH_RERANKER_MODEL` | Optional local /rerank endpoint and model alias. |
| `KNOWLEDGE_RESEARCH_NATIVE_ROOT` | Existing authorized native artifact root where required for receipt verification. |

No local text generator is required. Keep local models pinned to their configured aliases. Changing a model behind an unchanged alias requires a fresh comparison. Reopening a result reads the saved ordering without invoking the model again.

Back up the paired stores and retained artifacts before upgrading. Apply the normal project store migrations, including 0007, before admitting investigations. The additive tables hold results, observed claims and turns. There is no rewrite of legacy records. For rollback, stop new admissions, reconcile open work and retain all accounting evidence. Use the existing version-compatible client paths with the upgraded service or restore a matched pre-upgrade snapshot into an isolated installation. Do not downgrade a live ledger or erase pending claims. Preserve post-backup holds and results before switching installations.
