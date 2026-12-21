"""Physical page inventory, mixed OCR reconciliation and layout regressions."""
import base64
from copy import deepcopy
import hashlib
from types import SimpleNamespace
from uuid import uuid4

import pymupdf
import pytest

from nexaweave_knowledge.source_library import SourceError, SourceLibrary
from nexaweave_storage.pdf import PdfError, PdfNeedsOCR, extract_pdf


def _bundle(*, overlap=False, footer=False):
    with pymupdf.open() as doc:
        doc.new_page().insert_text((20, 40), "First notice")
        image = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 600, 300), False)
        image.clear_with(255)
        image.set_rect(pymupdf.IRect(30, 40, 570, 130), (0,))
        scan = doc.new_page(width=216, height=108)
        scan.insert_image(scan.rect, pixmap=image)
        scan.set_rotation(90)
        doc.new_page()
        mixed = doc.new_page(width=216, height=216)
        mixed.insert_text((20, 100 if overlap else 35), "Native heading")
        if footer:
            mixed.insert_text((20, 205), "Native footer")
        mixed.insert_image(pymupdf.Rect(0, 72, 216, 180), pixmap=image)
        return doc.tobytes(deflate=True)


def _batch(binary):
    def reading(page, box, text):
        return {"page": page, "page_count": 4, "language": "chi_sim",
                "input_sha256": hashlib.sha256(binary).hexdigest(),
                "regions": [{"text": text, "box": box, "crop": [1, 1, 200, 200]}]}
    return {"schema_version": 2, "readings": [
        reading(2, [0, 0, 300, 600], "雪猫\n"), reading(4, [0, 200, 600, 500], "猫雪\n")]}


def test_page_inventory_uses_complete_reconciled_readings():
    binary = _bundle()
    with pytest.raises(PdfError):
        extract_pdf(binary)
    with pytest.raises(PdfNeedsOCR) as error:
        extract_pdf(binary, ordered=True)
    assert error.value.targets == [2, 4] and error.value.page_count == 4
    batch = _batch(binary)
    result = extract_pdf(binary, ordered=True, ocr=batch, language="chi_sim")
    expected = ["First notice\n", "雪猫\n", "", "Native heading\n\n猫雪\n"]
    assert result.text == "\n\n".join(expected)
    assert result.empty_page_count == 1
    details = result.analysis["page_analysis"]
    assert [i["kind"] for i in details] == ["text", "image_only", "blank", "mixed"]
    assert details[1]["rotation"] == 90
    assert result.analysis["ocr_profile"]["language"] == "chi_sim"
    revision = str(uuid4())
    declarations = result.declarations(revision)
    assert [d["page"] for d in declarations] == [1, 2, 4]
    for page, text, item in zip(result.pages, expected, details, strict=True):
        assert result.text[page["start"]:page["end"]] == text
        assert page["excerpt_sha256"] == hashlib.sha256(text.encode()).hexdigest()
        for region in item["regions"]:
            assert text[region["start"]:region["end"]] == ("雪猫\n" if page["page"] == 2 else "猫雪\n")
    assert extract_pdf(binary, ordered=True, ocr=batch, language="chi_sim").declarations(revision) == declarations


def test_ocr_inserted_at_verified_block_boundary_between_heading_and_footer():
    binary = _bundle(footer=True)
    result = extract_pdf(binary, ordered=True, ocr=_batch(binary), language="chi_sim")
    page = result.pages[-1]
    assert result.text[page["start"]:page["end"]] == "Native heading\n\n猫雪\n\nNative footer\n"


@pytest.mark.parametrize("mutate", [
    lambda r: r.pop(), lambda r: r.reverse(), lambda r: r.append(deepcopy(r[-1])),
    lambda r: r[0].update(page=True), lambda r: r[0].update(page_count=5),
    lambda r: r[0].update(language="msa"), lambda r: r[0].update(input_sha256="0" * 64),
    lambda r: r[1]["regions"][0].update(text=" "), lambda r: r[1]["regions"][0].update(text="a" * 32768),
    lambda r: r[0]["regions"][0].update(box=[0, 0, 300, 599]),
    lambda r: r[1]["regions"][0].update(crop=[0, 0, 300, 301]),
    lambda r: r[1]["regions"].append(deepcopy(r[1]["regions"][0])),
])
def test_unmatched_or_unusable_readings_never_yield_partial_text(mutate):
    binary = _bundle()
    batch = _batch(binary)
    mutate(batch["readings"])
    with pytest.raises(PdfError):
        extract_pdf(binary, ordered=True, ocr=batch, language="chi_sim")


