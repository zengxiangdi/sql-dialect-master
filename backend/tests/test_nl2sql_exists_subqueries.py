"""Schema-aware integration tests for raw EXISTS subqueries."""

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
            {"name": "users", "columns": [{"name": value} for value in ("id", "tenant_id", "status")]},
            {"name": "orders", "columns": [{"name": value} for value in ("id", "tenant_id", "user_id", "status", "amount")]},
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


def test_exists_in_schema_where(schema: SchemaContext) -> None:
    result = generate(
        "show users.id from users where EXISTS (SELECT 1 FROM orders WHERE orders.status = 'paid')",
        schema,
    )
    assert "WHERE EXISTS (SELECT 1 FROM orders WHERE orders.status = 'paid')" in body(result)


def test_not_exists_in_schema_where(schema: SchemaContext) -> None:
    result = generate(
        "show users.id from users where NOT EXISTS (SELECT 1 FROM orders WHERE orders.status = 'paid')",
        schema,
    )
    assert "WHERE NOT EXISTS (SELECT 1 FROM orders WHERE orders.status = 'paid')" in body(result)


def test_exists_in_physical_inner_where(schema: SchemaContext) -> None:
    result = generate(
        "show users.id and users.status joined with orders joined with shipments "
        "where EXISTS (SELECT 1 FROM shipments WHERE shipments.region = 'east')",
        schema,
    )
    assert "WHERE EXISTS (SELECT 1 FROM shipments WHERE shipments.region = 'east')" in body(result)


@pytest.mark.parametrize("prefix", ["", "NOT ", "(NOT "])
def test_exists_combines_with_outer_boolean_predicates(prefix: str, schema: SchemaContext) -> None:
    suffix = ")" if prefix == "(NOT " else ""
    result = generate(
        "show users.id from users where users.status = 'active' AND "
        f"{prefix}EXISTS (SELECT 1 FROM orders WHERE orders.status = 'paid'){suffix}",
        schema,
    )
    assert result.success
    assert "EXISTS (SELECT 1 FROM orders" in body(result)


def test_exists_inner_boolean_and_expression(schema: SchemaContext) -> None:
    result = generate(
        "show users.id from users where EXISTS (SELECT 1 FROM orders AS o WHERE "
        "(o.status = 'paid' OR NOT o.amount IS NULL) AND o.amount + 1 > 2)",
        schema,
    )
    assert "EXISTS (SELECT 1 FROM orders AS o WHERE" in body(result)
    assert "o.amount + 1 > 2" in body(result)


def test_exists_inner_alias_and_canonical_table_are_preserved(schema: SchemaContext) -> None:
    aliased = generate(
        "show users.id from users where EXISTS (SELECT 1 FROM orders AS o WHERE o.status = 'paid')",
        schema,
    )
    canonical = generate(
        "show users.id from users where EXISTS (SELECT 1 FROM orders WHERE orders.status = 'paid')",
        schema,
    )
    assert "FROM orders AS o" in body(aliased)
    assert "FROM orders WHERE" in body(canonical)


@pytest.mark.parametrize("outer_ref", ["users.id", "u.id"])
def test_correlated_exists_inner_outer_qualifier(outer_ref: str, schema: SchemaContext) -> None:
    base = "show users.id from users as u" if outer_ref == "u.id" else "show users.id from users"
    result = generate(
        f"{base} where EXISTS (SELECT 1 FROM orders WHERE orders.user_id = {outer_ref})",
        schema,
    )
    assert result.success
    assert "orders.user_id = users.id" in body(result)


def test_correlated_not_exists(schema: SchemaContext) -> None:
    result = generate(
        "show users.id from users where NOT EXISTS "
        "(SELECT 1 FROM orders AS o WHERE o.user_id = users.id)", schema,
    )
    assert result.success
    assert "NOT EXISTS" in body(result)


def test_correlated_exists_left_base_where(schema: SchemaContext) -> None:
    result = generate(
        "show users.id left joined with orders where EXISTS "
        "(SELECT 1 FROM orders AS o WHERE o.user_id = users.id)", schema,
    )
    assert result.success
    assert "WHERE EXISTS" in body(result)


def test_correlated_exists_left_joined_on(schema: SchemaContext) -> None:
    result = generate(
        "show users.id left joined with orders where EXISTS "
        "(SELECT 1 FROM users AS u WHERE u.id = orders.user_id)", schema,
    )
    assert result.success
    assert "LEFT JOIN orders ON users.id = orders.user_id AND EXISTS" in body(result)


