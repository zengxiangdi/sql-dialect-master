"""Schema-aware IN and NOT IN subquery integration contracts."""

import sqlite3
from contextlib import closing

import pytest
import sqlglot

from backend.core.nl2sql import NL2SQLGenerator, NL2SQLResult
from backend.core.nl2sql_schema import SchemaContext
from backend.tests.test_nl2sql_physical_multihop_joins import DIALECTS


@pytest.fixture
def schema() -> SchemaContext:
    return SchemaContext.from_mapping({
        "tables": [
            {"name": "users", "columns": [{"name": value} for value in ("id", "status")]},
            {"name": "orders", "columns": [{"name": value} for value in ("id", "user_id", "status", "amount")]},
            {"name": "shipments", "columns": [{"name": value} for value in ("id", "order_id", "region")]},
        ],
        "relationships": [
            {"from_table": "orders", "from_column": "user_id", "to_table": "users", "to_column": "id"},
            {"from_table": "shipments", "from_column": "order_id", "to_table": "orders", "to_column": "id"},
        ],
    })


def generate(text: str, schema: SchemaContext | None, dialect: str = "postgres") -> NL2SQLResult:
    return NL2SQLGenerator().generate(text, dialect, schema=schema)


def body(result: NL2SQLResult) -> str:
    assert result.success, result.explanation
    assert result.sql is not None
    return result.sql.split("\n", 1)[1]


def test_in_subquery_ordinary_where(schema: SchemaContext) -> None:
    result = generate(
        "show orders.id from orders where orders.user_id IN (SELECT users.id FROM users WHERE users.status = 'active')",
        schema,
    )
    assert "WHERE orders.user_id IN (SELECT users.id FROM users WHERE users.status = 'active')" in body(result)


def test_not_in_subquery_preserves_native_sql(schema: SchemaContext) -> None:
    result = generate(
        "show orders.id from orders where orders.user_id NOT IN (SELECT users.id FROM users WHERE users.status = 'active')",
        schema,
    )
    assert "NOT IN (SELECT users.id FROM users WHERE users.status = 'active')" in body(result)
    assert "NOT EXISTS" not in body(result)


@pytest.mark.parametrize(
    "outer_expression, inner_expression",
    [
        ("LOWER(orders.status)", "users.status"),
        ("ABS(orders.amount)", "users.id"),
    ],
)
def test_outer_function_expression_in_subquery(outer_expression: str, inner_expression: str, schema: SchemaContext) -> None:
    result = generate(
        f"show orders.id from orders where {outer_expression} IN (SELECT {inner_expression} FROM users)",
        schema,
    )
    assert f"{outer_expression} IN (SELECT {inner_expression} FROM users)" in body(result)


def test_outer_function_expression_with_inner_alias(schema: SchemaContext) -> None:
    result = generate(
        "show orders.id from orders where LOWER(orders.status) IN (SELECT u.status FROM users AS u)",
        schema,
    )
    assert "LOWER(orders.status) IN (SELECT u.status FROM users AS u)" in body(result)


@pytest.mark.parametrize("outer_expression", ["LOWER(orders.status)", "ABS(orders.amount)"])
def test_outer_function_expression_not_in_preserves_native_semantics(outer_expression: str, schema: SchemaContext) -> None:
    result = generate(
        f"show orders.id from orders where {outer_expression} NOT IN (SELECT users.status FROM users)",
        schema,
    )
    assert f"{outer_expression} NOT IN (SELECT users.status FROM users)" in body(result)
    assert "NOT EXISTS" not in body(result)


def test_one_edge_physical_in_subquery_is_supported(schema: SchemaContext) -> None:
    result = generate(
        "show users.id joined with orders where orders.user_id IN (SELECT users.id FROM users)",
        schema,
    )
    assert result.success, result.explanation
    assert "WHERE orders.user_id IN (SELECT users.id FROM users)" in body(result)


def test_in_subquery_inner_alias_and_expression(schema: SchemaContext) -> None:
    result = generate(
        "show orders.id from orders where orders.user_id + 1 IN "
        "(SELECT ABS(u.id) FROM users AS u WHERE LOWER(u.status) = 'active')",
        schema,
    )
    assert "orders.user_id + 1 IN (SELECT ABS(u.id) FROM users AS u WHERE LOWER(u.status) = 'active')" in body(result)


def test_in_subquery_inner_where_boolean_expression(schema: SchemaContext) -> None:
    result = generate(
        "show orders.id from orders where orders.user_id IN "
        "(SELECT u.id FROM users AS u WHERE (u.status = 'active' OR NOT u.status IS NULL) AND u.id + 1 > 0)",
        schema,
    )
    assert result.success
    assert "IN (SELECT u.id FROM users AS u WHERE" in body(result)