def test_overlapping_layers_and_incomplete_probe_fail_before_storage(monkeypatch):
    with pytest.raises(PdfError) as error:
        extract_pdf(_bundle(overlap=True), ordered=True)
    assert not isinstance(error.value, PdfNeedsOCR)
    binary = _bundle()
    payload = {"schema_version": 2, "format": "pdf", "source_name": "notice.pdf",
               "source_revision": str(uuid4()), "ocr_language": "chi_sim",
               "input_sha256": hashlib.sha256(binary).hexdigest(),
               "content": base64.b64encode(binary).decode()}
    service = SourceLibrary(SimpleNamespace(connect=None))
    monkeypatch.setattr(service, "authorize", lambda: SimpleNamespace(project_id=uuid4()))
    monkeypatch.setattr("nexaweave_knowledge.source_library.SourceStore", lambda _: object())
    probe = service.execute("retain_pdf_binary_probe", payload)
    assert probe["targets"] == [2, 4] and probe["kind"] == "ocr_required"
    with pytest.raises(SourceError, match="invalid_request"):
        service.execute("retain_pdf_binary", payload)
    batch = _batch(binary)
    batch["readings"].pop()
    with pytest.raises(SourceError, match="invalid_request"):
        service.execute("retain_pdf_binary_ocr", {"upload": payload, "ocr": batch})


def test_currency_rows_keep_header_associations_and_ambiguous_columns_preserve_raw_text():
    with pymupdf.open() as doc:
        for headers in (("Branch", "Change"), ("Change", "Change")):
            page = doc.new_page()
            cells = [headers, ("North", "RM 40"), ("East", "(RM 40)"), ("West", "-RM 30")]
            for col in [1, 0]:
                for row, pair in enumerate(cells):
                    page.insert_text(((36, 216)[col], 54 + 26 * row), pair[col])
        raw = page.get_text()
        binary = doc.tobytes()
    result = extract_pdf(binary, ordered=True)
    assert [result.text[p["start"]:p["end"]] for p in result.pages] == [
        "Branch\tChange\nNorth\tRM 40\nEast\t(RM 40)\nWest\t-RM 30\n", raw]
    assert [page["layout"] for page in result.analysis["page_analysis"]] == ["ordered", "ordinary"]


@pytest.mark.parametrize("hidden", [["Open 15"], ["Open 51"], ["Open 15", "Open 15"]])
def test_only_one_matching_hidden_layer_can_be_reconciled(hidden):
    with pymupdf.open() as doc:
        page = doc.new_page(width=216, height=108)
        with pymupdf.open() as original:
            source = original.new_page(width=216, height=108)
            source.insert_text((20, 50), "Open 15")
            page.insert_image(page.rect, pixmap=source.get_pixmap(dpi=200, colorspace=pymupdf.csGRAY))
        for line in hidden:
            page.insert_text((20, 50), line, render_mode=3)
        binary = doc.tobytes(deflate=True)
    batch = {"schema_version": 2, "readings": [
        {"language": "eng", "page": 1, "page_count": 1, "input_sha256": hashlib.sha256(binary).hexdigest(),
         "regions": [{"box": [0, 0, 600, 300], "crop": [0, 0, 600, 300], "text": "Open 15\n"}]}]}
    if hidden == ["Open 15"]:
        with pytest.raises(PdfNeedsOCR):
            extract_pdf(binary, ordered=True)
        result = extract_pdf(binary, ordered=True, ocr=batch)
        assert result.text == "Open 15\n"
        assert result.analysis["page_analysis"][0]["kind"] == "image_only"
    else:
        with pytest.raises(PdfError):
            extract_pdf(binary, ordered=True, ocr=batch)
