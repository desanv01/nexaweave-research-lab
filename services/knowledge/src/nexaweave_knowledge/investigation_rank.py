"""Rank only the caller's eligible snapshot. A match is never a claim verdict."""
from collections import defaultdict
from functools import lru_cache
import math
import re
import sys

from .passage_research import _tokens, lexical_scores


def _text(value, maximum=32768):
    return isinstance(value, str) and 0 < len(value) <= maximum and bool(value.strip())


def _unique(rows, field, check):
    # Identical repeats must not affect BM25 statistics, votes, or paths.
    # An ambiguous identifier cannot be resolved by input order.
    by_id = {}
    for row in rows:
        check()
        key = row.get(field)
        if not _text(key, 256) or by_id.setdefault(key, row) != row:
            raise ValueError("invalid or ambiguous investigation identity")
    return by_id


def _scores(values, count):
    if not isinstance(values, (list, tuple)) or len(values) != count:
        raise ValueError("invalid ranking response size")
    if any(type(x) not in (float, int) or not -math.inf < x < math.inf for x in values):
        raise ValueError("invalid ranking value")
    try:
        return [float(x) for x in values]
    except OverflowError:
        raise ValueError("invalid ranking value") from None


def _cosines(question, excerpts, embed, check):
    check()
    vectors = embed([question, *excerpts])
    check()
    if (not isinstance(vectors, (list, tuple)) or len(vectors) != len(excerpts) + 1
            or not isinstance(vectors[0], (list, tuple)) or not 1 <= len(vectors[0]) <= 8192):
        raise ValueError("invalid embedding response")

    def unit(row):
        check()
        values = _scores(row, len(vectors[0]))
        norm = math.hypot(*values)
        if not math.isfinite(norm) or norm < sys.float_info.min:
            raise ValueError("invalid embedding norm")
        return [value / norm for value in values]

    query = unit(vectors[0])
    return [max(-1.0, min(1.0, math.fsum(a * b for a, b in zip(query, unit(row), strict=True))))
            for row in vectors[1:]]


def _cited(edge):
    ids = edge.get("evidence_ids")
    return (isinstance(ids, (list, tuple)) and 1 <= len(ids) <= 100
            and all(_text(key, 256) for key in ids)
            and not edge.get("unavailable_evidence_ids")
            and ("episode_ids" not in edge or bool(edge["episode_ids"]))
            and _text(edge.get("fact")))


_QUESTION_WORDS = {
    "a", "an", "the", "to", "is", "was", "of", "for", "in", "on", "and", "at", "by",
    "who", "what", "which", "how", "does", "did", "when", "where",
    "yang", "di", "ke", "dan", "untuk", "siapa", "apa", "mana", "bagaimana",
    "的", "了", "是", "谁", "哪", "个", "在", "哪个", "什么", "如何",
}

# A small, explicit relation vocabulary for ordering candidates. Keep
# procurement separate from accountability even when all names coincide.
_RELATIONS = {
    token: family
    for family, words in {
        "employment": "employer employers employee employees employ employs employment employed "
                      "works work working bekerja majikan pekerja 雇主 就职 工作 任职",
        "capacity": "capacity capacities seats seat seating places quota kapasiti tempat 座位 容量",
        "budget": "budget budgets budgeted allocation peruntukan bajet 预算",
        "price": "price cost costs harga kos 价格 费用",
        "rural": "village villages rural desa kampung luarbandar 村庄 乡村",
        "oversight": "supervise supervises supervised supervision supervisor oversees oversight "
                     "reports reporting accountable menyelia diselia penyelia melapor pengawasan mengawasi penyeliaan "
                     "监督 监管 主管 汇报",
        "procurement": "buys purchases purchased procurement supplier supplies membeli pembelian "
                       "pembekal bekalan 采购 购买 供应",
        "assignment": "assign assigned assigns assignment manages responsible operates operator provider "
                      "commission commissions contractor publisher melantik menugaskan penyedia pengendali penerbit 承办 委托 "
                      "mengurus pengendali ditugaskan bertanggungjawab penyedia 负责 运营 指派",
    }.items()
    for token in words.split()
}


