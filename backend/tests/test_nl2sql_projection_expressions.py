"""Projection expressions on schema-aware physical joins."""

import sqlite3
from contextlib import closing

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
        "packages": ("id", "shipment_id"),
        "items": ("id", "package_id"),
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
                ("shipments", "packages", "shipment_id"),
                ("packages", "items", "package_id"),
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
        "show orders.amount * 1.2 joined with users",
        "SELECT orders.amount * 1.2\nFROM orders\nINNER JOIN users ON orders.user_id = users.id",
    ),
    (
        "show lower(users.status) joined with orders",
        "SELECT LOWER(users.status)\nFROM users\nINNER JOIN orders ON users.id = orders.user_id",
    ),
    (
        "show users.status and orders.amount + 1 joined with orders",
        "SELECT users.status, orders.amount + 1\nFROM users\nINNER JOIN orders ON users.id = orders.user_id",
    ),
    (
        "show users.* and orders.amount * 1.2 joined with orders",
        (
            "SELECT users.id, users.status, orders.amount * 1.2\n"
            "FROM users\nINNER JOIN orders ON users.id = orders.user_id"
        ),
    ),
    (
        "show distinct lower(users.status) joined with orders",
        "SELECT DISTINCT LOWER(users.status)\nFROM users\nINNER JOIN orders ON users.id = orders.user_id",
    ),
])
def test_projection_expression_direct_sql(text: str, expected: str, schema: SchemaContext) -> None:
    assert sql_body(generate(text, schema)) == expected


def test_projection_expression_functions_and_source_order(schema: SchemaContext) -> None:
    result = generate(
        "show lower(users.status), upper(users.status) and abs(-(users.id + 1)), "
        "round(orders.amount /* and from shipments */, 2) "
        "joined with orders joined with shipments",
        schema,
    )

    assert sql_body(result).splitlines()[0] == (
        "SELECT LOWER(users.status), UPPER(users.status), ABS(-(users.id + 1)), ROUND(orders.amount, 2)"
    )


def test_projection_expression_quoted_delimiters_stay_inside_expression(schema: SchemaContext) -> None:
    result = generate(
        "show users.id and lower('FROM archives; AND O''Reilly, )') "
        "joined with orders joined with shipments",
        schema,
    )

    assert sql_body(result).splitlines()[0] == "SELECT users.id, LOWER('FROM archives; AND O''Reilly, )')"


def test_projection_expression_wildcard_keeps_distinct_column_and_expression(schema: SchemaContext) -> None:
    result = generate(
        "show users.* and users.id + 1 and USERS.ID + 1 and users.id "
        "joined with orders joined with shipments",
        schema,
    )

    assert sql_body(result).splitlines()[0] == "SELECT users.id, users.status, users.id + 1"


def test_projection_expression_all_columns_keeps_wildcard_order(schema: SchemaContext) -> None:
    result = generate("show all users and orders.amount * 1.2 joined with orders", schema)

    assert sql_body(result).splitlines()[0] == (
        "SELECT users.id, users.status, orders.amount, orders.id, orders.status, orders.user_id, orders.amount * 1.2"
    )


def test_projection_expression_uses_existing_table_aliases_and_unique_columns(schema: SchemaContext) -> None:
    result = generate(
        "show lower(u.status) and round(amount, 1) from users as u "
        "joined with orders as o joined with shipments as s",
        schema,
    )

    assert sql_body(result) == (
        "SELECT LOWER(u.status), ROUND(o.amount, 1)\n"
        "FROM users AS u\n"
        "INNER JOIN orders AS o ON u.id = o.user_id\n"
        "INNER JOIN shipments AS s ON o.id = s.order_id"
    )


def test_projection_expression_inner_may_combine_owners(schema: SchemaContext) -> None:
    result = generate(
        "show users.id + orders.amount * 2 joined with orders joined with shipments",
        schema,
    )

    assert sql_body(result).splitlines()[0] == "SELECT users.id + orders.amount * 2"


