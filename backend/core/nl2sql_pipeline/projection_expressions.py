"""Projection-list boundary detection for schema-aware scalar expressions."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .scanner import mask_nl2sql_non_executable

_START = re.compile(r"\b(?:show|select|display|list|get)\b", re.IGNORECASE)
_STOP = re.compile(
    r"\b(?:from|where|whose|group(?:ed)?\s+by|order(?:ed)?\s+by|"
    r"sort(?:ed)?\s+by|limit|top\s+\d+|left\s+joined|right\s+joined|"
    r"inner\s+joined|joined\s+with|joined\s+on)\b",
    re.IGNORECASE,
)
_AGGREGATE = re.compile(
    r"(?:count|sum|avg|min|max)\s*\(.*\)(?:\s+as\s+[A-Za-z_][A-Za-z0-9_$]*)?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_SIMPLE_COLUMN = re.compile(
    r"(?:[A-Za-z_][A-Za-z0-9_$]*\.)?[A-Za-z_][A-Za-z0-9_$]*"
    r"(?:\s+as\s+[A-Za-z_][A-Za-z0-9_$]*)?\s*$",
    re.IGNORECASE,
)
_WILDCARD = re.compile(
    r"(?:all(?:\s+columns)?|\*|[A-Za-z_][A-Za-z0-9_$]*\.\*)\s*$",
    re.IGNORECASE,
)
_AGGREGATE_START = re.compile(r"(?<![\w$.])(?:count|sum|avg|min|max)\s*\(", re.IGNORECASE)
_COLUMN = r"[A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)*"
_SIMPLE_AGGREGATE = re.compile(
    rf"(?:count\s*\(\s*\*\s*\)|(?:count|sum|avg|min|max)\s*\(\s*{_COLUMN}\s*\))"
    rf"(?:\s+as\s+{_COLUMN})?",
    re.IGNORECASE,
)
_ORDER_DIRECTION = re.compile(r"\s+(?:asc(?:ending)?|desc(?:ending)?)\s*$", re.IGNORECASE)
_CLAUSE_BOUNDARY = re.compile(
    r"(?<![\w$.])(?:(?P<group_by>group(?:ed)?\s+by)|(?P<order_by>(?:order(?:ed)?|sort(?:ed)?)\s+by)|"
    r"(?:where|whose|having|limit|top\s+\d+|offset|fetch|union|intersect|except))(?![\w$.])",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class AggregateExpressionClauses:
    """Source spans of the terms in a structured SELECT, GROUP BY, and ORDER BY."""

    projection: tuple[tuple[int, int], ...]
    group_by: tuple[tuple[int, int], ...]
    order_by: tuple[tuple[int, int], ...]


def _top_level_ranges(
    text: str, start: int, end: int, *, keep_empty: bool = False,
) -> list[tuple[int, int]]:
    """Split a projection list on top-level comma and natural-language AND."""
    ranges: list[tuple[int, int]] = []
    depth = 0
    segment_start = start
    index = start
    while index < end:
        char = text[index]
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth < 0:
                return []
        if depth == 0 and char == ",":
            if keep_empty or segment_start < index:
                ranges.append((segment_start, index))
            segment_start = index + 1
            index += 1
            continue
        if depth == 0 and text[index:index + 3].casefold() == "and":
            before = text[index - 1] if index > start else " "
            after = text[index + 3] if index + 3 < end else " "
            if not (before.isalnum() or before in "_$.") and not (after.isalnum() or after in "_$"):
                if keep_empty or segment_start < index:
                    ranges.append((segment_start, index))
                segment_start = index + 3
                index += 3
                continue
        index += 1
    if depth != 0:
        return []
    if keep_empty or segment_start < end:
        ranges.append((segment_start, end))
    return ranges


def _projection_window(text: str, executable: str) -> tuple[int, int] | None:
    match = _START.search(executable)
    if match is None:
        return None
    start = match.end()
    distinct = re.match(r"\s*(?:distinct|unique)\b", executable[start:], re.IGNORECASE)
    if distinct is not None:
        start += distinct.end()
    depth = 0
    index = start
    while index < len(executable):
        char = executable[index]
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        if depth == 0:
            stop = _STOP.match(executable, index)
            if stop is not None:
                return start, index
        index += 1
    return start, len(executable)


def _has_expression_shape(segment: str) -> bool:
    value = re.sub(r"\b([A-Za-z_][A-Za-z0-9_$]*)'s\b", r"\1", segment.strip(), flags=re.IGNORECASE)
    if not value or _SIMPLE_COLUMN.fullmatch(value) or _WILDCARD.fullmatch(value):
        return False
    if _AGGREGATE.fullmatch(value) and not re.search(r"[+\-*/%]|\b(?:case|select|over|cast|coalesce)\b", value, re.IGNORECASE):
        return False
    if re.search(r"[+\-*/%<>=(),]", value):
        return True
    if re.search(r"\b(?:case|select|over|cast|date|interval|coalesce|exists)\b", value, re.IGNORECASE):
        return True
    return bool(re.search(r"\b(?:lower|upper|abs|round|count|sum|avg|min|max)\s*\(", value, re.IGNORECASE))


def find_projection_expressions(text: str, executable: str | None = None) -> tuple[tuple[int, int], ...] | None:
    """Return source spans when a request contains projection-expression intent.

    The detector deliberately leaves plain columns, wildcards, and legacy
    aggregate calls on the established resolver path.
    """
    masked = executable if executable is not None else mask_nl2sql_non_executable(text)
    if text.count("'") % 2 and re.search(r"\b(?:lower|upper|abs|round)\s*\(", text, re.IGNORECASE):
        return ((0, len(text)),)
    if text.count("/*") != text.count("*/") and re.search(r"\b(?:lower|upper|abs|round)\s*\(", text, re.IGNORECASE):
        return ((0, len(text)),)
    window = _projection_window(text, masked)
    if window is None:
        return None
    start, end = window
    ranges = _top_level_ranges(masked, start, end)
    if not ranges:
        return None
    spans = tuple((left, right) for left, right in ranges if text[left:right].strip())
    if all(not text[left:right].strip() or not masked[left:right].strip() for left, right in spans):
        return None
    if re.search(r"(?:--|/\*)", text[:end]) and not any(_has_expression_shape(masked[left:right]) for left, right in spans):
        return None
    if any(
        _has_expression_shape(masked[left:right])
        or _has_expression_shape(text[left:right])
        for left, right in spans
    ):
        return spans

    return None


def _top_level_clause_matches(executable: str) -> list[re.Match[str]]:
    matches: list[re.Match[str]] = []
    depth = 0
    for index, character in enumerate(executable):
        if character == "(":
            depth += 1
        elif character == ")":
            depth = max(0, depth - 1)
        elif depth == 0:
            match = _CLAUSE_BOUNDARY.match(executable, index)
            if match is not None:
                matches.append(match)
    return matches


def find_aggregate_expression_clauses(
    text: str,
    executable: str,
    projection_spans: tuple[tuple[int, int], ...] | None,
) -> AggregateExpressionClauses | None:
    """Find expression clauses while retaining the original source offsets."""
    window = _projection_window(text, executable)
    if window is None and _AGGREGATE_START.match(executable.lstrip()):
        synthetic = "show " + executable
        bare_window = _projection_window(text, synthetic)
        if bare_window is not None:
            window = (0, bare_window[1] - len("show "))

    projection = () if window is None else tuple(
        _top_level_ranges(executable, *window, keep_empty=True)
    )
    projection_text = "" if window is None else executable[window[0]:window[1]]
    complex_aggregate = bool(_AGGREGATE_START.search(projection_text)) and (
        not projection or any(
            _AGGREGATE_START.search(executable[left:right])
            and not _SIMPLE_AGGREGATE.fullmatch(executable[left:right].strip())
            for left, right in projection
        )
    )
    physical_join = bool(re.search(r"\bjoined\s+(?:with|on)\b", executable, re.IGNORECASE))
    boundaries = _top_level_clause_matches(executable)
    clause_spans: dict[str, tuple[tuple[int, int], ...]] = {}
    seen_clauses: set[str] = set()
    invalid = False
    clause_expression = False
    for index, match in enumerate(boundaries):
        clause_name = match.lastgroup
        if clause_name is None:
            continue
        end = boundaries[index + 1].start() if index + 1 < len(boundaries) else len(text)
        spans = tuple(_top_level_ranges(executable, match.end(), end, keep_empty=True))
        invalid |= not spans or clause_name in seen_clauses
        seen_clauses.add(clause_name)
        clause_spans[clause_name] = spans
        for left, right in spans or ((match.end(), end),):
            raw = text[left:right]
            item = executable[left:right].strip()
            invalid |= not raw.strip()
            if clause_name == "order_by":
                item = _ORDER_DIRECTION.sub("", item)
                if re.fullmatch(r"count\s*\(\s*\*\s*\)", item, re.IGNORECASE):
                    clause_expression |= physical_join
                    continue
                if not physical_join and re.fullmatch(
                    rf"count\s*\(\s*distinct\s+{_COLUMN}\s*\)", item, re.IGNORECASE,
                ):
                    continue
            clause_expression |= bool(
                re.search(r"[+\-*/%<>=()]", item)
                or re.fullmatch(r"(?:\d+(?:\.\d*)?|\.\d+|null)", item, re.IGNORECASE)
                or re.match(r"\s*(?:(?:date|interval)\s+)?'", raw, re.IGNORECASE)
                or re.match(r"case\s+when\b", item, re.IGNORECASE)
            )

    grouped_projection = "group_by" in seen_clauses and projection_spans is not None and any(
        not _SIMPLE_AGGREGATE.fullmatch(executable[left:right].strip())
        and _has_expression_shape(executable[left:right])
        for left, right in projection
    )
    if not (complex_aggregate or clause_expression or grouped_projection):
        return None
    if invalid or (window is not None and not projection):
        raise ValueError("aggregate expression clauses are malformed")
    return AggregateExpressionClauses(
        projection=projection,
        group_by=clause_spans.get("group_by", ()),
        order_by=clause_spans.get("order_by", ()),
    )


__all__ = ["AggregateExpressionClauses", "find_aggregate_expression_clauses", "find_projection_expressions"]
