# Develop NexaWeave from source

These commands support source inspection, guarded unit checks and a frontend build. They are not a qualified service launch or deployment recipe. Use synthetic data, keep credentials out of the repository, and review [current status](status.md) before interpreting results.

## Toolchain

Use Python 3.12 and Node 24.14.1 or newer. The lean Python profile is pinned in tools/ci-unit-requirements.txt and resolves its transitive dependencies from a package index. It omits the full OASIS/CAMEL engine stack and is suitable for guarded source tests, not a live simulation engine. Use a disposable Python environment.

## Python source checks

From the repository root:

    python -m pip install -r tools/ci-unit-requirements.txt
    python -m pip install --no-deps services/knowledge
    python tools/check_baseline_manifest.py
    python tools/run_unit_tests.py

The installed distribution is `nexaweave-knowledge`; its canonical modules are `nexaweave_knowledge`, `nexaweave_storage` and `nexaweave_execution`. New configuration uses `NEXAWEAVE_` names. Existing import and configuration inputs remain explicit aliases, while conflicting old and new values fail closed. See [compatibility](compatibility.md) before working with existing data.

The manifest command checks archived source bytes and exceptions. The unit launcher uses dummy provider keys, disables .env loading, and blocks non-loopback connections in its guarded test processes while allowing local fixtures. Installing dependencies may contact a package registry. A passing run does not establish native engine, provider, browser or deployment qualification. Main owns execution and interpretation of project acceptance checks.

For real-store qualification, use the locked knowledge profile with the
`test` extra. Add the `source-pdf` extra for PDF cases or the `execution` extra
for Temporal cases. Browser checks use the separate pruned HTTP backend
profile defined in CI. Use fresh disposable loopback Neo4j and PostgreSQL
fixtures from `infra/compose.knowledge-test.yml` and
`infra/compose.operations-test.yml`. Temporal cases also need an owned
loopback fixture with the selected namespace ready. Bind scoped test
authority and verify restart readback and ordinary teardown when the
selected case exercises them.

## Local operator bootstrap and protected startup (W8.1)

Use uv 0.11.25 with separate locked environments. The Windows distribution
uses Python 3.11.15 for OASIS and Python 3.12.13 for knowledge. Follow the
[distribution procedure](../release/distribution.md) for the complete native profile.
Install the knowledge package non-editably in its own
environment. Set `KNOWLEDGE_PYTHON` and `BACKEND_PYTHON` to the absolute
interpreter paths for the two environments on your platform.

```sh
uv sync --locked --project backend --python 3.11.15
uv sync --locked --project services/knowledge --python 3.12.13 --extra graph --extra source-pdf
uv pip install --python "$KNOWLEDGE_PYTHON" --no-deps --reinstall services/knowledge
```

Prepare an empty, explicitly owned PostgreSQL database on
`127.0.0.1` or `::1`. The login role must own the database. Supply
`NEXAWEAVE_APPSTORE_DSN` privately with the explicit host, port, database, role,
and password. Clear ambient `PG*` variables before running the commands. Set
the example shell variables below to the same approved database and principal,
the initial project and workspace UUIDs, and a distinct source graph UUID and
display graph ID.

```sh
"$KNOWLEDGE_PYTHON" -I -m nexaweave_execution.operator_bootstrap migrate \
  --database "$DB_NAME" --owner-role "$DB_OWNER"
"$KNOWLEDGE_PYTHON" -I -m nexaweave_storage import-project \
  --principal "$PRINCIPAL" --workspace-id "$WORKSPACE_ID" --project-id "$PROJECT_ID" \
  --display-id "$PROJECT_DISPLAY_ID" --input "$PROJECT_SNAPSHOT_FILE"
"$KNOWLEDGE_PYTHON" -I -m nexaweave_execution.operator_bootstrap bind-source \
  --database "$DB_NAME" --owner-role "$DB_OWNER" \
  --principal "$PRINCIPAL" --workspace-id "$WORKSPACE_ID" --project-id "$PROJECT_ID" \
  --graph-id "$GRAPH_ID" --display-graph-id "$DISPLAY_GRAPH_ID"
```