def test_in_subquery_physical_inner_chain(schema: SchemaContext) -> None:
    result = generate(
        "show users.id and users.status joined with orders joined with shipments "
        "where orders.user_id IN (SELECT users.id FROM users WHERE users.status = 'active')",
        schema,
    )
    assert "WHERE orders.user_id IN (SELECT users.id FROM users WHERE users.status = 'active')" in body(result)


def test_left_base_owner_in_subquery_goes_to_where(schema: SchemaContext) -> None:
    result = generate(
        "show users.id left joined with orders left joined with shipments "
        "where users.id IN (SELECT orders.user_id FROM orders WHERE orders.status = 'paid')",
        schema,
    )
    assert "WHERE users.id IN (SELECT orders.user_id FROM orders WHERE orders.status = 'paid')" in body(result)


def test_left_joined_owner_in_subquery_goes_to_join_on(schema: SchemaContext) -> None:
    result = generate(
        "show users.id left joined with orders left joined with shipments "
        "where orders.user_id IN (SELECT users.id FROM users WHERE users.status = 'active')",
        schema,
    )
    assert "LEFT JOIN orders ON users.id = orders.user_id AND orders.user_id IN" in body(result)


def test_left_cross_owner_in_subquery_fails_closed(schema: SchemaContext) -> None:
    result = generate(
        "show users.id left joined with orders left joined with shipments "
        "where users.id + orders.user_id IN (SELECT users.id FROM users)", schema,
    )
    assert result.success is False
    assert result.sql is None


@pytest.mark.parametrize("text", [
    "show orders.id from orders where orders.user_id IN (SELECT users.id, users.status FROM users)",
    "show orders.id from orders where orders.user_id IN (SELECT * FROM users)",
    "show orders.id from orders where orders.user_id IN (SELECT users.id FROM users JOIN orders ON users.id = orders.user_id)",
    "show orders.id from orders where orders.user_id IN (SELECT users.id FROM users UNION SELECT orders.id FROM orders)",
    "show orders.id from orders where orders.user_id IN (SELECT users.id FROM users GROUP BY users.id)",
    "show orders.id from orders where orders.user_id IN (SELECT users.id FROM users ORDER BY users.id)",
    "show orders.id from orders where orders.user_id IN (SELECT COUNT(*) FROM users)",
    "show orders.id from orders where orders.user_id IN (SELECT users.id FROM users WHERE users.id IN (SELECT orders.id FROM orders))",
    "show orders.id from orders where orders.user_id IN (SELECT users.id FROM users AS orders)",
    "show orders.id from orders where orders.user_id IN (SELECT missing.id FROM missing)",
    "show orders.id from orders where (SELECT users.id FROM users) = orders.user_id",
])
def test_in_subquery_unsupported_scope_and_shape_fails_closed(text: str, schema: SchemaContext) -> None:
    result = generate(text, schema)
    assert result.success is False
    assert result.sql is None


def test_scalar_in_list_regression(schema: SchemaContext) -> None:
    result = generate("show orders.id from orders where orders.status IN ('paid', 'pending')", schema)
    assert result.success
    assert "status IN ('paid', 'pending')" in body(result)


def test_exists_regression(schema: SchemaContext) -> None:
    result = generate("show users.id from users where EXISTS (SELECT 1 FROM orders WHERE orders.status = 'paid')", schema)
    assert result.success
    assert "EXISTS (SELECT 1 FROM orders" in body(result)


def test_natural_language_path_regression(schema: SchemaContext) -> None:
    result = generate("users who have orders", schema)
    assert result.success
    assert result.sql is not None and "EXISTS" in result.sql


@pytest.mark.parametrize("text", [
    "show users.id right joined with orders where users.id IN (SELECT orders.user_id FROM orders)",
    "show users.id from users where orders.id IN (SELECT users.id FROM users)",
])
def test_in_subquery_schema_boundaries_fail_closed(text: str, schema: SchemaContext) -> None:
    result = generate(text, None if "IN (SELECT" in text and text.startswith("show orders") else schema)
    assert result.success is False
    assert result.sql is None


def test_correlated_in_inner_and_not_in(schema: SchemaContext) -> None:
    for operator in ("IN", "NOT IN"):
        result = generate(
            "show orders.id from orders where orders.user_id "
            f"{operator} (SELECT users.id FROM users WHERE users.id = orders.user_id)",
            schema,
        )
        assert result.success, result.explanation
        assert f"{operator} (SELECT users.id FROM users WHERE users.id = orders.user_id)" in body(result)


def test_correlated_in_left_base_owner_goes_to_where(schema: SchemaContext) -> None:
    result = generate(
        "show users.id left joined with orders where users.id IN "
        "(SELECT o.user_id FROM orders AS o WHERE o.status = 'paid' AND o.user_id = users.id)",
        schema,
    )
    assert result.success, result.explanation
    assert "WHERE users.id IN" in body(result)


