"""Bind aggregate arguments and GROUP BY / ORDER BY terms on physical joins."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from .expressions import (
    ColumnRef,
    ExpressionNode,
    ExpressionSyntaxError,
    bind_projection_expression,
    collect_columns,
    parse_expression_span,
    projection_expression_identity,
    serialize_expression,
)
from .projection_expressions import AggregateExpressionClauses

_IDENTIFIER = r"[A-Za-z_][A-Za-z0-9_$]*"
_ALIAS = re.compile(rf"\s+AS\s+({_IDENTIFIER})\s*$", re.IGNORECASE)
_AGGREGATE_CALL = re.compile(r"\s*(COUNT|SUM|AVG|MIN|MAX)\s*\((.*)\)\s*", re.IGNORECASE | re.DOTALL)
_DIRECTION = re.compile(r"\s+(asc|desc|ascending|descending)\s*$", re.IGNORECASE)
_COUNT_STAR = re.compile(r"COUNT\s*\(\s*\*\s*\)", re.IGNORECASE)
_WILDCARD = re.compile(rf"(?:all(?:\s+columns)?|\*)(?:\s+{_IDENTIFIER})?|{_IDENTIFIER}\.\*", re.IGNORECASE)
_RESERVED_ALIASES = {
    "and", "as", "by", "distinct", "from", "group", "having", "limit", "not",
    "null", "on", "or", "order", "select", "where",
}


@dataclass(frozen=True)
class BoundAggregateQuery:
    columns: list[str]
    aggregations: list[str]
    group_by: list[str]
    orderings: list[tuple[str, str]]
    select_items: list[str]


def resolve_aggregate_expression_clauses(
    text: str,
    executable: str,
    clauses: AggregateExpressionClauses,
    resolve_column: Callable[[ColumnRef], tuple[str, str]],
    expand_wildcards: Callable[[tuple[tuple[int, int], ...]], list[str]],
    *,
    left_join: bool,
    distinct: bool,
    table_qualifiers: set[str],
) -> BoundAggregateQuery:
    """Resolve all terms before rendering a query with aggregate or clause expressions."""
    aliases: set[str] = set()
    projection = []
    for start, end in clauses.projection:
        alias_match = _ALIAS.search(executable, start, end)
        alias = alias_match[1] if alias_match else None
        if alias is not None and alias_match is not None:
            key = alias.casefold()
            if key in aliases or key in table_qualifiers or key in _RESERVED_ALIASES:
                raise ExpressionSyntaxError("invalid or duplicate output alias")
            aliases.add(key)
            end = alias_match.start()
        projection.append((start, end, alias))

    def bind_column(column: ColumnRef) -> tuple[str, str]:
        if column.name.casefold() in aliases:
            raise ExpressionSyntaxError("output aliases cannot be expression inputs")
        return resolve_column(column)

    def bind(node: ExpressionNode) -> ExpressionNode:
        bound = bind_projection_expression(node, bind_column)
        if left_join and len(bound.owner_set) > 1:
            raise ExpressionSyntaxError("LEFT join expression crosses owners")
        return bound

    columns: list[str] = []
    aggregates: list[str] = []
    select_items: list[str] = []
    count_orders: dict[str, str] = {}
    projected_identities: set[tuple[object, ...]] = set()
    wildcard_spans = []
    for start, end, alias in projection:
        raw = executable[start:end].strip()
        if _WILDCARD.fullmatch(raw):
            if alias is not None:
                raise ExpressionSyntaxError("wildcard aliases are unsupported")
            wildcard_spans.append((start, end))
            continue

        call = _AGGREGATE_CALL.fullmatch(executable, start, end)
        if call is not None or raw.casefold() == "count":
            function = call[1].upper() if call is not None else "COUNT"
            if call is None or call[2].strip() == "*":
                if function != "COUNT":
                    raise ExpressionSyntaxError("only COUNT accepts *")
                argument = "*"
            else:
                node = parse_expression_span(text, *call.span(2))
                if function == "COUNT" and not isinstance(node, ColumnRef):
                    raise ExpressionSyntaxError("COUNT requires a single column or *")
                argument = serialize_expression(bind(node))
            value = f"{function}({argument})"
            if function == "COUNT":
                alias = alias or "count"
                count_orders[alias.casefold()] = value if argument == "*" else alias
            rendered = f"{value} AS {alias}" if alias is not None else value
            aggregates.append(rendered)
            select_items.append(rendered)
            continue

        node = parse_expression_span(text, start, end)
        if alias is not None and not isinstance(node, ColumnRef):
            raise ExpressionSyntaxError("expression aliases are unsupported")
        bound = bind(node)
        if left_join and not bound.owner_set:
            raise ExpressionSyntaxError("LEFT projection expressions require a single owner")
        identity = projection_expression_identity(bound)
        if identity in projected_identities and alias is None:
            continue
        projected_identities.add(identity)
        value = serialize_expression(bound)
        rendered = f"{value} AS {alias}" if alias is not None else value
        columns.append(rendered)
        select_items.append(rendered)

    if wildcard_spans:
        if clauses.group_by or aggregates:
            raise ExpressionSyntaxError("wildcards cannot combine with grouped or aggregate expressions")
        expanded = expand_wildcards(tuple(wildcard_spans))
        expanded_identities = {
            projection_expression_identity(parse_expression_span(value, 0, len(value)))
            for value in expanded
        }
        columns = list(dict.fromkeys([*expanded, *columns]))
        select_items = columns
        projected_identities.update(expanded_identities)

    group_by: list[str] = []
    group_identities: set[tuple[object, ...]] = set()
    for start, end in clauses.group_by:
        bound = bind(parse_expression_span(text, start, end))
        identity = projection_expression_identity(bound)
        if not bound.owner_set or identity in group_identities:
            raise ExpressionSyntaxError("GROUP BY expression has no owner or is duplicated")
        group_identities.add(identity)
        group_by.append(serialize_expression(bound))
    if (group_by or aggregates) and not projected_identities.issubset(group_identities):
        raise ExpressionSyntaxError("physical chain projection must be grouped")

    orderings: list[tuple[str, str]] = []
    seen_order: set[tuple[object, ...]] = set()
    for start, end in clauses.order_by:
        direction_match = _DIRECTION.search(executable, start, end)
        direction = "ASC"
        if direction_match is not None:
            direction = "DESC" if direction_match[1].casefold().startswith("desc") else "ASC"
            end = direction_match.start()
        raw = executable[start:end].strip()
        count_order = count_orders.get(raw.casefold())
        if _COUNT_STAR.fullmatch(raw):
            if "COUNT(*)" not in count_orders.values():
                raise ExpressionSyntaxError("COUNT(*) ordering requires COUNT(*) projection")
            count_order = "COUNT(*)"
        if count_order is not None:
            value = count_order
            identity = ("count", value.casefold())
        else:
            bound = bind(parse_expression_span(text, start, end))
            identity = projection_expression_identity(bound)
            if not bound.owner_set:
                raise ExpressionSyntaxError("ORDER BY expression requires a column owner")
            if (group_by or aggregates) and identity not in group_identities and any(
                projection_expression_identity(column) not in group_identities
                for column in collect_columns(bound)
            ):
                raise ExpressionSyntaxError("ORDER BY expression must use grouped terms")
            if distinct and identity not in projected_identities:
                raise ExpressionSyntaxError("DISTINCT ORDER BY expression must be projected")
            value = serialize_expression(bound)
        if identity in seen_order:
            raise ExpressionSyntaxError("duplicate ORDER BY expression")
        seen_order.add(identity)
        orderings.append((value, direction))

    if not select_items:
        raise ExpressionSyntaxError("aggregate and clause expressions require a projection")
    return BoundAggregateQuery(columns or ["*"], aggregates, group_by, orderings, select_items)
