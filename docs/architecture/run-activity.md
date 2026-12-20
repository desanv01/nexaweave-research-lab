# Run and observe both platforms

## Operator setup

Use the installed research-local profile. Run the existing operator migrations before launching new monitored simulations. The additive mf_activity schema stores one ordered journal per run and an operation receipt per projected event. An older installation with no schema can continue reading existing results. A pre-upgrade result has no live journal and the UI must never synthesize one from a summary.

Use the same observation-event write configuration as connected reporting. Set NEXAWEAVE_OBSERVATION_EVENTS_ENABLED to 1 and bind NEXAWEAVE_OBSERVATION_ARTIFACT_ROOT, NEXAWEAVE_OBSERVATION_RUNTIME_SHA256 and the NEXAWEAVE_OBSERVATION_NEO4J_URI, USER and PASSWORD fields to the managed owner's existing protected local settings. Keep secrets outside the repository. The graph target, runtime digest, principal, source scope and artifact root must match. Without write authority observations can accumulate pending projection. A report cannot use those events until verified. Do not point a second writer at another graph to clear the backlog.

On Preparation choose one platform or both. Keep inherited scheduling and sampling by default. The optional controls freeze directed follows, named feed presets, local clock offsets, eligible hours and integer activity percentages. Ranked mode applies the reviewed morning and work period policy and orders the returned candidates using recency, engagement relative to threshold, topic overlap and follow affinity. The original sampler still determines candidacy. Explicit search may return a muted author. Personalized refresh filters muted authors before ranking. Paired checkpoint preparation has separate eligibility rules. A fork has its own identity and does not inherit report admission.

## What the monitor counts

From a protected launch or Recent operations, open activity. The guided monitor uses the same protected read endpoint. Reconnecting and paging issue reads only. A terminal failure or cancellation can retain usable partial observations. Use the launch status for final settlement. Holding the view does not pause simulation. Inspect the actual platform, actor ID, simulated round and time, decision, target, outcome and graph disposition. Feed delivery establishes exposure to returned items. It cannot establish attention or causation.

The child sends bounded JSON frames over a dedicated inherited pipe. A native write must pass effect validation. Each committed result is flushed immediately. Its parent binds the attempt and child instance under the active lease before acknowledging a contiguous sequence. Missing acknowledgements fail that producer. The graph dispatcher recovers admitted rows without repeating a native action. A crash between SQLite commit and parent admission is an incomplete run. Do not infer a complete history from the prefix or repeat a possibly committed action. Inspect both the native receipt and the journal. Do not promote an uncertain result to completed.

POST /api/native-observations/activity/<graph_id> accepts the original schema_version, launch_id and launch_sha256 with after (exclusive, initially zero) and limit (1 to 50). next is the last delivered sequence. latest, coverage and per-platform counts describe the authorized snapshot. An empty page never advances beyond its high-water mark. The browser detaches data, verifies hashes, rejects inconsistent pages and clears protected details on authority loss. Keep journal contents as private as the original inputs.

## Reporting and recovery

An event belongs to the simulation layer of its run. Identity includes the originating execution and evidence digest. A graph operation reconciles its deterministic identity and relationships before committing a verified receipt. A mismatched object remains blocked. Revocation prevents further authorized reads or writes. Graph lag is independent of native completion.

A whole-run report rechecks graph receipts. A limited report requires its selected event and dependencies, including verified checkpoint history. Its native index is the event's position within that platform in the journal. Original native observation positions remain separate. The report binds the exact record and dependency hashes. A follow-up on that selection must retrieve and cite its native marker. Citations establish reference integrity only. A preparation restricted to selected excerpts cannot be expanded to entire source documents by this selection path.

Stop admission, drain owned workers and keep the databases and checkpoint files together before rollback. Retain the journal, graph receipts and their migration history. Do not downgrade a writer over a newer active run or replay a pending reservation. Use a matched backup when restoring older software. Reopen by the original identity after recovery and verify pending operations before resuming writes.
