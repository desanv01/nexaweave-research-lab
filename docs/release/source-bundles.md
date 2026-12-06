# Unqualified committed source bundles

`tools/build_source_release.py` builds a deterministic source ZIP or verifies an
existing ZIP without extraction. Python 3.11+ and local Git are needed for build;
verify uses only the Python standard library. No application, dependency manager,
archived workflow, model provider or database is run.

Main must first review the exact commit, inherited notices, provenance and source
contents. The tool does not grant acceptance or permission to distribute the
inherited baseline. Preserve the original archive and unrelated research.

Use an explicit canonical absolute repository root, full lowercase 40-hex HEAD
revision, and an absolute new output filename in an existing trusted directory.
For example, Main replaces the placeholders below with trusted reviewed values:

```powershell
python tools/build_source_release.py build --repository C:/trusted/repository --revision FULL_LOWERCASE_40_HEX --output C:/trusted/artifacts/source.zip
python tools/build_source_release.py verify --artifact C:/trusted/artifacts/source.zip --revision FULL_LOWERCASE_40_HEX --expected-sha256 TRUSTED_LOWERCASE_64_HEX
```

The successful build prints the artifact SHA-256 externally. Retain that hash
through a trusted channel and supply it explicitly to verify. Neither operation
has a HEAD fallback, publication command or qualified-release switch. Every CLI
invocation reports one bounded JSON line with exit 0 for success or 2 for failure;
argument errors use fixed codes without echoing supplied values. CLI help switches
are deliberately absent; this document is the usage reference.

Build rejects tracked changes and mismatched HEAD before collecting committed
objects, and checks them again before output. It exports the complete admitted
tree using bounded read-only Git calls, including linked-worktree support through
Git itself. No `.git` copying or caller configuration parsing is involved.
Untracked and ignored material is excluded and expressly unaudited. The output
must not exist: creation uses exclusive admission and failure cleanup targets
only a regular file created by that invocation. Directory trees are never deleted.

All admitted committed source, tests, docs and lock bytes are retained. The fixed
128-entry original archive SHA identity, imported per-file hashes and recorded
original/current patch hashes are checked using the baseline checker's comparison
semantics. This preserves the inherited LICENSE, README/ignore references and
inert workflow references. It does not authenticate who reviewed a patch, determine
the original archive commit, or establish a licensing conclusion.

The ZIP adds `.mirofish-release/manifest.json` and
`.mirofish-release/dependency-inventory.json`. The manifest records the exact
revision, reconstructed Git tree ID, source paths/modes/sizes/SHA-256 values,
counts, total bytes and inventory digest. Both unqualified flags remain false.
ZIP members have fixed timestamps, sorted order, Unix regular-file mode metadata
and stored compression. Metadata contains no creation time, host identity,
absolute checkout path or test-pass assertion. The artifact does not contain its
own ZIP digest.

New builds emit dependency inventory schema v2 from `backend/uv.lock`,
`services/knowledge/uv.lock`, `frontend/package-lock.json`, and the root
`package-lock.json`. The root lock covers the development launcher's
`concurrently` dependency. Each lock is hashed independently from its original
bytes. npm package rows carry both the lock path and the location within that
lock. The inventory reports declared package identities, safe source locators,
and present artifact hashes. It retains `license=NOASSERTION`,
`installed_platform_status=unknown`, `active_dependency_closure=unknown`, and
`complete_sbom=false`. Unsafe or unbounded optional locators carry an omission
reason. Installed packages and binary dependency closure require separate evidence.

Verify and inventory also accept schema v1 archives and regenerate their
original three-lock metadata byte for byte. Their root lock, when present, is
covered by the source-member hashes. All builds use schema v2.

Verify checks the trusted whole-artifact digest, entry admission, CRC, exact
generated schemas/bytes, required notice/provenance/locks, baseline/patch hashes,
inventory digest, per-file data/modes, and reconstructed Git tree ID. It regenerates
the canonical ZIP in memory and compares every byte, rejecting extra entries,
comments, prefixes, trailing data, altered ordering and metadata. It does not
extract files, invoke Git, contact a network or execute packaged source. A matching
trusted hash establishes matching bytes, not publisher authenticity.

Main's proposed focused test command, to be run only after source review:

```powershell
python -m unittest discover -s tests -p test_source_release.py
```

Tests author local temporary Git repositories and commits only when Main executes
them. Their 128-entry baselines are synthetic and do not prove original-archive
identity. Main must separately build and verify the actual reviewed repository
revision and retain exact check evidence. See [fixed limits](source-bundle-limits.md).

## Installed knowledge-profile reconciliation

