# Administering the research allowance

Use this server command to record **one verified final invoice item** or **one explicitly approved cap increase**. It has no browser route and makes no provider requests. It cannot approve a demonstration, authorize a model, remove an unresolved hold by hand or resume a job.

## Before importing

1. Work on the project’s own installation with its current PostgreSQL account. Run the existing operator migrations and preserve a consistent backup, including both `mf_execution` and `mf_spending`.
2. Use a backend Python environment with the matching installed `nexaweave-knowledge` wheel and `cryptography` package. The lean knowledge environment alone may lack the signature verifier. There is no unsigned mode.
3. Configure `NEXAWEAVE_APPSTORE_DSN` through the existing protected service configuration. Use an explicit loopback host, port, database, owner role and password. The command checks that the session role owns the database. Remove ambient PostgreSQL environment variables. Do not include credentials in command arguments, signed files, terminal output or support tickets.
4. Set `NEXAWEAVE_SPENDING_TRUST` in the trusted operator process environment separately from the imported file. Only installation administrators may modify this configuration. Keep all signing keys outside the application. Never take verification keys from a research client or from the input envelope.

## Configure one scope

The trust setting is a single UTF-8 JSON object with the fields below. Use canonical lowercase UUID strings and 64 lowercase hex characters for SHA-256 digests and raw Ed25519 public keys. The trust object and input envelope are each limited to 8,192 bytes.

| Fields | Required values |
| --- | --- |
| `database`, `owner_role` | The exact local database and database owner passed to the command. |
| `principal`, `project_id`, `account_id` | The owner’s exact application principal and existing project and account IDs. |
| `owner_public_key` | Include this only to enable signed owner increases. |
| `billing_public_key`, `provider`, `billing_account_sha256`, `policy_sha256` | Include all four together to enable billing imports. Pin the independent billing verifier’s public key, the exact provider label, the digest of its verified billing account identifier and the tariff fingerprint from the recovered request. |

The two public keys must differ. Match the provider account to the authorized route used at dispatch before pinning it. Preserve historical tariff fingerprints when pricing changes. A trust change requires independent review. Omit an action’s trust fields to disable it.

## Obtain a signed decision

The owner signs an explicit increase after reviewing both caps. For billing, a separate trusted verifier checks the provider’s **final itemized record** against the provider account, actual request, model, time, units and amount. A calculated usage cost, dashboard total, browser result or product receipt cannot justify that signature. If attribution is missing, preserve the hold.

Use one JSON envelope with exactly `statement` and `signature`. Sign the byte prefix `b"NexaWeave/spending-admin/v1\0"` followed by the ASCII encoding of the statement serialized with Python `json.dumps(statement, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)`. Encode the Ed25519 signature as 128 lowercase hex characters. Keep a protected copy of the signed decision and its source document. No raw provider IDs, credentials, prompts or document text belong in the envelope.

| Statement fields | Meaning |
| --- | --- |
| `schema_version`, `action` | Integer 1 and exactly `increase` or `reconcile`. |
| `database`, `owner_role`, `principal`, `project_id`, `account_id` | Exact values from the reviewed trust scope. |
| `currency`, `unit` | Exactly `USD` and `microUSD`. Amounts are nonnegative integer decimal strings without signs, whitespace or leading zeroes except `"0"`. |
| `issued_at`, `expires_at` | Integer UTC Unix seconds. Valid from issuance up to but excluding expiry, for at most 600 seconds. Use a new short-lived signed envelope for an older invoice item. |
| `evidence_sha256` | SHA-256 of the unique archived owner approval or exact final invoice line with its item identity. The same proof cannot be imported twice, including across actions. |

For `increase`, add only `expected_cap` and `new_cap`. Both are positive money strings. The current cap must equal the expected cap and the new amount must be larger. The increase changes neither prior charges nor active holds.

For `reconcile`, add all of the following fields.

| Additional fields | Required values |
| --- | --- |
| `final`, `amount` | Boolean true and the attributable final money string. Zero requires explicit final non-billing proof. |
| `provider`, `billing_account_sha256`, `policy_sha256` | Exact trusted route. The tariff must match the saved priced request. |
| `operation_id`, `attempt_id`, `call_id`, `input_sha256`, `role`, `model` | Exact saved operation, parent attempt, physical call, input digest, role and model. |
| `provider_id_sha256` | Hash the UTF-8 provider label, a single zero byte and the UTF-8 raw provider request ID with SHA-256. This digest must already be in the saved response and request record. |
| `request_at` | Provider request time in whole UTC Unix seconds, inclusive between the recorded pre-send and response timestamps rounded down to seconds. The response must predate or coincide with signature issuance. |
| `input_tokens`, `output_tokens`, `cached_tokens`, `items` | Integer counts. Match the saved limits, batch size and every known usage count. Cached tokens are included in input tokens. |

## Run the command

The examples use the disposable loopback fixture database and the installed Windows backend interpreter from the repository root. Run them in PowerShell against separately signed files for that fixture. For an owned installation use its own database and owner role. Pass only the intended action.

~~~powershell
Get-Content -LiteralPath .\final-item.json -Raw -Encoding utf8 |
    & .\backend\.venv\Scripts\python.exe -I -B -m nexaweave_execution.spending_admin reconcile --database mirofish_operations_test --owner-role mirofish_fixture

Get-Content -LiteralPath .\approved-increase.json -Raw -Encoding utf8 |
    & .\backend\.venv\Scripts\python.exe -I -B -m nexaweave_execution.spending_admin increase --database mirofish_operations_test --owner-role mirofish_fixture
~~~

Use an ASCII-escaped envelope for compatibility with older PowerShell pipelines. The command emits a small JSON receipt containing the version, action and `applied` on success. On refusal it exits with code 2. Check the saved account before trying again, especially after a lost command reply. An already imported proof is refused even if the first receipt was lost.

## Check the result

Reopen the project allowance and inspect the saved operation. A confirmed charge reduces spendable exposure only after the supervisor has separately verified that every request is accounted for and the operation is permanently closed. A provider ID missing from the received response, an unknown tariff, mismatched scope or evidence outside the time window leaves the hold unresolved.

A verified overrun or contradictory final charge writes a discrepancy and freezes admission. Preserve the original receipts and the disputed item for investigation. The command has no unfreeze option. Never restore an older account snapshot to clear a charge or issue another request to obtain a missing receipt.
