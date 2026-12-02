"""Projection-list boundary detection for schema-aware scalar expressions."""

from __future__ import annotations

import re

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


def _top_level_ranges(text: str, start: int, end: int) -> list[tuple[int, int]]:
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
            if segment_start < index:
                ranges.append((segment_start, index))
            segment_start = index + 1
            index += 1
            continue
        if depth == 0 and text[index:index + 3].casefold() == "and":
            before = text[index - 1] if index > start else " "
            after = text[index + 3] if index + 3 < end else " "
            if not (before.isalnum() or before in "_$.") and not (after.isalnum() or after in "_$"):
                if segment_start < index:
                    ranges.append((segment_start, index))
                segment_start = index + 3
                index += 3
                continue
        index += 1
    if depth != 0:
        return []
    if segment_start < end:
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

    # Detect unsupported expression syntax in non-projection clauses so it
    # cannot silently fall through to the scalar predicate/order resolvers.
    tail = masked[end:]
    if (
        re.search(r"\b(?:joined\s+with|joined\s+on)\b", masked, re.IGNORECASE)
        and
        re.search(r"\b(?:where|whose|on|group(?:ed)?\s+by|order(?:ed)?\s+by)\b", tail, re.IGNORECASE)
        and re.search(r"[+\-*/%]|\b(?:lower|upper|abs|round|case|select|exists|over|cast|date|interval|coalesce)\s*", tail, re.IGNORECASE)
    ):
        return spans
    return None


__all__ = ["find_projection_expressions"]
