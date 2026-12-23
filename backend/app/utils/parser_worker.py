"""Fixed one-shot parser child. Do not import the application package here."""

import importlib.util
import json
import os
import sys
from dataclasses import replace
from pathlib import Path


_VERSION = 1
_OCR_VERSION = 2
_OCR_PAGES_VERSION = 3
_OCR_REGIONS_VERSION = 4
_REVIEW_OCR_VERSION = 5
_REVIEW_TEXT_VERSION = 6
_REVIEW_VERSIONS = (_REVIEW_OCR_VERSION, _REVIEW_TEXT_VERSION)
_MAX_REQUEST_BYTES = 16 * 1024
_LIMIT_FIELDS = frozenset(
    {
        "max_file_bytes",
        "max_text_chars",
        "max_pdf_pages",
        "max_files",
        "max_aggregate_chars",
    }
)
_ALLOWED_PARSE_ERRORS = frozenset(
    {
        "limit_exceeded",
        "unsupported_document",
        "malformed_document",
        "invalid_source",
        "parse_error",
    }
)


class _ProtocolFailure(Exception):
    pass


def _strict_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise _ProtocolFailure()
        result[key] = value
    return result


def _reject_constant(_value):
    raise _ProtocolFailure()


def _load_file_parser():
    # The parent deliberately supplies no application environment or sys.path.
    # Use only the fixed backend policy, even without an installed overlay.
    from runpy import run_path
    policy = Path(__file__).resolve(strict=True).parents[1] / "services/managed_imports.py"
    try:
        run_path(str(policy))["install"]()
    except OSError as error:
        # A missing installation component is not a missing user document.
        raise ImportError("parser policy unavailable") from error
    source = Path(__file__).with_name("file_parser.py")
    spec = importlib.util.spec_from_file_location("_nexaweave_file_parser", source)
    if spec is None or spec.loader is None:
        raise ImportError("parser module unavailable")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _request():
    raw = sys.stdin.buffer.read(_MAX_REQUEST_BYTES + 1)
    if len(raw) > _MAX_REQUEST_BYTES:
        raise _ProtocolFailure()
    try:
        value = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_strict_object,
            parse_constant=_reject_constant,
        )
    except (UnicodeError, ValueError, TypeError, RecursionError):
        raise _ProtocolFailure() from None
    required = {"version", "file_path", "limits"}
    if type(value) is dict and value.get("version") in (_OCR_REGIONS_VERSION, *_REVIEW_VERSIONS):
        required.add("page")
        if type(value.get("page")) is not int or not 1 <= value["page"] <= 100:
            raise _ProtocolFailure()
    if type(value) is not dict or set(value) not in (required, required | {"ocr_language"}):
        raise _ProtocolFailure()
    version = value["version"]
    if type(version) is not int or version not in (
            _VERSION, _OCR_VERSION, _OCR_PAGES_VERSION, _OCR_REGIONS_VERSION, *_REVIEW_VERSIONS):
        raise _ProtocolFailure()
    language = value.get("ocr_language", "eng")
    if "ocr_language" in value and (version == _VERSION or type(language) is not str):
        raise _ProtocolFailure()
    path = value["file_path"]
    if type(path) is not str or not path or "\x00" in path or not os.path.isabs(path):
        raise _ProtocolFailure()
    fields = value["limits"]
    if type(fields) is not dict or set(fields) != _LIMIT_FIELDS:
        raise _ProtocolFailure()
    if any(type(item) is not int or item <= 0 for item in fields.values()):
        raise _ProtocolFailure()
    return version, path, fields, language, value.get("page")


def _run():
    try:
        version, path, fields, language, page = _request()
    except _ProtocolFailure:
        return {"version": _VERSION, "error": "parser_protocol_error"}
    try:
        parser = _load_file_parser()
        limits = parser.ParseLimits(**fields)
        if version in (_OCR_REGIONS_VERSION, *_REVIEW_VERSIONS):
            if (language not in parser._SCANNED_OCR_ASSETS or Path(path).suffix.lower() != ".pdf"):
                raise parser.UnsupportedDocumentError()
            bounded = replace(limits, max_file_bytes=min(limits.max_file_bytes,
                                                         parser._SCANNED_PDF_MAX_BYTES))
            data = parser._bounded_source_bytes(path, bounded)
            if version in _REVIEW_VERSIONS:
                spec = importlib.util.spec_from_file_location(
                    "_nexaweave_ocr_review", Path(__file__).with_name("ocr_review.py"))
                if spec is None or spec.loader is None:
                    raise ImportError("review unavailable")
                review = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(review)
                result = review.review_page(parser, data, page, language, version == _REVIEW_OCR_VERSION)
                return {"version": version, **result}
            result = parser._recognize_pdf(data, bounded, language, page_number=page)
            return {"version": version, **result}
        ocr = version in (_OCR_VERSION, _OCR_PAGES_VERSION)
        if ocr:
            if language not in parser._SCANNED_OCR_ASSETS:
                return {"version": version, "error": "parser_failed"}
            text = parser.FileParser._extract_scanned_pdf_text(
                path, limits=limits, ocr_language=language, allow_render=version == _OCR_VERSION)
        else:
            text = parser.FileParser.extract_text(path, limits=limits)
        if type(text) is not str or len(text) > limits.max_text_chars:
            return {"version": version, "error": "parser_protocol_error"}
        if ocr and (
            not text.strip() or len(text.encode("utf-8")) > parser._SCANNED_OCR_MAX_TEXT_BYTES
        ):
            return {"version": version, "error": "parser_protocol_error"}
        if version == _OCR_PAGES_VERSION:
            # The accepted raw scan preflight and recognition each enforce one page.
            return {"version": version, "page_count": 1, "page_text": [text]}
        return {"version": version, "text": text}
    except FileNotFoundError:
        return {"version": version, "error": "missing_file"}
    except Exception as error:
        code = getattr(error, "code", None)
        if type(code) is str and code in _ALLOWED_PARSE_ERRORS:
            return {"version": version, "error": code}
        return {"version": version, "error": "parser_failed"}


def main():
    result = _run()
    output = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    sys.stdout.buffer.write(output)


if __name__ == "__main__":
    main()