def test_correlated_in_left_joined_owner_goes_to_on(schema: SchemaContext) -> None:
    result = generate(
        "show users.id left joined with orders where orders.user_id IN "
        "(SELECT u.id FROM users AS u WHERE u.status = 'active' AND u.id = orders.user_id)",
        schema,
    )
    assert result.success, result.explanation
    assert "LEFT JOIN orders ON users.id = orders.user_id AND orders.user_id IN" in body(result)


def test_correlated_in_left_cross_owner_fails_closed(schema: SchemaContext) -> None:
    result = generate(
        "show users.id left joined with orders where orders.user_id IN "
        "(SELECT u.id FROM users AS u WHERE u.id = users.id AND u.status = orders.status)",
        schema,
    )
    assert result.success is False
    assert result.sql is None


def test_correlated_in_inner_cross_owner_stays_where(schema: SchemaContext) -> None:
    result = generate(
        "show users.id joined with orders where orders.user_id IN "
        "(SELECT s.id FROM shipments AS s WHERE s.order_id = orders.id AND s.id = users.id)",
        schema,
    )
    assert result.success, result.explanation
    assert "WHERE orders.user_id IN" in body(result)


@pytest.mark.parametrize("dialect", DIALECTS)
def test_in_subquery_sql_parseable_in_every_dialect(dialect: str, schema: SchemaContext) -> None:
    result = generate(
        "show orders.id from orders where orders.user_id IN (SELECT users.id FROM users WHERE users.status = 'active')",
        schema,
        dialect,
    )
    assert sqlglot.parse_one(body(result), read=dialect) is not None


def test_in_subquery_runtime_sqlite(schema: SchemaContext) -> None:
    result = generate(
        "show orders.id from orders where orders.user_id IN (SELECT users.id FROM users WHERE users.status = 'active')",
        schema,
    )
    sql = body(result)
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.executescript(
            "CREATE TABLE users(id INTEGER, status TEXT);"
            "CREATE TABLE orders(id INTEGER, user_id INTEGER, status TEXT);"
            "INSERT INTO users VALUES (1, 'active'), (2, 'inactive');"
            "INSERT INTO orders VALUES (10, 1, 'paid'), (20, 2, 'paid'), (30, 1, 'pending');"
        )
        assert connection.execute(sql).fetchall() == [(10,), (30,)]


def test_in_subquery_deterministic(schema: SchemaContext) -> None:
    text = "show orders.id from orders where orders.user_id NOT IN (SELECT users.id FROM users WHERE users.status = 'active')"
    first = generate(text, schema)
    second = generate(text, schema)
    assert first.sql == second.sql
    assert first.explanation == second.explanation
    assert first.evidence == second.evidence


def test_one_edge_inner_in_subquery(schema: SchemaContext) -> None:
    result = generate(
        "show users.id joined with orders where orders.user_id IN "
        "(SELECT users.id FROM users WHERE users.status = 'active')",
        schema,
    )
    assert "WHERE orders.user_id IN (SELECT users.id FROM users WHERE users.status = 'active')" in body(result)


def test_one_edge_inner_not_in_subquery(schema: SchemaContext) -> None:
    result = generate(
        "show users.id joined with orders where orders.user_id NOT IN "
        "(SELECT users.id FROM users WHERE users.status = 'active')",
        schema,
    )
    assert "WHERE orders.user_id NOT IN (SELECT users.id FROM users WHERE users.status = 'active')" in body(result)


def test_one_edge_left_joined_in_subquery_goes_to_on(schema: SchemaContext) -> None:
    result = generate(
        "show users.id left joined with orders where orders.user_id IN "
        "(SELECT users.id FROM users WHERE users.status = 'active')",
        schema,
    )
    assert "LEFT JOIN orders ON users.id = orders.user_id AND orders.user_id IN" in body(result)


@pytest.mark.parametrize("suffix", [
    "SELECT users.id FROM users AS u WHERE u.status = 'active'",
    "SELECT u.id FROM users AS u WHERE users.status = 'active'",
    "SELECT u.id FROM users AS users WHERE users.status = 'active'",
])
def test_inner_alias_scope_is_enforced_on_one_edge(suffix: str, schema: SchemaContext) -> None:
    result = generate(
        f"show users.id joined with orders where orders.user_id IN ({suffix})", schema,
    )
    assert result.success is (suffix.startswith("SELECT u.id FROM users AS u WHERE u.status"))


def test_inner_alias_scope_is_enforced_on_multi_hop(schema: SchemaContext) -> None:
    result = generate(
        "show users.id joined with orders joined with shipments where "
        "orders.user_id IN (SELECT u.id FROM users AS u WHERE users.status = 'active')",
        schema,
    )
    assert result.success is False
    assert result.sql is None