Migration reports `status: ready` and all eight verified catalogs. Each driver
owns its transaction. If a later catalog refuses, earlier committed catalogs
remain available for the same checked migration command to verify on retry.
Import creates the project from a valid legacy snapshot or a matching
revision-one export. Binding reports `status: bound` and the canonical source
scope. An identical binding returns the same result on repeat. A conflicting
or tombstoned binding refuses. Keep the project display ID separate from the
graph display ID.

Export the protected launcher settings below so the backend process and its
children inherit them. Disable both dotenv loaders before starting:

```sh
export PYTHON_DOTENV_DISABLED=1
export FLASK_SKIP_DOTENV=1
```

For the protected launcher, set `NEXAWEAVE_APP_MODE=research_local`,
`FLASK_DEBUG=0`, `FLASK_HOST=127.0.0.1`, and the explicitly allowed origins in
`NEXAWEAVE_ALLOWED_ORIGINS`. Set `KNOWLEDGE_BOOTSTRAP_SCRIPT` to the installed
`nexaweave_knowledge/read_bootstrap.py` in the knowledge interpreter's
`site-packages`. Supply `KNOWLEDGE_READ_TOKEN` privately and set
`KNOWLEDGE_PRINCIPAL`, `KNOWLEDGE_DISPLAY_GRAPH_ID`, and
`KNOWLEDGE_BOUND_SCOPE_JSON` from the binding receipt. Point
`KNOWLEDGE_PG_HOST`, `KNOWLEDGE_PG_PORT`, `KNOWLEDGE_PG_DATABASE`,
`KNOWLEDGE_PG_USER`, and `KNOWLEDGE_PG_PASSWORD` at the same owned store.
Supply explicit `KNOWLEDGE_NEO4J_URI`, `KNOWLEDGE_NEO4J_USER`, and
`KNOWLEDGE_NEO4J_PASSWORD` for the owned Neo4j service. Start with
`"$BACKEND_PYTHON" backend/run.py`. The protected default listener is
`127.0.0.1:5001`. Check `/health` for `research_local` and an authenticated
`/api/source/library/<display_graph_id>` for the owner's source metadata.

The guarded readiness case uses one disposable PostgreSQL fixture and the real
launcher with a fixture-owned loopback readiness and shutdown hook. It checks
catalog receipts, owner metadata across restart, and owned cleanup. Full
Neo4j connectivity, Temporal workers, provider access, and the complete
research journey have separate prerequisites and acceptance checks.

### Managed startup on Windows

Use this launch mode to start the protected source application and its two
owned Temporal workers. Run PowerShell 7 from the repository root with uv 0.11.25, Windows CPython
3.11.15 for the OASIS backend and 3.12.13 for the separate knowledge process.
OASIS 0.2.5 and Unstructured 0.13.7 both require Python below 3.12. Use a reviewed noneditable
`nexaweave-knowledge` wheel built from the same source revision for both
installs. Set `$KnowledgeWheel` to the absolute path of that wheel.

```powershell
uv sync --locked --project backend --python 3.11.15 --extra dev --extra native-store --extra native-temporal
uv sync --locked --project services/knowledge --python 3.12.13 --extra test
$backendVenv = (Resolve-Path backend/.venv).Path
$knowledgeVenv = (Resolve-Path services/knowledge/.venv).Path
$backendPython = Join-Path $backendVenv 'Scripts/python.exe'
$env:KNOWLEDGE_PYTHON = Join-Path $knowledgeVenv 'Scripts/python.exe'
& $backendPython tools/apply_native_import_patch.py --apply
& $backendPython tools/apply_native_import_patch.py --check
uv pip install --python $backendPython --no-deps $KnowledgeWheel
uv pip check --offline --python $backendPython
uv pip install --python $env:KNOWLEDGE_PYTHON --no-deps --reinstall $KnowledgeWheel
```