def _normalize_days(text):
    # Match common equivalent spellings while retaining the original citations.
    for suffix in "一二三四五六日":
        text = text.replace("星期" + suffix, "周" + suffix).replace("礼拜" + suffix, "周" + suffix)
    return text.replace("周天", "周日")


def _specific_terms(text):
    tokens = set(_tokens(_normalize_days(text)))
    # A shared single Han character is a poor vote in a phrase query.
    # Keep single characters available for one-character searches.
    if any(len(t) == 2 and "\u3400" <= t[0] <= "\u9fff" for t in tokens):
        tokens = {t for t in tokens if len(t) > 1 or not "\u3400" <= t <= "\u9fff"}
    return tokens


def _relationship_terms(text):
    return {_RELATIONS.get(term, term) for term in _specific_terms(text) if term not in _QUESTION_WORDS}


_QUANTITIES = {"capacity", "budget", "price"}
_MODIFIERS = {"a", "are", "do", "both", "their", "many", "much", "has", "have", "were",
              "current", "currently", "original", "previous", "earlier", "revised", "old",
              "latest", "new", "approved", "before", "after", "same", "shared", "common",
              "from", "with", "show", "me", "please", "berapa", "apakah", "多少",
              "available", "listed", "stated", "there", "now", "number", "total", "per", "each"}


def shared_predicate(name, question):
    """Group equivalent employee → employer labels, never the inverse or mixed predicates."""
    label = " ".join(re.findall(r"[^\W_]+", (name or "").casefold()))
    if label in {"works for", "works at", "employed by", "employed at", "employee of", "staff of",
                 "bekerja di", "bekerja untuk", "任职于", "受雇于"}:
        return "employment"
    if "employment" in _relationship_terms(question or ""):
        return None
    return label or None


def compatible_shared(left, right, question=None):
    family = shared_predicate(left, question)
    return family is not None and family == shared_predicate(right, question)


# Keep measurements local to one clause. A day, page number or a different
# site's value elsewhere in a long retained passage is not a measurement.
_NUMBER = r"(?<![\d.,+\-])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?!\d|[.,]\d)"
_SEATS = r"(?:\bseats?\b|\btempat\s+duduk\b|座位|席)"
_MONEY = r"(?:\b(?:usd|myr|rm|eur|gbp|cny|rmb)(?![a-z])|[$€£¥])"
_AMOUNT = re.compile(rf"({_MONEY})\s*({_NUMBER})")
_BOUND = re.compile(r"(?:[<>≤≥±~≈+\-–—−/]|(?:\b(?:to|until|from|through|hingga|sampai|minimum|maximum)"
                    r"|至|到))\s*$")
_CAPACITY_BOUND = re.compile(
    r"[<>≤≥±~≈]|\b(?:at most|less than|more than|fewer than|or more|or fewer|or less|minimum|maximum|"
    r"min|max|around|below|above|sehingga|sekurang-kurangnya|maksimum)\b|至少|至多|最多|以上|以下|超过"
    rf"|\d\s*(?:{_SEATS}\s*)?(?:[-–—−+/]|to|through|until|hingga|sampai|至|到)\s*\d"
    rf"|\d\s*\+\s*{_SEATS}")
_SCALE = re.compile(r"\b(?:hundreds?|thousands?|millions?|billions?|trillions?|ribu|juta|bilion)\b|万|亿")
_EDITION = {"current", "currently", "original", "previous", "earlier", "revised", "old",
            "latest", "new", "before", "after", "now"}
_FILLER = (_MODIFIERS - _EDITION) | {"edition", "version", "duduk", "amount", "value", "pada",
                                     "ialah", "berapa", "berapakah", "jumlah", "adalah"}
_CLAUSES = re.compile(r"[\n;。；!?]|[.,](?!\d)|，|\b(?:and|but|while|whereas|dan|tetapi)\b", re.I)
_UNCERTAIN = re.compile(r"\b(?:no|not|never|unknown|unconfirmed|unspecified|missing|unavailable|"
                        r"about|approximately|roughly|between|at least|up to|over|under|"
                        r"tiada|tidak|belum)\b|未知|尚未|不详|没有|约")