@pytest.mark.parametrize("operator", ["IN", "NOT IN"])
def test_correlated_in_is_deferred_during_c1a(schema: SchemaContext, operator: str) -> None:
    result = generate(
        f"show users.id left joined with orders where orders.user_id {operator} "
        "(SELECT users.id FROM users WHERE users.id = orders.id)", schema,
    )
    assert result.success is False
    assert result.sql is None


def test_correlated_exists_left_cross_owner_fails_closed(schema: SchemaContext) -> None:
    result = generate(
        "show users.id left joined with orders where EXISTS "
        "(SELECT 1 FROM orders AS o WHERE o.user_id = users.id "
        "AND o.tenant_id = orders.tenant_id)", schema,
    )
    assert result.success is False
    assert result.sql is None


def test_correlated_exists_inner_cross_owner_stays_where(schema: SchemaContext) -> None:
    result = generate(
        "show users.id joined with orders where EXISTS "
        "(SELECT 1 FROM orders AS o WHERE o.user_id = users.id "
        "AND o.status = orders.status)", schema,
    )
    assert result.success
    assert "WHERE EXISTS" in body(result)
    assert "users.id" in body(result)
    assert "orders.status" in body(result)


@pytest.mark.parametrize("join_text", [
    "left joined with orders",
    "left joined with orders left joined with shipments",
])
def test_correlated_exists_left_cross_owner_is_rejected(join_text: str, schema: SchemaContext) -> None:
    result = generate(
        f"show users.id {join_text} where EXISTS (SELECT 1 FROM orders AS o "
        "WHERE o.user_id = users.id AND o.tenant_id = orders.tenant_id)",
        schema,
    )
    assert result.success is False
    assert result.sql is None


def test_correlated_exists_left_base_owner_exact_where(schema: SchemaContext) -> None:
    result = generate(
        "show users.id left joined with orders left joined with shipments where "
        "EXISTS (SELECT 1 FROM users AS u WHERE u.id = users.id)", schema,
    )
    assert result.success
    assert "WHERE EXISTS" in body(result)


def test_correlated_exists_left_joined_owner_exact_on(schema: SchemaContext) -> None:
    result = generate(
        "show users.id left joined with orders where "
        "EXISTS (SELECT 1 FROM users AS u WHERE u.id = orders.user_id)", schema,
    )
    assert result.success
    assert "LEFT JOIN orders ON users.id = orders.user_id AND EXISTS" in body(result)


@pytest.mark.parametrize("text", [
    "show users.id from users where EXISTS (SELECT users.id FROM orders WHERE orders.user_id = users.id)",
    "show users.id from users where EXISTS (SELECT 1 FROM orders AS users WHERE users.user_id = users.id)",
    "show users.id from users where EXISTS (SELECT 1 FROM orders WHERE orders.user_id = unknown.id)",
    "show users.id from users where EXISTS (SELECT 1 FROM orders WHERE orders.user_id = users.missing)",
])
def test_correlated_exists_scope_fail_closed(text: str, schema: SchemaContext) -> None:
    result = generate(text, schema)
    assert result.success is False
    assert result.sql is None


@pytest.mark.parametrize(
    "text",
    [
        "show users.id from users where EXISTS (SELECT 1 FROM orders WHERE orders.status = 'paid')",
        "show users.id from users where NOT EXISTS (SELECT 1 FROM orders WHERE orders.status = 'paid')",
    ],
)
def test_exists_sql_is_parseable_in_every_dialect(text: str, schema: SchemaContext) -> None:
    result = generate(text, schema)
    sql = body(result)
    for dialect in DIALECTS:
        assert sqlglot.parse_one(sql, read=dialect) is not None


