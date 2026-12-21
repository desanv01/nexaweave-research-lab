"""Reconcile the original PDF's displayed geometry with independent OCR page readings."""
import re
import unicodedata

ASSETS = {
    "eng": "7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2",
    "chi_sim": "a5fcb6f0db1e1d6d8522f39db4e848f05984669172e584e8d76b6b3141e1f730",
    "msa": "e41a3e5febfec50c90371eb1cbb17a48b10cad387900e3420b1f134c1b766cba",
}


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
                or any(unicodedata.category(c).startswith("C") and c not in "\t\n\r" for c in text)
                or any(c.isalpha() and not (unicodedata.name(c, "").startswith("LATIN ") or
                       (value["language"] == "chi_sim" and unicodedata.name(c, "").startswith(
                           "CJK UNIFIED IDEOGRAPH-"))) for c in text)):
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


def profile(language):
    return {"language": language, "dpi": 200, "engine": "PyMuPDF 1.26.7 / Tesseract",
            "data_sha256": ASSETS[language]}


def _layer_tokens(text):
    return re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", text).split()


def classify(page, text, reading=None):
    """Return boxes in displayed 200 dpi pixels and their native insertion offsets.

    Hidden text needs independent agreement. A heading over a scan needs a
    worker-verified blank margin and a matching cut in displayed coordinates.
    """
    import pymupdf

    if "\ufffd" in text or page.rotation not in (0, 90, 180, 270):
        raise ValueError
    images = page.get_image_info()
    trace = page.get_bboxlog()
    hidden = [tuple(box) for kind, box in trace if kind == "ignore-text"]
    if not images:
        if hidden or (not text.strip() and page.get_drawings()):
            raise ValueError
        return []
    if len(images) > 8 or len(trace) > 8192:
        raise ValueError
    matrix = pymupdf.Matrix(200 / 72, 200 / 72)
    words = [pymupdf.Rect(w[:4]) * page.rotation_matrix for w in page.get_text("words")]
    if bool(words) != bool(text.strip()) or len(words) > 4096:
        raise ValueError
    if hidden and (not words or len(images) != 1 or len(hidden) != len(set(hidden))
                   or any(kind in ("fill-text", "stroke-text") for kind, _ in trace)):
        raise ValueError
    regions = []
    blocks = None
    pixels = 0
    for image in images:
        width, height = image["width"], image["height"]
        if not (0 < width <= 4096 and 0 < height <= 4096 and width * height <= 4_000_000):
            raise ValueError
        clip = pymupdf.Rect(image["bbox"]) * page.rotation_matrix
        if clip.is_empty or not page.rect.contains(clip):
            raise ValueError
        raster = (clip * matrix).irect
        pixels += raster.width * raster.height
        if (raster.is_empty or max(raster.width, raster.height) > 4096 or pixels > 4_000_000
                or any(not (raster.x1 <= prior.x0 or raster.x0 >= prior.x1
                            or raster.y1 <= prior.y0 or raster.y0 >= prior.y1) for prior, _ in regions)):
            raise ValueError
        if hidden:
            if not all(clip.contains(word) for word in words):
                raise ValueError
            if reading is not None and (len(reading["regions"]) != 1 or
                    _layer_tokens(text) != _layer_tokens(reading["regions"][0]["text"])):
                raise ValueError
            # This single region replaces the independently verified hidden layer.
            offset = None
        elif all(word.y1 * 200 / 72 <= raster.y0 for word in words):
            offset = len(text)
        elif all(word.y0 * 200 / 72 >= raster.y1 for word in words):
            offset = 0
        elif (len(images) == 1 and all(clip.contains(word) for word in words)
              and max(word.y1 for word in words) <= clip.y0 + clip.height / 3):
            placement = pymupdf.Matrix(image["transform"]) * page.rotation_matrix
            cut = int(max(word.y1 for word in words) * 200 / 72) + 2 - raster.y0
            paint = [kind for kind, _ in trace]
            if (placement.b or placement.c or min(placement.a, placement.d) <= 0
                    or not paint or paint[0] != "fill-image" or "fill-text" not in paint
                    or page.get_drawings() or (reading is not None and
                        (len(reading["regions"]) != 1 or reading["regions"][0]["crop"][1] < cut))):
                raise ValueError
            offset = len(text)
        else:
            # A heading and footer may bracket the scan. Only split the
            # original at a verified block boundary in the original order.
            if blocks is None:
                blocks = page.get_text("blocks", flags=pymupdf.TEXTFLAGS_TEXT)
                if "".join(b[4] for b in blocks) != text:
                    raise ValueError
            offset = 0
            below = False
            for block in blocks:
                bounds = pymupdf.Rect(block[:4]) * page.rotation_matrix
                if bounds.y1 * 200 / 72 <= raster.y0 and not below:
                    offset += len(block[4])
                elif bounds.y0 * 200 / 72 >= raster.y1:
                    below = True
                else:
                    raise ValueError
        regions.append((raster, offset))
    regions.sort(key=lambda entry: (entry[0].y0, entry[0].x0))
    return [(list(box), offset) for box, offset in regions]


def merge_regions(ordinary, plan, readings):
    """Preserve the native text verbatim and bind codepoint offsets to each OCR region."""
    if len(plan) != len(readings):
        raise ValueError
    pieces, regions = [], []
    offset = cursor = 0
    for (box, position), region in zip(plan, readings, strict=True):
        if box != region["box"] or not cursor <= position <= len(ordinary):
            raise ValueError
        if cursor < position:
            pieces.append(ordinary[cursor:position])
            offset += position - cursor + 1
            cursor = position
        text = region["text"]
        regions.append({"box": box, "crop": region["crop"], "start": offset, "end": offset + len(text)})
        pieces.append(text)
        offset += len(text) + 1
    if cursor < len(ordinary):
        pieces.append(ordinary[cursor:])
    return "\n".join(pieces), regions