_DATED = re.compile(
    r"\b(effective|recorded|dated|issued|ingested|berkuat kuasa|direkodkan)\b"
    r"(?:\s+(?:date|on|as of|from|is|was|pada))?\s*[:=]?\s*"
    r"(\d{4}-\d{2}-\d{2}|\d{1,2}\s+[a-z]{3,9}\b|[a-z]{3,9}\s+\d{1,2}\b)")


def _quantity_labels(text):
    # Avoid accidental Han word pairs straddling question words or units.
    clean = re.sub(r"是多少|多少|什么|请问|的|是|个|有|[吗呢]", " ", text.casefold())
    clean = re.sub(r"(座位|容量|预算|价格|费用|席)", r" \1 ", clean)
    clean = re.sub(r"\b(?:revised|revision|correction)\b", "corrected", clean)
    labels = _relationship_terms(clean) - _FILLER - _QUANTITIES
    # Keep the roles bound to their own dates, even when the same clause
    # also supplies another clock. Never infer either from ingestion time.
    labels.update((role, " ".join(date.split())) for role, date in _DATED.findall(clean))
    return labels


def _capacity_bound(text):
    # A calendar date is separate from the count and may contain hyphens.
    return _CAPACITY_BOUND.search(re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " ", text))


def _measurements(text, kind, *, seats=False, table=False):
    if _UNCERTAIN.search(text):
        return set()
    if kind == "capacity":
        if _capacity_bound(text):
            return set()
        values = {m[1] for m in re.finditer(rf"({_NUMBER})\s*(?:个\s*)?{_SEATS}", text)}
        values.update(m[1] for m in re.finditer(
            rf"{_SEATS}\s*(?:is|are|was|were|:|=|\|)?\s*({_NUMBER})(?=\s*$)", text))
        if not seats:
            values.update(m[1] for m in re.finditer(
                rf"(?:\bcapacity\b|\bkapasiti\b|容量)\s*(?:is|was|of|:|=|为)?\s*({_NUMBER})\s*$", text))
            if table and "|" in text:
                # Infer a missing column heading only for a single numeric
                # cell after row labels. Never pick the last of several values.
                prefix, separator, cell = text.strip().strip("|").rpartition("|")
                if (separator and not re.search(r"\d", prefix)
                        and not _relationship_terms(prefix) & {"price", "budget"}
                        and re.fullmatch(_NUMBER, cell.strip())):
                    values.add(cell.strip())
        return {("seat", n.replace(",", "")) for n in values}
    # Accept only one unscaled monetary value. Do not silently discard a
    # multiplier, range endpoint, percentage or rate following the number.
    amount = _AMOUNT.search(text)
    if not amount:
        return set()
    prefix, suffix = text[:amount.start()], text[amount.end():].strip(" .?!。？！")
    if (_BOUND.search(prefix) or _SCALE.search(prefix)
            or (suffix and not _DATED.fullmatch(suffix))):
        return set()
    return {(amount[1], amount[2].replace(",", ""))}


def _quantity_screen(question, kind):
    seats = bool(re.search(_SEATS, question, re.I))
    labels = _quantity_labels(question)
    normalized = question.casefold().strip(" ?？.")
    requested = _measurements(normalized, kind, seats=seats)
    # A requested amount we cannot parse must not become an open-ended query.
    unsupported = (_capacity_bound(normalized) if kind == "capacity" else
                   not requested and re.search(rf"{_MONEY}\s*[+\-−]?\d", normalized))

    @lru_cache(maxsize=128)
    def values(text, *, table=False):
        if unsupported:
            return frozenset()
        result = set()
        for clause in _CLAUSES.split(text.casefold()):
            if not clause.strip():
                continue
            row = table and kind == "capacity" and labels and "|" in clause
            if not row and kind not in _relationship_terms(clause):
                continue
            if not labels <= _quantity_labels(clause):
                continue
            numbers = _measurements(clause, kind, seats=seats, table=row)
            if len(numbers) == 1 and (not requested or numbers == requested):
                result.update(numbers)
        return frozenset(result)
    return values