Use the migration, project import and source binding steps above with the
separate knowledge interpreter. Keep ambient `PG*` variables unset. Reuse the
bound principal, display graph and
canonical source scope, with no run or branch ID. Supply the PostgreSQL
database, owner role and password through the existing explicit
`KNOWLEDGE_PG_*` settings. Use an owned loopback PostgreSQL listener, a
direct loopback Neo4j Bolt listener and an owned IPv4 loopback Temporal
listener. The ports below are the fixture ports. Substitute the ports of your
owned services when they differ. Supply the Neo4j credentials and read token
privately, and set `NEXAWEAVE_ALLOWED_ORIGINS` for your loopback client.

Set the current project revision and the canonical UUID of an existing budget
account owned by the bound principal for that project. The artifact root must
already exist as an absolute, resolved, owned directory beneath a filesystem
root. Use an approved runtime SHA-256. Record the installed-file hashes only
after verifying the two installations against the reviewed source and locks.

```powershell
$env:PYTHON_DOTENV_DISABLED = '1'
$env:FLASK_SKIP_DOTENV = '1'
$env:NEXAWEAVE_APP_MODE = 'research_local'
$env:FLASK_DEBUG = '0'
$env:FLASK_HOST = '127.0.0.1'
$env:FLASK_PORT = '5001'
$env:KNOWLEDGE_PG_HOST = '127.0.0.1'
$env:KNOWLEDGE_PG_PORT = '15432'
$env:KNOWLEDGE_NEO4J_URI = 'bolt://127.0.0.1:17687'
$env:NEXAWEAVE_MANAGED_TEMPORAL_ADDRESS = '127.0.0.1:17233'
$env:NEXAWEAVE_MANAGED_TEMPORAL_NAMESPACE = 'default'
$env:NEXAWEAVE_MANAGED_QUEUE_PREFIX = 'nexaweave-local'
$env:NEXAWEAVE_MANAGED_PROJECT_REVISION = '<current-project-revision>'
$env:NEXAWEAVE_MANAGED_BUDGET_ACCOUNT_ID = '<owned-budget-account-uuid>'
$env:KNOWLEDGE_PREPARATION_ARTIFACT_ROOT = '<absolute-owned-artifact-directory>'
$env:NEXAWEAVE_MANAGED_RUNTIME_SHA256 = '<approved-runtime-sha256>'

$record = Join-Path $backendVenv 'Lib/site-packages/nexaweave_knowledge-0.1.0.dist-info/RECORD'
$env:KNOWLEDGE_BOOTSTRAP_SCRIPT = Join-Path $knowledgeVenv 'Lib/site-packages/nexaweave_knowledge/read_bootstrap.py'
$env:NEXAWEAVE_MANAGED_OVERLAY_RECORD_SHA256 = (Get-FileHash -LiteralPath $record -Algorithm SHA256).Hash.ToLowerInvariant()
$env:NEXAWEAVE_MANAGED_KNOWLEDGE_PYTHON_SHA256 = (Get-FileHash -LiteralPath $env:KNOWLEDGE_PYTHON -Algorithm SHA256).Hash.ToLowerInvariant()
$env:NEXAWEAVE_MANAGED_KNOWLEDGE_PYVENV_SHA256 = (Get-FileHash -LiteralPath (Join-Path $knowledgeVenv 'pyvenv.cfg') -Algorithm SHA256).Hash.ToLowerInvariant()
$env:NEXAWEAVE_MANAGED_KNOWLEDGE_BOOTSTRAP_SHA256 = (Get-FileHash -LiteralPath $env:KNOWLEDGE_BOOTSTRAP_SCRIPT -Algorithm SHA256).Hash.ToLowerInvariant()

& $backendPython backend/run.py --managed-research-local
```

Use a queue prefix dedicated to this launcher and keep the chosen Temporal
namespace available through shutdown. The launcher verifies the overlay
`RECORD` and installed files, the separate knowledge interpreter and
`pyvenv.cfg`, and the installed child bootstrap and support files.

