"""SDK-cold shared report wire boundary."""
from nexaweave_execution import report_contracts as _wire
from nexaweave_execution.report_contracts import (ReportError, CODES, STATES, IDENTITY, KEYS,
    REQUEST_BYTES, RESULT_BYTES, CONTENT_BYTES, CONTEXT_BYTES, FILE_BYTES, TOTAL_BYTES,
    BASE_NAMES, DEFAULT_LIMITS, encoded, canonical, digest, exact, integer, text, sha,
    uuid_string, strict_json, scalar_tree, validate_payload, validate_limits, validate_identity,
    validate_binding, validate_manifest, validate_result, validate_read, validate_download,
    artifact_name, reference_key)

# A retained checkpoint may require the previous installed execution wheel.
# That validator accepts only the original terminal codes. Keep its validation
# intact, including its refusal to publish a partial report.
FAILURE_CODES = getattr(_wire, 'FAILURE_CODES', frozenset())
