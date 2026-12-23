# Archived source import and patch record

## Artwork replacement · 23 December 2026

NexaWeave now supplies the Workbench icon and the illustrations in the source package.
The original paths, sizes and hashes remain in the archive manifest. Its
`imported_path` field points to the current replacement. The change register
records both hashes for each of the 15 replacements. Older README snapshots
remain historical text, including references to the original image paths.
The original ZIP and Git history retain their identities. The Star History
renderer and both chart pairs now use the same project mark instead of the
inherited inline JPEG. The two historical SVG references retain the original
counts, styling and Star History attribution. Their avatar bytes have changed.
The original hashes are recorded in the manifest and the ZIP and Git history
retain the unmodified references. The watermark license remains in
.github/star-history/THIRD_PARTY_NOTICES.md.

The editable icon source is `docs/assets/nexaweave/mark.svg`. With the locked
frontend development dependencies installed, run
`node frontend/render-icon.mjs <absolute-chromium-path> <new-output.png>`
to render it offline at 192 × 192. Use the committed PNG for release builds.
The light and dark wordmarks and guide illustrations are editable SVGs.
The six workflow illustrations describe a process. They do not establish
that an interface has passed a test. The library and scenario examples are fictional.

## Original snapshot

The fixed input is `MiroFish-main.zip`, SHA-256 `d3bef0afea92b99626526ffcce0508414feb3f9e88c3edda1f283ce5f447bf53`, from [666ghj/MiroFish](https://github.com/666ghj/MiroFish). The 128-file path, size and SHA-256 inventory is [archive-manifest.json](archive-manifest.json). `tools/import_baseline.ps1` records the historical import procedure. The source license is the unchanged root [AGPL-3.0 text](../../LICENSE).

On 23 December 2026 we matched the original ZIP to [60757b3c825d577a1d7a86ab1ba6d5c21f51c261](https://github.com/666ghj/MiroFish/tree/60757b3c825d577a1d7a86ab1ba6d5c21f51c261). To reproduce, verify the whole archive digest, read the ZIP comment and fetch the complete recursive Git tree at that commit. Reject truncation, duplicate names, missing or extra files. Remove only the `MiroFish-main/` prefix and compare each original path, size and SHA-256 to the manifest. Compare the Git blob ID of each unmodified file to the upstream tree. All 128 matched. Compare local changes separately using `imported_path` and the patch register. This identifies file content. Publisher signatures and third-party asset rights require separate verification.

As observed on 2026-09-26, upstream HEAD `39d849138ef254f6c737ab4c4705e5545dbe31d4` matched 123 of the 128 archive files. The five differences were `.github/star-history/history.json`, `.github/workflows/update-star-history.yml`, `static/image/star-history-dark.svg`, `static/image/star-history-light.svg`, and `tests/test_local_star_count_fetch.py`. All app code and dependency manifests matched that observed HEAD. This comparison does **not** establish an exact archive commit. Upstream changes are selected and reviewed separately; the archive remains the immutable reference.

The archived English and Chinese READMEs and `.gitignore` are byte-preserved as `README.md.reference`, `README-ZH.md.reference`, and `gitignore.reference` in this directory. The two inherited workflows are byte-preserved under `workflows/*.reference`. They are intentionally inert: the old Docker workflow published upstream images and the star-history workflow ran on a schedule. No inherited scheduled or publishing job is activated in this repository. The active README, ignore rules and CI describe this derived project.

`python tools/check_baseline_manifest.py` checks all 128 imported paths. Any changed imported file requires a per-file entry in [patches.json](patches.json) with the original and current hashes, phase and reason. The checker never silently refreshes archive hashes. One U00 patch candidate changes only the old workflow-inspection test path to the quarantined workflow reference. Its assertions are unchanged and main review is pending. Main owns acceptance and may revise this record after checks.

No upload, environment secret, installed package or runtime database belongs in the import. The inherited application still uses Zep; Graphiti/Neo4j cutover is later work. The observed upstream SHA is a comparison point, not a claim of functional equivalence.