def relevance(question):
    """A retrieval score alone (especially an embedding) cannot establish support."""
    original = _relationship_terms(question)
    terms = original - _MODIFIERS
    required = terms & _QUANTITIES
    anchors = terms - required
    screens = [_quantity_screen(question, kind) for kind in required]
    exact = (any(t.isdecimal() for t in terms) or terms & {"effective", "recorded", "edition", "corrected"}
             or original & _EDITION)
    labels = _quantity_labels(question) if exact else None

    def matches(text, *, table=False):
        if screens:
            return all(screen(text, table=table) for screen in screens)
        if not anchors:
            return False
        # Exact identifiers, dates and editions must stay in one clause even
        # for a unit outside the small explicit measurement vocabulary.
        if exact:
            return bool(labels) and any(labels <= _quantity_labels(c) for c in _CLAUSES.split(text))
        actual = _relationship_terms(text)
        return len(anchors & actual) >= min(len(anchors), 2)
    return matches


def cited_relevance(question):
    """Require the same amount on a graph claim and at least one linked original."""
    screens = [_quantity_screen(question, kind) for kind in _relationship_terms(question) & _QUANTITIES]
    matches = relevance(question)

    def paired(fact, excerpt):
        if screens:
            return all(screen(fact) & screen(excerpt, table=True) for screen in screens)
        return matches(fact) and matches(excerpt)
    return paired


def prefer_values(question, candidates):
    """When a numeric row matches, a heading alone cannot displace it."""
    if _relationship_terms(question) & _QUANTITIES:
        numeric = {key: row for key, row in candidates.items()
                   if any(term.isdecimal() for term in _tokens(row["excerpt"]))}
        if numeric:
            return numeric
    return candidates


def _overlap(terms, edge):
    predicate = terms & _relationship_terms(edge.get("name") or "")
    fact = terms & _relationship_terms(edge["fact"])
    return len(fact - predicate) + 3 * len(predicate)


def _graph_scores(question, passages, edges, check):
    terms = _relationship_terms(question)
    best = {}
    for edge in _unique(edges, "provider_id", check).values():
        check()
        if not _cited(edge) or not set(edge["evidence_ids"]).issubset(passages):
            continue
        relevance = _overlap(terms, edge)
        if relevance:
            # Each passage gets one graph vote, even for parallel relations.
            for key in edge["evidence_ids"]:
                best[key] = max(best.get(key, 0.0), float(relevance))
    return best


def _ordered(scores):
    return sorted(scores, key=lambda key: (-scores[key], key))


def _page_votes(question, passages):
    """An explicit page is a hint within the already authorized snapshot.

    Short OCR rows often lack the column heading. Do not concatenate a
    neighbouring heading (possibly excluded), or replace the cited text.
    """
    locator = re.compile(
        r"\b(?:page|halaman)\s+([1-9][0-9]{0,5})\b|第\s*([1-9][0-9]{0,5})\s*页",
        flags=re.IGNORECASE)
    pages = {int(n) for pair in locator.findall(question) for n in pair if n}
    if not pages:
        return {}
    terms = _specific_terms(locator.sub(" ", question)) - _QUESTION_WORDS
    terms = {t for t in terms if not t.isdecimal()}
    return {key: 0.5 for key, row in passages.items()
            if row.get("declared_page") in pages and
            not terms.isdisjoint(_tokens(_normalize_days(row["excerpt"])))}


def _defer_repeated_logs(question, passages, ranks, scores, check):
    """Diversify semantic-only searches without dropping individual occurrences."""
    if ranks["lexical"] or ranks["graph"] or any(c.isdecimal() for c in question):
        return
    seen = set()
    for key in ranks["embedding"]:
        check()
        lines = passages[key]["excerpt"].strip().splitlines()
        if len(lines) < 3:
            continue
        # Only the leading row counter may vary. Preserve amounts, dates,
        # statuses and every other character of the message itself.
        first = re.fullmatch(r"([^\W\d_]{1,24}\s+)?\d{1,12}([.:)]\s+.+)", lines[0])
        if not first:
            continue
        prefix, body = first[1] or "", first[2]
        counters = [line[len(prefix):-len(body)] for line in lines
                    if line.startswith(prefix) and line.endswith(body)]
        if (len(set(counters)) != len(lines) or
                not all(len(value) <= 12 and value.isdecimal() for value in counters)):
            continue
        template = (prefix, body)
        if template in seen:
            scores[key] /= len(scores) + 1
        seen.add(template)