def test_projection_expression_nested_unary_minus_remains_executable(schema: SchemaContext) -> None:
    result = generate("show - -users.id joined with orders joined with shipments", schema)
    sql = sql_body(result)

    assert "--" not in sql
    assert len(sqlglot.parse_one(sql, read="postgres").expressions) == 1


def test_projection_expression_left_keeps_scalar_where_and_on_placement(schema: SchemaContext) -> None:
    result = generate(
        "show lower(users.status) and orders.amount + 1 and upper(shipments.region) "
        "left joined with orders left joined with shipments "
        "where users.status = 'ACTIVE' and orders.status = 'paid'",
        schema,
    )

    assert sql_body(result) == (
        "SELECT LOWER(users.status), orders.amount + 1, UPPER(shipments.region)\n"
        "FROM users\n"
        "LEFT JOIN orders ON users.id = orders.user_id AND orders.status = 'paid'\n"
        "LEFT JOIN shipments ON orders.id = shipments.order_id\n"
        "WHERE users.status = 'ACTIVE'"
    )


@pytest.mark.parametrize("projection", [
    "users.id and trIm(users.status)",
    "users.id and lower(users.status, 2)",
    "users.id and round(orders.amount, 1, 2)",
    "users.id and abs()",
    "users.id and sum(orders.amount + 1)",
    "users.id and abs(sum(orders.amount))",
    "users.id and case when users.id > 0 then 1 else 0 end",
    "users.id and (select max(id) from orders)",
    "users.id and row_number() over (order by users.id)",
    "users.id and cast(orders.amount as int)",
    "users.id and date '2026-01-01'",
    "users.id and interval '1' day",
    "users.id and coalesce(orders.amount, 0)",
    "users.id and orders.amount > 1",
    "users.id and orders.amount is null",
    "users.id and (orders.amount + 1 > 1)",
    "users.id and abs(orders.amount > 1)",
    "users.id or orders.amount + 1",
    "users.id and not (orders.amount + 1)",
    "users.id and (orders.amount + 1) as adjusted",
    "users.id as user_identifier and abs(user_identifier)",
    "users.id as amount and abs(amount)",
    "users.id and abs(orders.unknown_column)",
    "users.id and abs(id)",
    "users.id and abs(packages.id)",
    "users.id and lower('unterminated)",
    "users.id and /* unterminated round(orders.amount)",
])
def test_projection_expression_rejects_unsupported_segments(projection: str, schema: SchemaContext) -> None:
    result = generate(f"show {projection} joined with orders joined with shipments", schema)

    assert result.success is False
    assert result.sql is None


@pytest.mark.parametrize("text", [
    "show lower(users.status) from users",
    "show lower(users.status) from users who have orders",
    "show users.id + orders.amount left joined with orders left joined with shipments",
    "show lower(users.status) right joined with orders",
    "show lower(users.status) right joined with orders right joined with shipments",
    "show lower(users.status) left joined with orders joined with shipments",
    "show lower(users.status) joined with orders joined with shipments joined with packages joined with items",
    "show lower(users.status) from users as u joined with orders as o",
    "show lower(users.status) joined with orders joined with shipments group by lower(users.status)",
    "show lower(users.status) joined with orders joined with shipments order by lower(users.status)",
    "show lower(users.status) joined with orders joined with shipments where orders.amount + 1 > 5",
    "show lower(users.status) left joined with orders left joined with shipments where orders.amount + 1 > 5",
    "show lower(users.status) and count orders per user joined with orders joined with shipments",
    "show lower(users.status) and count distinct shipments per user joined with orders joined with shipments",
    "show lower(users.status) and count distinct shipments per user including zero joined with orders joined with shipments",
    "show lower(users.status) joined with orders joined with shipments; select users.id from users",
])
def test_projection_expression_rejects_unsupported_query_shapes(text: str, schema: SchemaContext) -> None:
    result = generate(text, schema)

    assert result.success is False
    assert result.sql is None


