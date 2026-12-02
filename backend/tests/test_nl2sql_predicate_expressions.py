"""Schema-aware predicate expressions and LEFT owner placement."""

import pytest
import sqlglot

from backend.core.nl2sql import NL2SQLGenerator, NL2SQLResult
from backend.core.nl2sql_schema import SchemaContext
from backend.tests.test_nl2sql_physical_multihop_joins import DIALECTS


@pytest.fixture
def schema() -> SchemaContext:
    columns = {
        "users": ("status", "id"),
        "orders": ("user_id", "status", "id", "amount"),
        "shipments": ("id", "order_id", "region"),
    }
    return SchemaContext.from_mapping({
        "tables": [
            {"name": table, "columns": [{"name": name} for name in names], "primary_key": ["id"]}
            for table, names in columns.items()
        ],
        "relationships": [
            {"from_table": source, "from_column": "id", "to_table": target, "to_column": key}
            for source, target, key in (
                ("users", "orders", "user_id"),
                ("orders", "shipments", "order_id"),
            )
        ],
    })


def generate(text: str, schema: SchemaContext | None, dialect: str = "postgres") -> NL2SQLResult:
    return NL2SQLGenerator().generate(text, dialect, schema=schema)


def sql_body(result: NL2SQLResult) -> str:
    assert result.success, result.explanation
    assert result.sql is not None
    return result.sql.split("\n", 1)[1]


@pytest.mark.parametrize("text, expected", [
    (
        "show users.status and users.id joined with orders where orders.amount + 1 > 5",
        "SELECT users.status, users.id\nFROM users\nINNER JOIN orders ON users.id = orders.user_id\nWHERE orders.amount + 1 > 5",
    ),
    (
        "show users.status and users.id joined with orders where lower(orders.status) = 'paid'",
        "SELECT users.status, users.id\nFROM users\nINNER JOIN orders ON users.id = orders.user_id\nWHERE LOWER(orders.status) = 'paid'",
    ),
    (
        "show users.status and users.id joined with orders where orders.amount + 1 IS NULL",
        "SELECT users.status, users.id\nFROM users\nINNER JOIN orders ON users.id = orders.user_id\nWHERE orders.amount + 1 IS NULL",
    ),
    (
        "show users.status and users.id joined with orders where users.id + 1 = orders.amount * 2",
        "SELECT users.status, users.id\nFROM users\nINNER JOIN orders ON users.id = orders.user_id\nWHERE users.id + 1 = orders.amount * 2",
    ),
])
def test_inner_predicate_expression_sql(text: str, expected: str, schema: SchemaContext) -> None:
    assert sql_body(generate(text, schema)) == expected


def test_left_joined_expression_is_kept_in_on(schema: SchemaContext) -> None:
    result = generate(
        "show users.status and users.id left joined with orders where orders.amount + 1 > 5",
        schema,
    )
    assert sql_body(result) == (
        "SELECT users.status, users.id\n"
        "FROM users\n"
        "LEFT JOIN orders ON users.id = orders.user_id AND orders.amount + 1 > 5"
    )


def test_left_base_expression_remains_where(schema: SchemaContext) -> None:
    result = generate(
        "show users.status and users.id left joined with orders where users.id + 1 > 1",
        schema,
    )
    assert sql_body(result) == (
        "SELECT users.status, users.id\n"
        "FROM users\n"
        "LEFT JOIN orders ON users.id = orders.user_id\n"
        "WHERE users.id + 1 > 1"
    )


def test_left_target_expression_uses_target_on(schema: SchemaContext) -> None:
    result = generate(
        "show users.status and users.id left joined with orders left joined with shipments "
        "where shipments.region = lower('east')",
        schema,
    )
    assert sql_body(result).endswith(
        "LEFT JOIN shipments ON orders.id = shipments.order_id AND shipments.region = LOWER('east')"
    )


def test_left_cross_owner_expression_fails_closed(schema: SchemaContext) -> None:
    result = generate(
        "show users.status and users.id left joined with orders where users.id + orders.amount > 5",
        schema,
    )
    assert result.success is False
    assert result.sql is None


def test_inner_cross_owner_function_expression_is_where(schema: SchemaContext) -> None:
    result = generate(
        "show users.status and users.id joined with orders where abs(users.id - orders.amount) > 1",
        schema,
    )
    assert sql_body(result).endswith("WHERE ABS(users.id - orders.amount) > 1")


def test_predicate_expression_respects_boolean_parentheses(schema: SchemaContext) -> None:
    result = generate(
        "show users.status and users.id left joined with orders where users.id > 0 "
        "and (orders.amount + 1 > 5 or orders.amount IS NULL)",
        schema,
    )
    assert sql_body(result).endswith(
        "LEFT JOIN orders ON users.id = orders.user_id "
        "AND (orders.amount + 1 > 5 OR orders.amount IS NULL)\n"
        "WHERE users.id > 0"
    )


@pytest.mark.parametrize("function", ["trim", "coalesce", "count"])
def test_predicate_expression_rejects_unsupported_function(function: str, schema: SchemaContext) -> None:
    result = generate(
        f"show users.status and users.id joined with orders where {function}(orders.amount) > 1",
        schema,
    )
    assert result.success is False
    assert result.sql is None


@pytest.mark.parametrize("expression", [
    "case when orders.amount > 0 then 1 else 0 end > 0",
    "orders.amount IN (orders.id + 1, 2)",
    "orders.amount BETWEEN users.id + 1 AND 5",
    "orders.status LIKE lower('p%')",
    "(select max(amount) from orders) > 1",
    "cast(orders.amount as int) > 1",
    "date '2026-01-01' = orders.status",
])
def test_predicate_expression_rejects_unsupported_shape(expression: str, schema: SchemaContext) -> None:
    result = generate(f"show users.status and users.id joined with orders where {expression}", schema)
    assert result.success is False
    assert result.sql is None


def test_predicate_expression_resolves_table_aliases(schema: SchemaContext) -> None:
    result = generate(
        "show u.status and u.id from users as u joined with orders as o "
        "where o.amount + 1 > 5",
        schema,
    )
    assert sql_body(result).endswith("WHERE o.amount + 1 > 5")


@pytest.mark.parametrize("dialect", DIALECTS)
def test_predicate_expression_serialization_is_parseable(dialect: str, schema: SchemaContext) -> None:
    result = generate(
        "show users.status and users.id joined with orders where lower(orders.status) = 'paid' "
        "and orders.amount + 1 > 5",
        schema,
        dialect,
    )
    sql = sql_body(result)
    assert sqlglot.parse_one(sql, read=dialect) is not None


def test_predicate_expression_requires_schema(schema: SchemaContext) -> None:
    result = generate("show users where amount + 1 > 5", None)
    assert result.success is False
    assert result.sql is None


def test_predicate_expression_is_null_placement(schema):
    inner = generate(
        "show users.status joined with orders where orders.amount is null",
        schema,
    )
    assert "WHERE orders.amount IS NULL" in sql_body(inner)

    not_null = generate(
        "show users.status joined with orders where orders.amount is not null",
        schema,
    )
    assert "WHERE orders.amount IS NOT NULL" in sql_body(not_null)

    left = generate(
        "show users.status left joined with orders where orders.amount is null",
        schema,
    )
    assert "AND orders.amount IS NULL" in sql_body(left)
    assert "WHERE orders.amount IS NULL" not in sql_body(left)

    base = generate(
        "show users.status left joined with orders where users.status is null",
        schema,
    )
    assert "WHERE users.status IS NULL" in sql_body(base)