def _rankings(question, passages, edges, methods, limit, check, embed, rerank):
    check()
    if (not _text(question, 2000) or type(limit) is not int or not 1 <= limit <= 1000
            or len(passages) > 1000 or len(edges) > 2500):
        raise ValueError("invalid investigation bounds")
    fused = "hybrid" in methods or "reranked" in methods
    components = ("lexical", "embedding", "graph") if fused else methods
    if "embedding" in components and not callable(embed):
        raise ValueError("embedding unavailable")
    if "reranked" in methods and not callable(rerank):
        raise ValueError("reranking unavailable")
    by_id = _unique(passages, "evidence_id", check)
    ids = sorted(by_id)
    if not ids:
        return {method: [] for method in methods}
    excerpts = [by_id[key].get("excerpt") for key in ids]
    if not all(_text(text) for text in excerpts):
        raise ValueError("invalid investigation excerpt")

    scores = {}
    if "lexical" in components:
        values = lexical_scores(_normalize_days(question), [_normalize_days(t) for t in excerpts], check)
        terms = _specific_terms(question)
        scores["lexical"] = {
            key: value for key, value, content in zip(ids, values, excerpts, strict=True)
            if value > 0 and not terms.isdisjoint(_tokens(_normalize_days(content)))
        }
    if "graph" in components:
        scores["graph"] = _graph_scores(question, by_id, edges, check)
    if "embedding" in components:
        values = _cosines(question, excerpts, embed, check)
        scores["embedding"] = dict(zip(ids, values, strict=True))

    ranks = {name: {key: i for i, key in enumerate(_ordered(values), 1)}
             for name, values in scores.items()}
    if fused:
        # Use the full eligible lists. Never feed a fused result back into RRF.
        # Short lists need head separation. Missing lexical / graph votes
        # must not overwhelm a strong semantic match without those terms.
        weights = {"embedding": 2, "lexical": 1, "graph": 0.5}
        page_votes = _page_votes(question, by_id)
        scores["hybrid"] = {
            key: math.fsum(weights[name] / (3 + ranks[name][key])
                           for name in components if key in ranks[name]) + page_votes.get(key, 0.0)
            for key in ids
        }
        _defer_repeated_logs(question, by_id, ranks, scores["hybrid"], check)
        order = _ordered(scores["hybrid"])
        ranks["hybrid"] = {key: i for i, key in enumerate(order, 1)}
        if "reranked" in methods:
            check()
            result = rerank(question, [by_id[key]["excerpt"] for key in order])
            check()
            scores["reranked"] = dict(zip(order, _scores(result, len(order)), strict=True))
            ranks["reranked"] = {key: i for i, key in enumerate(_ordered(scores["reranked"]), 1)}

    results = {}
    for method in methods:
        details = {"hybrid": components, "reranked": tuple(scores)}.get(method, (method,))
        results[method] = [
            dict(evidence_id=key, rank=i, score=scores[method][key],
                 ranks={name: ranks[name][key] for name in details if key in ranks[name]},
                 scores={name: scores[name][key] for name in details if key in scores[name]})
            for key, i in list(ranks[method].items())[:limit]
        ]
    check()
    return results


def compare(question, passages, edges, *, limit, check, embed, rerank=None):
    """Compare the same complete lists with one embedding batch and optional reranking."""
    methods = ("lexical", "embedding", "graph", "hybrid")
    if rerank is not None:
        methods += ("reranked",)
    return _rankings(question, passages, edges, methods, limit, check, embed, rerank)


def rank(question, passages, edges, *, method, limit, check, embed=None, rerank=None):
    """Return the selected ranking without invoking unrelated providers."""
    if method not in ("lexical", "embedding", "graph", "hybrid", "reranked"):
        raise ValueError("unknown investigation method")
    return _rankings(question, passages, edges, (method,), limit, check, embed, rerank)[method]


