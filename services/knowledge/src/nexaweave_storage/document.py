"""Protected document decoding and stable passage locations."""
import hashlib
import json
from dataclasses import asdict
from uuid import uuid5

from .validation import uuid_value

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MEDIA = {"text/markdown", "text/plain", DOCX}
TEXT_LIMIT = 1024 * 1024


def decode_document(media, content):
    if type(media) is not str or media not in MEDIA:
        raise ValueError
    if type(content) is not bytes or not 0 < len(content) <= TEXT_LIMIT * (2 if media == DOCX else 1):
        raise ValueError
    blocks = None
    if media == DOCX:
        from .document_docx import extract_docx
        extracted = extract_docx(content, max_file_bytes=2 * TEXT_LIMIT, max_text_chars=TEXT_LIMIT)
        text = extracted.text
        blocks = [dict(asdict(item), ordinal=i, empty=item.start == item.end)
                  for i, item in enumerate(extracted.blocks)]
    else:
        text = content.decode("utf-8-sig")
    if (not text.strip() or len(text.encode()) > TEXT_LIMIT
            or any((ord(c) < 32 and c not in "\t\n\r") or ord(c) == 127 for c in text)):
        raise ValueError
    return text, media, blocks


def binding_digest(project_id, revision, name, text_sha, passages, media, original_sha, location):
    encoded = json.dumps({
        "project": str(project_id), "revision": str(revision), "name": name,
        "text_sha256": text_sha, "media": media, "original_sha256": original_sha,
        "passages": [[str(p.evidence_id), p.start, p.end, p.page, p.excerpt_sha256] for p in passages],
        "location": location,
    }, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def declarations(revision, text, blocks, *, group_blocks=False, legacy_cuts=False):
    namespace = uuid_value(revision)
    result = []
    if blocks is None:
        start = size = line = space = 0
        for end, char in enumerate(text):
            width = len(char.encode())
            if size + width > 32768:
                # Keep a complete row where possible. Bound the backtrack so
                # even all four-byte input stays within the passage limit.
                cut = end
                if group_blocks and not legacy_cuts:
                    if start < line and end - line <= 1024:
                        cut = line
                    elif start < space and end - space <= 128:
                        cut = space
                identity = f"retained-text-v1:{len(result)}:{start}:{cut}"
                result.append({"evidence_id": str(uuid5(namespace, identity)), "start": start, "end": cut})
                start, size = cut, len(text[cut:end].encode())
            size += width
            if char == "\n":
                line = end + 1
            if char.isspace():
                space = end + 1
        if start < len(text):
            identity = f"retained-text-v1:{len(result)}:{start}:{len(text)}"
            result.append({"evidence_id": str(uuid5(namespace, identity)), "start": start, "end": len(text)})
    else:
        if type(blocks) is not list or len(blocks) > 5000:
            raise ValueError
        previous = 0
        nonempty = []
        fields = {"kind", "start", "end", "table", "row", "cell", "grid_span", "vertical_merge", "ordinal", "empty"}
        for ordinal, block in enumerate(blocks):
            if (type(block) is not dict or set(block) != fields or type(block["ordinal"]) is not int
                    or block["ordinal"] != ordinal or type(block["start"]) is not int
                    or type(block["end"]) is not int or not previous <= block["start"] <= block["end"] <= len(text)
                    or type(block["empty"]) is not bool or block["empty"] != (block["start"] == block["end"])
                    or block["kind"] not in {"paragraph", "table_cell"}
                    or type(block["grid_span"]) is not int or not 1 <= block["grid_span"] <= 9999
                    or block["vertical_merge"] not in {None, "restart", "continue"}
                    or any(block[key] is not None and (type(block[key]) is not int or block[key] < 0)
                           for key in ("table", "row", "cell"))):
                raise ValueError
            previous = block["end"]
            if not block["empty"]:
                nonempty.append(block)
        # Keep all previously admitted block identities. For longer maps,
        # group whole blocks on codepoint boundaries so a receipt without
        # text derives the same ranges. 8192 points fit even at 4 bytes each.
        if len(nonempty) > 100 and not group_blocks:
            raise ValueError
        i = 0
        while i < len(nonempty):
            first = nonempty[i]
            j = i + 1
            if len(nonempty) > 100:
                while j < len(nonempty) and nonempty[j]["end"] - first["start"] <= 8192:
                    j += 1
            last = nonempty[j - 1]
            if i + 1 == j:
                prefix, location = "docx-main-body-v1:", first
            else:
                prefix = "docx-main-body-group-v1:"
                location = blocks[first["ordinal"]:last["ordinal"] + 1]
            identity = prefix + json.dumps(location, ensure_ascii=False, sort_keys=True,
                                           allow_nan=False, separators=(",", ":"))
            result.append({"evidence_id": str(uuid5(namespace, identity)),
                           "start": first["start"], "end": last["end"]})
            i = j
    if not 1 <= len(result) <= 100 or any(len(text[p["start"]:p["end"]].encode()) > 32768 for p in result):
        raise ValueError
    return result
