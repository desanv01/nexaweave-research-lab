"""Read-only adapters. Only the owning service can supply the original bytes."""
import hashlib
import re

from .investigation_report import _hash, _require, _uuid, history


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def anchor(document, target, scope, snapshot):
    body = document["markdown"]
    fingerprint = digest(body)
    identity = _hash(["review-v1", scope, target, fingerprint, snapshot])
    offset = 0
    for index, claim in enumerate(document["claims"]):
        text = claim["text"]
        start = claim.get("start")
        if start is None:
            start = body.index("- " + text, offset) + 2
        end = start + len(text)
        _require(text.strip() and start >= offset and text == body[start:end])
        claim.update(start=start, end=end, occurrence=index, text_sha256=digest(text))
        claim["id"] = _hash([identity, claim])
        offset = end
    _require(0 < len(document["claims"]) <= 1000)
    document.update(digest=fingerprint, target=target, target_key=identity, binding_sha256=snapshot,
                    offset_unit="unicode_codepoints")
    return document


def _spans(content, lookup, category):
    """Use adjacent markers only. Preserve exact offsets even for repeated prose."""
    section = "1"
    token = re.compile(r"\[\[(?:source|native):[^\]\n]+\]\]")
    for line in re.finditer(r"(?m)^[^\r\n]+", content):
        raw = line.group()
        if raw.startswith("#"):
            section = raw[:256]
        if not raw.strip(" \t#|:*-"):
            continue
        cursor, pending = 0, None
        # A citation after punctuation attaches to the preceding statement,
        # never to every other statement on the line.
        for marker in list(token.finditer(raw)) + [None]:
            chunk = raw[cursor:marker.start() if marker else None]
            for part in re.finditer(r".+?(?:[。！？；|]|[.!?;](?=\s|$)|$)", chunk):
                value = part.group().strip(" \t|")
                if not value.strip("#*- ."):
                    continue
                if pending:
                    yield pending
                pending = dict(text=value, section=section, refs=[], category=category,
                               start=line.start() + cursor + part.start() + part.group().index(value))
            if marker:
                ref = lookup(marker.group())
                if pending and ref and ref not in pending["refs"]:
                    pending["refs"].append(ref)
                cursor = marker.end()
        if pending:
            yield pending


def _native(target, facades, graph):
    from .connected_report_tools import RecordedNativeEvents, source_passages
    kind = target["kind"]
    key = "report_id" if kind == "report" else "turn_id"
    _require(set(target) == {"kind", key, "plan_sha256"})
    _uuid(target[key])
    args = {key: target[key], "plan_sha256": target["plan_sha256"], "schema_version": 1}
    facade = facades[int(kind == "followup")]
    read = facade.execute("read", graph, args)
    row = facade.host._row(args)
    if kind == "followup":
        parent = row.frozen["identity"]["binding"]["report"]
        row = facades[0].host._row(parent)
    context = row.frozen["context"]
    evidence = {}

    def lookup(token):
        if token not in evidence:
            params = dict(references=[token])
            if token.startswith("[[source:"):
                item, = source_passages(context, params)
                text, layer = item["excerpt"], "source"
            else:
                item, = RecordedNativeEvents(context).selected(params)
                text, layer = item["raw_json"], "simulation"
            evidence[token] = dict(item, id=token, label=token, text=text, kind=layer)
        return token

    claims = list(_spans(read["content"], lookup, "analysis"))
    return read["content"], claims, list(evidence.values()), _hash([context, target])


def _dossier(reader, graph, target):
    from .knowledge_evidence_client import validate_payload
    _require(set(target) == {"kind", "request", "records_sha256", "input_sha256"})
    validate_payload("dossier", target["request"], graph)
    data = reader.execute("dossier", graph, target["request"])
    _require(all(target[k] == data[k] for k in ("records_sha256", "input_sha256")))
    refs = [dict(item["citation"], id=item["key"], label=item["key"], kind="source",
                 text=item["citation"]["excerpt"]) for item in data["references"] if item["status"] == "resolved"]
    allowed = {r["id"] for r in refs}
    claims, lines = [], []
    for item in data["claims"]:
        lines.append(item["text"])
        claims.append(dict(text=item["text"], start=sum(len(line)+1 for line in lines[:-1]),
                           section=item["key"], category=item["claim_class"], record=item,
                           refs=[ref for ref in item["reference_keys"] if ref in allowed]))
    return "\n".join(lines), claims, refs, _hash([data["claims"], data["references"], data["markdown"]])


def external(settings, target, reader, facades, reopen):
    kind = target["kind"]
    ids = []
    if kind in ("report", "followup"):
        values = _native(target, facades, settings.display_graph_id)
    elif kind == "dossier":
        values = _dossier(reader, settings.display_graph_id, target)
    else:
        _require(kind == "investigation" and set(target) == {"kind", "operation_id", "investigation_id"})
        key = target["investigation_id"]
        ids.append(key)
        turn, = [t for t in history(settings, key, reopen) if t["operation_id"] == target["operation_id"]]
        data = reopen(key)
        refs = [dict(c, id=c["evidence_id"], label=c["evidence_id"], text=c["excerpt"], kind="source")
                for c in data["citations"] if c["evidence_id"] in turn["references"]]
        claims = []
        offset = 0
        for ref in turn["references"]:
            row, = [r for r in refs if r["id"] == ref]
            block = "[" + ref + "] " + row["text"]
            start = turn["answer"].index(block, offset) + len(ref) + 3
            offset = start + len(row["text"])
            for claim in _spans(row["text"], lambda _: None, "source"):
                claim.update(start=start + claim["start"], refs=[ref])
                claims.append(claim)
        if not turn["references"]:
            claims = list(_spans(turn["answer"], lambda _: None, "unknown"))
        values = turn["answer"], claims, refs, _hash([data, turn])
    body, claims, evidence, snapshot = values
    return dict(title=kind, markdown=body, claims=claims, evidence=evidence, tools=[], calculations=[],
                limitations=["legacy_scope"], parent_id=None, investigation_ids=ids), snapshot
