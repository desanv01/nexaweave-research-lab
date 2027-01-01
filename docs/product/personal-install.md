# Install and recover NexaWeave on Windows x64

Use this source launcher for personal testing with one Windows user and one project per installation. Start with fictional documents. The [#317 source edition](https://github.com/desanv01/nexaweave-research-lab/pull/317) was exercised on Windows with local stores, a synthetic hosted report and a fresh recovery. See [the operator checklist](personal-acceptance.md) for the limits of that evidence and how to check your installation. Public binaries and production deployment remain blocked. The launcher does not establish isolation from other software under your account, Docker administrators or outbound network access.

For a prepared computer, go straight to [Install and open](#install-and-open). For an existing installation, [back up before changing anything](#back-up-and-verify).

## Gather the inputs once

Use a fresh Git clone of [NexaWeave](https://github.com/desanv01/nexaweave-research-lab) at the reviewed revision containing [NexaWeave.ps1](../../NexaWeave.ps1). Compare `git rev-parse HEAD` with the full commit ID from your trusted handoff and check that `git status --short` is empty. Keep the checkout unchanged during setup. A downloaded source ZIP lacks the required Git history.

Prepare PowerShell 7, Git for Windows, Node **24.14.1** with its bundled npm **11**, uv **0.11.25**, a browser and Docker Desktop in its standard Program Files location. Start Docker Desktop's **local Linux engine**. Use a normal PowerShell session where these tools are available. The following acquisition commands require network access.

```powershell
uv python install 3.11.15 3.12.13
docker pull --platform linux/amd64 postgres:18.7-bookworm@sha256:6cac465fdb2d06f43c6ea5460c735aeab0040349dde4999a13b5f50ac48cf774
docker pull --platform linux/amd64 neo4j:5.26.35-community@sha256:1d8d184679210c332c1ce719bc6b4d17dbed03ee80c419d0c10296fe6ecf3fd5
```

Keep both managed x64 Python installations in place. The backend uses 3.11.15 and the knowledge service and graphical launcher use 3.12.13 with Tk. Obtain these additional files in private local folders.

| Local tools field | What to select |
| --- | --- |
| Temporal | Extract the [Temporal CLI 1.11.0 Windows AMD64 ZIP](https://github.com/temporalio/cli/releases/download/v1.11.0/temporal_cli_1.11.0_windows_amd64.zip) and select `temporal.exe`. |
| Embedding server | Extract the entire [llama.cpp b12244 Windows CPU x64 ZIP](https://github.com/ggml-org/llama.cpp/releases/download/b12244/llama-b12244-bin-win-cpu-x64.zip). Keep the DLLs beside `llama-server.exe` and select that executable. |
| Qwen3 embedding weights | Select [Qwen3-Embedding-0.6B-Q8_0.gguf](https://huggingface.co/Qwen/Qwen3-Embedding-0.6B-GGUF/tree/370f27d7550e0def9b39c1f16d3fbaa13aa67728), the 639,150,592-byte file. It produces local 1,024-dimensional embeddings only. |
| OCR language folder | From [tessdata_fast](https://github.com/tesseract-ocr/tessdata_fast/tree/65727574dfcd264acbb0c3e07860e4e9e9b22185) save the raw files `eng.traineddata`, `chi_sim.traineddata`, `msa.traineddata` and `LICENSE` together. Select their folder. The suggested folder is absent in a fresh checkout. |

In the download folder, compare the results of `Get-FileHash -Algorithm SHA256 -Path .\*.zip` for the two ZIPs with the values below before extracting. Setup checks the [executables and weights](../../tools/personal/actions.py) and [OCR data and license](../../tools/personal/package.py). Retain the original archives and licenses.

```text
73d53064380794bf3e411bc5e378be64988314114c0c09bcf4bdd637bf57e8cb  temporal_cli_1.11.0_windows_amd64.zip
318f11fadcbc3a86541ec55d9930cc76646c6b8d2ff18798c8477e9ff0dc452a  llama-b12244-bin-win-cpu-x64.zip
```

### Prepare for offline builds

For the first build, leave **Use cached build dependencies only** clear. npm and uv may download dependencies. Preserve the complete caches from a successful build on the same platform and revision, including optional and development npm packages, Python wheels and build requirements such as setuptools 84.0.0. The build uses the root and frontend npm locks and the backend and knowledge uv locks.

Keep the checkout, tools, managed interpreters, both local Docker images with their digests and all four local inputs above. If using separate cache locations, set `NPM_CONFIG_CACHE`, `UV_CACHE_DIR` and, if needed, `UV_PYTHON_INSTALL_DIR` to existing absolute local directories in the launch session. The default npm cache is `%LOCALAPPDATA%\npm-cache`.

Select **Use cached build dependencies only** on Install, Upgrade or Restore. Prove the cache on a new disposable installation before relying on it for recovery. **Check setup** cannot establish cache completeness. This switch controls npm and uv downloads. Flash consent is separate.

## Install and open

1. From the reviewed checkout root run `pwsh -NoProfile -File .\NexaWeave.ps1`. Keep this launcher available for future sessions. If script execution is blocked, use an approved environment and leave Windows policy unchanged.
2. Select **Check setup**. Enter a new private installation path under an existing parent outside the checkout. The default is `%LOCALAPPDATA%\NexaWeaveResearch`. Use short absolute local paths without links, junctions, network shares or commas. Select the four inputs above. Check the displayed source revision. Setup requires **over 6 GiB free disk**. Allow extra space for builds, Docker storage, retained versions and backups. Check available RAM separately while the stores run.
3. Choose **Back to tasks → Install**. Check the final path after browsing, as the launcher suggests a subfolder. Confirm and wait for **Completed**. The build checks tool versions and installed files, prepares private stores and creates the project and allowance. No manual project IDs, database edits or access tokens are needed.
4. Choose **Open Workbench** with Flash off. Keep the manager open. If the browser does not open, use the exact `http://127.0.0.1` address and port displayed. Enter the current eight-digit PIN only there. Each PIN works once and expires after 10 minutes. If the PIN has expired, submitting it prompts the manager to show a new one. After a refresh or in a new tab, pair again with the current PIN.
5. Confirm the project ID and **Local only** status. In **Sources**, try a short fictional text, inspect a saved passage and compare the downloaded original. Finish or reconcile pending work. Choose **Close Workbench** in the manager and wait for **Workbench closed**. Closing a browser tab leaves services running. Reopen the same installation, pair again and verify the project and passage.

For later sessions, a Windows shortcut can target `pwsh.exe -NoProfile -File "C:\NexaWeave\NexaWeave.ps1"` with your actual checkout path. Keep uv, both managed interpreters, Docker and the runtime tools in place. Choose **Open Workbench** on your existing root.

Choose English, 简体中文 or Bahasa Melayu in the manager and Workbench separately. Use Tab and Shift+Tab to move, arrow keys to select, Space for checkboxes and Enter on buttons. In the browser use the skip link, stage links and graph list. Try a single pane on narrow screens or at high zoom. Interface language, OCR language and generated answer language are separate choices.

## Choose what may run

**Flash off** is the default. Use local parsing, eligible scan OCR, available indexes, graph reads, saved results, playback and permitted downloads. Model-dependent indexing, preparation, fresh simulation decisions and new generated answers need hosted access. An empty project has no history to replay. Local reading can still change installation state.

**Flash on** can send content to DeepSeek and incur charges. Use only authorized synthetic inputs. Before opening, review the destination, [allowance and current rates](research-allowance.md), expiry, request limits and operation ceiling. Select **Allow DeepSeek Flash for this session** and browse to a private UTF-8 `.env.local` outside source, data and backup folders with a single `DEEPSEEK_API_KEY` assignment. Never paste the key into the browser or a command.

Choose **Platforms for this session** to match the run you intend to prepare. Use Twitter, Reddit or Twitter + Reddit. Stop and reopen to change the selection. A saved run still requires its original platforms.

The [built-in policy](../../tools/personal/actions.py) targets `deepseek-flash` at `https://api.deepseek.com`, expires **23 January 2027 at 00:00 UTC** and sets a 100,000 microUSD operation ceiling. A new project starts with 1,000,000 microUSD of accounting allowance. This does not fund a provider account. The optional reviewed JSON file replaces the policy. Use the same fields and units as `FLASH`, with a ten-digit Unix `expires_utc`, positive integer `ceiling_microusd` and a `price` object containing provider, model, revision and integer microUSD rates per million tokens. Leave Flash off if terms are uncertain. Close and reopen without consent to return to local use. No alternate provider or local generator is configured.

Follow the [Workbench guide](workbench.md) through **Sources → Environment → Simulation → Report → Interactions**. Check the edition, selected passages, actors, platforms, duration and allowance. READY still requires a separate launch. Compare activity on each platform, inspect a checkpoint and distinguish simulated reactions from cited originals. Verify the saved report revision, speaker and missing replies after reopening. After a lost response refresh the original ID in **Recent operations** before considering another submission. Keep uncertain charges held.

## Know where the project lives

The installation root contains `active.json`, tool settings and separate version folders. Each version has verified `app` files, `data` including the project binding, Temporal database and research artifacts, and `private` service credentials and ownership records. PostgreSQL and Neo4j use persistent Docker volumes. Windows also records the active writer under `%LOCALAPPDATA%\NexaWeave-owners`. Leave these records, stopped containers and volumes intact. Copying the folder alone misses the databases. Browser downloads are separate.

## Back up and verify

1. Record the project, last operation IDs, report revision, balances and holds. Stop new submissions, resolve outstanding operations and close Workbench through the manager. Keep Docker Desktop running.
2. Choose **Back up** with the existing installation and a **new** folder outside it. Browse to the parent and check the suggested name. Wait for completion. Store the **64-character SHA-256 fingerprint separately** before leaving the result.
3. Choose **Verify backup**, select the exact backup folder and enter that fingerprint. Check the returned revision. Protect the entire folder, including `backup.json`, `data` and `stores`, on separate private storage. The backup is unencrypted. It contains project files and database dumps. Keep the build inputs separately for reinstalling software.

**If you plan to restore, leave the original closed.** Under the same Windows account only the latest eligible backup can replace the current writer. Opening the original again can invalidate that eligibility even with Flash off. Take a fresh backup after any such session. A verified fingerprint proves integrity alone. A [Move research](move-research.md) ZIP transfers permitted history and cannot replace this full backup.

## Upgrade, interrupt or return

This controller also recognizes the [tested #317 head](https://github.com/desanv01/nexaweave-research-lab/commit/e48b01081e125cc699428391cf622fb0511727a8) and [its merge](https://github.com/desanv01/nexaweave-research-lab/commit/99914a8ef1057bb578155a8d03870a69b3b2f973) for upgrade and full restoration. The two commits share tree `24cdaa50853c6e87d3a98486729b323f7390d334`. An older launcher may refuse a backup from the other commit. Check the exact origin and target. Retain the matching source checkout and backup, and never change a revision or fingerprint to make it pass.

Use **Upgrade** from the reviewed target checkout for a managed installation at [the supported #316 base](https://github.com/desanv01/nexaweave-research-lab/commit/f0d9abf0d49d6e9094a3e55bc02b58ccf70d049e), [the first personal preview](https://github.com/desanv01/nexaweave-research-lab/commit/02cc2388df70889726595a08fc339b522a3b4b26), [the report preview](https://github.com/desanv01/nexaweave-research-lab/commit/4b6d439ab905af40667de8545d8ff933b31c4e67), [the Flash reader preview](https://github.com/desanv01/nexaweave-research-lab/commit/9b35fe9bdbfd3014ced6a37b3229f2f156d26d4c) or the exact target revision. A development tree, arbitrary database or legacy export is ineligible. Preserve older or unknown formats for separate inspection.

Close Workbench, select the current root, confirm tools and choose a fresh backup destination. Upgrade takes its own backup, builds and checks a separate copy, then switches the active version. Save the displayed fingerprint. Keep that backup at its original path and retain both versions.

| What happened | Safe action |
| --- | --- |
| Stopped during setup or upgrade | Reopen the manager on the same root. **Resume activation** rechecks a verified pending copy. If still unverified, **Set aside unfinished copy** retains its files and leaves the active version in place. Resolve the cause before starting again with a fresh backup path. |
| Interrupted during shutdown | After the prior launcher exits, use **Resume activation** on the same root to reconcile unconfirmed shutdown. If it fails, preserve the installation for inspection. |
| Unsure whether the switch completed | Avoid repeating the upgrade. If there is no pending stage, inspect the active version's `installed.json` revision via the `active` folder named in `active.json`. Never edit these files. Stop on conflicting ownership or revision. |
| Need to undo a completed switch | Before reopening, choose **Return to previous version**. Both versions must match the upgrade backup. Opening the app can change scheduler files. If refused, keep both copies and back up current work for reconciliation. Never overwrite newer research, access changes or charges. |

## Restore to fresh storage

Verify your trusted full backup first. Confirm the latest charges, holds and access rights independently. Keep the old installation offline permanently if switching. On the recovery computer prepare the same prerequisites and a compatible checkout. Choose **Restore**, enter a new private installation path, select the tools, backup and separately saved fingerprint, then confirm all three ownership and safety conditions. Stop if any condition is unknown.

After completion open with Flash off. Compare the project, originals, exact citations, graph, operations, checkpoint, reports, downloads and balance against your records. Check that no job or charge repeated. Only after these agree, make a small permitted change, close and reopen to verify persistence. The backup carries the original launch identity. A move may change the package installer’s location and cache metadata. The launcher still verifies the full new installation and refuses a mismatched runtime. For a failed or uncertain report with verified shutdown, no publishable output and recorded replies, backup retains its status, usage and full unconfirmed hold together. Do not resubmit it to clear the hold. Incomplete delivery or missing cleanup evidence still blocks backup. A backup recovers its saved point. Reconcile any later activity separately.

## If a step fails

| Symptom | Next action |
| --- | --- |
| Missing tool, asset mismatch, failed build | Check the exact versions, hashes, adjacent DLLs, managed interpreters and cached packages. Use **Change tool paths for this session** for relocated runtime tools. Leave verified application files unchanged. |
| Docker, port or service error | Check the local Linux engine, image digests and other open sessions. Leave unfamiliar listeners and containers alone. |
| Busy, low disk or incomplete backup | Wait for operations to finish, check disk and Docker capacity, then use a fresh destination. Preserve the last good backup and all journals. |
| Generation unavailable or access denied | Reopen locally, check pricing expiry and permissions, then review the existing operation and hold. Never bypass a refusal. |
| Changed backup, damaged installation or unexpected results | Stop writes. Preserve all copies. Check the trusted fingerprint and source revision. Never combine files from different backups. |

For help record the revision, Windows build, language, profile, task, last step, error code and whether a retry might charge. Omit private paths, logs, keys, PINs, research and unredacted screenshots.
