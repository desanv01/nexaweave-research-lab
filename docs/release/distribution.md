# Windows x64 distribution review

## Isolated managed research candidate

This is a qualification configuration for a single project. It requires
a separate Windows service identity and protected credential storage.
A working loopback test under one desktop account is insufficient for release.

1. Stage the locked Windows CPython 3.11.15 backend and CPython 3.12.13
   knowledge environment separately. Verify wheel files, installed RECORD,
   entry points and the pinned startup modules before provision. Keep the
   native import restrictions and the matching knowledge release together.
2. Quiesce a dedicated migrated PostgreSQL database. Review the fixed
   example names and grants in `tools/release/runtime-grants.sql` in the
   matching source. Apply only to the matching isolated fixture. Retire
   the migration login and supply a new SCRAM secret privately for the
   ordinary login. The application uses that login and sets
   `NEXAWEAVE_MANAGED_PG_OWNER` to the non-login owner name. Preserve the
   existing project revision, runtime and budget pins. Use a different
   read-only login and service for recovery inspection.
3. Provision the graph service under a dedicated account. Deny the application,
   workers and other users access to its credentials, process, writable files,
   real Bolt port and Docker administration. Keep the database local. Grant
   each service only the required artifact directory. Permit no outbound
   service traffic in the confined profile. Test identity separation both
   before launch and after restart. The loopback protocol authenticates its
   frames. It does not encrypt local traffic or enforce operating system ACLs.
4. Start the installed knowledge interpreter with
   `-IB -m nexaweave_knowledge.graph_service research_local PORT`.
   Configure its existing principal, graph, exact scope and PostgreSQL
   settings independently. Use the real loopback Bolt URI with an explicit
   port and database credentials only inside the trusted services. Pin
   `NEXAWEAVE_GRAPH_REVISION` to the current project access revision from
   the provisioned binding. Revoke and replace all grants when that binding
   changes. For page and evidence reads alone select `graphiti_readonly`
   and its own mode-specific revision.
5. Generate independent random 32-byte keys encoded as lowercase hex.
   Set `NEXAWEAVE_GRAPH_READ_KEY` on the service. The application uses
   `KNOWLEDGE_NEO4J_URI=bolt://127.0.0.1:PORT` pointing to the service,
   `KNOWLEDGE_NEO4J_USER=nw_read` and the read key in
   `KNOWLEDGE_NEO4J_PASSWORD`. This URI identifies the private channel.
   Never point an ordinary Neo4j client at that endpoint.
6. Enable only the necessary operation grants. Pair the service's
   `NEXAWEAVE_GRAPH_OBSERVE_KEY` with the application's
   `NEXAWEAVE_OBSERVATION_NEO4J_PASSWORD`, the same service endpoint and
   user `nw_observe`. Pin the observation runtime SHA and owned artifact root
   on both sides. Verification and ingestion use separate shared
   `NEXAWEAVE_GRAPH_VERIFY_KEY` and `NEXAWEAVE_GRAPH_INGEST_KEY` values.
   The latter also requires the existing explicit execution approvals,
   same account, ceiling, provider restrictions and metering in the trusted
   service. Leave it absent for offline checks. Never forward the database
   password or other role keys to a child.
7. Launch each transfer service separately with the installed backend
   `-m app.services.transfer_service`, debug disabled,
   `NEXAWEAVE_APP_MODE=research_local`, `PYTHON_DOTENV_DISABLED=1` and
   `FLASK_SKIP_DOTENV=1`. Use a dedicated `NEXAWEAVE_TRANSFER_ENDPOINT`
   in the same loopback URI format and independent `NEXAWEAVE_TRANSFER_KEY`
   for each application and service pair. The writer requires the managed
   owner setting. The recovery reader requires `NEXAWEAVE_RECOVERY_READER_OWNER`
   instead. Keep source and destination grants separate. Account for full
   archive buffers when sizing the service.
8. Refuse fallback to direct credentials on a denied operation. Reconcile
   pending writes, transfers, observations and allowance holds by their
   existing IDs before retrying a lost response. Stop intake, drain work,
   revoke service keys and stop owned processes before rollback. Restore
   the prior verified application and matching data copy together. Preserve
   unsettled results and keep the previous installation isolated.

For disposable tests use the matching source's `tools/release/service_profile.py`.
Use a new project per profile and the launcher's documented two-file private
directory. Run `up`, `verify`, then the foreground `relay`. Wait for readiness.
The two internal bridges reserve 10.252.249.0/28 and 10.252.249.16/28.
Stop if these conflict with local routing. Docker publishes no database ports.
Only the trusted test operator runs the relay. It opens temporary loopback
listeners at 25432 and 27687 and permits fixed database targets only.
Close stdin, verify release, then run `down` and remove the two owned
secrets. Preserve any failed receipts. This fixture uses volatile data.
Never use it to host retained research.

## Change notice and matching source

On 23 December 2026 NexaWeave retained OASIS 0.2.5 and CAMEL 0.2.78
for existing checkpoints. The managed host verifies the installed overlay
before activating its import restrictions. Run the managed backend with
`-IB` from its dedicated environment. Start each native worker in a fresh
process. Never add a second interpreter's packages to its search path.
The worker strips inherited credentials and disables model downloads.
Hosted requests remain under the parent's authorization and accounting.

