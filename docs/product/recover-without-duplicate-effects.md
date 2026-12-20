# Recovering a research operation after a lost reply

## Start with the saved operation

Reconnect to the same project and graph in the Research Workbench. Open **Recent operations**. Filter by state, page through the saved rows or enter the operation ID. A filtered page can be empty and still have another page. Search within the loaded rows is separate from looking up an exact ID.

Select the row and choose **Check status**. This reads the current records. It does not start another job. If the account, graph or reviewed inputs have changed, reconnect and review the current record before acting.

| Indicator | What to look for | Safe action |
| --- | --- | --- |
| Work | The saved task may still be running even if the tab disappeared. | Open a completed result or reconcile the same operation. |
| Delivery | A missing reply leaves the outcome uncertain. | Check the original attempt. Avoid submitting a second Start. |
| Charge | A reservation or hold can survive a network failure. | Keep it until the corresponding accounting evidence resolves it. A graph receipt alone cannot determine a charge. |
| Cleanup | A result can be complete while a resource is still closing. | Let shutdown finish. If offered, review and confirm **Retry cleanup** for the retained preparation transport. |

Actions depend on the current permissions, saved fingerprint, operation type and available service. An unavailable or unknown status is a reason to preserve the record. A pending cancellation may still be followed by an already committed result. Reopen it before deciding whether any more work is required.

## Graph, simulation and report recovery

- **Graph ingestion.** Use **Verify graph** on an unresolved ingestion. The service checks the expected episode, source, content digest, evidence and completion marker against the admitted attempt. A match can repair the missing completion record. Incomplete, foreign or conflicting evidence leaves the operation unresolved. Verification cannot start another extraction.
- **Preparation and simulation.** Look up the original operation. Reconciliation checks the saved workflow identity. A cancellation before handoff can release an unstarted reservation when the store confirms no child was admitted. After handoff, allow the owner to drain and reconcile its work. Reopening an existing continuation uses the [saved checkpoint and child](capture-and-continue.md).
- **Reports and follow-ups.** Reopen the selected result and check its evidence before downloading it again. Keep the original report, conversation position, locale and question when recovering a missing answer. An intentional change requires a new turn after reconciling the old one.
- **Legacy workflows.** Review a retained graph and its draft separately. Verify the existing batch before requesting recovery. Replacement and reset require a fresh review of the current generation. Reset retains historical references. It does not erase remote data. A legacy report or interview whose owner disappeared after dispatch may remain uncertain. Avoid repeating a request on the assumption that a missing reply means no effect occurred.

## Service ownership and recovery data

The protected history endpoint is `POST /api/operations/<graph_id>/recent` in the research-local application. It reads scoped operation metadata with a bounded cursor. The separate `retry-cleanup` action is restricted to the exact retained preparation attempt. Neither endpoint grants access to a different graph, account or provider. Legacy file-backed work remains in its project views.

The managed launcher has independent controls for preparation, native execution, reports and follow-ups. The `NEXAWEAVE_MANAGED_` settings for each role use its own `*_ENABLED` flag. Enabling one service does not authorize the others. Configure the required account, runtime identity, limits, transport and artifact directories for the selected services. A local model transport requires an explicitly configured compatible endpoint. No generator is downloaded by recovery. Keep credentials out of source, browser state, logs and research exports.

During shutdown stop new admissions, let owned work and late replies settle, then release the worker, child processes and transports. If a resource stays pending, preserve the owner information. Do not terminate unrelated processes by name or by a port number. An external service shared by other projects has its own lifecycle.

## Upgrade and rollback

1. Stop new work and let current operations settle. Record unresolved operation IDs, pending charges and the active service owners.
2. Back up the matching PostgreSQL and graph data, application data directories, artifacts, project metadata and simulation folders together. Include the per-simulation `operations.sqlite3` and report `_legacy_reports.sqlite3` journals with their sidecars. Use a consistent database backup or stop all writers first.
3. Start the matching application and worker versions. Reopen a saved operation and verify its original identity and result. Legacy records with inadequate proof may require explicit review. Do not invent missing receipts.
4. If rollback is needed, stop the new writers first. Preserve evidence created after the backup. Restore the matching application, workers and consistent data snapshot in isolation. Reconcile external effects and charges that occurred after the snapshot before enabling new submissions. An older binary cannot safely interpret every newer recovery record.

Recovery prevents a second local admission for the same verified intent. An external provider can accept a request before losing its response. When that provider supplies no verifiable outcome, the honest state remains uncertain.
