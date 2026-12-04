"""Unit tests for the isolated Phase B subquery parser."""

import pytest
import sqlglot

from backend.core.nl2sql_pipeline.subqueries import (
    SubquerySyntaxError,
    parse_subquery_span,
    serialize_subquery,
)
from backend.tests.test_nl2sql_physical_multihop_joins import DIALECTS


def parse(text: str):
    return parse_subquery_span(text, 0, len(text))


@pytest.mark.parametrize(
    "text, kind",
    [
        ("EXISTS (SELECT 1 FROM orders)", "EXISTS"),
        ("NOT EXISTS (SELECT 1 FROM orders AS o)", "NOT_EXISTS"),
        ("orders.user_id IN (SELECT users.id FROM users)", "IN"),
        ("orders.user_id NOT IN (SELECT users.id FROM users AS u)", "NOT_IN"),
    ],
)
def test_subquery_kinds_and_basic_scope(text: str, kind: str) -> None:
    plan = parse(text)
    assert plan.kind == kind
    assert plan.source_span == (0, len(text))
    assert serialize_subquery(plan) == text


def test_exists_requires_select_one() -> None:
    with pytest.raises(SubquerySyntaxError, match="SELECT 1"):
        parse("EXISTS (SELECT orders.id FROM orders)")


def test_in_keeps_outer_and_inner_scalar_expressions() -> None:
    plan = parse(
        "orders.amount + 1 IN "
        "(SELECT ROUND(users.id + 1, 2) FROM users WHERE users.status = 'active')"
    )
    assert plan.outer_expression is not None
    assert plan.inner_projection is not None
    assert plan.inner_condition_text == "users.status = 'active'"
    assert serialize_subquery(plan) == (
        "orders.amount + 1 IN "
        "(SELECT ROUND(users.id + 1, 2) FROM users WHERE users.status = 'active')"
    )


@pytest.mark.parametrize(
    "text",
    [
        "EXISTS (SELECT 1 FROM orders WHERE SUM(orders.amount) > 1)",
        "EXISTS (SELECT 1 FROM orders WHERE UNKNOWN_FN(orders.amount) > 1)",
        "EXISTS (SELECT 1 FROM orders WHERE ROUND(orders.amount, 1, 2) > 1)",
        "EXISTS (SELECT SUM(orders.amount) FROM orders)",
    ],
)
def test_subquery_function_allowlist_rejects_aggregate_unknown_and_wrong_arity(text: str) -> None:
    with pytest.raises(SubquerySyntaxError):
        parse(text)


@pytest.mark.parametrize("function", ["ROUND", "LOWER", "UPPER", "ABS"])
def test_subquery_scalar_function_allowlist_accepts_supported_functions(function: str) -> None:
    text = f"EXISTS (SELECT 1 FROM orders WHERE {function}(orders.amount) > 1)"
    assert serialize_subquery(parse(text)) == text


@pytest.mark.parametrize(
    "text",
    [
        "EXISTS (SELECT 1 FROM orders WHERE orders.id IN (1, 2, 3))",
        "EXISTS (SELECT 1 FROM orders WHERE orders.id NOT IN (1, 2, 3))",
        "EXISTS (SELECT 1 FROM orders WHERE orders.amount BETWEEN 1 AND 5)",
        "EXISTS (SELECT 1 FROM orders WHERE orders.amount NOT BETWEEN 1 AND 5)",
        "EXISTS (SELECT 1 FROM orders WHERE orders.status LIKE 'p%')",
        "EXISTS (SELECT 1 FROM orders WHERE orders.status NOT LIKE 'p%')",
        "EXISTS (SELECT 1 FROM orders WHERE orders.id BETWEEN 1 AND 5 AND orders.status = 'paid')",
    ],
)
def test_inner_scalar_set_predicates_round_trip(text: str) -> None:
    assert serialize_subquery(parse(text)) == text


def test_inner_set_predicate_subquery_stays_fail_closed() -> None:
    with pytest.raises(SubquerySyntaxError):
        parse("EXISTS (SELECT 1 FROM orders WHERE orders.id IN (SELECT users.id FROM users))")


def test_inner_where_supports_boolean_tree_and_parentheses() -> None:
    text = (
        "EXISTS (SELECT 1 FROM orders AS o WHERE "
        "o.status = 'paid' AND (o.amount + 1 > 5 OR NOT o.amount IS NULL))"
    )
    plan = parse(text)
    assert plan.inner_condition_text == (
        "o.status = 'paid' AND (o.amount + 1 > 5 OR NOT o.amount IS NULL)"
    )
    assert serialize_subquery(plan) == text


