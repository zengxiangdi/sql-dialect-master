"""Aggregate, grouping, and ordering expressions on physical join chains."""

import sqlite3
from contextlib import closing

import pytest
import sqlglot

from backend.core.nl2sql_schema import SchemaContext
from backend.tests.test_nl2sql_physical_multihop_joins import DIALECTS
from backend.tests.test_nl2sql_projection_expressions import generate, sql_body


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

INNER_CHAIN = (
    "FROM users\n"
    "INNER JOIN orders ON users.id = orders.user_id\n"
    "INNER JOIN shipments ON orders.id = shipments.order_id"
)


@pytest.mark.parametrize("function", ["sum", "avg", "min", "max"])
def test_aggregate_expression_arithmetic(function: str, schema: SchemaContext) -> None:
    result = generate(f"show {function}(users.id + orders.amount * 2) joined with orders joined with shipments", schema)
    assert sql_body(result) == f"SELECT {function.upper()}(users.id + orders.amount * 2)\n{INNER_CHAIN}"


def test_aggregate_expression_nested_functions_in_direct_join(schema: SchemaContext) -> None:
    result = generate("show max(round(abs(orders.amount), 2)) joined with users", schema)
    assert sql_body(result) == (
        "SELECT MAX(ROUND(ABS(orders.amount), 2))\n"
        "FROM orders\n"
        "INNER JOIN users ON orders.user_id = users.id"
    )


def test_left_no_alias_projection_expression_uses_canonical_qualifier(schema: SchemaContext) -> None:
    result = generate(
        "show orders.amount + 1 left joined with orders left joined with shipments", schema,
    )
    assert sql_body(result) == (
        "SELECT orders.amount + 1\n"
        "FROM users\n"
        "LEFT JOIN orders ON users.id = orders.user_id\n"
        "LEFT JOIN shipments ON orders.id = shipments.order_id"
    )


def test_left_no_alias_aggregate_expression_uses_canonical_qualifier(schema: SchemaContext) -> None:
    result = generate(
        "show sum(orders.amount * 1.2) left joined with orders left joined with shipments", schema,
    )
    assert sql_body(result) == (
        "SELECT SUM(orders.amount * 1.2)\n"
        "FROM users\n"
        "LEFT JOIN orders ON users.id = orders.user_id\n"
        "LEFT JOIN shipments ON orders.id = shipments.order_id"
    )


def test_left_no_alias_group_expression_uses_canonical_qualifier(schema: SchemaContext) -> None:
    result = generate(
        "show lower(orders.status) and count left joined with orders left joined with shipments "
        "group by lower(orders.status)", schema,
    )
    assert sql_body(result) == (
        "SELECT LOWER(orders.status), COUNT(*) AS count\n"
        "FROM users\n"
        "LEFT JOIN orders ON users.id = orders.user_id\n"
        "LEFT JOIN shipments ON orders.id = shipments.order_id\n"
        "GROUP BY LOWER(orders.status)"
    )


def test_left_no_alias_order_expression_uses_canonical_qualifier(schema: SchemaContext) -> None:
    result = generate(
        "show orders.amount + 1 left joined with orders left joined with shipments "
        "order by orders.amount + 1 desc", schema,
    )
    assert sql_body(result).endswith("ORDER BY orders.amount + 1 DESC")


def test_left_base_expression_without_alias_regression(schema: SchemaContext) -> None:
    result = generate(
        "show lower(users.status) left joined with orders left joined with shipments", schema,
    )
    assert result.success


def test_left_cross_owner_expression_without_alias_stays_fail_closed(schema: SchemaContext) -> None:
    result = generate(
        "show users.id + orders.amount left joined with orders left joined with shipments", schema,
    )
    assert result.success is False
    assert result.sql is None


def test_group_projection_identity_uses_bound_expression(schema: SchemaContext) -> None:
    result = generate(
        "show orders.amount + 1 joined with orders joined with shipments group by (AMOUNT + 1)", schema,
    )
    sql = sql_body(result)
    assert sql.startswith(f"SELECT orders.amount + 1\n{INNER_CHAIN}\n")
    grouped = sqlglot.parse_one(sql, read="postgres").args["group"].expressions[0].unnest()
    assert grouped.sql() == "orders.amount + 1"


