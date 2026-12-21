"""Bounded geometry for text-layer PDF columns and table rows."""
from collections import Counter
from dataclasses import dataclass
from itertools import groupby
from math import isfinite
import re
from statistics import median

_MAX_WORDS = 4096
_MAX_ROWS = 256
_MIN_COLUMNS_GAP = 16
_NUMBER = re.compile(
    r"^(?P<loss>\()?[+\-−]?\s*(?:[$€£¥]|RM|MYR|USD|CNY)?\s*"
    r"[+\-−]?\d[\d.,:/-]*(?:\s*%)?(?(loss)\))$"
)


@dataclass(frozen=True)
class _TextFragment:
    left: float
    top: float
    right: float
    bottom: float
    text: str


def _fragments(words):
    for _, line in groupby(words, key=lambda word: (word[5], word[6])):
        groups = []
        right = None
        for word in sorted(line, key=lambda item: item[0]):
            if right is not None and word[0] - right < _MIN_COLUMNS_GAP:
                groups[-1].append(word)
                right = max(right, word[2])
            else:
                groups.append([word])
                right = word[2]
        for group in groups:
            yield _TextFragment(
                min(word[0] for word in group), min(word[1] for word in group),
                max(word[2] for word in group), max(word[3] for word in group),
                " ".join(word[4] for word in group),
            )


def _rows(fragments, tolerance):
    rows = []
    for fragment in sorted(fragments, key=lambda part: (part.top, part.left)):
        if not rows or fragment.top - rows[-1][0].top > tolerance:
            rows.append([fragment])
        else:
            rows[-1].append(fragment)
    return [sorted(row, key=lambda part: part.left) for row in rows]


def _aligned_region(rows, start, height):
    first = rows[start]
    if len(first) < 2 or any(b.left - a.right < _MIN_COLUMNS_GAP for a, b in zip(first, first[1:])):
        return start + 1
    stop = start + 1
    while stop < len(rows):
        row = rows[stop]
        if len(row) != len(first) or row[0].top - rows[stop - 1][0].top > 3 * height:
            break
        if any(abs(current.left - anchor.left) > height / 2 for current, anchor in zip(row, first)):
            break
        if any(b.left - a.right < _MIN_COLUMNS_GAP for a, b in zip(row, row[1:])):
            break
        stop += 1
    return stop if stop - start >= 3 else start + 1


def _grid_lines(page):
    """Gather only bounded straight lines from the installed page's vector paths."""
    paths = page.get_drawings()
    if len(paths) > 512 or sum(len(path["items"]) for path in paths) > 2048:
        return (), ()
    horizontal, vertical = [], []
    for path in paths:
        for item in path["items"]:
            if item[0] == "l":
                a, b = item[1:3]
                if abs(a.y - b.y) < 1:
                    horizontal.append((min(a.x, b.x), max(a.x, b.x), a.y))
                if abs(a.x - b.x) < 1:
                    vertical.append((min(a.y, b.y), max(a.y, b.y), a.x))
            elif item[0] == "re":
                rect = item[1]
                horizontal.extend((rect.x0, rect.x1, y) for y in (rect.y0, rect.y1))
                vertical.extend((rect.y0, rect.y1, x) for x in (rect.x0, rect.x1))
    return horizontal, vertical


def _numeric_table(region):
    # Repeated aligned numeric cells below a text header distinguish common
    # borderless tables from equally aligned columns of prose.
    return any(not _NUMBER.fullmatch(column[0].text) and
               all(_NUMBER.fullmatch(cell.text) for cell in column[1:]) for column in zip(*region))


def _ruled_table(region, lines):
    horizontal, vertical = lines
    left, right = region[0][0].left, max(part.right for row in region for part in row)
    top, bottom = min(part.top for part in region[0]), max(part.bottom for part in region[-1])
    # Require separators between successive text rows and a divider between
    # text columns. An underline or a page margin alone is not a grid.
    ruled_rows = sum(any(x0 <= left + 2 and x1 >= right - 2 and
                         max(part.bottom for part in first) - 1 <= y <= min(part.top for part in second) + 1
                         for x0, x1, y in horizontal) for first, second in zip(region, region[1:]))
    ruled_columns = all(
        any(y0 <= top + 2 and y1 >= bottom - 2
            and all(row[col].right - 1 <= x <= row[col + 1].left + 1 for row in region)
            for y0, y1, x in vertical)
        for col in range(len(region[0]) - 1))
    return ruled_rows == len(region) - 1 and ruled_columns


def layout_text(page, ordinary, max_bytes):
    """Keep the original extraction unless a bounded region can be reordered without text loss."""
    if len(ordinary.splitlines()) < 3 or page.rotation:
        return ordinary
    words = page.get_text("words")
    if (not 6 <= len(words) <= _MAX_WORDS or any(
            not all(map(isfinite, word[:4])) or word[0] >= word[2] or word[1] >= word[3]
            for word in words)):
        return ordinary
    fragments = list(_fragments(words))
    heights = [part.bottom - part.top for part in fragments]
    height = median(heights)
    if height <= 0:
        return ordinary
    rows = _rows(fragments, height / 4)
    if len(rows) > _MAX_ROWS:
        return ordinary
    output = []
    changed = False
    ruled = None
    start = 0
    while start < len(rows):
        stop = _aligned_region(rows, start, height)
        region = rows[start:stop]
        if len(region) == 1:
            output.extend(part.text for part in region[0])
        else:
            # A cell spanning the gap between two header positions, or rows
            # with overlapping baselines, cannot be attributed unambiguously.
            if any(max(row[i].right for row in region) >= min(row[i + 1].left for row in region)
                   for i in range(len(region[0]) - 1)):
                return ordinary
            if any(second[0].top - first[0].top < height / 2
                   for first, second in zip(region, region[1:])):
                return ordinary
            table = _numeric_table(region)
            if not table:
                if ruled is None:
                    ruled = _grid_lines(page)
                table = _ruled_table(region, ruled)
            if table:
                headers = [cell.text.casefold().strip() for cell in region[0]]
                if len(set(headers)) != len(headers) or not all(headers):
                    return ordinary
                output.extend("\t".join(part.text for part in row) for row in region)
            else:
                if any(_NUMBER.fullmatch(cell.text) for row in region for cell in row):
                    # An interrupted or ragged table is not a column of prose.
                    return ordinary
                output.extend(part.text for column in zip(*region) for part in column)
            changed = True
        start = stop
    if not changed:
        return ordinary
    candidate = "\n".join(output) + "\n"
    if (len(candidate.encode("utf-8")) > max_bytes or Counter(candidate.split()) != Counter(ordinary.split())
            or any((ord(c) < 32 and c not in "\t\n\r") or ord(c) == 127 for c in candidate)):
        return ordinary
    return candidate