The import policy excludes unused language models, document parsers and
Pillow image plugins from native decisions. The separately installed
knowledge service retains its document and embedding capabilities. Keep
the locked runtime intact, including the Torch and Pillow libraries used
by upstream imports. Test the actual capture, continuation and fork paths.
Do not count an import filter as OS isolation or clearance of an advisory.
Verify service permissions, allowed connections and active modules separately.

The distribution now uses the project mark in the star charts and pins
Axios 1.21.0. The historical references preserve chart data and watermark
credits. Retain the chart renderer, artwork sources and change register.
The disposable PostgreSQL test mount hides the supplier's example key.
It must never shadow operator credentials during an installation or upgrade.

## Separate reader for recovered research

The optional HTTP transfer reader uses a dedicated PostgreSQL login. Set
`NEXAWEAVE_RECOVERY_READER_OWNER` in that reader process to the expected
database owner, separately from the reader's `KNOWLEDGE_PG_USER`. The owner
must be a disabled migration login with no elevated role attributes. Use
an isolated recovery database. Never change roles in a populated installation
without a backup and separate recovery authority. Leave the option unset
for bootstrap, interactive write operations and the owner-only restore CLI.

After recovery, remove the migration password, disable its login and revoke
public create and temporary privileges. Give the separate NOINHERIT reader
no role memberships or ownership, only CONNECT, schema USAGE and table SELECT.
For row locks grant UPDATE on exactly the columns in `_LOCK_COLUMNS` in
`backend/app/services/portable_ready_restore_cli.py`. Enable row security
on each of these tables with SELECT access and an UPDATE policy permitting
row locks with `USING (true) WITH CHECK (false)`. Grant no other write
permissions. Check these settings on a fresh connection before each read.
Keep the graph read-only and isolate its administrator separately.

The reader can inspect, list, open, replay, search and download recovered
material subject to the usual project checks. It refuses new exports,
restores, cancellation and resume. Missing or changed authority fails
closed. To return to the previous installation, stop the reader, revoke
its login and restore the verified prior database and configuration.
Do not give a reader ownership to make a failing check pass.

## Fixed document fixture

The Elmbridge library layout PDF in `services/knowledge/tests/fixtures/c40-browser-layout`
is a fictional ReportLab document. The project maintains the original 3,663
bytes as the test input, alongside an independent cell and reading-order key.
Its SHA-256 is `0f3b63b7326f8b759215a624bbbd45ed59517c41bc8dd554ab7a000e4dcca9c2`.
The file references Helvetica and Helvetica-Bold without embedding font programs.
Keep the original and its key together. A regenerated PDF is a separate fixture
and must receive its own identity and independent key.

On 23 December 2026 NexaWeave replaced inherited raster artwork in both
the application and source companion. See the artwork mapping and rendering
instructions in `docs/upstream/import-notes.md`. Include the editable
graphics and the renderer in the source companion. Preserve the original
attribution. Never distribute past snapshots as if they were this reviewed build.

On 23 December 2026 the NexaWeave project changed MiroFish distribution
tooling, dependency selection, startup guidance and frontend packaging.
Retain the inherited copyright notices, root LICENSE, THIRD_PARTY_NOTICES.md,
docs/upstream patch register and frontend/dist/THIRD-PARTY-NOTICES.txt.
The knowledge wheel is an integral project component under the project
license. Never redistribute it apart from its notices and matching source.

Supply the matching source ZIP alongside the application ZIP, at no extra
charge, including all build and installation scripts. Read source_revision
and source_sha256 from the application manifest. Verify the source ZIP
against that digest and the separately trusted revision before use.
The repository path for browsing the exact tree is
`https://github.com/desanv01/nexaweave-research-lab/tree/<source_revision>`.
Keep the offline source available even when repository access changes.
For modified network deployments provide all users prominent access to the
corresponding source. Review this before any deployment. Neither ZIP includes
service images, an installed third-party Python environment or model assets.
The local OASIS patch delays optional recommendation imports. Its source,
original digest and transformation are in tools/apply_native_import_patch.py.
Do not distribute a patched environment with this package.

This procedure makes a candidate for review. A successful build, a valid SBOM
and a clean CI run each establish different facts. None authorizes release.
The source-based application needs two interpreters, existing services and
local data assets. Never install the backend wheel by itself.

## Build from a clean commit

Use two independently provisioned, empty roots. Record the Git SHA, tree, four
lock hashes, tool versions and trusted digests outside the candidate. Use
UTF-8 and the exact repository blobs. Do not carry over .env files, a user
profile, package directories, credentials, uploads, caches or database data.
Use an isolated build environment without keys. Keep generated evidence outside
the trees. Fail on any command error. Refuse an existing destination.

1. Follow [source bundles](source-bundles.md) to build and verify a current
   four-lock source ZIP. Historical source archives remain inspection inputs.