def test_group_and_order_expressions_keep_source_order(schema: SchemaContext) -> None:
    result = generate(
        "show lower(users.status) and round(orders.amount, 2) and sum(orders.amount * 2) "
        "joined with orders joined with shipments "
        "group by round(orders.amount, 2) and lower(users.status) "
        "order by lower(users.status) desc, round(orders.amount, 2) asc",
        schema,
    )
    assert sql_body(result) == (
        f"SELECT LOWER(users.status), ROUND(orders.amount, 2), SUM(orders.amount * 2)\n{INNER_CHAIN}\n"
        "GROUP BY ROUND(orders.amount, 2), LOWER(users.status)\n"
        "ORDER BY LOWER(users.status) DESC, ROUND(orders.amount, 2) ASC"
    )


def test_inner_group_and_order_expression_can_use_multiple_owners(schema: SchemaContext) -> None:
    result = generate(
        "show users.id + orders.amount joined with orders joined with shipments "
        "group by users.id + orders.amount order by users.id + orders.amount desc",
        schema,
    )
    assert sql_body(result) == (
        f"SELECT users.id + orders.amount\n{INNER_CHAIN}\n"
        "GROUP BY users.id + orders.amount\nORDER BY users.id + orders.amount DESC"
    )


def test_order_expression_can_use_table_aliases(schema: SchemaContext) -> None:
    result = generate(
        "show u.status from users as u joined with orders as o order by o.amount * 1.2 desc",
        schema,
    )
    assert sql_body(result) == (
        "SELECT u.status\nFROM users AS u\nINNER JOIN orders AS o ON u.id = o.user_id\n"
        "ORDER BY o.amount * 1.2 DESC"
    )


def test_distinct_expression_and_ordering(schema: SchemaContext) -> None:
    result = generate(
        "show distinct lower(users.status) joined with orders joined with shipments order by lower(users.status)",
        schema,
    )
    assert sql_body(result) == (
        f"SELECT DISTINCT LOWER(users.status)\n{INNER_CHAIN}\nORDER BY LOWER(users.status) ASC"
    )


@pytest.mark.parametrize("count_order", ["count", "count(*)"])
def test_count_star_with_group_expression(count_order: str, schema: SchemaContext) -> None:
    result = generate(
        "show lower(users.status) and count(*) joined with orders joined with shipments "
        f"group by lower(users.status) order by {count_order} desc",
        schema,
    )
    assert sql_body(result) == (
        f"SELECT LOWER(users.status), COUNT(*) AS count\n{INNER_CHAIN}\n"
        "GROUP BY LOWER(users.status)\nORDER BY COUNT(*) DESC"
    )


def test_scalar_aggregate_alias_and_count_ordering_regression(schema: SchemaContext) -> None:
    result = generate(
        "show users.status as label and count(orders.id) joined with orders joined with shipments "
        "group by users.status order by count desc",
        schema,
    )
    assert sql_body(result) == (
        f"SELECT users.status AS label, COUNT(orders.id) AS count\n{INNER_CHAIN}\n"
        "GROUP BY users.status\nORDER BY COUNT DESC"
    )


@pytest.mark.parametrize("text", [
    "show orders.amount + 1 joined with orders joined with shipments group by orders.amount",
    "show orders.amount + 1 joined with orders joined with shipments group by 1 + orders.amount",
    "show orders.amount + (1 + 2) joined with orders joined with shipments group by (orders.amount + 1) + 2",
    "show users.id + 1 as next_id joined with orders joined with shipments group by users.id + 1",
    "show users.id as output_id and sum(output_id + 1) joined with orders joined with shipments group by users.id",
    "show users.id as output_id joined with orders joined with shipments group by output_id + 1",
    "show users.id as output_id joined with orders joined with shipments order by output_id + 1",
    "show users.* and users.id + 1 joined with orders joined with shipments group by users.id + 1",
    "show sum(users.id + orders.amount) left joined with orders left joined with shipments",
    "show users.id left joined with orders left joined with shipments group by users.id, users.id + orders.amount",
    "show users.id left joined with orders left joined with shipments order by users.id + orders.amount",
    "show users.id right joined with orders order by users.id + 1",
    "show users.id joined with orders joined with shipments order by sum(orders.amount * 2)",
    "show users.id joined with orders joined with shipments order by abs(id)",
    "show users.id joined with orders joined with shipments order by abs(orders.missing)",
    "show users.id joined with orders joined with shipments order by orders.amount * 2 as adjusted",
    "show users.id joined with orders joined with shipments where lower(orders.status) like 'p%' order by users.id + 1",
    "show users.id joined with orders joined with shipments order by lower('unterminated)",
    "show users.id joined with orders joined with shipments order by users.id + 1 /* unterminated",
    "show users.id joined with orders joined with shipments order by users.id + 1; select 1",
])
def test_aggregate_group_order_expression_rejects_unsupported_query(text: str, schema: SchemaContext) -> None:
    result = generate(text, schema)
    assert result.success is False
    assert result.sql is None


