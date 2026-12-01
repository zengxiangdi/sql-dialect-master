import pytest
import sqlglot

from backend.core.nl2sql_pipeline.expressions import (
    MAX_EXPRESSION_DEPTH,
    MAX_EXPRESSION_TOKENS,
    ExpressionSyntaxError,
    Function,
    collect_columns,
    parse_expression,
    parse_expression_span,
    serialize_expression,
    tokenize_expression,
    validate_expression_source,
    validate_function_allowlist,
)


def test_expression_precedence_and_parentheses() -> None:
    node = parse_expression("(users.id + 1) * 2")
    assert serialize_expression(node) == "(users.id + 1) * 2"
    assert node.start == 0 and node.end == len("(users.id + 1) * 2")


@pytest.mark.parametrize("text", ["-users.id", "+users.id", "- -users.id", "+ +users.id", "users.id / 2 % 1"])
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


def test_expression_token_limit_counts_executable_tokens() -> None:
    source = " + ".join(["1"] * (MAX_EXPRESSION_TOKENS // 2))
    assert len(tokenize_expression(source + " /* ignored (*)) ; */")) == MAX_EXPRESSION_TOKENS
    with pytest.raises(ExpressionSyntaxError, match="token limit"):
        tokenize_expression(source + " + 1")


@pytest.mark.parametrize(
    "text",
    [
        "(" * (MAX_EXPRESSION_DEPTH + 1) + "users.id" + ")" * (MAX_EXPRESSION_DEPTH + 1),
        "ABS(" * (MAX_EXPRESSION_DEPTH + 1) + "users.id" + ")" * (MAX_EXPRESSION_DEPTH + 1),
        "- " * (MAX_EXPRESSION_DEPTH + 1) + "users.id",
        "NOT " * (MAX_EXPRESSION_DEPTH + 1) + "users.id",
        " + ".join(["users.id"] * (MAX_EXPRESSION_DEPTH + 2)),
    ],
)
def test_expression_nesting_limit_bounds_all_ast_paths(text: str) -> None:
    with pytest.raises(ExpressionSyntaxError, match="nesting limit"):
        parse_expression(text)


def test_expression_nested_functions_at_depth_limit() -> None:
    text = "ABS(" * MAX_EXPRESSION_DEPTH + "users.id" + ")" * MAX_EXPRESSION_DEPTH
    expression = parse_expression(text)
    validate_function_allowlist(expression)
    assert serialize_expression(expression) == text


def test_expression_comments_and_strings_preserve_original_spans() -> None:
    text = "ROUND(orders.amount -- ignored ) ;\r, 2) + LOWER('a; /* AND */')"
    node = parse_expression(text)
    assert [(column.name, column.start, column.end) for column in collect_columns(node)] == [
        ("orders.amount", 6, 19),
    ]
    assert serialize_expression(node) == "ROUND(orders.amount, 2) + LOWER('a; /* AND */')"


def test_expression_rejects_nonportable_backslash_escape() -> None:
    with pytest.raises(ExpressionSyntaxError, match="backslashes"):
        parse_expression(r"LOWER('O\'Reilly')")


def test_expression_source_accepts_masked_delimiters() -> None:
    validate_expression_source(
        "show LOWER('a; /*') joined with orders -- ;\r"
        'where status = "x; /*" /* ; */'
    )


@pytest.mark.parametrize("suffix", ["; SELECT 1", "/* unclosed", "where status = 'open", 'where status = "open'])
def test_expression_source_checks_lexical_boundaries_after_projection(suffix: str) -> None:
    with pytest.raises(ExpressionSyntaxError):
        validate_expression_source(f"show ABS(users.id) joined with orders {suffix}")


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
