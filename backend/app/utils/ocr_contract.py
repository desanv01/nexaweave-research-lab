"""Strict, native-free validation of the owned OCR worker and persisted receipts."""
import json
import re

from .file_parser import _SCANNED_OCR_ASSETS as ASSETS


def _box(box, width, height):
    if (type(box) is not list or len(box) != 4 or any(type(x) is not int for x in box)
            or not 0 <= box[0] < box[2] <= width or not 0 <= box[1] < box[3] <= height):
        raise ValueError


def _region(region):
    box = region["box"]
    _box(box, 100_000, 100_000)
    width, height = box[2] - box[0], box[3] - box[1]
    if max(width, height) > 4096 or width * height > 4_000_000:
        raise ValueError
    _box(region["crop"], width, height)


def validate_reading(value):
    if (type(value) is not dict or set(value) != {"page", "page_count", "language", "input_sha256", "regions"}
            or type(value["page"]) is not int or type(value["page_count"]) is not int
            or not 1 <= value["page"] <= value["page_count"] <= 100
            or type(value["input_sha256"]) is not str or not re.fullmatch("[a-f0-9]{64}", value["input_sha256"])
            or type(value["language"]) is not str or value["language"] not in ASSETS
            or type(value["regions"]) is not list or not 1 <= len(value["regions"]) <= 8):
        raise ValueError
    size = 0
    for region in value["regions"]:
        if type(region) is not dict or set(region) != {"box", "crop", "text"}:
            raise ValueError
        _region(region)
        text = region["text"]
        if (type(text) is not str or not text.strip() or "\ufffd" in text
                or any((ord(c) < 32 and c not in "\t\n\r") or ord(c) == 127 for c in text)):
            raise ValueError
        size += len(text.encode())
        if size > 32768:
            raise ValueError
    return size


def validate_ocr_batch(value, upload):
    if (type(value) is not dict or set(value) != {"schema_version", "readings"}
            or type(value["schema_version"]) is not int or value["schema_version"] != 2
            or type(value["readings"]) is not list or not 1 <= len(value["readings"]) <= 100):
        raise ValueError
    previous = size = 0
    for reading in value["readings"]:
        size += validate_reading(reading)
        if (reading["page"] <= previous or reading["page_count"] != value["readings"][0]["page_count"]
                or reading["language"] != upload.get("ocr_language", "eng")
                or reading["input_sha256"] != upload["input_sha256"] or size > 1024 * 1024):
            raise ValueError
        previous = reading["page"]


def validate_pdf_analysis(analysis):
    if (type(analysis) is not dict or set(analysis) != {"page_analysis", "ocr_profile"}
            or type(analysis["page_analysis"]) is not list or not 1 <= len(analysis["page_analysis"]) <= 100
            or len(json.dumps(analysis, separators=(",", ":")).encode()) > 256 * 1024):
        raise ValueError
    recognized = False
    for index, item in enumerate(analysis["page_analysis"], 1):
        if (type(item) is not dict or set(item) != {"page", "kind", "rotation", "layout", "regions"}
                or type(item["page"]) is not int or item["page"] != index
                or type(item["rotation"]) is not int or item["rotation"] not in (0, 90, 180, 270)
                or item["kind"] not in ("text", "blank", "mixed", "image_only")
                or item["layout"] not in ("ordinary", "ordered")
                or type(item["regions"]) is not list or len(item["regions"]) > 8
                or bool(item["regions"]) != (item["kind"] in ("mixed", "image_only"))):
            raise ValueError
        previous = 0
        for region in item["regions"]:
            if (type(region) is not dict or set(region) != {"box", "crop", "start", "end"}
                    or type(region["start"]) is not int or type(region["end"]) is not int
                    or not previous <= region["start"] < region["end"] <= 32768):
                raise ValueError
            _region(region)
            previous = region["end"]
            recognized = True
    profile = analysis["ocr_profile"]
    if recognized:
        if (type(profile) is not dict or type(profile.get("language")) is not str
                or profile["language"] not in ASSETS or type(profile.get("dpi")) is not int
                or profile != {"language": profile["language"], "dpi": 200,
                               "engine": "PyMuPDF 1.26.7 / Tesseract",
                               "data_sha256": ASSETS[profile["language"]][1]}):
            raise ValueError
    elif profile is not None:
        raise ValueError
    return analysis


def check_analysis(extraction, upload):
    analysis = validate_pdf_analysis({key: extraction[key] for key in ("page_analysis", "ocr_profile")})
    profile = analysis["ocr_profile"]
    if (len(analysis["page_analysis"]) != extraction["page_count"]
            or bool(profile) != extraction["ocr_performed"]
            or (profile and profile["language"] != upload.get("ocr_language", "eng"))):
        raise ValueError
    for item, text in zip(analysis["page_analysis"], extraction["page_text"], strict=True):
        if (item["kind"] == "blank") != (not text.strip()):
            raise ValueError
        previous = 0
        ordinary = []
        for region in item["regions"]:
            start, end = region["start"], region["end"]
            if end > len(text) or not text[start:end].strip():
                raise ValueError
            ordinary.append(text[previous:start])
            previous = end
        ordinary.append(text[previous:])
        if item["regions"] and bool("".join(ordinary).strip()) != (item["kind"] == "mixed"):
            raise ValueError


def check_recognition(extraction, batch):
    if not extraction["ocr_performed"]:
        raise ValueError
    if batch["schema_version"] == 1:
        if extraction["page_text"] != batch["page_text"]:
            raise ValueError
        return
    actual = []
    for item, text in zip(extraction["page_analysis"], extraction["page_text"], strict=True):
        if item["regions"]:
            regions = [{"box": region["box"], "crop": region["crop"],
                        "text": text[region["start"]:region["end"]]} for region in item["regions"]]
            actual.append({"page": item["page"], "page_count": extraction["page_count"],
                           "language": extraction["ocr_profile"]["language"],
                           "input_sha256": extraction["input_sha256"], "regions": regions})
    if actual != batch["readings"]:
        raise ValueError
