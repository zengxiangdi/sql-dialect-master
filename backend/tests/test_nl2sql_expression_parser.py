import pytest
import sqlglot

from backend.core.nl2sql_pipeline.expressions import (
    ExpressionSyntaxError,
    Function,
    collect_columns,
    parse_expression,
    parse_expression_span,
    serialize_expression,
    validate_function_allowlist,
)


def test_expression_precedence_and_parentheses() -> None:
    node = parse_expression("(users.id + 1) * 2")
    assert serialize_expression(node) == "(users.id + 1) * 2"
    assert node.start == 0 and node.end == len("(users.id + 1) * 2")


@pytest.mark.parametrize("text", ["-users.id", "+users.id", "users.id / 2 % 1"])
def test_expression_unary_and_arithmetic(text: str) -> None:
    assert serialize_expression(parse_expression(text)) == text


@pytest.mark.parametrize("text", [
    "LOWER(users.status)",
    "UPPER(users.status)",
    "ABS(users.id)",
    "ROUND(users.id)",
    "ROUND(users.id, 2)",
])
def test_expression_allowlisted_functions(text: str) -> None:
    node = parse_expression(text)
    validate_function_allowlist(node)
    assert isinstance(node, Function)
    assert serialize_expression(node) == text


@pytest.mark.parametrize("text", [
    "TRIM(users.status)",
    "LOWER(users.status, users.id)",
    "ROUND(users.id, 1, 2)",
    "SUM(users.id)",
    "CASE WHEN users.id > 0 THEN 1 ELSE 0 END",
    "CAST(users.id AS TEXT)",
    "users.id IN (SELECT id FROM orders)",
    "ROW_NUMBER() OVER (ORDER BY users.id)",
])
def test_expression_unsupported_forms_fail_closed(text: str) -> None:
    with pytest.raises(ExpressionSyntaxError):
        node = parse_expression(text)
        validate_function_allowlist(node)


def test_expression_collects_columns_and_preserves_spans() -> None:
    text = "  LOWER(users.status) = 'active'"
    node = parse_expression_span(text, 2, len(text))
    columns = collect_columns(node)
    assert [(column.name, column.start, column.end) for column in columns] == [
        ("users.status", 8, 20),
    ]


@pytest.mark.parametrize("text", ["users.id; DROP TABLE users", "'unterminated", "/* unterminated"])
def test_expression_lexical_boundaries_fail_closed(text: str) -> None:
    with pytest.raises(ExpressionSyntaxError):
        parse_expression(text)


def test_expression_string_round_trip_and_dialects() -> None:
    sql = serialize_expression(parse_expression("LOWER(users.status) = 'O''Reilly'"))
    assert sql == "LOWER(users.status) = 'O''Reilly'"
    for dialect in [
        "mysql", "postgres", "oracle", "tsql", "hive", "spark",
        "trino", "databricks", "snowflake", "redshift", "clickhouse", "duckdb",
    ]:
        assert sqlglot.parse_one(f"SELECT {sql}", read=dialect) is not None


def test_expression_serialization_is_deterministic() -> None:
    text = "ROUND((users.id + 1) * 2, 2)"
    first = serialize_expression(parse_expression(text))
    second = serialize_expression(parse_expression(text))
    assert first == second
