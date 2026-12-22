# Move and recover research

Use the **Move research** panel in the protected Research Workbench or the installed Python operator. Keep the archive and the separate SHA-256 receipt private. The digest checks integrity. It proves neither the sender's identity nor the recipient's right to receive a copy. There is no built-in encryption. Verify the digest over a trusted channel before restoration.

## Installation and recovery

Back up the destination's PostgreSQL, graph and file state together. Use the matching installed backend and knowledge packages. In the configured knowledge environment, run `python -m nexaweave_execution.operator_bootstrap migrate --controlled-experiments --research-transfer`. This adds the transfer journal and local search index. Existing READY reconstruction still requires its dedicated migration and operator. A missing or incompatible store blocks publication. Keep the old reader available during the upgrade.

Use an authorized source graph on a destination project that you own. It is the permission boundary for a separate recovery, never the project being overwritten. Keep the connection on loopback. Provide the configured preparation and report roots to export historical files. The destination does not need the source directories, account secrets or a generation provider.

The following commands run in the configured backend environment. Use new absolute private output paths. On Windows use a normalized drive path with backslashes. Get the revision from the catalog. Substitute the actual digest and operation ID.

Graph publication requires the destination graph writer to be able to create and read the unique recovery fence constraint. A cancelled target leaves a small fence record so a delayed writer cannot recreate it. If a constraint cannot be verified, keep the receipt and reconcile with the database operator before retrying. Exports record the digest, byte count, selection fingerprint and authority in the private export journal.

```text
python -m app.services.research_transfer_cli catalog
python -m app.services.research_transfer_cli export --revision REV --output NEW_ZIP
python -m app.services.research_transfer_cli inspect --input ZIP --sha256 DIGEST
python -m app.services.research_transfer_cli restore --input ZIP --sha256 DIGEST
python -m app.services.research_transfer_cli status --operation-id OP
python -m app.services.research_transfer_cli resume --operation-id OP
python -m app.services.research_transfer_cli open --operation-id OP --output NEW_JSON
python -m app.services.research_transfer_cli reexport --operation-id OP --output NEW_ZIP
```

- Full export requires authority over the entire project. For a limited collection, repeat `--source REVISION_UUID` for each authorized **whole source**. A preparation's selected passages do not authorize disclosure of an entire source. Omit a document completely if the recipient cannot have its original and all its text. A limited collection excludes project history, graphs, unrelated metadata and legacy records.
- Inspect reads only the package. Restore stages it once. Resume from `staged` to verify graph publication, then from `graph` to publish a new project. Check status after an interruption or lost reply. Reuse the same operation ID. A completed operation can be reopened without running it again.
- Cancel an unpublished operation with `cancel --operation-id OP`. A repeat submission for that intent returns its old receipt. For a deliberate new attempt after cancellation use `restore --input ZIP --sha256 DIGEST --after CANCELLED_OP`. A stale anchor requires review and a fresh intent. Never delete another project's files or graph nodes to resolve a conflict.
- A completed recovery is an immutable, permission-checked historical view. Reopening verifies target identity, originals, passages, legacy reports, graph and stored digests. The new source and passage IDs map back to the archive IDs. Search uses the destination's local text index. Historical references retain their original project, revision, actor, platform, time and layer. Re-export is the verified source package, preserving its origin. No portable receipt grants launch, billing, graph-write or provider authority.

## Format and limitations

| Input | Recovery |
|---|---|
| Project ZIP v1 | Stored entries only, canonical UTF-8 sections and manifest, exact per-entry lengths and SHA-256. At most 10,000 members, 1 GiB total and 256 MiB per member. Smaller component limits apply. Inspection and export use memory. Allow space for multiple copies. |
| Flat project or revision-one envelope | Preserve the snapshot and original file. Treat old paths, remote IDs and missing originals as historical metadata. |
| Retained v1 through v4 | Preserve validated texts, linked excerpts and original PDFs when present. Do not infer missing original bytes, links or modern layout. |
| Binary v1 and v2 | Preserve PDF originals, OCR and layout where recorded, DOCX, text and Markdown, and original passage offsets. |
| Historical simulation | Supply the exact configuration plus the platform's ordered CSV or JSON. Supply both only for a verified pair. Unknown formats are refused. |
| Legacy report | Require completed metadata and matching Markdown. Re-register under destination ownership. Historical citations remain unverified where there is no binding. |
| READY, native and comparison records | Keep source receipts, controls, grounding, sealed history, checkpoint, transfer and fork records as evidence. Only verified recordings support playback. No automatic continuation, command dispatch or model calls. |
| Research and costs | Retain recorded claims, report versions, responses, actor slots, omissions and accounting snapshots. Outstanding holds stay historical. Never post them into a second active allowance. |

To convert older records, use `legacy --record project PROJECT_JSON --record paired CONFIG_JSON TWITTER_CSV REDDIT_JSON --record report META_JSON REPORT_MD --output NEW_ZIP`. Use the original basenames `project.json`, `simulation_config.json`, `twitter_profiles.csv`, `reddit_profiles.json`, `meta.json` and `full_report.md`. Use `twitter` or `reddit` for one platform. For a retained bundle use `--record retained BUNDLE_JSON` with `bundle.json` as the root instead of a project file. Recover a record's inert files with `extract-legacy --input ZIP --sha256 DIGEST --index N --output NEW_DIRECTORY`.

## Verification and rollback

Use `tools/qualify_transfer13.py --phase export --output NEW_DIRECTORY` on a disposable origin. Use a fresh local PostgreSQL DSN in `NEXAWEAVE_TRANSFER_SOURCE_DSN` and the test graph settings. Copy only the four packages, pins.json, A.json and source.json to a clean directory. Disconnect the origin. With a fresh `NEXAWEAVE_TRANSFER_TARGET_DSN` and independent graph, use `--phase recover --output DIRECTORY`. The graph settings are `KNOWLEDGE_NEO4J_URI`, `KNOWLEDGE_NEO4J_USER` and `KNOWLEDGE_NEO4J_PASSWORD`. Never run the fixture against live data. The test uses synthetic document, graph and legacy records. Native playback, report generation and browser tests require separate witnesses.

For rollback stop new admissions, keep receipts and unfinished packages, and revert the application and frontend together. Leave additive private storage intact. If restoration of the old installation is needed, recover the matched backup in a separate namespace. Never downgrade by dropping shared schemas or replaying jobs. Report unrecognized records, changed access, unavailable indexes and interrupted publication before trying a fresh conversion.