Run the standalone report with Python 3.11 or later, the accepted
`services/knowledge/uv.lock` bytes, that member's independently retained SHA-256,
and the explicit site-packages directory of the qualified knowledge environment.
Use a trusted interpreter. The invocation disables Python's ambient site hooks.

```powershell
python -I -S tools/report_installed_knowledge.py --lock C:/trusted/source/services/knowledge/uv.lock --expected-sha256 TRUSTED_LOWERCASE_64_HEX --site-packages C:/trusted/knowledge-env/Lib/site-packages
```

The supported profile uses the knowledge project's `test` and `source-pdf` extras.
Its required witnesses are `nexaweave-knowledge`, `graphiti-core==0.30.2`,
`PyMuPDF==1.26.7`, `pytest`, and `pytest-asyncio`. A witness requires one
well-formed installed record matching the lock and any explicit profile pin.
Other lock entries can describe optional extras or platform alternatives.

The report reads immediate `.dist-info/METADATA` headers. Each directory must use
`<distribution>-<version>.dist-info` with the exact metadata version. The
distribution and metadata names must agree after folding case and collapsing runs of dots,
underscores, and hyphens to one hyphen. A directory identity mismatch is
malformed and cannot satisfy a witness. Lock comparisons use the normalized
name and exact version strings. The report sorts installed observations by name
and version and labels each as `matched`, `unlisted`, `mismatch`, `duplicate`, or
`malformed`. Multiple valid records for the same name are duplicates. Missing
or invalid metadata and linked entries have anonymous malformed rows with fixed
reason codes. The report includes the lock digest and any missing witnesses.
Output contains no filesystem paths beyond the fixed repository-relative lock
name and no raw metadata. A completed report exits 0 even with discrepancies.
Input or whole-report limit failures exit 2 with a fixed JSON error.

Absolute local paths are required. The report checks path components and rejects
symbolic links and Windows reparse points. On Windows, use operator-controlled lock
and site-packages paths. Keep both paths and their parent directories stable for
the entire report. The path-based checks compare identities at read boundaries.
Concurrent parent path replacement falls outside the Windows audit boundary.

The report caps the lock at 16 MiB, examines at most 8,192 immediate directory
entries, reads up to 64 KiB per metadata entry and 16 MiB in aggregate, and limits UTF-8 JSON output
to 4 MiB. The command reads files offline through the standard library. Installed
metadata is a local observation. Artifact authenticity, license coverage, active
dependency closure, and SBOM completion remain outside the report's scope.

## Partial release evidence

The first-main runs below each passed the named browser integration fixture with
zero skips and ordinary fixture cleanup. Each result applies to its listed commit.

- **C01 — Multi-file PDF, Markdown, and text ingestion.** PR #216, commit
  `3a747645aa85523b052fc5934349e579f0b28534`. The paired actual-graph browser
  integration in `test_connected_native_report.py` retained PDF, Markdown, text,
  and DOCX through Workbench intake and carried the exact revisions through the
  graph, saved READY state, paired execution, report, and reconnect. Coverage
  across all supported modes and negative authority cases remains open.
  [First-main run 44590575579, knowledge-compatibility](https://github.com/desanv01/nexaweave-research-lab/actions/runs/44590575579/job/135795158774)
- **C11 — Each supported simulation environment running independently.** PR
  #222, commit `9d30d65d7b56f181341cb3c05bd701c0d48bce45`.
  `test_connected_native_single_platform_browser.py` passed two separately configured
  actual-graph browser integration cases, one Twitter-only and one Reddit-only.
  The Reddit-only case verified Suggest, exact saved READY, native execution,
  and receipt-bound Reddit outputs. Mode-specific actions, failure handling,
  and resource isolation remain open, along with the full authority and
  recovery matrix.
  [First-main run 44649351818, knowledge-compatibility](https://github.com/desanv01/nexaweave-research-lab/actions/runs/44649351818/job/136000032274)
- **C19 — Investigative reports using repeated research tools.** PR #220, commit
  `f0ac0acaa84428c6370e861be2bb3fd0dc72f6af`. The ordinary actual-graph browser
  integration in `test_connected_native_report.py` verified that cited claims
  carried their exact retained passages and source provenance through protected
  Read and downloads, with matching report metadata. Broader research cases,
  independent semantic-support assessment, and substantive live-model report
  quality remain open.
  [First-main run 44633536584, knowledge-compatibility](https://github.com/desanv01/nexaweave-research-lab/actions/runs/44633536584/job/135946151018)

The source-artifact probes passed. The artifacts remain unqualified, with
`qualified_release` and `all44_accepted` both false. Full release acceptance
remains open.