def test_inner_alias_is_optional_and_spelling_is_preserved() -> None:
    plan = parse("EXISTS (SELECT 1 FROM sales.orders AS OrderRows)")
    assert plan.inner_table == "sales.orders"
    assert plan.inner_alias == "OrderRows"
    assert serialize_subquery(plan) == "EXISTS (SELECT 1 FROM sales.orders AS OrderRows)"


def test_source_spans_use_original_offsets() -> None:
    prefix = "WHERE  "
    text = prefix + "orders.id IN (SELECT users.id FROM users WHERE users.status = 'active')"
    plan = parse_subquery_span(text, len(prefix), len(text))
    assert plan.source_span == (len(prefix), len(text))
    assert plan.inner_condition_span is not None
    assert text[plan.inner_condition_span[0]:plan.inner_condition_span[1]] == "users.status = 'active'"


def test_correlated_qualifier_is_preserved_for_later_scope_validation() -> None:
    text = "EXISTS (SELECT 1 FROM orders AS o WHERE o.user_id = u.id)"
    plan = parse(text)
    assert plan.inner_condition_text == "o.user_id = u.id"
    assert serialize_subquery(plan) == text


@pytest.mark.parametrize(
    "text",
    [
        "SELECT 1 FROM orders",
        "EXISTS (SELECT * FROM orders)",
        "EXISTS (SELECT 1, 2 FROM orders)",
        "orders.id IN (1, 2)",
        "orders.id IN (SELECT users.id, users.status FROM users)",
        "EXISTS (SELECT MAX(orders.id) FROM orders)",
        "EXISTS (SELECT 1 FROM orders JOIN users ON orders.user_id = users.id)",
        "EXISTS (SELECT 1 FROM orders GROUP BY orders.status)",
        "EXISTS (SELECT 1 FROM orders ORDER BY orders.id)",
        "EXISTS (SELECT 1 FROM orders UNION SELECT 1 FROM users)",
        "EXISTS (SELECT 1 FROM orders WHERE CASE WHEN orders.id > 0 THEN 1 ELSE 0 END = 1)",
        "EXISTS (SELECT 1 FROM orders WHERE CAST(orders.id AS INT) > 0)",
        "EXISTS (SELECT 1 FROM orders WHERE DATE '2026-01-01' = orders.created_at)",
        "EXISTS (SELECT 1 FROM orders WHERE COALESCE(orders.id, 0) > 0)",
        "(SELECT users.id FROM users)",
        "EXISTS (SELECT 1 FROM orders); SELECT 1",
        "EXISTS (SELECT 1 FROM orders WHERE orders.status = 'open)",
        "EXISTS (SELECT 1 FROM orders WHERE /* unfinished)",
    ],
)
def test_subquery_unsupported_shapes_fail_closed(text: str) -> None:
    with pytest.raises(SubquerySyntaxError):
        parse(text)


def test_unparenthesized_exists_and_in_fail() -> None:
    with pytest.raises(SubquerySyntaxError):
        parse("EXISTS SELECT 1 FROM orders")
    with pytest.raises(SubquerySyntaxError):
        parse("orders.id IN SELECT users.id FROM users")


@pytest.mark.parametrize(
    "text",
    [
        "EXISTS (SELECT 1 FROM orders WHERE o.status = 'paid' AND o.id > 1)",
        "orders.id IN (SELECT users.id FROM users WHERE users.id > 1)",
        "NOT EXISTS (SELECT 1 FROM orders WHERE orders.id IS NOT NULL)",
    ],
)
def test_serialized_subqueries_parse_in_every_dialect(text: str) -> None:
    serialized = serialize_subquery(parse(text))
    for dialect in DIALECTS:
        assert sqlglot.parse_one(serialized, read=dialect) is not None


def test_subquery_serialization_is_deterministic() -> None:
    text = "NOT EXISTS (SELECT 1 FROM orders AS o WHERE o.status = 'paid')"
    first = serialize_subquery(parse(text))
    second = serialize_subquery(parse(text))
    assert first == second == text


@pytest.mark.parametrize(
    "text",
    [
        "EXISTS (SELECT 1 FROM orders WHERE orders.id + 1 > 5)",
        "EXISTS (SELECT 1 FROM orders WHERE LOWER(orders.status) = 'paid')",
        "orders.id NOT IN (SELECT users.id + 1 FROM users WHERE ABS(users.id) > 0)",
    ],
)
def test_scalar_expression_variants_round_trip(text: str) -> None:
    assert serialize_subquery(parse(text)) == text

