# Project allowance and cited follow-ups

An allowance belongs to one managed project. Each admitted operation has a ceiling in integer millionths of a US dollar. It shares that account with other tabs, runs, child processes and background jobs. Do not configure the same physical provider behind a free loopback relay. Loopback routes assume a verified non-billing backend.

## Upgrade and recovery

1. Stop dispatch, wait for owned jobs to drain, and back up PostgreSQL with the matching report, native and preparation artifact roots. Keep any ambiguous external request on hold.
2. Install the matching backend and knowledge package together. Run the existing managed migrations before letting workers claim jobs. Execution migration installs the separate `mf_spending` schema and checks both catalogs. A conflict requires operator inspection. Keep the original v1 account and receipts.
3. Verify the existing account, owner, project revision, evidence scope and available balance. Old settled operations without a verified request inventory keep their ceiling accounted. Missing usage or invoice evidence stays unknown.
4. To disable generation, turn off the relevant managed enabled flags while retaining the owned roots and scope. Reopen existing reports and turns with the same operator. Use Recent operations after any lost reply. Verify the original operation before considering a new one.
5. For rollback, fence all writers and preserve the current journal and archived outputs. Reopen read-only until both versions agree on outstanding balances. Never restore old spending capacity over later dispatches. An older worker without the journal must not process requests for the upgraded account.

## Hosted opt-in

A saved key grants no spending authority. Set these values only in the trusted server process after reviewing the approved destination, ceiling, request limits, scope and current rates.

- Use the existing managed account, runtime, artifact roots and per-stage ceilings. Select the stage using `NEXAWEAVE_MANAGED_<STAGE>_ROUTE=deepseek` and the matching `_MODEL=deepseek-flash` and `_ENABLED=1`. Stages are `PREPARATION`, `NATIVE`, `REPORT` and `FOLLOWUP`. Omit that stage's loopback port. Follow-up generation requires its parent report host. Existing native time and request limits remain mandatory.
- Set `NEXAWEAVE_DEEPSEEK_KEY_FILE` to a private absolute path with a single `DEEPSEEK_API_KEY` entry. Keep it outside source control. Do not pass the key to browsers or put it in a plan.
- Set `NEXAWEAVE_HOSTED_ALLOWED=1` and `NEXAWEAVE_HOSTED_EXPIRES_UTC` to an approved ten-digit Unix expiry. The generation endpoint is `https://api.deepseek.com/chat/completions`. The application sends bounded non-streaming calls without automatic paid retries.
- Supply `NEXAWEAVE_PRICE_GENERATION` as one JSON object. Set `model`, `provider` (deepseek), a version label in `revision`, and integer microUSD per million tokens in `input_per_million`, `output_per_million` and optionally `cached_per_million`. Use an upper bound across all applicable pricing periods. Review the [provider tariff](https://api-docs.deepseek.com/quick_start/pricing/) before every approval. Do not reuse an old quote.
- Retain the existing knowledge service configuration. External embedding and reranking require their own reviewed `NEXAWEAVE_PRICE_EMBEDDING` or `NEXAWEAVE_PRICE_RERANKING`, the exact TLS hostname as provider and the matching model. Include an integer `per_item` charge when applicable. A paid query requires a single-use admission under an authorized parent. Standalone reads cannot create spending authority.
- Legacy hosted report and chat operations require a linked local project, local graph, a per-operation server approval (`NEXAWEAVE_LEGACY_PROJECT_ID` and `NEXAWEAVE_LEGACY_APPROVAL_JSON`), and a separate local bearer token. See the exact fields and binding checks in [legacy_project_spending.py](../../backend/app/services/legacy_project_spending.py). A browser request cannot grant that authority. Use the managed native route for hosted simulations. Unbound scripts and unrelated helpers cannot make paid calls.

## What the operator sees

Review allowance before Start. The operation ceiling is a worst-case allocation. Available excludes accounted amounts, active reservations and uncertain exposure. Calculated usage is an estimate. Confirmed charges require independently attributable evidence. Never add estimates to a settled balance. Check [allowance administration](allowance-administration.md) for signed increases and reconciliation.

For a challenge, select the cited report references and ask about them in the follow-up view. The server retrieves the pinned passages and recorded events. History is context only. A simulated reaction cannot change a source requirement. The answer displays the evidence or explains the missing support. Check the conversation, source and native evidence, and tool trace before relying on the result. A valid reference alone does not establish a conclusion.

After an interruption, open the saved turn, verify its report revision and history, and inspect its cost. Replaying an operation cannot sign off a new charge. A changed history requires a new review. A revoked source stops access. For contradictory billing evidence, keep the account frozen and preserve the original receipts.