With the same graph ID and private read token in a second PowerShell session,
confirm health reports `research_local` and the source library returns the
bound owner's metadata. The same library request without a bearer returns
HTTP 401.

```powershell
$base = 'http://127.0.0.1:5001'
Invoke-RestMethod "$base/health"
Invoke-RestMethod "$base/api/source/library/$env:KNOWLEDGE_DISPLAY_GRAPH_ID" -Headers @{
    Authorization = "Bearer $env:KNOWLEDGE_READ_TOKEN"
}
```

Stop from the foreground launcher console with Ctrl+C and wait for the
backend to exit before stopping the owned services. Restart with the same
settings to check the retained metadata again. The installed readiness case
verifies protected metadata across restart, a real managed launcher with
owned Temporal workers, graceful drain of a held-open incomplete request,
both worker exits and ordinary fixture shutdown. This managed lifecycle profile supplies
neither preparation model authority nor a native dispatch permit. A complete installed
source-to-native terminal journey has separate acceptance.

## Opt-in scanned PDF uploads on Windows (W7.2)

The ontology upload route uses ordinary text extraction by default. To enable
OCR, set `NEXAWEAVE_SCANNED_PDF_OCR_ENABLED=1` in the backend process
environment before startup. The supported profile requires:

- Windows with a qualified child-process owner that enforces the 256 MiB
  Windows Job commit limit. Use the pinned `PyMuPDF==1.26.7` package with its
  OCR support available.
- The preprovisioned English `eng.traineddata` asset in the `ocr_tessdata`
  directory alongside the installed parser module. The parser requires an
  ordinary, single-linked file of 4,113,088 bytes and verifies its pinned SHA-256
  before recognition.

Text PDFs keep the ordinary extraction path. For scans, choose one of
`eng`, `msa` or `chi_sim` and stage the corresponding verified file below.
The parser works offline. It inspects up to 100 pages of a PDF up to 2 MiB,
including supported mixed pages. Review each OCR reading before citing
names, amounts, dates or negations. A language choice applies to one upload.
If a page is unreadable or has an ambiguous text layer, use Preview pages
without saving, compare the native and OCR readings, then retry the page
or provide a corrected edition. A page retry is bound to the original digest.
It cannot publish a partial document or replace a saved passage.

### Protected original-PDF retention with OCR

Use the backend and knowledge package from the same revision. Back up the
stores before applying migration 0006. This migration adds original text and
Word documents without backfilling missing originals. Older extracted-only
revisions stay readable. For rollback, stop writers, retain the upgraded
snapshot and use the previous application with its matching pre-upgrade
backup. Do not reset a live project to repeat an uncertain operation.

Start with a fresh, operator-owned copy of that source revision on Windows x64.
Use Windows CPython 3.12.13, uv 0.11.25, the revision's `backend/uv.lock` and
`services/knowledge/uv.lock`, and a prefilled offline dependency cache. Obtain a
reviewed, noneditable `nexaweave-knowledge` wheel built from the same revision.
Keep the approved PyMuPDF wheel and language files as separate local inputs.

| Local input | Bytes | SHA-256 |
| --- | ---: | --- |
| `pymupdf-1.26.7-cp310-abi3-win_amd64.whl` | 18,405,952 | `425b1befe40d41b72eb0fe211711c7ae334db5eb60307e9dd09066ed060cceba` |
| `eng.traineddata` | 4,113,088 | `7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2` |
| `msa.traineddata` | 1,747,801 | `e41a3e5febfec50c90371eb1cbb17a48b10cad387900e3420b1f134c1b766cba` |
| `chi_sim.traineddata` | 2,469,156 | `a5fcb6f0db1e1d6d8522f39db4e848f05984669172e584e8d76b6b3141e1f730` |
| `LICENSE` accompanying the English data | 11,358 | `cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30` |

