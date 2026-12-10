"""Parser for the bounded, schema-independent Phase B subquery grammar."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .expressions import (
    Binary,
    Comparison,
    ExpressionNode,
    ExpressionSyntaxError,
    IsNull,
    Parenthesis,
    Unary,
    parse_expression_span,
    serialize_expression,
    validate_function_allowlist,
)
from .scanner import mask_nl2sql_non_executable

MAX_SUBQUERY_TOKENS = 512
MAX_SUBQUERY_LENGTH = 8192

_IDENTIFIER = r"[A-Za-z_][A-Za-z0-9_$]*"
_TABLE = rf"{_IDENTIFIER}(?:\.{_IDENTIFIER})*"
_SELECT = re.compile(r"SELECT\b", re.IGNORECASE)
_FORBIDDEN = re.compile(
    r"\b(?:join|union|intersect|except|with|having|order|group|over|case|cast|"
    r"date|interval|coalesce|window|offset|fetch)\b",
    re.IGNORECASE,
)
_COMPARISON = re.compile(r"(?:>=|<=|<>|!=|=|>|<)")


class SubquerySyntaxError(ValueError):
    """Raised when text is outside the supported subquery grammar."""


@dataclass(frozen=True)
class SubqueryPlan:
    kind: str
    outer_expression: ExpressionNode | None
    inner_projection: ExpressionNode | None
    inner_table: str
    inner_alias: str | None
    inner_condition_text: str | None
    source_span: tuple[int, int]
    inner_condition_span: tuple[int, int] | None
    inner_aggregate: str | None = None


def _fail(message: str) -> SubquerySyntaxError:
    return SubquerySyntaxError(message)


def _check_source(text: str) -> str:
    if not isinstance(text, str) or len(text) > MAX_SUBQUERY_LENGTH:
        raise _fail("subquery source is too long")
    try:
        executable = mask_nl2sql_non_executable(text)
    except (ValueError, IndexError) as exc:
        raise _fail("unterminated literal or comment") from exc
    if ";" in executable:
        raise _fail("statement separators are unsupported")
    if executable.count("(") != executable.count(")"):
        raise _fail("subquery parentheses are unbalanced")
    if len(re.findall(r"\b[A-Za-z_][A-Za-z0-9_$]*\b|\S", executable)) > MAX_SUBQUERY_TOKENS:
        raise _fail("subquery token limit exceeded")
    if len(re.findall(r"\bselect\b", executable, re.IGNORECASE)) != 1:
        raise _fail("nested subqueries are unsupported")
    return executable


def _top_level_keyword(text: str, keyword: str, start: int = 0) -> re.Match[str] | None:
    masked = mask_nl2sql_non_executable(text)
    depth = 0
    pattern = re.compile(rf"(?<![\w$]){keyword}(?![\w$])", re.IGNORECASE)
    for index in range(start, len(masked)):
        char = masked[index]
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif depth == 0:
            match = pattern.match(masked, index)
            if match is not None:
                return match
    return None


def _strip_outer_parentheses(text: str, start: int, end: int) -> tuple[int, int]:
    while start < end and text[start].isspace():
        start += 1
    while start < end and text[end - 1].isspace():
        end -= 1
    while start < end and text[start] == "(" and text[end - 1] == ")":
        depth = 0
        closes_at_end = True
        masked = mask_nl2sql_non_executable(text)
        for index in range(start, end):
            if masked[index] == "(":
                depth += 1
            elif masked[index] == ")":
                depth -= 1
                if depth == 0 and index != end - 1:
                    closes_at_end = False
                    break
        if not closes_at_end:
            break
        start += 1
        end -= 1
        while start < end and text[start].isspace():
            start += 1
        while start < end and text[end - 1].isspace():
            end -= 1
    return start, end


def _has_boolean_node(node: ExpressionNode) -> bool:
    if isinstance(node, Binary):
        if node.operator.casefold() in {"and", "or"}:
            return True
        return _has_boolean_node(node.left) or _has_boolean_node(node.right)
    if isinstance(node, Unary):
        return node.operator.casefold() == "not" or _has_boolean_node(node.operand)
    if isinstance(node, Parenthesis):
        return _has_boolean_node(node.expression)
    return isinstance(node, (Comparison, IsNull))


def _validate_scalar(text: str, start: int, end: int) -> ExpressionNode:
    start, end = _strip_outer_parentheses(text, start, end)
    if start >= end:
        raise _fail("subquery expression is empty")
    try:
        node = parse_expression_span(text, start, end)
    except ExpressionSyntaxError as exc:
        raise _fail("unsupported scalar expression") from exc
    try:
        validate_function_allowlist(node)
    except ExpressionSyntaxError as exc:
        raise _fail("unsupported or disallowed scalar function") from exc
    if _has_boolean_node(node):
        raise _fail("boolean expression is not scalar")
    return node


def _top_level_comparison(text: str, start: int, end: int) -> tuple[int, int] | None:
    masked = mask_nl2sql_non_executable(text)
    depth = 0
    for index in range(start, end):
        char = masked[index]
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif depth == 0:
            match = _COMPARISON.match(masked, index)
            if match is not None:
                return match.start(), match.end()
    return None


def _top_level_word_positions(text: str, start: int, end: int, word: str) -> list[tuple[int, int]]:
    masked = mask_nl2sql_non_executable(text)
    depth = 0
    pattern = re.compile(rf"(?<![\w$]){word}(?![\w$])", re.IGNORECASE)
    positions: list[tuple[int, int]] = []
    for index in range(start, end):
        char = masked[index]
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif depth == 0:
            match = pattern.match(masked, index)
            if match is not None:
                positions.append((match.start(), match.end()))
    return positions


def _validate_scalar_list(text: str, start: int, end: int) -> None:
    while start < end and text[start].isspace():
        start += 1
    while start < end and text[end - 1].isspace():
        end -= 1
    if start >= end or text[start] != "(" or text[end - 1] != ")":
        raise _fail("IN requires a parenthesized scalar list")
    inner_start, inner_end = start + 1, end - 1
    masked = mask_nl2sql_non_executable(text)
    if re.search(r"\bselect\b", masked[inner_start:inner_end], re.IGNORECASE):
        raise _fail("IN subqueries are unsupported inside subquery predicates")
    depth = 0
    cursor = inner_start
    parts: list[tuple[int, int]] = []
    for index in range(inner_start, inner_end):
        char = masked[index]
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append((cursor, index))
            cursor = index + 1
    parts.append((cursor, inner_end))
    if not parts or any(start_part >= end_part for start_part, end_part in parts):
        raise _fail("IN scalar list is empty")
    for start_part, end_part in parts:
        _validate_scalar(text, start_part, end_part)


def _validate_set_predicate(text: str, start: int, end: int) -> bool:
    masked = mask_nl2sql_non_executable(text)
    for word, kind in (("IN", "IN"), ("BETWEEN", "BETWEEN"), ("LIKE", "LIKE")):
        positions = _top_level_word_positions(text, start, end, word)
        if not positions:
            continue
        operator_start, operator_end = positions[0]
        prefix = masked[start:operator_start]
        negated = bool(re.search(r"\bNOT\s*$", prefix, re.IGNORECASE))
        if negated:
            not_match = re.search(r"\bNOT\s*$", prefix, re.IGNORECASE)
            if not_match is None:
                raise _fail("invalid negated predicate")
            lhs_end = start + not_match.start()
        else:
            lhs_end = operator_start
        _validate_scalar(text, start, lhs_end)
        if kind == "IN":
            _validate_scalar_list(text, operator_end, end)
            return True
        if kind == "LIKE":
            _validate_scalar(text, operator_end, end)
            return True
        # BETWEEN's internal AND remains inside this leaf.
        and_positions = _top_level_word_positions(text, operator_end, end, "AND")
        if len(and_positions) != 1:
            raise _fail("BETWEEN requires two scalar bounds")
        lower_start, lower_end = operator_end, and_positions[0][0]
        _validate_scalar(text, lower_start, lower_end)
        _validate_scalar(text, and_positions[0][1], end)
        return True
    return False


def _split_boolean(text: str, start: int, end: int) -> list[tuple[int, int, str]]:
    """Return top-level boolean connector positions for recursive validation."""
    masked = mask_nl2sql_non_executable(text)
    result: list[tuple[int, int, str]] = []
    for match in re.finditer(r"\b(?:AND|OR|NOT)\b", masked[start:end], re.IGNORECASE):
        position = start + match.start()
        before = masked[position - 1] if position > start else " "
        after = masked[start + match.end()] if start + match.end() < end else " "
        depth = 0
        for char in masked[start:position]:
            depth += (char == "(") - (char == ")")
        if depth == 0 and not (before.isalnum() or before in "_$.") and not (after.isalnum() or after in "_$"):
            result.append((position, start + match.end(), match.group(0).upper()))
    return result


def _validate_condition(text: str, start: int, end: int) -> None:
    start, end = _strip_outer_parentheses(text, start, end)
    if start >= end:
        raise _fail("subquery WHERE condition is empty")
    masked = mask_nl2sql_non_executable(text)
    if _FORBIDDEN.search(masked[start:end]):
        raise _fail("unsupported subquery WHERE syntax")
    connectors = _split_boolean(text, start, end)
    set_operator: tuple[str, int] | None = None
    for word in ("IN", "BETWEEN", "LIKE"):
        positions = _top_level_word_positions(text, start, end, word)
        if positions:
            set_operator = (word, positions[0][0])
            break
    top_connectors = [item for item in connectors if item[2] in {"AND", "OR"}]
    if set_operator is not None and set_operator[0] == "BETWEEN":
        internal_and = next(
            (item for item in connectors if item[2] == "AND" and item[0] > set_operator[1]),
            None,
        )
        if internal_and is not None:
            top_connectors = [item for item in top_connectors if item != internal_and]
    if top_connectors:
        cursor = start
        for connector_start, connector_end, _ in top_connectors:
            _validate_condition(text, cursor, connector_start)
            cursor = connector_end
        _validate_condition(text, cursor, end)
        return
    if connectors and connectors[0][2] == "NOT" and not text[start:connectors[0][0]].strip():
        _validate_condition(text, connectors[0][1], end)
        return
    if set_operator is not None and _validate_set_predicate(text, start, end):
        return
    is_null = re.search(r"\bis\s+(?:not\s+)?null\b", masked[start:end], re.IGNORECASE)
    if is_null is not None:
        left_end = start + is_null.start()
        _validate_scalar(text, start, left_end)
        return
    comparison = _top_level_comparison(text, start, end)
    if comparison is None:
        raise _fail("subquery WHERE requires a scalar comparison")
    operator_start, operator_end = comparison
    _validate_scalar(text, start, operator_start)
    _validate_scalar(text, operator_end, end)


def _parse_inner(text: str, start: int, end: int, kind: str, outer: ExpressionNode | None, source_span: tuple[int, int]) -> SubqueryPlan:
    masked = _check_source(text[start:end])
    select = _SELECT.match(masked, 0)
    if select is None:
        raise _fail("subquery must start with SELECT")
    from_match = _top_level_keyword(text, "FROM", start + select.end())
    if from_match is None or from_match.start() >= end:
        raise _fail("subquery requires FROM")
    projection_start = start + select.end()
    while projection_start < from_match.start() and text[projection_start].isspace():
        projection_start += 1
    projection_end = from_match.start()
    while projection_end > projection_start and text[projection_end - 1].isspace():
        projection_end -= 1
    projection_text = mask_nl2sql_non_executable(text[projection_start:projection_end]).strip()
    projection_masked = mask_nl2sql_non_executable(text)
    projection_depth = 0
    has_top_level_comma = False
    for index in range(projection_start, projection_end):
        char = projection_masked[index]
        if char == "(":
            projection_depth += 1
        elif char == ")":
            projection_depth -= 1
        elif char == "," and projection_depth == 0:
            has_top_level_comma = True
            break
    if projection_text == "*" or has_top_level_comma:
        raise _fail("subquery projection must contain one scalar expression")
    if kind in {"EXISTS", "NOT_EXISTS"} and projection_text != "1":
        raise _fail("EXISTS projection must be SELECT 1")
    aggregate_text: str | None = None
    if kind == "SCALAR_AGGREGATE":
        aggregate_match = re.fullmatch(
            r"\s*(COUNT|SUM|AVG|MIN|MAX)\s*\((.*)\)\s*",
            text[projection_start:projection_end], re.IGNORECASE | re.DOTALL,
        )
        if aggregate_match is None:
            raise _fail("scalar subquery requires one aggregate projection")
        function, argument = aggregate_match.groups()
        if re.search(r"\b(?:COUNT|SUM|AVG|MIN|MAX)\s*\(", argument, re.IGNORECASE):
            raise _fail("nested aggregate is unsupported")
        if function.casefold() == "count" and argument.strip().casefold().startswith("distinct"):
            raise _fail("COUNT(DISTINCT) is unsupported")
        if argument.strip() != "*":
            argument_start = projection_start + text[projection_start:projection_end].find(argument)
            _validate_scalar(text, argument_start, argument_start + len(argument))
        aggregate_text = f"{function.upper()}({argument.strip()})"
        projection = None
    else:
        projection = _validate_scalar(text, projection_start, projection_end)
    from_start = from_match.end()
    while from_start < end and text[from_start].isspace():
        from_start += 1
    table_match = re.match(_TABLE, text[from_start:end])
    if table_match is None:
        raise _fail("subquery table is invalid")
    table_start = from_start + table_match.start()
    table_end = from_start + table_match.end()
    inner_table = text[table_start:table_end]
    cursor = table_end
    while cursor < end and text[cursor].isspace():
        cursor += 1
    alias: str | None = None
    alias_match = re.match(r"AS\s+(" + _IDENTIFIER + r")\b", text[cursor:end], re.IGNORECASE)
    if alias_match is not None:
        alias = alias_match.group(1)
        cursor += alias_match.end()
        while cursor < end and text[cursor].isspace():
            cursor += 1
    if cursor == end:
        return SubqueryPlan(kind, outer, projection, inner_table, alias, None, source_span, None, aggregate_text)
    where_match = re.match(r"WHERE\b", text[cursor:end], re.IGNORECASE)
    if where_match is None:
        raise _fail("unsupported subquery tail")
    condition_start = cursor + where_match.end()
    while condition_start < end and text[condition_start].isspace():
        condition_start += 1
    condition_end = end
    _validate_condition(text, condition_start, condition_end)
    condition = text[condition_start:condition_end].strip()
    trimmed_start = condition_start + (len(text[condition_start:condition_end]) - len(text[condition_start:condition_end].lstrip()))
    trimmed_end = trimmed_start + len(condition)
    return SubqueryPlan(kind, outer, projection, inner_table, alias, condition, source_span, (trimmed_start, trimmed_end), aggregate_text)


def parse_subquery_span(text: str, start: int, end: int) -> SubqueryPlan:
    if start < 0 or end <= start or end > len(text):
        raise _fail("subquery span is invalid")
    executable = _check_source(text[start:end])
    leading = len(executable) - len(executable.lstrip())
    absolute_start = start + leading
    absolute_end = end - (len(executable) - len(executable.rstrip()))
    if (
        absolute_start < absolute_end
        and text[absolute_start] == "("
        and text[absolute_end - 1] == ")"
    ):
        absolute_start, absolute_end = _strip_outer_parentheses(text, absolute_start, absolute_end)
    masked = mask_nl2sql_non_executable(text)
    exists_match = re.match(r"(?:(NOT)\s+)?EXISTS\b", masked[absolute_start:absolute_end], re.IGNORECASE)
    if exists_match is not None:
        kind = "NOT_EXISTS" if exists_match.group(1) else "EXISTS"
        cursor = absolute_start + exists_match.end()
        while cursor < absolute_end and text[cursor].isspace():
            cursor += 1
        if cursor >= absolute_end or text[cursor] != "(":
            raise _fail("EXISTS requires a parenthesized SELECT")
        inner_start, inner_end = _strip_outer_parentheses(text, cursor, absolute_end)
        if inner_start != cursor + 1 or inner_end != absolute_end - 1:
            raise _fail("EXISTS parentheses are invalid")
        return _parse_inner(text, inner_start, inner_end, kind, None, (start, end))
    if re.match(r"SELECT\b", masked[absolute_start:absolute_end], re.IGNORECASE):
        inner_start, inner_end = _strip_outer_parentheses(text, absolute_start, absolute_end)
        return _parse_inner(text, inner_start, inner_end, "SCALAR_AGGREGATE", None, (start, end))
    in_match = re.search(r"\b(NOT\s+IN|IN)\b", masked[absolute_start:absolute_end], re.IGNORECASE)
    if in_match is None:
        raise _fail("subquery must be EXISTS or IN")
    operator_start = absolute_start + in_match.start()
    outer = _validate_scalar(text, absolute_start, operator_start)
    kind = "NOT_IN" if in_match.group(1).casefold().startswith("not") else "IN"
    cursor = absolute_start + in_match.end()
    while cursor < absolute_end and text[cursor].isspace():
        cursor += 1
    if cursor >= absolute_end or text[cursor] != "(":
        raise _fail("IN subquery requires a parenthesized SELECT")
    inner_start, inner_end = _strip_outer_parentheses(text, cursor, absolute_end)
    if inner_start != cursor + 1 or inner_end != absolute_end - 1:
        raise _fail("IN parentheses are invalid")
    return _parse_inner(text, inner_start, inner_end, kind, outer, (start, end))


def serialize_subquery(plan: SubqueryPlan) -> str:
    if plan.kind not in {"EXISTS", "NOT_EXISTS", "IN", "NOT_IN", "SCALAR_AGGREGATE"}:
        raise _fail("subquery kind is invalid")
    if not re.fullmatch(_TABLE, plan.inner_table) or (
        plan.inner_alias is not None and not re.fullmatch(_IDENTIFIER, plan.inner_alias)
    ):
        raise _fail("subquery identifier is invalid")
    if plan.inner_projection is None and plan.inner_aggregate is None:
        raise _fail("subquery projection is missing")
    projection = plan.inner_aggregate or (
        serialize_expression(plan.inner_projection)
        if plan.inner_projection is not None else ""
    )
    if plan.kind in {"EXISTS", "NOT_EXISTS"}:
        if projection != "1":
            raise _fail("EXISTS projection must be SELECT 1")
        prefix = "NOT EXISTS" if plan.kind == "NOT_EXISTS" else "EXISTS"
    elif plan.kind == "SCALAR_AGGREGATE":
        prefix = ""
    else:
        if plan.outer_expression is None:
            raise _fail("IN outer expression is missing")
        prefix = serialize_expression(plan.outer_expression)
        prefix += " NOT IN" if plan.kind == "NOT_IN" else " IN"
    inner = f"SELECT {projection} FROM {plan.inner_table}"
    if plan.inner_alias is not None:
        inner += f" AS {plan.inner_alias}"
    if plan.inner_condition_text is not None:
        inner += f" WHERE {plan.inner_condition_text}"
    if plan.kind == "SCALAR_AGGREGATE":
        return f"({inner})"
    if plan.kind in {"EXISTS", "NOT_EXISTS"}:
        return f"{prefix} ({inner})"
    return f"{prefix} ({inner})"


__all__ = ["MAX_SUBQUERY_LENGTH", "MAX_SUBQUERY_TOKENS", "SubqueryPlan", "SubquerySyntaxError", "parse_subquery_span", "serialize_subquery"]