2. Use the repository Node version and reviewed npm. Run
   `npm ci --ignore-scripts --include=optional --no-audit --no-fund` in the
   root and in frontend. Keep a separate verified npm cache. Run
   `node frontend/release-build.mjs --output ABSOLUTE_PROOF_PATH` at the root.
   Serve the resulting static files on loopback. Do not deploy the Vite server.
3. Use uv 0.11.25, CPython 3.11.15 for native OASIS and 3.12.13 for knowledge.
   Set UV_LINK_MODE=copy and SOURCE_DATE_EPOCH=1704067200. Build the
   knowledge wheel once per root under 3.12.13 with a reviewed build backend.
   Verify the original package downloads independently. Retain any source
   distribution and build inputs, including the langdetect build record.

    ```text
    uv build --wheel --python 3.12.13 --out-dir EMPTY_OUTPUT services/knowledge
    uv sync --locked --no-dev --no-install-project --project backend --python 3.11.15 --extra native-store --extra native-temporal
    uv sync --locked --no-dev --no-install-project --project services/knowledge --python 3.12.13 --extra graph --extra execution --extra source-pdf
    uv pip install --offline --no-deps --python BACKEND_PYTHON WHEEL
    uv pip install --offline --no-deps --python KNOWLEDGE_PYTHON WHEEL
    BACKEND_PYTHON -IB tools/apply_native_import_patch.py --apply
    BACKEND_PYTHON -IB tools/apply_native_import_patch.py --check
    uv pip check --offline --python BACKEND_PYTHON
    uv pip check --offline --python KNOWLEDGE_PYTHON
    ```

   Supply absolute interpreter and wheel paths. Use offline builds for the
   repeat. The knowledge process owns Graphiti and its Neo4j driver. The
   native environment uses the same non-editable overlay and OASIS's driver.
   Never import the graph adapter in the native process. Retain scripts,
   locales, startup code and migrations with the application.
4. Obtain the locked PostgreSQL and Neo4j images, Temporal, local embedding
   executable and embedding weights, OCR engine and English, Simplified Chinese
   and Malay trained data separately. Record supplier, platform digest, file
   inventory, dependencies and notices. No generation weights are included.
   Preserve local graph, search, storage and OCR. Keep hosted generation disabled
   throughout qualification, including on the hosted-capable profile.

## Reconcile before startup

Use a trusted Python 3.12 interpreter with -IBS on a quiescent local copy.
Each tool below is under tools/release. Supply absolute paths, unique outputs
and trusted digests from separate records. Use --help for exact option names.

* Run python_inventory.py for backend and knowledge with --venv, --lock,
  --profile, --expected, --generated, --overlay-wheel and --output. Supply
  --oasis-wheel for backend. Derive expected versions independently using
  the locked export, exact extras and target markers. Derive generated file
  pins from an independently reviewed installation recipe. Record the
  Windows time budget and phase timings. Reject timeouts and partial results.
  Compare payloads to original wheel members as well as installed RECORD.
  Review script launchers, relocation, omitted bytecode and startup hooks.
* Run web_inventory.py with --root, --revision, --cache, --provenance and
  --output. Require archive verification and compare the second receipt using
  --compare. Record platform exclusions and package instances separately.
* Run runtime_bundle.py build with --revision, --source, --wheel, --proof,
  the corresponding three --NAME-sha256 values, --dist and --output. Repeat
  with verify, replacing --output with --artifact and --sha256. Compare ZIPs,
  wheels and assets across roots. Never extract an unverified ZIP into a live
  installation. The application manifest declares external prerequisites.
* Run distribution_bom.py with --revision, --source, --source-sha256,
  --runtime, --runtime-sha256, --proof, both --python receipts, --web and
  --external inventories. Retain --output, --evidence and the contents of
  the empty directory passed to --artifacts. Use --compare for the second
  canonical CycloneDX index. Validate the index and subdocuments against
  the reviewed offline 1.6 schema. Check every gap and rights entry. A
  diagnostic git archive or missing supplier coverage cannot qualify.

## Decide per installation

Use isolated clean and populated copies for confined and hosted-inactive
settings. Validate actual imports, listeners, service versions, browser
assets, downloads, revocation, restart and rollback against the signed-off
expected list. Keep the original installation intact. Revert by switching
back to that installation and its untouched store copy. Stop only the owned
processes and remove only verified temporary resources. Retain failure records.

Use disposition.py with the private ledger, --artifact-sha256 and
--inventory-sha256. The module documents the input and tests include a
synthetic example. Use --lang en, zh, ms or json. Maintain separate immutable
receipts for expected, delivered, installed and running instances. Check
authoritative feed coverage and refresh within 24 hours. Map each finding
to affected bytes, exposure, remedy, recheck and rollback. Confirm secret
scan controls without printing matches. Keep raw paths and findings private.
Verify notices, corresponding source, modification records and redistribution
rights for every delivered component. Require independent owner decisions
for residual risks. Never derive approval pins from unreviewed input.
Any unavailable evidence, unresolved rights, stale review, mismatched artifact
or blocking finding stops delivery. Rebuild and recheck for the actual merge SHA.
