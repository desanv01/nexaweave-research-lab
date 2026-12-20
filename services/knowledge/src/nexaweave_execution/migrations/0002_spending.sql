-- Additive extension. Existing v1 receipts, catalog and account balances stay intact.
CREATE SCHEMA mf_spending;
CREATE TABLE mf_spending.schema_migrations (
    version integer PRIMARY KEY,
    checksum text NOT NULL CHECK (checksum ~ '^[0-9a-f]{64}$'),
    schema_checksum text NOT NULL CHECK (schema_checksum ~ '^[0-9a-f]{64}$'),
    applied_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE mf_spending.preparation_terms (
    operation_id uuid PRIMARY KEY,
    principal text NOT NULL,
    plan_sha256 text NOT NULL CHECK (plan_sha256 ~ '^[0-9a-f]{64}$'),
    terms_sha256 text NOT NULL CHECK (terms_sha256 ~ '^[0-9a-f]{64}$')
);

CREATE TABLE mf_spending.cap_increases (
    approval_sha256 text PRIMARY KEY CHECK (approval_sha256 ~ '^[0-9a-f]{64}$'),
    account_id uuid NOT NULL REFERENCES mf_execution.accounts(account_id),
    principal text NOT NULL,
    old_cap bigint NOT NULL CHECK (old_cap > 0),
    new_cap bigint NOT NULL CHECK (new_cap > old_cap),
    approved_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (account_id, old_cap)
);

CREATE TABLE mf_spending.operations (
    account_id uuid NOT NULL,
    operation_id uuid NOT NULL,
    attempt_id uuid NOT NULL,
    fingerprint text NOT NULL CHECK (fingerprint ~ '^[0-9a-f]{64}$'),
    ceiling bigint NOT NULL CHECK (ceiling > 0),
    closure_sha256 text UNIQUE CHECK (closure_sha256 ~ '^[0-9a-f]{64}$'),
    closure_count bigint CHECK (closure_count > 0),
    closed_at timestamptz,
    PRIMARY KEY (account_id,operation_id),
    FOREIGN KEY (account_id,operation_id) REFERENCES mf_execution.reservations(account_id,operation_id),
    CHECK ((closed_at IS NULL) = (closure_sha256 IS NULL)),
    CHECK ((closed_at IS NULL) = (closure_count IS NULL))
);

CREATE TABLE mf_spending.calls (
    account_id uuid NOT NULL,
    operation_id uuid NOT NULL,
    call_id uuid NOT NULL,
    logical_id uuid NOT NULL,
    number bigint NOT NULL CHECK (number > 0),
    input_sha256 text NOT NULL CHECK (input_sha256 ~ '^[0-9a-f]{64}$'),
    policy jsonb NOT NULL CHECK (jsonb_typeof(policy) = 'object'),
    input_tokens bigint NOT NULL CHECK (input_tokens >= 0),
    output_tokens bigint NOT NULL CHECK (output_tokens >= 0),
    items bigint NOT NULL CHECK (items > 0),
    maximum bigint NOT NULL CHECK (maximum >= 0),
    state text NOT NULL CHECK (state IN ('reserved','possible','sent','uncertain','released','charged','settled')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    possible_at timestamptz,
    failed_at timestamptz,
    response_at timestamptz,
    response jsonb,
    calculated bigint CHECK (calculated >= 0),
    confirmed bigint CHECK (confirmed >= 0 AND confirmed <= maximum),
    provider_id_sha256 text UNIQUE CHECK (provider_id_sha256 ~ '^[0-9a-f]{64}$'),
    PRIMARY KEY (account_id,call_id),
    FOREIGN KEY (account_id,operation_id) REFERENCES mf_spending.operations(account_id,operation_id),
    UNIQUE (account_id,operation_id,logical_id,number),
    CHECK ((possible_at IS NULL) = (state IN ('reserved','released'))),
    CHECK ((response_at IS NULL) = (response IS NULL)),
    CHECK (response IS NOT NULL OR calculated IS NULL),
    CHECK ((confirmed IS NOT NULL) = (state IN ('charged','settled')))
);
CREATE INDEX calls_recent_idx ON mf_spending.calls(account_id,operation_id,created_at DESC,call_id);

-- Anomalies persist independently of caller failure. Conflicting evidence or a
-- liability outside the approved bound freezes the account for investigation.
CREATE TABLE mf_spending.events (
    event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_id uuid NOT NULL,
    call_id uuid NOT NULL,
    kind text NOT NULL CHECK (kind IN ('final','conflict','overrun','substitution')),
    provider_id_sha256 text CHECK (provider_id_sha256 ~ '^[0-9a-f]{64}$'),
    evidence_sha256 text NOT NULL CHECK (evidence_sha256 ~ '^[0-9a-f]{64}$'),
    amount bigint CHECK (amount >= 0),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (account_id,call_id) REFERENCES mf_spending.calls(account_id,call_id),
    CHECK (kind <> 'final' OR (provider_id_sha256 IS NOT NULL AND amount IS NOT NULL))
);
CREATE UNIQUE INDEX final_receipt_idx ON mf_spending.events(evidence_sha256) WHERE kind='final';
CREATE UNIQUE INDEX final_call_idx ON mf_spending.events(account_id,call_id) WHERE kind='final';
CREATE INDEX anomalies_idx ON mf_spending.events(account_id) WHERE kind <> 'final';