@pytest.mark.parametrize("projection", [
    "sum(foo(users.id))",
    "sum(round(users.id, 1, 2))",
    "sum(max(users.id) + 1)",
    "count(distinct users.id + 1)",
    "sum(case when users.id > 1 then 2 else 3 end)",
    "sum((select min(id) from users))",
    "sum(cast(users.id as int))",
    "min(date '2026-12-03')",
    "sum(coalesce(users.id, 0))",
    "sum(users.id + 1) over (partition by users.status)",
])
def test_aggregate_argument_rejects_unsupported_expression(projection: str, schema: SchemaContext) -> None:
    result = generate(f"show {projection} joined with orders joined with shipments", schema)
    assert result.success is False
    assert result.sql is None


@pytest.mark.parametrize("text", [
    "show sum(users.id + 1) joined with orders",
    "show users.id joined with orders group by users.id * 2",
    "show users.id joined with orders order by lower(users.status)",
])
def test_aggregate_group_order_expression_requires_schema(text: str) -> None:
    result = generate(text, None)
    assert result.success is False
    assert result.sql is None


@pytest.mark.parametrize("dialect", DIALECTS)
def test_aggregate_group_order_expression_parses_in_every_dialect(dialect: str, schema: SchemaContext) -> None:
    result = generate(
        "show lower(users.status) and sum(orders.amount * 1.2) joined with orders joined with shipments "
        "group by lower(users.status) order by lower(users.status) desc",
        schema,
        dialect,
    )
    statement = sqlglot.parse_one(sql_body(result), read=dialect)
    assert len(statement.expressions) == 2
    assert len(statement.args["group"].expressions) == 1
    assert len(statement.args["order"].expressions) == 1


@pytest.mark.parametrize("engine", ["sqlite", "duckdb"])
def test_left_nullable_expression_runtime(engine: str, schema: SchemaContext) -> None:
    text = (
        "show round(orders.amount + 1, 0) and sum(orders.amount * 2) "
        "from users as u left joined with orders left joined with shipments "
        "where u.status = 'active' and orders.status = 'paid' "
        "group by round(orders.amount + 1, 0) order by round(orders.amount + 1, 0) desc"
    )
    result = generate(text, schema, "postgres" if engine == "sqlite" else "duckdb")
    sql = sql_body(result)
    assert sql == (
        "SELECT ROUND(orders.amount + 1, 0), SUM(orders.amount * 2)\n"
        "FROM users AS u\n"
        "LEFT JOIN orders ON u.id = orders.user_id AND orders.status = 'paid'\n"
        "LEFT JOIN shipments ON orders.id = shipments.order_id\n"
        "WHERE u.status = 'active'\n"
        "GROUP BY ROUND(orders.amount + 1, 0)\n"
        "ORDER BY ROUND(orders.amount + 1, 0) DESC"
    )

    connect = sqlite3.connect if engine == "sqlite" else pytest.importorskip("duckdb").connect
    with closing(connect(":memory:")) as connection:
        connection.execute("CREATE TABLE users(id INTEGER, status VARCHAR)")
        connection.execute("CREATE TABLE orders(id INTEGER, user_id INTEGER, status VARCHAR, amount DOUBLE)")
        connection.execute("CREATE TABLE shipments(id INTEGER, order_id INTEGER, region VARCHAR)")
        connection.execute("INSERT INTO users VALUES (1, 'active'), (2, 'active'), (3, 'active'), (4, 'inactive')")
        connection.execute(
            "INSERT INTO orders VALUES (10, 1, 'paid', 1.25), (11, 1, 'paid', 1.125), "
            "(20, 2, 'paid', 4.25), (30, 3, 'pending', 3), (40, 4, 'paid', 8)"
        )

        assert connection.execute(sql).fetchall() == [(5.0, 8.5), (2.0, 4.75), (None, None)]


def test_grouped_expression_sql_and_evidence_are_deterministic(schema: SchemaContext) -> None:
    text = (
        "show lower(users.status) and sum(orders.amount + 2) joined with orders joined with shipments "
        "group by lower(users.status) order by lower(users.status)"
    )
    first = generate(text, schema)
    second = generate(text, schema)
    assert sql_body(first) == sql_body(second)
    assert first.evidence == second.evidence