@pytest.mark.parametrize(
    "text",
    [
        "show users.id from users where EXISTS (SELECT 1 FROM orders WHERE orders.user_id = other.id)",
        "show users.id from users where EXISTS (SELECT 1 FROM orders AS users WHERE users.user_id = users.id)",
        "show users.id from users where EXISTS (SELECT 1 FROM missing WHERE missing.id = users.id)",
        "show users.id from users where EXISTS (SELECT 1 FROM orders WHERE missing.id = orders.id)",
        "show users.id from users where EXISTS (SELECT * FROM orders)",
        "show users.id from users where EXISTS (SELECT orders.id, orders.status FROM orders)",
        "show users.id from users where orders.id IN (SELECT users.id FROM users)",
        "show users.id from users where (SELECT users.id FROM users) = users.id",
        "show users.id from users where EXISTS (SELECT 1 FROM orders WHERE EXISTS (SELECT 1 FROM users))",
        "show users.id from users where EXISTS (SELECT 1 FROM orders JOIN users ON orders.status = 'paid')",
        "show users.id from users where EXISTS (SELECT 1 FROM orders UNION SELECT 1 FROM users)",
        "show users.id from users where EXISTS (SELECT 1 FROM orders GROUP BY orders.status)",
        "show users.id from users where EXISTS (SELECT 1 FROM orders ORDER BY orders.id)",
        "show users.id from users where EXISTS (SELECT COUNT(*) FROM orders)",
    ],
)
def test_exists_unsupported_scope_and_shape_fails_closed(text: str, schema: SchemaContext) -> None:
    result = generate(text, schema)
    assert result.success is False
    assert result.sql is None


def test_exists_requires_schema(schema: SchemaContext) -> None:
    result = generate(
        "show users.id from users where EXISTS (SELECT 1 FROM orders WHERE orders.status = 'paid')",
        None,
    )
    assert result.success is False
    assert result.sql is None


def test_left_unowned_exists_fails_closed(schema: SchemaContext) -> None:
    result = generate(
        "show users.id left joined with orders left joined with shipments "
        "where EXISTS (SELECT 1 FROM orders WHERE orders.status = 'paid')",
        schema,
    )
    assert result.success is False
    assert result.sql is None


def test_right_exists_fails_closed(schema: SchemaContext) -> None:
    result = generate(
        "show users.id right joined with orders where EXISTS (SELECT 1 FROM orders)",
        schema,
    )
    assert result.success is False
    assert result.sql is None


def test_natural_language_exists_path_is_unchanged(schema: SchemaContext) -> None:
    result = generate("users who have orders", schema)
    assert result.success
    assert result.sql is not None
    assert "EXISTS" in result.sql
    assert "SELECT 1" in result.sql and "FROM orders" in result.sql


def test_exists_runtime_sqlite(schema: SchemaContext) -> None:
    result = generate(
        "show users.id from users where EXISTS (SELECT 1 FROM orders WHERE orders.status = 'paid')",
        schema,
    )
    sql = body(result)
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.executescript(
            "CREATE TABLE users(id INTEGER, status TEXT);"
            "CREATE TABLE orders(id INTEGER, user_id INTEGER, status TEXT);"
            "INSERT INTO users VALUES (1, 'active'), (2, 'inactive'), (3, 'active');"
            "INSERT INTO orders VALUES (10, 1, 'paid'), (20, 1, 'pending');"
        )
        assert connection.execute(sql).fetchall() == [(1,), (2,), (3,)]


def test_exists_sql_is_deterministic(schema: SchemaContext) -> None:
    text = "show users.id from users where NOT EXISTS (SELECT 1 FROM orders WHERE orders.status = 'paid')"
    first = generate(text, schema)
    second = generate(text, schema)
    assert first.sql == second.sql
    assert first.explanation == second.explanation
    assert first.evidence == second.evidence


def test_one_edge_inner_exists_subquery(schema: SchemaContext) -> None:
    result = generate(
        "show users.id joined with orders where EXISTS "
        "(SELECT 1 FROM shipments WHERE shipments.region = 'east')",
        schema,
    )
    assert "WHERE EXISTS (SELECT 1 FROM shipments WHERE shipments.region = 'east')" in body(result)


def test_one_edge_inner_not_exists_subquery(schema: SchemaContext) -> None:
    result = generate(
        "show users.id joined with orders where NOT EXISTS "
        "(SELECT 1 FROM shipments WHERE shipments.region = 'east')",
        schema,
    )
    assert "WHERE NOT EXISTS (SELECT 1 FROM shipments WHERE shipments.region = 'east')" in body(result)


def test_one_edge_left_exists_unowned_fails_closed(schema: SchemaContext) -> None:
    result = generate(
        "show users.id left joined with orders where EXISTS "
        "(SELECT 1 FROM shipments WHERE shipments.region = 'east')",
        schema,
    )
    assert result.success is False
    assert result.sql is None