Verify the wheel and asset pins before use. From the source root, set
`$LocalPython`, `$KnowledgeWheel`, and `$PyMuPDFWheel` to the absolute paths of
the approved local inputs. Run the install steps in PowerShell and stop at
the first failure.

```powershell
$env:UV_PYTHON_DOWNLOADS = 'never'
uv --no-config sync --locked --offline --no-editable --no-dev --project backend --python $LocalPython --extra native-store
uv --no-config sync --locked --offline --no-editable --no-dev --project services/knowledge --python $LocalPython --extra source-pdf
$backendPython = (Resolve-Path 'backend/.venv/Scripts/python.exe').Path
$env:KNOWLEDGE_PYTHON = (Resolve-Path 'services/knowledge/.venv/Scripts/python.exe').Path
uv --no-config pip install --offline --no-deps --reinstall --python $backendPython $PyMuPDFWheel
uv --no-config pip install --offline --no-deps --reinstall --python $env:KNOWLEDGE_PYTHON $KnowledgeWheel
```

Compare the installed knowledge package files to the reviewed source, including
`nexaweave_knowledge/source_bootstrap.py` and
`nexaweave_storage/legacy_report.py`. Compare the backend environment's
`pymupdf/_extra.pyd`, `pymupdf/_mupdf.pyd`, and `pymupdf/mupdfcpp64.dll` bytes
with the corresponding files in the verified PyMuPDF wheel.

Copy the verified language data and accompanying licenses into
`backend/app/utils/ocr_tessdata/` in the operator-owned source tree beside
`file_parser.py`. Make both copies read-only and verify their hashes again.
Use regular, singly linked files and stable directories free of reparse points.
The launcher loads the parser from this source tree.