@pytest.mark.parametrize("expression", [
    "(" * 40 + "orders.amount" + ")" * 40,
    "ABS(" * 40 + "orders.amount" + ")" * 40,
    "orders.amount" + " + 1" * 130,
])
def test_projection_expression_parser_limits(expression: str, schema: SchemaContext) -> None:
    result = generate(f"show users.id and {expression} joined with orders joined with shipments", schema)

    assert result.success is False
    assert result.sql is None


@pytest.mark.parametrize("text", [
    "show users.id + 1 joined with orders",
    "show lower(users.status) joined with orders",
    "show lower(status) from users",
])
def test_projection_expression_requires_schema(text: str) -> None:
    result = generate(text, None)

    assert result.success is False
    assert result.sql is None


def test_projection_expression_preserves_legacy_no_schema_scalar_selection() -> None:
    result = generate("show status from users", None)

    assert sql_body(result).splitlines()[0] == "SELECT status"
    assert result.schema_used is False


def test_projection_expression_preserves_legacy_schema_scalar_projection(schema: SchemaContext) -> None:
    result = generate(
        "show users.status and shipments.region joined with orders joined with shipments", schema,
    )

    assert sql_body(result).splitlines()[0] == "SELECT users.status, shipments.region"


@pytest.mark.parametrize("dialect", DIALECTS)
def test_projection_expression_parses_in_every_dialect(dialect: str, schema: SchemaContext) -> None:
    result = generate(
        "show distinct lower(users.status) and round((orders.amount + 1) / 2, 2) "
        "left joined with orders left joined with shipments",
        schema,
        dialect,
    )
    sql = sql_body(result)

    assert sql.splitlines()[0] == "SELECT DISTINCT LOWER(users.status), ROUND((orders.amount + 1) / 2, 2)"
    assert sqlglot.parse_one(sql, read=dialect) is not None


@pytest.mark.parametrize("dialect", ["sqlite", "duckdb"])
def test_projection_expression_left_runtime_null_extension(dialect: str, schema: SchemaContext) -> None:
    result = generate(
        "show users.id and lower(users.status) and round(orders.amount * 1.2, 2) "
        "left joined with orders left joined with shipments "
        "where orders.status = 'paid' order by users.id",
        schema,
        "postgres" if dialect == "sqlite" else dialect,
    )
    sql = sql_body(result)
    connect = sqlite3.connect if dialect == "sqlite" else pytest.importorskip("duckdb").connect

    with closing(connect(":memory:")) as connection:
        connection.execute("CREATE TABLE users(id INTEGER, status VARCHAR)")
        connection.execute("CREATE TABLE orders(id INTEGER, user_id INTEGER, status VARCHAR, amount DOUBLE)")
        connection.execute("CREATE TABLE shipments(id INTEGER, order_id INTEGER, region VARCHAR)")
        connection.execute("INSERT INTO users VALUES (1, 'ACTIVE'), (2, 'PENDING'), (3, 'INACTIVE')")
        connection.execute("INSERT INTO orders VALUES (10, 1, 'paid', 12.5), (20, 2, 'pending', 5)")

        assert connection.execute(sql).fetchall() == [
            (1, "active", 15.0), (2, "pending", None), (3, "inactive", None),
        ]


def test_projection_expression_preserves_simple_alias_and_deterministic_evidence(schema: SchemaContext) -> None:
    text = (
        "show u.status as user_status and round(o.amount, 2) "
        "from users as u joined with orders as o joined with shipments"
    )
    first = generate(text, schema)
    second = generate(text, schema)

    assert sql_body(first).splitlines()[0] == "SELECT u.status AS user_status, ROUND(o.amount, 2)"
    assert first.sql == second.sql
    assert first.explanation == second.explanation
    assert first.evidence == second.evidence
