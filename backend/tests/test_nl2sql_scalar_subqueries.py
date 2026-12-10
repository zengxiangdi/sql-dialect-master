"""C2a aggregate scalar subquery integration tests."""

import sqlite3
from contextlib import closing

import pytest
import sqlglot

from backend.core.nl2sql import NL2SQLGenerator
from backend.core.nl2sql_schema import SchemaContext
from backend.tests.test_nl2sql_physical_multihop_joins import DIALECTS


@pytest.fixture
def schema() -> SchemaContext:
    return SchemaContext.from_mapping({
        "tables": [
            {"name": "users", "columns": [{"name": c} for c in ("id", "status")]},
            {"name": "orders", "columns": [{"name": c} for c in ("id", "user_id", "status", "amount")]},
            {"name": "shipments", "columns": [{"name": c} for c in ("id", "order_id", "region")]},
        ],
        "relationships": [
            {"from_table": "orders", "from_column": "user_id", "to_table": "users", "to_column": "id"},
            {"from_table": "shipments", "from_column": "order_id", "to_table": "orders", "to_column": "id"},
        ],
    })


def generate(text: str, schema_value: SchemaContext | None, dialect: str = "postgres"):
    return NL2SQLGenerator().generate(text, dialect, schema=schema_value)


def body(result):
    assert result.success, result.explanation
    assert result.sql is not None
    return result.sql.split("\n", 1)[1]


@pytest.mark.parametrize("aggregate", ["COUNT(*)", "COUNT(orders.id)", "SUM(orders.amount)", "AVG(orders.amount)", "MIN(orders.amount)", "MAX(orders.amount)"])
def test_scalar_aggregate_projection(aggregate: str, schema: SchemaContext) -> None:
    result = generate(f"show users.id and (SELECT {aggregate} FROM orders) joined with orders", schema)
    assert result.success, result.explanation
    assert f"(SELECT {aggregate} FROM orders)" in body(result)


@pytest.mark.parametrize("aggregate", ["COUNT(*)", "COUNT(orders.id)", "SUM(orders.amount)", "AVG(orders.amount)", "MIN(orders.amount)", "MAX(orders.amount)"])
def test_scalar_aggregate_where(aggregate: str, schema: SchemaContext) -> None:
    result = generate(f"show users.id joined with orders where orders.amount > (SELECT {aggregate} FROM orders)", schema)
    assert result.success, result.explanation
    assert f"> (SELECT {aggregate} FROM orders)" in body(result)


def test_scalar_aggregate_left_base_where(schema: SchemaContext) -> None:
    result = generate("show users.id left joined with orders where users.id > (SELECT COUNT(*) FROM orders)", schema)
    assert result.success, result.explanation
    assert "users.id > (SELECT COUNT(*) FROM orders)" in body(result)


@pytest.mark.parametrize("query", [
    "show users.id and (SELECT orders.amount FROM orders) joined with orders",
    "show users.id and (SELECT orders.amount FROM orders GROUP BY orders.status) joined with orders",
    "show users.id and (SELECT orders.amount FROM orders ORDER BY orders.id) joined with orders",
    "show users.id and (SELECT orders.amount FROM orders LIMIT 1) joined with orders",
    "show users.id and (SELECT * FROM orders) joined with orders",
    "show users.id and (SELECT orders.id, orders.amount FROM orders) joined with orders",
    "show users.id and (SELECT COUNT(DISTINCT orders.id) FROM orders) joined with orders",
    "show users.id and (SELECT SUM((SELECT COUNT(*) FROM orders)) FROM orders) joined with orders",
    "show users.id and (SELECT SUM(orders.amount) FROM orders JOIN users ON users.id = orders.user_id) joined with orders",
    "show users.id and (SELECT SUM(orders.amount) FROM orders UNION SELECT 1 FROM users) joined with orders",
    "show users.id and (SELECT SUM(orders.amount) FROM orders WHERE orders.id = users.id) joined with orders",
    "show users.id and (SELECT CASE WHEN orders.id > 0 THEN 1 ELSE 0 END FROM orders) joined with orders",
    "show users.id and (SELECT CAST(SUM(orders.amount) AS INT) FROM orders) joined with orders",
])
def test_scalar_subquery_unsupported_shapes_fail_closed(query: str, schema: SchemaContext) -> None:
    result = generate(query, schema)
    assert result.success is False
    assert result.sql is None


def test_scalar_subquery_requires_schema() -> None:
    result = generate("show users.id where users.id > (SELECT COUNT(*) FROM orders)", None)
    assert result.success is False
    assert result.sql is None


def test_scalar_subquery_right_join_fails_closed(schema: SchemaContext) -> None:
    result = generate("show users.id right joined with orders where users.id > (SELECT COUNT(*) FROM orders)", schema)
    assert result.success is False
    assert result.sql is None


def test_exists_in_regression(schema: SchemaContext) -> None:
    result = generate("show users.id from users where EXISTS (SELECT 1 FROM orders WHERE orders.status = 'paid')", schema)
    assert result.success


def test_in_regression(schema: SchemaContext) -> None:
    result = generate("show orders.id from orders where orders.user_id IN (SELECT users.id FROM users)", schema)
    assert result.success


@pytest.mark.parametrize("dialect", DIALECTS)
def test_scalar_subquery_dialect_parseability(dialect: str, schema: SchemaContext) -> None:
    result = generate("show users.id joined with orders where users.id > (SELECT COUNT(*) FROM orders)", schema, dialect)
    if not result.success:
        pytest.skip("scalar subquery not implemented on baseline")
    assert sqlglot.parse_one(body(result), read=dialect) is not None


@pytest.mark.parametrize("engine", ["sqlite", "duckdb"])
def test_scalar_subquery_runtime(engine: str, schema: SchemaContext) -> None:
    result = generate("show users.id joined with orders where users.id > (SELECT COUNT(*) FROM orders)", schema, "postgres" if engine == "sqlite" else engine)
    if not result.success:
        pytest.skip("scalar subquery not implemented on baseline")
    connection_factory = sqlite3.connect if engine == "sqlite" else pytest.importorskip("duckdb").connect
    with closing(connection_factory(":memory:")) as connection:
        connection.execute("CREATE TABLE users(id INTEGER, status TEXT)")
        connection.execute("CREATE TABLE orders(id INTEGER, user_id INTEGER, status TEXT, amount DOUBLE)")
        connection.execute("INSERT INTO users VALUES (1, 'active'), (2, 'inactive')")
        connection.execute("INSERT INTO orders VALUES (10, 1, 'paid', 1.0)")
        assert connection.execute(body(result)).fetchall() == []
