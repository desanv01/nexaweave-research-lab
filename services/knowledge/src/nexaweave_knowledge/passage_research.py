"""Score only the current owner's admitted excerpts. No shared index or graph fallback."""
from collections import Counter
from dataclasses import replace
import hashlib
import math
import re
import unicodedata

from .research_contracts import Citation, PassageHit, PassageScan, PassageSearchResult


def _tokens(text):
    # Normalize only for ranking. Emit code points and adjacent pairs for Han
    # text without spaces, keeping the original excerpt and offsets intact.
    text = unicodedata.normalize("NFKC", text).casefold()
    for word in re.findall(r"[\u3400-\u9fff]+|[^\W_\u3400-\u9fff]+", text):
        if "\u3400" <= word[0] <= "\u9fff":
            yield from word
            yield from (word[i:i+2] for i in range(len(word)-1))
        else:
            yield word


def lexical_scores(query, excerpts, check):
    """Okapi BM25 (k1=1.2, b=0.75). Keep only query-term counts in memory."""
    terms = set(_tokens(query))
    frequency, rows = Counter(), []
    for excerpt in excerpts:
        check()
        counts, length = Counter(), 0
        for length, token in enumerate(_tokens(excerpt), 1):
            if token in terms:
                counts[token] += 1
        frequency.update(counts.keys())
        rows.append((length, counts))
    mean = sum(length for length, _ in rows) / len(rows) or 1
    weights = {term: math.log1p((len(rows) - df + 0.5) / (df + 0.5))
               for term, df in frequency.items()}
    return [sum(weights[term] * 2.2 * tf / (tf + 1.2 * (0.25 + 0.75 * length / mean))
                for term, tf in counts.items()) for length, counts in rows]


def _coverage(source, passages):
    cursor = covered = missing = 0
    for p in sorted(passages, key=lambda item: item.start):
        if not 0 <= p.start < p.end <= len(source.text):
            raise ValueError("invalid retained interval")
        if p.start > cursor:
            missing += sum(not char.isspace() for char in source.text[cursor:p.start])
        covered += max(0, p.end - max(p.start, cursor))
        cursor = max(cursor, p.end)
    missing += sum(not char.isspace() for char in source.text[cursor:])
    return covered, missing


def _candidates(request, scope, records, check):
    candidates, scans, seen = [], [], set()
    for declared, source in zip(request.sources, records, strict=True):
        check()
        raw = source.text.encode("utf-8")
        if (source.project_id != scope.project_id or source.source_revision != declared.source_revision
                or len(raw) != source.byte_length or len(source.text) != source.codepoint_length
                or hashlib.sha256(raw).hexdigest() != source.text_sha256
                or source.text_sha256 != declared.source_sha256 or not 1 <= len(source.passages) <= 100):
            raise ValueError("source mismatch")
        by_id = {item.evidence_id: item for item in source.passages}
        if len(by_id) != len(source.passages) or not seen.isdisjoint(by_id):
            raise ValueError("ambiguous passage")
        seen.update(by_id)
        selected = (source.passages if declared.evidence_ids is None
                    else tuple(by_id[key] for key in declared.evidence_ids))
        covered, missing = _coverage(source, source.passages)
        if declared.evidence_ids is not None:
            if declared.intervals is not None:
                clipped = []
                for p, (start, end) in zip(selected, declared.intervals, strict=True):
                    if not p.start <= start < end <= p.end or p.excerpt != source.text[p.start:p.end]:
                        raise ValueError("outside retained passage")
                    text = p.excerpt[start-p.start:end-p.start]
                    clipped.append(replace(p, start=start, end=end, excerpt=text,
                                           excerpt_sha256=hashlib.sha256(text.encode()).hexdigest()))
                selected = tuple(clipped)
            covered, _ = _coverage(source, selected)
        scans.append(dict(source_revision=source.source_revision, source_sha256=source.text_sha256,
                          retained_passages=len(source.passages), admitted_passages=len(selected),
                          retained_codepoints=source.codepoint_length, admitted_codepoints=covered,
                          uncovered_codepoints=missing))
        for p in selected:
            check()
            if (p.project_id != scope.project_id or p.source_revision != source.source_revision
                    or p.excerpt != source.text[p.start:p.end]):
                raise ValueError("passage mismatch")
            candidates.append(Citation(evidence_id=p.evidence_id, project_id=p.project_id,
                source_revision=p.source_revision, source_name=source.name, source_sha256=source.text_sha256,
                source_byte_length=source.byte_length, source_codepoint_length=source.codepoint_length,
                source_recorded_at=source.recorded_at, start=p.start, end=p.end, declared_page=p.page,
                offset_unit="unicode_codepoint", excerpt=p.excerpt, excerpt_sha256=p.excerpt_sha256))
    return candidates, scans


def search_passages(request, scope, records, *, check, deadline, local_ranker=None, ranker_id=None):
    candidates, scans = _candidates(request, scope, records, check)
    excerpts = tuple(c.excerpt for c in candidates)
    check()
    if request.rank_basis == "local_embedding":
        # Only a trusted host can bind the model. No request-provided URLs,
        # implicit model download, lexical substitution or unselected context.
        if not callable(local_ranker) or type(ranker_id) is not str or not 1 <= len(ranker_id.strip()) <= 256:
            raise ValueError("local ranker unavailable")
        scores = local_ranker(request.text, excerpts, deadline=deadline)
        if len(scores) != len(excerpts) or any(type(s) not in (float, int) or not -1 <= s <= 1 for s in scores):
            raise ValueError("invalid cosine scores")
    else:
        ranker_id = "bm25-nfkc-v1"
        scores = lexical_scores(request.text, excerpts, check)
    check()
    # Stable sort breaks ties by declared source and passage order. Do not
    # pad lexical misses with unrelated excerpts. Cosine ranks every vector.
    ranked = sorted(((float(score), c) for score, c in zip(scores, candidates, strict=True)
                     if score > 0 or request.rank_basis == "local_embedding"), key=lambda row: -row[0])
    matched = Counter(c.source_revision for _, c in ranked)
    hits = tuple(PassageHit(rank=i, score=score, citation=c)
                 for i, (score, c) in enumerate(ranked[:request.top_k], 1))
    returned = Counter(hit.citation.source_revision for hit in hits)
    return PassageSearchResult(display_graph_id=request.display_graph_id, scope=scope,
        top_k=request.top_k, rank_basis=request.rank_basis, ranker_id=ranker_id,
        sources=tuple(PassageScan(**scan, matched_passages=matched[scan["source_revision"]],
                                  returned_passages=returned[scan["source_revision"]]) for scan in scans),
        hits=hits)