For the readiness check, follow the [protected startup steps](#local-operator-bootstrap-and-protected-startup-w81)
against a disposable owned project and PostgreSQL store. In the same PowerShell
session, set `$env:NEXAWEAVE_SCANNED_PDF_OCR_ENABLED = '1'` before starting
`& $backendPython backend/run.py` in `research_local` mode. Confirm `GET /health`
reports `research_local` with `source_retention`. This confirms route availability.
To verify OCR, send an authenticated schema-version-2 request to
`POST /api/source/retain-original/<display_graph_id>` with an approved synthetic
English scan with one grayscale page. Use a fresh
source revision, the original PDF bytes and their SHA-256. Require
`extraction.ocr_performed = true`, a passage on page 1, and the original byte
digest in the receipt. Stop the launcher ordinarily, restart with the same
binding, and read the original and source item through the authenticated
`/api/source/original/<display_graph_id>/<source_revision>` and
`/api/source/item/<display_graph_id>/<source_revision>` routes. Compare the
decoded PDF byte-for-byte and check the retained text and passage against the
receipt. Stop the launcher before shutting down the owned services.

### Evidence from long documents

Use Retain original for a byte-for-byte download, including Markdown and
plain text with a byte order mark. Inspect the edition and its hash before
choosing excerpts. Locations are half-open Unicode codepoint intervals.
PDF page numbers are physical pages. Word uses body blocks and table cells.
Protected Word imports with over 100 nonempty blocks group adjacent blocks
while preserving individual block positions. A document that cannot fit
the passage limits is refused as a unit.

Passage search uses the stored revision and digest. Select the full revision
or explicit passage IDs. The research API also accepts an ordered list of
nonoverlapping `intervals` paired with those IDs. A host using local embedding
must explicitly supply the ranker and its identity. The default lexical search
needs no provider. A search hit verifies an excerpt, not graph completeness.
Review the allowance and window count before ingestion. If a reply is missing,
look up the existing operation before continuing. Keep unresolved spending held.
Selected preparation freezes the chosen order. A subsequent report or follow-up
must retain that scope. Reopen the cited evidence before relying on an answer.

## Opt-in PostgreSQL logical restore exercise (W8.2)

Main/Codex alone qualifies and runs this selected exercise; authoring is not a
verification result. Existing original-PDF `--unit` and `--postgres` modes are
unchanged. From the repository root, with the prerequisites below already met:

    <QUALIFIED_PYTHON> tools/run_source_binary_tests.py --backup-restore

The runner selects one test, requires one pass with zero skips, and checks that
storage/knowledge packages load from the interpreter's installed site-packages.
Use a qualified installed knowledge distribution with the source-pdf/PyMuPDF
profile, pytest, pytest-asyncio and psycopg. No package installation, Docker launch,
HTTP host, provider call or tool download is performed by this mode.

### Operator prerequisites (not established by the runner)

- Windows with qualified nested Job/pipe support. Other operating systems fail
  closed: the shared process helper does not prove descendant ownership there.
- Exclusive use of the existing disposable loopback fixture at
  `127.0.0.1:15432`, maintenance database `mirofish_operations_test`, role
  `mirofish_fixture`, PostgreSQL 18. The role must already have create/drop
  rights; new exercise databases are created with that owner. Missing permission is a failure, not
  authority to change roles, broaden fixture admission or reuse persistent data.
- Qualified absolute paths to matching PostgreSQL 18 `pg_dump.exe` and
  `pg_restore.exe`; establish their versions, dependencies, trusted directories,
  identities, native egress and process behavior before execution. Executable
  SHA-256 checks do not qualify DLLs or prevent a writable-path replacement race.
- A preprovisioned private temporary root outside the checkout, with Windows
  inherited ACLs restricting access to the operator and approved system
  principals. Qualify the directory/ancestor ACLs and reparse-point custody
  before allowing credential writes. TemporaryDirectory alone is not ACL proof.
- Qualify the temporary-volume and PostgreSQL server resource envelope, including
  quotas/free-space policy for WAL, server logs and native temporary files.
  The archive sink cap below is **not** a whole-exercise runtime disk quota.

Supply these environment inputs through the qualified private operator process,
not a committed file, shell history containing passwords, or public diagnostics:

| Input | Required value |
| --- | --- |
| `PROJECT_STORE_POSTGRES_BACKUP_RESTORE` | `1` (explicit exercise opt-in) |
| `PROJECT_STORE_TEST_PASSWORD` | `<DISPOSABLE_FIXTURE_PASSWORD>` |
| `PROJECT_STORE_BACKUP_RESTORE_PRIVATE_ROOT` | `<ABSOLUTE_QUALIFIED_PRIVATE_ROOT>` |
| `PROJECT_STORE_PG_DUMP` | `<ABSOLUTE_QUALIFIED_PG18_BIN>/pg_dump.exe` |
| `PROJECT_STORE_PG_DUMP_SHA256` | `<64_LOWERCASE_HEX_DIGITS>` |
| `PROJECT_STORE_PG_RESTORE` | `<ABSOLUTE_QUALIFIED_PG18_BIN>/pg_restore.exe` |
| `PROJECT_STORE_PG_RESTORE_SHA256` | `<64_LOWERCASE_HEX_DIGITS>` |
| `PROJECT_STORE_BACKUP_RESTORE_RESOURCES_QUALIFIED` | `1`, only after the preceding ownership, tool, credential and resource qualification |

The final flag is an operator attestation, not an automatically established
security property. Do not set it to bypass a missing enforceable resource bound.
All inherited `PG*` variables are refused, even empty ones. The runner constructs
the fixed fixture DSN and integration opt-in itself. Native tools receive a
minimal environment with an exercise-created private passfile, never the DSN or
password in arguments. Passfile escaping is applied; passwords with CR/LF/NUL or
over 1024 characters are refused. The passfile must not be retained or published.

### Lifecycle, enforced limits and cleanup

The test creates distinct run-UUID source/target databases from `template0`,
records names/OIDs, migrates only the source, and commits one project revision
(integer 1), one real synthetic PDF, its separate source-revision UUID and page
passages. The project evidence manifest references that source and first passage;
its object key is inert metadata, not external-file custody. No target migration
or seed can repair missing restored content.

`pg_dump` uses custom format on binary stdout, no owner/ACL export, and a 5-second
lock wait. An incremental Python sink writes at most 32 MiB, checks remaining
allowance **before every write**, and stops the owned tool on overflow. This is
not a post-run size check. Each diagnostic stream is counted to 1 MiB and
discarded; no unbounded native log or communicate buffer is retained. Restore
uses `--exit-on-error --single-transaction --no-owner --no-privileges`; no
`--clean`, `--create`, parallelism or retry into a partial target is used.

Native tool calls retain 60-second owned deadlines and 3-second connection
timeouts; `pg_dump` also uses `--lock-wait-timeout=5s`. No native `PGOPTIONS`
statement/lock timeout is supplied or claimed: PostgreSQL 18.6 clients reset
those settings. The test has a 480-second work budget checked at connection/tool
boundaries; the outer child wait is 600 seconds. Each native/outer owner gets
the shared helper's 3-second cleanup budget. Separate management SQL uses
30-second statements/5-second lock waits, reduced to 5/2 seconds for cleanup.
Store operations retain their existing 5/2/10-second transaction profiles;
migration retains its 10/3/15-second profile. A 64-MiB source-size check before
dump is admission only, not a runtime PostgreSQL disk cap. No CPU/memory or total
disk quota is implemented by the process owner. Native pipe denial or missing
external bounds must be reported, not replaced with unbounded file redirection.

Every connection returned to the real stores verifies database name, role,
recorded OID and the admitted server endpoint (which may expose server port
5432 behind host port 15432). Readback checks current/explicit project revision,
history/digest/manifest, source/passage/evidence binding, exact original bytes,
SHA-256 and wrong-owner refusal. A separate source readback confirms unchanged
data. Receipts contain only synthetic identities, counts, hashes and fixed
failure codes; tool errors and PDF bytes are not printed.

Finally, ordinary cleanup closes owned processes/connections, checks recorded
name/OID/owner, and drops only successfully identified run-created databases.
It separately attempts run-private file cleanup and reports cleanup failures
independently of the primary error. No forced session termination, persistent
fixture schema cleanup, role changes or volume deletion is allowed. Unknown
CREATE outcomes are reported, not adopted by name/prefix. On an outer kill,
process crash or host loss, Main must reconcile the emitted database-attempt
and database-created receipts; this is not a crash-proof cleanup service. Do not
blindly delete matching names or retain passfiles/archives as public evidence.

A pass establishes one bounded logical restore and store-level isolation, not
PITR, interrupted-migration recovery, physical backup, production RPO/RTO,
protected HTTP/browser behavior, or complete W8.2 disaster recovery.

## Frontend build

From the repository root:

    cd frontend
    npm ci --ignore-scripts
    npm run build

The build checks the Vue artifact; it does not exercise a browser journey. If running Vite for a separately authorized local investigation, use BROWSER=none and avoid automatic URL opening. Do not treat the inherited root development scripts or Docker setup as a supported full launch.

## Model and runtime boundaries

Graphiti and self-hosted Neo4j Community form the knowledge direction. PostgreSQL and Temporal provide durable authority and orchestration. Generation is configurable for official DeepSeek deepseek-flash, with embeddings separately configured. Paid calls require actual local credentials and a concrete total spending cap. There is no qualified fully local, no-egress profile, full release sequence or public app deployment yet.

The Workbench UI locale controls interface strings. The connected report and follow-up output-language choice independently sends `en` (English), `zh` (Chinese), or `ms` (Malay) in the request. The backend uses that choice to instruct the model which language to write in. The scripted follow-up test checks that English and Malay instructions produce distinct answers in the protected Read response. This verifies the request-to-answer path with a scripted model. Live-model prose can vary.

For scoped work and review expectations, see [contributing](../../CONTRIBUTING.md). The older [import-stage development notes](../development.md) remain a historical source record, not the current status page.