def paths(question, edges, source_node_id, target_node_id, *, check):
    """Keep A → B → C distinct from A → B ← C. Never reverse a stored claim."""
    check()
    if (not _text(question, 2000) or not _text(source_node_id, 256)
            or not _text(target_node_id, 256) or source_node_id == target_node_id):
        raise ValueError("invalid path request")
    if len(edges) > 500:
        return dict(status="incomplete_scan", paths=[])
    terms = _relationship_terms(question)
    first, second = defaultdict(list), defaultdict(list)
    shared_left, shared_right = defaultdict(list), defaultdict(list)
    common = bool(terms & {"common", "same", "share", "shared", "both", "employment",
                           "connect", "connects", "connected", "connection", "related",
                           "sama", "bersama", "共同", "同一"})
    endpoints = (source_node_id, target_node_id)
    for key, edge in _unique(edges, "provider_id", check).items():
        check()
        start, end = edge.get("source_node_id"), edge.get("target_node_id")
        if start == source_node_id and end not in endpoints:
            index, middle = first, end
        elif end == target_node_id and start not in endpoints:
            index, middle = second, start
        elif common and start == target_node_id and end not in endpoints:
            index, middle = shared_right, end
        else:
            continue
        if not _text(middle, 256):
            continue
        scope = edge.get("scope") or {}
        bridge = (middle, edge.get("display_graph_id"), edge.get("group_id"),
                  scope.get("group_id"), edge.get("claim_class"), edge.get("layer"))
        if index is not shared_right:
            index.setdefault(bridge, [])
        if _cited(edge):
            score = _overlap(terms, edge)
            quantities = terms & _QUANTITIES
            if quantities and quantities.isdisjoint(
                    _relationship_terms(edge["fact"] + " " + (edge.get("name") or ""))):
                score = 0
            if index is first and "assignment" in terms:
                first_kind = _relationship_terms(edge.get("name") or "")
                if "procurement" in first_kind and "assignment" not in first_kind:
                    score = 0
            if index is second:
                families = {"oversight", "procurement"}
                wanted = terms & families
                actual = _relationship_terms(edge.get("name") or "") & families
                if wanted and actual and wanted.isdisjoint(actual):
                    score = 0
            if index is not shared_right:
                index[bridge].append((score, key))
            if common and index is not second:
                # A common neighbour requires two comparable predicates.
                # Endpoint names alone cannot turn an unrelated link into employment.
                family = shared_predicate(edge.get("name"), question)
                if not family:
                    continue
                side = shared_left if index is first else shared_right
                side[(bridge, family)].append((score, key))

    bridges = first.keys() & second.keys()
    choices = []
    # A fourth edge on either side cannot beat all three better substitutions
    # on that side. Keep parallel links without a quadratic Cartesian product.
    def best(rows):
        return sorted(rows, key=lambda row: (-row[0], row[1]))[:3]

    for pair in shared_left.keys() & shared_right.keys():
        check()
        for left, left_id in best(shared_left[pair]):
            for right, right_id in best(shared_right[pair]):
                if min(left, right) and left_id != right_id:
                    choices.append(dict(middle=pair[0][0], edge_ids=[left_id, right_id],
                                        score=min(left, right) + (left + right) / (6 * len(terms) + 1),
                                        reason="shared_neighbor"))
    for bridge in bridges:
        check()
        for left, left_id in best(first[bridge]):
            for right, right_id in best(second[bridge]):
                weak, total = min(left, right), left + right
                # Preserve weakest-hop priority even with a very long question.
                score = weak + total / (6 * len(terms) + 1)
                reason = ("both_hops_match" if weak else
                          "single_hop_match" if total else "no_question_match")
                choices.append(dict(middle=bridge[0], edge_ids=[left_id, right_id],
                                    score=score, reason=reason))
    check()
    choices.sort(key=lambda row: (-row["score"], row["edge_ids"]))
    if not choices:
        status = "evidence_unavailable" if bridges else "no_route"
    elif choices[0]["reason"] not in ("both_hops_match", "shared_neighbor"):
        status = "insufficient_evidence"
    else:
        status = "alternatives" if len(choices) > 1 else "candidate"
    return dict(status=status, paths=choices[:3])
