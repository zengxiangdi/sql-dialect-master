"""Explicit physical INNER join chain contracts."""

import sqlite3

import pytest
import sqlglot

from backend.core.nl2sql import NL2SQLGenerator
from backend.core.nl2sql_schema import SchemaContext
from backend.tests.test_nl2sql_three_hop_path import schema

DIALECTS = ["mysql", "postgres", "oracle", "tsql", "hive", "spark", "trino", "databricks", "snowflake", "redshift", "clickhouse", "duckdb"]


def generate(text, context=None, dialect="postgres"):
    return NL2SQLGenerator().generate(text, dialect, schema=context)


@pytest.mark.parametrize("text,joins", [
    ("show user status joined with orders joined with shipments", ["JOIN orders", "JOIN shipments"]),
    ("show user status joined with orders joined with shipments joined with products", ["JOIN orders", "JOIN shipments", "JOIN products"]),
])
def test_inner_chain_renders_ordered_relationships(text, joins):
    result = generate(text, schema())
    assert result.success, result.explanation
    assert all(fragment in result.sql for fragment in joins)
    assert "LEFT JOIN" not in result.sql and "RIGHT JOIN" not in result.sql


def test_chain_reverses_relationship_pairs_and_validates_composite_edges():
    result = generate(
        "show user status joined with orders joined with shipments",
        schema(),
    )
    assert result.success
    assert "users.tenant_id = orders.tenant_id" in result.sql
    assert "orders.id = shipments.order_id" in result.sql


@pytest.mark.parametrize("text", [
    "users joined with orders and shipments",
    "users and orders joined with shipments",
    "users joined on orders.user_id = users.id joined with shipments",
    "users joined with orders joined on orders.id = shipments.order_id",
    "users joined with orders left joined with shipments",
    "users joined with orders natural join shipments",
    "users joined with orders cross join shipments",
    "users joined with orders joined with shipments joined with products joined with archives",
])
def test_invalid_chain_forms_fail_closed(text):
    result = generate(text, schema())
    assert result.success is False
    assert result.sql is None


def test_direct_select_star_remains_legacy():
    direct = generate("users joined with orders", schema())
    assert direct.success
    assert "SELECT *" in direct.sql


CHAIN_WILDCARD_COLUMNS = (
    "users.id, users.status, users.tenant_id, "
    "orders.id, orders.status, orders.tenant_id, orders.user_id, "
    "shipments.id, shipments.order_id, shipments.product_id, shipments.region, shipments.tenant_id"
)


def _select_clause(sql: str) -> str:
    return sql.splitlines()[1]


@pytest.mark.parametrize("prefix", ["show all users", "show all columns users", "show * users"])
def test_chain_wildcard_forms_expand_in_chain_order(prefix):
    result = generate(prefix + " joined with orders joined with shipments", schema())

    assert result.success, result.explanation
    assert _select_clause(result.sql) == "SELECT " + CHAIN_WILDCARD_COLUMNS


@pytest.mark.parametrize(
    "text,expected",
    [
        (
            "show users.status and orders.* joined with orders joined with shipments",
            "SELECT users.status, orders.id, orders.status, orders.tenant_id, orders.user_id",
        ),
        (
            "show users.status and shipments.* joined with orders joined with shipments",
            "SELECT users.status, shipments.id, shipments.order_id, shipments.product_id, shipments.region, shipments.tenant_id",
        ),
        (
            "show users.* and shipments.* joined with orders joined with shipments",
            "SELECT users.id, users.status, users.tenant_id, shipments.id, shipments.order_id, shipments.product_id, shipments.region, shipments.tenant_id",
        ),
    ],
)
def test_chain_table_wildcards_support_joined_tables_and_multiple_wildcards(text, expected):
    result = generate(text, schema())

    assert result.success, result.explanation
    assert _select_clause(result.sql) == expected


@pytest.mark.parametrize("text", [
    "show users.* and orders.status joined with orders joined with shipments",
    "show orders.status and users.* joined with orders joined with shipments",
    "show users.* and shipments.region joined with orders joined with shipments",
    "show orders.* and users.* joined with orders joined with shipments",
])
def test_chain_wildcard_expansion_precedes_explicit_projection(text):
    result = generate(text, schema())

    assert result.success, result.explanation
    select = _select_clause(result.sql)
    if "orders.*" in text:
        assert select.startswith("SELECT users.id, users.status, users.tenant_id, orders.id")
    elif "shipments.region" in text:
        assert select.startswith("SELECT users.id, users.status, users.tenant_id, shipments.region")
    elif "shipments.*" in text:
        assert select.startswith("SELECT users.id, users.status, users.tenant_id, shipments.id")
    else:
        assert select.startswith("SELECT users.id, users.status, users.tenant_id, orders.status")
    if "shipments.region" in text:
        assert select.count("shipments.region") == 1
    else:
        assert select.count("orders.status") == 1


def test_chain_wildcard_and_explicit_projection_deduplicate_columns():
    result = generate(
        "show all users and users.status and orders.id joined with orders joined with shipments",
        schema(),
    )

    assert result.success, result.explanation
    assert _select_clause(result.sql) == "SELECT " + CHAIN_WILDCARD_COLUMNS
    assert _select_clause(result.sql).count("users.status") == 1
    assert _select_clause(result.sql).count("orders.id") == 1


@pytest.mark.parametrize(
    "text",
    [
        "show all users and orders.* joined with orders joined with shipments",
        "show all users and shipments.* joined with orders joined with shipments",
    ],
)
def test_chain_all_and_table_wildcard_combinations_deduplicate(text):
    result = generate(text, schema())

    assert result.success, result.explanation
    assert _select_clause(result.sql) == "SELECT " + CHAIN_WILDCARD_COLUMNS


@pytest.mark.parametrize(
    "text",
    [
        "show all users joined with orders joined with shipments where orders.status = 'paid'",
        "show all users joined with orders joined with shipments whose orders.status is paid",
        "show all users left joined with orders left joined with shipments where orders.status = 'paid'",
        "show all users joined with orders joined with shipments order by orders.status desc limit 5",
    ],
)
def test_chain_wildcard_keeps_filter_join_order_and_limit_out_of_projection(text):
    result = generate(text, schema())

    assert result.success, result.explanation
    assert _select_clause(result.sql) == "SELECT " + CHAIN_WILDCARD_COLUMNS
    if "left joined" in text:
        assert "orders.status = 'paid'" in result.sql.split("LEFT JOIN orders ON ", 1)[1]
    elif "where" in text:
        assert "WHERE orders.status" in result.sql
    elif "whose" in text:
        assert "WHERE orders.status = 'paid'" in result.sql
    if "order by" in text:
        assert "ORDER BY orders.status DESC" in result.sql
        assert result.sql.endswith("LIMIT 5")


@pytest.mark.parametrize(
    "text",
    [
        "show all users and count joined with orders joined with shipments",
        "show users.* and count joined with orders joined with shipments",
        "show all users joined with orders joined with shipments group by users.id",
        "show all users joined with orders joined with shipments order by count desc",
        "show distinct all users and count joined with orders joined with shipments",
    ],
)
def test_chain_wildcard_with_aggregate_or_group_fails_closed(text):
    result = generate(text, schema())

    assert result.success is False
    assert result.sql is None


def test_chain_distinct_wildcard_expands_with_complete_metadata():
    result = generate(
        "show distinct all users joined with orders joined with shipments",
        schema(),
    )

    assert result.success, result.explanation
    assert _select_clause(result.sql) == "SELECT DISTINCT " + CHAIN_WILDCARD_COLUMNS


def test_chain_wildcard_expansion_is_deterministic():
    text = "show all users joined with orders joined with shipments"
    first = generate(text, schema())
    second = generate(text, schema())

    assert first.success and second.success
    assert first.sql == second.sql
    assert first.explanation == second.explanation
    assert first.evidence == second.evidence


def test_chain_wildcard_expansion_executes_in_sqlite():
    result = generate(
        "show all users joined with orders joined with shipments",
        schema(),
    )
    assert result.success, result.explanation

    connection = sqlite3.connect(":memory:")
    connection.executescript(
        "CREATE TABLE users(tenant_id INTEGER,id INTEGER,status TEXT);"
        "CREATE TABLE orders(tenant_id INTEGER,id INTEGER,user_id INTEGER,status TEXT);"
        "CREATE TABLE shipments(tenant_id INTEGER,id INTEGER,order_id INTEGER,product_id INTEGER,region TEXT);"
        "INSERT INTO users VALUES (1,1,'active');"
        "INSERT INTO orders VALUES (1,10,1,'paid');"
        "INSERT INTO shipments VALUES (1,100,10,20,'east');"
    )

    rows = connection.execute(result.sql.split("\n", 1)[1]).fetchall()
    assert rows == [
        (1, "active", 1, 10, "paid", 1, 1, 100, 10, 20, "east", 1),
    ]


def _schema_mapping(context: SchemaContext) -> dict:
    return {
        "tables": [
            {
                "name": table.name,
                "columns": [{"name": column} for column in sorted(table.columns)],
                "primary_key": list(table.primary_key),
            }
            for table in context.tables
        ],
        "relationships": [
            {
                "from_table": relationship.from_table,
                "to_table": relationship.to_table,
                "columns": [
                    {"from_column": left, "to_column": right}
                    for left, right in relationship.column_pairs
                ],
            }
            for relationship in context.relationships
        ],
    }


def test_chain_wildcard_requires_metadata_for_every_table():
    mapping = _schema_mapping(schema())
    mapping["tables"][1]["columns"] = []

    result = generate(
        "show all users joined with orders joined with shipments",
        SchemaContext.from_mapping(mapping),
    )

    assert result.success is False
    assert result.sql is None


def test_chain_wildcard_enforces_expansion_limit_without_partial_projection():
    mapping = _schema_mapping(schema())
    mapping["tables"][0]["columns"] = [
        {"name": "tenant_id"},
        {"name": "id"},
        *[{"name": f"extra_{index}"} for index in range(255)],
    ]

    result = generate(
        "show all users joined with orders joined with shipments",
        SchemaContext.from_mapping(mapping),
    )

    assert result.success is False
    assert result.sql is None


@pytest.mark.parametrize(
    "text",
    [
        "show * joined with orders joined with shipments",
        "show all joined with orders joined with shipments",
        "show everything users joined with orders joined with shipments",
        "show users.status and unknown.* joined with orders joined with shipments",
        "show users.status and products.* joined with orders joined with shipments",
    ],
)
def test_chain_wildcard_requires_explicit_base_and_chain_table(text):
    result = generate(text, schema())

    assert result.success is False
    assert result.sql is None


@pytest.mark.parametrize("dialect", DIALECTS)
def test_chain_wildcard_sql_parses_in_all_dialects(dialect):
    result = generate(
        "show all users joined with orders joined with shipments",
        schema(),
        dialect,
    )

    assert result.success, result.explanation
    assert sqlglot.parse_one(result.sql, read=dialect) is not None


@pytest.mark.parametrize("text", [
    "show user status joined with orders joined with shipments where users.status = 'active'",
    "show user status joined with orders joined with shipments whose users.status is active",
])
def test_chain_allows_base_owned_filters(text):
    result = generate(text, schema())
    assert result.success
    assert "users.status = 'active'" in result.sql


@pytest.mark.parametrize("text", [
    "show user status joined with orders joined with shipments where orders.status = 'paid'",
    "show user status joined with orders joined with shipments whose orders.status is paid",
    "show user status joined with orders joined with shipments where status = 'paid'",
])
def test_chain_rejects_joined_owned_or_ambiguous_filters(text):
    result = generate(text, schema())
    if "where orders.status" in text or "whose orders.status" in text:
        assert result.success
        assert "orders.status" in result.sql
    else:
        assert result.success is False
        assert result.sql is None


@pytest.mark.parametrize("predicate,expected", [
    ("users.status='active'", "users.status = 'active'"),
    ("users.status is null", "users.status IS NULL"),
    ("users.status is not null", "users.status IS NOT NULL"),
    (
        "users.status is not null and users.id > 0",
        "users.status IS NOT NULL AND users.id > 0",
    ),
    ("users.status='active' and users.id>0", "users.status = 'active' AND users.id > 0"),
    ("users.id>0 and users.status='active'", "users.id > 0 AND users.status = 'active'"),
    (
        "users.status='active' and users.status!='paid'",
        "users.status = 'active' AND users.status != 'paid'",
    ),
])
def test_chain_where_predicates_map_to_their_own_columns(predicate, expected):
    result = generate(
        "show users.status joined with orders joined with shipments where " + predicate,
        schema(),
    )

    assert result.success, result.explanation
    assert result.sql.split("WHERE ", 1)[1] == expected


@pytest.mark.parametrize("condition,expected", [
    ("status IS NULL", "users.status IS NULL"),
    ("status IS NOT NULL AND id > 0", "users.status IS NOT NULL AND users.id > 0"),
    ("users.status IS NOT NULL", "users.status IS NOT NULL"),
    ("status = 'active'", "users.status = 'active'"),
    (
        "unknown = 1 AND status = 'status IS NOT NULL' /* id > 0 */",
        "unknown = 1 AND users.status = 'status IS NOT NULL' /* id > 0 */",
    ),
    (
        "status = 'IS NOT NULL AND OR IN LIKE BETWEEN TRUE FALSE' -- status = 'active'",
        "users.status = 'IS NOT NULL AND OR IN LIKE BETWEEN TRUE FALSE' -- status = 'active'",
    ),
])
def test_chain_condition_qualification_only_changes_real_unquoted_columns(condition, expected):
    users = schema().table_candidates("users")[0]

    assert NL2SQLGenerator._schema_qualify_base_condition(condition, users) == expected


@pytest.mark.parametrize("predicate", [
    "status='paid'",
    "status='paid' and users.id>0",
    "users.status='active' and status='paid'",
    "status='paid' and users.status='active'",
    "status='paid' and users.status='active' and users.id>0",
    "users.id>0 and status='paid' and users.status='active'",
    "status='users.status' and users.id>0",
    "orders.status='paid' and users.status='active'",
])
def test_chain_where_cannot_borrow_another_predicate_qualifier(predicate):
    result = generate(
        "show users.status joined with orders joined with shipments where " + predicate,
        schema(),
    )

    if "orders.status='paid'" in predicate and "users.status='active'" in predicate:
        assert result.success
        assert "orders.status" in result.sql and "users.status" in result.sql
    else:
        assert result.success is False
        assert result.sql is None


def test_chain_base_only_unqualified_where_column_remains_allowed():
    context = schema()
    context = SchemaContext.from_mapping({
        "tables": [
            {
                "name": table.name,
                "columns": [{"name": column} for column in sorted(table.columns)]
                + ([{"name": "nickname"}] if table.name == "users" else []),
                "primary_key": list(table.primary_key),
            }
            for table in context.tables
        ],
        "relationships": [
            {
                "from_table": edge.from_table,
                "to_table": edge.to_table,
                "columns": [
                    {"from_column": left, "to_column": right}
                    for left, right in edge.column_pairs
                ],
            }
            for edge in context.relationships
        ],
    })
    result = generate(
        "show users.status joined with orders joined with shipments "
        "where nickname='bob' and users.id>0",
        context,
    )

    assert result.success, result.explanation
    assert "WHERE users.nickname = 'bob' AND users.id > 0" in result.sql


@pytest.mark.parametrize("literal", ["and, users.status = active", "x，y and users.id > 0"])
def test_chain_where_segment_mapping_preserves_literal_connectors(literal):
    result = generate(
        "show users.status joined with orders joined with shipments "
        f"where users.status='{literal}' and users.id>0",
        schema(),
    )

    assert result.success, result.explanation
    assert f"WHERE users.status = '{literal}' AND users.id > 0" in result.sql


@pytest.mark.parametrize("predicates", [
    "users.status='active' and",
    "users.status='active' and users.id>0 users.status='paid'",
    "users.status='active' users.status='paid'",
])
def test_chain_unmappable_where_segments_fail_closed(predicates):
    result = generate(
        "show users.status joined with orders joined with shipments where " + predicates,
        schema(),
    )

    assert result.success is False
    assert result.sql is None


@pytest.mark.parametrize("extracted", [[], ["status = 'active'", "id > 0"], ["id = 'active'"]])
def test_chain_where_extraction_count_or_column_mismatch_fails_closed(monkeypatch, extracted):
    generator = NL2SQLGenerator()
    monkeypatch.setattr(generator, "_extract_conditions_enhanced", lambda *_: extracted)
    result = generator.generate(
        "show users.status joined with orders joined with shipments where users.status='active'",
        "postgres",
        schema=schema(),
    )

    assert result.success is False
    assert result.sql is None


@pytest.mark.parametrize("text", [
    "show user status joined with orders joined with shipments with products",
    "show user status joined with orders joined with shipments who have products",
    "show user status joined with orders joined with shipments and products",
    "show user status joined with orders joined with shipments products",
    "show user status joined with orders joined with shipments join products",
])
def test_chain_tail_extra_tables_and_exists_fail_closed(text):
    result = generate(text, schema())
    assert result.success is False
    assert result.sql is None


@pytest.mark.parametrize("literal", [
    "'status = x'", "'x = y'", "'where status = x'", "'distinct'",
    "'limit 5'", "'order by users.id desc'", "'group by users.id'",
])
def test_chain_condition_qualification_preserves_literals(literal):
    result = generate(
        f"show user status joined with orders joined with shipments "
        f"where users.status = {literal}",
        schema(),
    )
    assert result.success
    assert f"users.status = {literal}" in result.sql
    assert literal.count("status") == literal.count("status")


@pytest.mark.parametrize("text", [
    "show user status joined with orders joined with shipments where status = 'paid'",
    "show user status joined with orders joined with shipments group by status",
    "show user status joined with orders joined with shipments order by status",
    "show user status joined with orders joined with shipments whose status is active",
])
def test_chain_unqualified_shared_columns_fail_closed(text):
    result = generate(text, schema())
    assert result.success is False


def test_chain_base_qualified_group_and_order_are_allowed():
    result = generate(
        "show user status joined with orders joined with shipments "
        "group by users.status order by users.status",
        schema(),
    )
    assert result.success
    assert "GROUP BY users.status" in result.sql
    assert "ORDER BY users.status" in result.sql


def test_chain_joined_qualified_projection_is_canonicalized():
    result = generate(
        "show users.status and orders.status joined with orders joined with shipments",
        schema(),
    )

    assert result.success
    assert "SELECT users.status, orders.status" in result.sql


def test_chain_joined_qualified_filter_is_owned():
    result = generate(
        "show users.status joined with orders joined with shipments where orders.status = 'paid'",
        schema(),
    )

    assert result.success
    assert "WHERE orders.status = 'paid'" in result.sql


@pytest.mark.parametrize("predicate, expected", [
    ("orders.status = 'paid'", "orders.status = 'paid'"),
    ("orders.id BETWEEN 1 AND 5", "orders.id BETWEEN 1 AND 5"),
    ("orders.status IN ('paid','pending')", "orders.status IN ('paid','pending')"),
])
def test_chain_filter_does_not_pollute_projection(predicate: str, expected: str) -> None:
    result = generate(
        f"show users.status joined with orders joined with shipments where {predicate}",
        schema(),
    )

    assert result.success
    assert "SELECT users.status\n" in result.sql
    assert expected in result.sql


def test_chain_like_filter_does_not_pollute_projection() -> None:
    result = generate(
        "show users.status joined with orders joined with shipments where orders.status like 'p%'",
        schema(),
    )

    assert result.success
    assert "SELECT users.status\n" in result.sql
    assert "WHERE orders.status LIKE 'p%'" in result.sql


def test_chain_whose_filter_does_not_pollute_projection() -> None:
    result = generate(
        "show users.status joined with orders joined with shipments whose shipments.region is east",
        schema(),
    )

    assert result.success
    assert "SELECT users.status\n" in result.sql
    assert "WHERE shipments.region = 'east'" in result.sql


@pytest.mark.parametrize("text", [
    "show users.status joined with orders joined with shipments order by orders.status desc",
])
def test_chain_joined_order_is_canonicalized(text):
    result = generate(text, schema())
    assert result.success
    assert "orders.status" in result.sql


@pytest.mark.parametrize("text", [
    "show users.status joined with orders joined with shipments where orders.status in ('paid', 'pending')",
    "show users.status joined with orders joined with shipments where shipments.region like 'east%'",
    "show users.status joined with orders joined with shipments where orders.id between 1 and 10",
])
def test_chain_joined_scalar_predicates_are_supported(text):
    result = generate(text, schema())
    assert result.success, result.explanation
    assert "WHERE" in result.sql


@pytest.mark.parametrize("predicate", [
    "shipments.region LIKE lower('east%')",
    "shipments.region LIKE ('east%')",
])
def test_chain_like_requires_a_scalar_string_literal(predicate):
    result = generate(
        f"show users.status joined with orders joined with shipments where {predicate}",
        schema(),
    )
    assert result.success is False
    assert result.sql is None


def test_chain_like_ignores_clause_words_in_comments():
    result = generate(
        "show users.status joined with orders joined with shipments "
        "where /* IN and order by are comments */ shipments.region like 'east%'",
        schema(),
    )
    assert result.success, result.explanation
    assert "SELECT users.status\n" in result.sql
    assert "WHERE shipments.region LIKE 'east%'" in result.sql


def test_chain_or_predicate_is_supported_for_same_owner():
    result = generate(
        "show users.status joined with orders joined with shipments where users.status = 'active' or users.status = 'pending'",
        schema(),
    )
    assert result.success, result.explanation
    assert "WHERE (users.status = 'active' OR users.status = 'pending')" in result.sql


@pytest.mark.parametrize("text", [
    "show count(distinct users.id) joined with orders joined with shipments",
    "count distinct orders per user joined with orders joined with shipments",
])
def test_chain_unique_count_conflicts_fail_closed(text):
    result = generate(text, schema())
    assert result.success is False
    assert result.sql is None


def test_chain_base_group_aggregate_order_limit():
    result = generate(
        "show users.id and count joined with orders joined with shipments "
        "group by users.id order by users.id desc limit 5",
        schema(),
    )
    assert result.success
    assert "GROUP BY users.id" in result.sql
    assert "ORDER BY users.id DESC" in result.sql
    assert result.sql.endswith("LIMIT 5")


def test_chain_joined_group_by_owns_joined_projection():
    result = generate(
        "show orders.status and count joined with orders joined with shipments "
        "group by orders.status",
        schema(),
    )
    assert result.success, result.explanation
    assert "SELECT orders.status, COUNT(*) AS count" in result.sql
    assert "GROUP BY orders.status" in result.sql


def test_chain_joined_target_group_by_is_canonicalized():
    result = generate(
        "show shipments.region and count joined with orders joined with shipments "
        "group by shipments.region",
        schema(),
    )
    assert result.success, result.explanation
    assert "SELECT shipments.region, COUNT(*) AS count" in result.sql
    assert "GROUP BY shipments.region" in result.sql


def test_chain_joined_aggregate_and_group_preserve_both():
    result = generate(
        "show users.status and sum(orders.id) joined with orders joined with shipments "
        "group by users.status",
        schema(),
    )
    assert result.success, result.explanation
    assert "SELECT users.status, SUM(orders.id)" in result.sql
    assert "GROUP BY users.status" in result.sql


@pytest.mark.parametrize("text", [
    "show users.status and orders.status joined with orders joined with shipments group by users.status",
    "show users.status and count joined with orders joined with shipments group by orders.status",
])
def test_chain_group_by_must_cover_non_aggregate_projection(text):
    result = generate(text, schema())
    assert result.success is False
    assert result.sql is None


@pytest.mark.parametrize("text", [
    "show users.status and sum(orders.id) joined with orders joined with shipments",
    "show users.status and count joined with orders joined with shipments",
])
def test_chain_aggregate_without_group_rejects_non_aggregate_projection(text):
    result = generate(text, schema())
    assert result.success is False
    assert result.sql is None


def test_chain_count_ordering_uses_unqualified_count_expression():
    result = generate(
        "show users.status and count joined with orders joined with shipments "
        "group by users.status order by count desc limit 5",
        schema(),
    )
    assert result.success, result.explanation
    assert "ORDER BY COUNT(*) DESC" in result.sql
    assert "users.COUNT(*)" not in result.sql
    assert result.sql.endswith("LIMIT 5")


def test_chain_joined_ordering_uses_joined_column():
    result = generate(
        "show users.status and count joined with orders joined with shipments "
        "group by users.status order by shipments.region desc",
        schema(),
    )
    assert result.success, result.explanation
    assert "ORDER BY shipments.region DESC" in result.sql


@pytest.mark.parametrize("dialect", DIALECTS)
def test_chain_joined_count_ordering_is_parseable(dialect):
    result = generate(
        "show users.status and count joined with orders joined with shipments "
        "group by users.status order by count desc limit 5",
        schema(), dialect,
    )
    assert result.success, result.explanation
    assert sqlglot.parse_one(result.sql, read=dialect) is not None


@pytest.mark.parametrize("function", ["sum", "avg", "min", "max"])
def test_chain_base_qualified_aggregates_are_qualified(function):
    result = generate(
        f"show {function}(users.id) joined with orders joined with shipments",
        schema(),
    )
    assert result.success
    assert f"{function.upper()}(users.id)" in result.sql


@pytest.mark.parametrize("text", [
    "show sum(id) joined with orders joined with shipments",
])
def test_chain_aggregate_ownership_fail_closed(text):
    result = generate(text, schema())
    assert result.success is False
    assert result.sql is None


@pytest.mark.parametrize("function,table,column", [
    ("sum", "orders", "id"),
    ("avg", "shipments", "id"),
    ("min", "orders", "id"),
    ("max", "orders", "id"),
    ("count", "orders", "id"),
])
def test_chain_joined_qualified_aggregate_is_scalar(function, table, column):
    result = generate(
        f"show {function}({table}.{column}) joined with orders joined with shipments",
        schema(),
    )
    assert result.success, result.explanation
    assert f"{function.upper()}({table}.{column})" in result.sql


def test_chain_count_aggregate_regression():
    result = generate("show count(users.id) joined with orders joined with shipments", schema())
    assert result.success
    assert "COUNT(users.id) AS count" in result.sql


def test_chain_fanout_runtime_sqlite():
    result = generate("show user status joined with orders joined with shipments", schema())
    assert result.success
    connection = sqlite3.connect(":memory:")
    connection.executescript(
        "CREATE TABLE users(tenant_id INTEGER,id INTEGER,status TEXT);"
        "CREATE TABLE orders(tenant_id INTEGER,id INTEGER,user_id INTEGER,status TEXT);"
        "CREATE TABLE shipments(tenant_id INTEGER,id INTEGER,order_id INTEGER,product_id INTEGER,region TEXT);"
        "INSERT INTO users VALUES (1,1,'active');"
        "INSERT INTO orders VALUES (1,10,1,'paid'),(1,11,1,'paid');"
        "INSERT INTO shipments VALUES (1,100,10,20,'east'),(1,101,10,21,'east'),(1,102,11,20,'east');"
    )
    rows = connection.execute(result.sql.split("\n", 1)[1]).fetchall()
    assert len(rows) == 3


@pytest.mark.parametrize("dialect", DIALECTS)
def test_chain_parseability(dialect):
    result = generate(
        "show user status joined with orders joined with shipments",
        schema(), dialect,
    )
    assert result.success
    assert sqlglot.parse_one(result.sql, read=dialect) is not None


def test_chain_does_not_mix_unique_or_exists_paths():
    for text in [
        "count distinct products per user joined with orders joined with shipments",
        "users who have orders joined with shipments",
        "count distinct products per user including zero joined with orders joined with shipments",
    ]:
        result = generate(text, schema())
        assert result.success is False


def test_chain_with_table_hint_conflict_fails():
    result = NL2SQLGenerator().generate(
        "show user status joined with orders joined with shipments",
        "postgres",
        table_hint="orders",
        schema=schema(),
    )
    assert result.success is False


def test_chain_is_deterministic_and_no_schema_unchanged():
    text = "show user status joined with orders joined with shipments"
    first, second = generate(text, schema()), generate(text, schema())
    assert first.success and second.success
    assert first.sql == second.sql and first.explanation == second.explanation
    legacy = generate("users joined with orders")
    assert legacy.schema_used is False and legacy.success


def test_left_chain_preserves_ordered_relationships():
    result = generate(
        "show users.status left joined with orders left joined with shipments",
        schema(),
    )
    assert result.success, result.explanation
    assert "SELECT users.status" in result.sql
    assert "LEFT JOIN orders ON users.tenant_id = orders.tenant_id AND users.id = orders.user_id" in result.sql
    assert "LEFT JOIN shipments ON orders.tenant_id = shipments.tenant_id AND orders.id = shipments.order_id" in result.sql
    assert "INNER JOIN" not in result.sql


def test_left_chain_supports_three_edges():
    result = generate(
        "show users.status left joined with orders left joined with shipments left joined with products",
        schema(),
    )
    assert result.success, result.explanation
    assert result.sql.count("LEFT JOIN") == 3
    assert "LEFT JOIN products" in result.sql


def test_left_chain_places_base_filter_in_where_and_joined_filters_in_on():
    result = generate(
        "show users.status left joined with orders left joined with shipments "
        "where users.status = 'active' and orders.status = 'paid' "
        "and shipments.region like 'east%'",
        schema(),
    )
    assert result.success, result.explanation
    assert "LEFT JOIN orders ON users.tenant_id = orders.tenant_id AND users.id = orders.user_id AND orders.status = 'paid'" in result.sql
    assert "LEFT JOIN shipments ON orders.tenant_id = shipments.tenant_id AND orders.id = shipments.order_id AND shipments.region LIKE 'east%'" in result.sql
    assert "WHERE users.status = 'active'" in result.sql
    assert "WHERE users.status = 'active' AND orders.status" not in result.sql


def test_left_chain_whose_filters_follow_owner_placement():
    result = generate(
        "show users.status left joined with orders left joined with shipments "
        "whose users.status is active and orders.status is paid",
        schema(),
    )
    assert result.success, result.explanation
    assert "orders.status = 'paid'" in result.sql.split("LEFT JOIN orders ON", 1)[1].split("LEFT JOIN", 1)[0]
    assert "WHERE users.status = 'active'" in result.sql


def test_left_chain_target_whose_filter_is_on_condition():
    result = generate(
        "show users.status left joined with orders left joined with shipments "
        "whose shipments.region is east",
        schema(),
    )
    assert result.success, result.explanation
    assert "shipments.region = 'east'" in result.sql.split("LEFT JOIN shipments ON", 1)[1]
    assert "WHERE" not in result.sql


@pytest.mark.parametrize("predicate,fragment", [
    ("orders.id between 1 and 5", "orders.id BETWEEN 1 and 5"),
    ("orders.status in ('paid','pending')", "orders.status IN ('paid','pending')"),
    ("shipments.region like 'east%'", "shipments.region LIKE 'east%'") ,
])
def test_left_chain_scalar_filters_are_placed_in_on(predicate, fragment):
    result = generate(
        "show users.status left joined with orders left joined with shipments "
        f"where /* group by and order by are comments */ {predicate}",
        schema(),
    )
    assert result.success, result.explanation
    assert fragment in result.sql
    assert "WHERE" not in result.sql


def test_left_chain_preserves_subjects_without_matching_rows_in_sqlite():
    result = generate(
        "show users.id and orders.id and shipments.id "
        "left joined with orders left joined with shipments",
        schema(),
    )
    assert result.success, result.explanation
    connection = sqlite3.connect(":memory:")
    connection.executescript(
        "CREATE TABLE users(tenant_id INTEGER,id INTEGER,status TEXT);"
        "CREATE TABLE orders(tenant_id INTEGER,id INTEGER,user_id INTEGER,status TEXT);"
        "CREATE TABLE shipments(tenant_id INTEGER,id INTEGER,order_id INTEGER,product_id INTEGER,region TEXT);"
        "INSERT INTO users VALUES (1,1,'active'),(1,2,'active');"
        "INSERT INTO orders VALUES (1,10,1,'paid');"
    )
    rows = connection.execute(result.sql.split("\n", 1)[1]).fetchall()
    assert rows == [(1, 10, None), (2, None, None)]


def test_left_chain_count_star_and_joined_pk_remain_distinct():
    count_star = generate(
        "show users.status and count left joined with orders left joined with shipments "
        "group by users.status",
        schema(),
    )
    count_orders = generate(
        "show users.status and count(orders.id) left joined with orders left joined with shipments "
        "group by users.status",
        schema(),
    )
    assert count_star.success, count_star.explanation
    assert count_orders.success, count_orders.explanation
    assert "COUNT(*) AS count" in count_star.sql
    assert "COUNT(orders.id) AS count" in count_orders.sql


def test_left_chain_count_star_and_joined_pk_have_null_extension_semantics():
    connection = sqlite3.connect(":memory:")
    connection.executescript(
        "CREATE TABLE users(tenant_id INTEGER,id INTEGER,status TEXT);"
        "CREATE TABLE orders(tenant_id INTEGER,id INTEGER,user_id INTEGER,status TEXT);"
        "CREATE TABLE shipments(tenant_id INTEGER,id INTEGER,order_id INTEGER,product_id INTEGER,region TEXT);"
        "INSERT INTO users VALUES (1,1,'active'),(1,2,'active');"
        "INSERT INTO orders VALUES (1,10,1,'paid');"
    )
    for expression, expected in [("count", [(1, 1), (2, 1)]), ("count(orders.id)", [(1, 1), (2, 0)])]:
        result = generate(
            f"show users.id and {expression} left joined with orders left joined with shipments group by users.id",
            schema(),
        )
        assert result.success, result.explanation
        rows = connection.execute(result.sql.split("\n", 1)[1]).fetchall()
        assert rows == expected


def test_left_chain_numeric_aggregates_preserve_null_extension():
    connection = sqlite3.connect(":memory:")
    connection.executescript(
        "CREATE TABLE users(tenant_id INTEGER,id INTEGER,status TEXT);"
        "CREATE TABLE orders(tenant_id INTEGER,id INTEGER,user_id INTEGER,status TEXT);"
        "CREATE TABLE shipments(tenant_id INTEGER,id INTEGER,order_id INTEGER,product_id INTEGER,region TEXT);"
        "INSERT INTO users VALUES (1,1,'active'),(1,2,'active');"
        "INSERT INTO orders VALUES (1,10,1,'paid');"
    )
    for function in ("SUM", "AVG", "MIN", "MAX"):
        result = generate(
            f"show users.id and {function.lower()}(orders.id) left joined with orders "
            "left joined with shipments group by users.id",
            schema(),
        )
        assert result.success, result.explanation
        rows = connection.execute(result.sql.split("\n", 1)[1]).fetchall()
        assert rows[0][0] == 1 and rows[0][1] == 10
        assert rows[1][0] == 2 and rows[1][1] is None


def test_left_chain_nullable_group_and_order_are_qualified():
    result = generate(
        "show users.id and shipments.region and count left joined with orders "
        "left joined with shipments group by users.id and shipments.region "
        "order by shipments.region desc",
        schema(),
    )
    assert result.success, result.explanation
    assert "GROUP BY users.id, shipments.region" in result.sql
    assert "ORDER BY shipments.region DESC" in result.sql


def test_left_chain_distinct_and_limit_boundaries():
    distinct = generate(
        "show distinct users.status left joined with orders left joined with shipments",
        schema(),
    )
    star = generate(
        "show distinct users left joined with orders left joined with shipments",
        schema(),
    )
    limited = generate(
        "show users.status left joined with orders left joined with shipments limit 2",
        schema(),
    )
    assert distinct.success, distinct.explanation
    assert "SELECT DISTINCT users.status" in distinct.sql
    assert star.success is False
    assert limited.success, limited.explanation
    assert limited.sql.endswith("LIMIT 2")


def test_uniform_right_chain_is_normalized_to_reversed_left():
    result = generate(
        "show users.status right joined with orders right joined with shipments "
        "where users.status = 'active' or orders.status = 'paid'",
        schema(),
    )
    assert result.success, result.explanation
    assert result.sql.startswith("-- Generated for POSTGRES\nSELECT users.status\nFROM shipments")
    assert "LEFT JOIN orders" in result.sql
    assert "LEFT JOIN users" in result.sql
    assert "WHERE (users.status = 'active' OR orders.status = 'paid')" in result.sql


def test_uniform_right_chain_supports_aliases_and_rejects_mixed_kinds():
    aliased = generate(
        "show u.status from users as u right joined with orders as o "
        "right joined with shipments as s",
        schema(),
    )
    assert aliased.success, aliased.explanation
    assert "FROM shipments AS s" in aliased.sql
    assert "LEFT JOIN orders AS o" in aliased.sql
    assert "LEFT JOIN users AS u" in aliased.sql

    mixed = generate(
        "show users.status right joined with orders left joined with shipments",
        schema(),
    )
    assert mixed.success is False
    assert mixed.sql is None


def test_left_chain_rejects_mixed_kinds_and_unsupported_shapes():
    for text in [
        "show users.status left joined with orders joined with shipments",
        "show users.status left joined with orders right joined with shipments",
        "show users.status left joined with orders left joined with shipments left joined with products joined with archives",
        "users left joined with orders left joined with shipments",
    ]:
        result = generate(text, schema())
        assert result.success is False
        assert result.sql is None


@pytest.mark.parametrize("dialect", DIALECTS)
def test_left_chain_sql_parses_in_all_dialects(dialect):
    result = generate(
        "show users.status left joined with orders left joined with shipments",
        schema(), dialect,
    )
    assert result.success, result.explanation
    assert sqlglot.parse_one(result.sql, read=dialect) is not None


@pytest.mark.parametrize("text,expected", [
    (
        ("show users.status joined with orders joined with shipments "
         "where users.status = 'active' or users.status = 'pending'"),
        "WHERE (users.status = 'active' OR users.status = 'pending')",
    ),
    (
        ("show users.status joined with orders joined with shipments "
         "where users.status = 'active' and (users.status = 'pending' or users.status = 'disabled')"),
        "WHERE users.status = 'active' AND (users.status = 'pending' OR users.status = 'disabled')",
    ),
])
def test_physical_chain_same_owner_or_preserves_parentheses(text, expected):
    result = generate(text, schema())
    assert result.success, result.explanation
    assert expected in result.sql


@pytest.mark.parametrize("text,expected", [
    (
        ("show users.status left joined with orders left joined with shipments "
         "where users.status = 'active' or users.status = 'pending'"),
        "WHERE (users.status = 'active' OR users.status = 'pending')",
    ),
    (
        ("show users.status left joined with orders left joined with shipments "
         "where orders.status = 'paid' or orders.status = 'pending'"),
        "AND (orders.status = 'paid' OR orders.status = 'pending')",
    ),
    (
        ("show users.status left joined with orders left joined with shipments "
         "where shipments.region = 'east' or shipments.region = 'west'"),
        "AND (shipments.region = 'east' OR shipments.region = 'west')",
    ),
])
def test_left_chain_same_owner_or_uses_where_or_join_on(text, expected):
    result = generate(text, schema())
    assert result.success, result.explanation
    assert expected in result.sql


def test_inner_chain_cross_owner_or_stays_in_where():
    result = generate(
        "show users.status joined with orders joined with shipments "
        "where users.status = 'active' or orders.status = 'paid'",
        schema(),
    )
    assert result.success, result.explanation
    assert "WHERE (users.status = 'active' OR orders.status = 'paid')" in result.sql
    assert "INNER JOIN" in result.sql


@pytest.mark.parametrize("text,expected", [
    (
        "show users.status left joined with orders left joined with shipments where users.status = 'active' or orders.status = 'paid'",
        "WHERE (users.status = 'active' OR orders.status = 'paid')",
    ),
    (
        "show users.status left joined with orders left joined with shipments where users.status = 'active' and (orders.status = 'paid' or users.status = 'pending')",
        "WHERE users.status = 'active' AND (orders.status = 'paid' OR users.status = 'pending')",
    ),
])
def test_left_chain_cross_owner_or_stays_in_where(text, expected):
    result = generate(text, schema())
    assert result.success, result.explanation
    assert expected in result.sql


@pytest.mark.parametrize("text", [
    "show users.status joined with orders joined with shipments whose users.status is active or users.status is pending",
    "show users.status left joined with orders left joined with shipments whose orders.status is paid or orders.status is pending",
])
def test_physical_chain_whose_or_preserves_owner(text):
    result = generate(text, schema())
    assert result.success, result.explanation


@pytest.mark.parametrize("predicate", [
    "orders.status in ('paid') or orders.status = 'pending'",
    "orders.id between 1 and 5 or orders.id between 10 and 20",
    "shipments.region like 'east%' or shipments.region like 'west%'",
])
def test_left_chain_scalar_predicates_can_form_same_owner_or(predicate):
    result = generate(
        "show users.status left joined with orders left joined with shipments where "
        + predicate,
        schema(),
    )
    assert result.success, result.explanation


@pytest.mark.parametrize("predicate", [
    "orders.status in (select status from orders)",
    "shipments.region like lower('east%')",
])
def test_physical_chain_unsupported_boolean_predicates_fail_closed(predicate):
    result = generate(
        "show users.status left joined with orders left joined with shipments where "
        + predicate,
        schema(),
    )
    assert result.success is False
    assert result.sql is None


def test_chain_standalone_not_and_double_not():
    for text, expected in (
        (
            (
                "show users.status joined with orders joined with shipments "
                "where not users.status = 'active'"
            ),
            "WHERE NOT (users.status = 'active')",
        ),
        (
            (
                "show users.status joined with orders joined with shipments "
                "where not not users.status = 'active'"
            ),
            "WHERE NOT (NOT (users.status = 'active'))",
        ),
        (
            (
                "show users.status joined with orders joined with shipments "
                "where not (users.status = 'active' or users.status = 'pending')"
            ),
            "WHERE NOT (users.status = 'active' OR users.status = 'pending')",
        ),
    ):
        result = generate(text, schema())
        assert result.success, result.explanation
        assert expected in result.sql


def test_inner_chain_cross_owner_not_stays_in_where():
    result = generate(
        "show users.status joined with orders joined with shipments "
        "where not (users.status = 'active' or orders.status = 'paid')",
        schema(),
    )
    assert result.success, result.explanation
    assert "WHERE NOT (users.status = 'active' OR orders.status = 'paid')" in result.sql


def test_left_chain_same_owner_not_uses_where_and_on():
    base = generate(
        "show users.status left joined with orders left joined with shipments "
        "where not (users.status = 'active' or users.status = 'pending')",
        schema(),
    )
    assert base.success, base.explanation
    assert "WHERE NOT (users.status = 'active' OR users.status = 'pending')" in base.sql

    joined = generate(
        "show users.status left joined with orders left joined with shipments "
        "where not (orders.status = 'paid' or orders.status = 'pending')",
        schema(),
    )
    assert joined.success, joined.explanation
    assert "AND NOT (orders.status = 'paid' OR orders.status = 'pending')" in joined.sql
    assert "WHERE NOT" not in joined.sql


@pytest.mark.parametrize("predicate", [
    "not (users.status = 'active' or orders.status = 'paid')",
    "not (users.status = 'active' and orders.status = 'paid')",
])
def test_left_chain_cross_owner_not_stays_in_where(predicate):
    result = generate(
        "show users.status left joined with orders left joined with shipments where "
        + predicate,
        schema(),
    )
    assert result.success, result.explanation
    assert "WHERE NOT (" in result.sql
    assert "AND NOT (" not in result.sql


def test_chain_not_between_in_like_and_leaf_operators():
    for text, expected in (
        (
            (
                "show users.status joined with orders joined with shipments "
                "where orders.id not between 1 and 5"
            ),
            "orders.id NOT BETWEEN 1 and 5",
        ),
        (
            (
                "show users.status joined with orders joined with shipments "
                "where orders.status not in ('paid','pending')"
            ),
            "orders.status NOT IN ('paid','pending')",
        ),
        (
            (
                "show users.status joined with orders joined with shipments "
                "where orders.status not like 'p%'"
            ),
            "orders.status NOT LIKE 'p%'",
        ),
        (
            (
                "show users.status joined with orders joined with shipments "
                "where not orders.id between 1 and 5"
            ),
            "NOT (orders.id BETWEEN 1 and 5)",
        ),
    ):
        result = generate(text, schema())
        assert result.success, result.explanation
        assert expected in result.sql


def test_ordinary_schema_aware_not_is_preserved():
    result = generate("show users where not (status = 'active' or status = 'pending')", schema())
    assert result.success, result.explanation
    assert "WHERE NOT (users.status = 'active' OR users.status = 'pending')" in result.sql


@pytest.mark.parametrize("text,expected", [
    ("show users where status not between 1 and 5", "users.status NOT BETWEEN 1 and 5"),
    ("show users where status not like 'p%'", "users.status NOT LIKE 'p%'"),
    ("show users where status not in ('active','pending')", "users.status NOT IN ('active','pending')"),
    ("show users where status is not null", "status IS NOT NULL"),
])
def test_ordinary_schema_aware_leaf_negation(text, expected):
    result = generate(text, schema())
    assert result.success, result.explanation
    assert expected in result.sql


def test_no_schema_is_not_null_remains_supported():
    result = generate("show users where status is not null")
    assert result.success, result.explanation
    assert "status IS NOT NULL" in result.sql


@pytest.mark.parametrize("text", [
    "show users where not status = 'active'",
    "show users where status not between 1 and 5",
    "show users where status not like 'p%'",
])
def test_no_schema_not_fails_closed(text):
    result = generate(text)
    assert result.success is False
    assert result.sql is None


@pytest.mark.parametrize("dialect", DIALECTS)
def test_chain_not_predicates_parse_in_all_dialects(dialect):
    result = generate(
        "show users.status left joined with orders left joined with shipments "
        "where not (orders.status = 'paid' or orders.status = 'pending') "
        "and orders.id not between 1 and 5",
        schema(),
        dialect,
    )
    assert result.success, result.explanation
    assert sqlglot.parse_one(result.sql, read=dialect) is not None


def test_base_table_alias_from_clause_and_wildcard():
    result = generate(
        "show u.status from users as u joined with orders as o joined with shipments as s "
        "where u.status = 'active' and o.status = 'paid'",
        schema(),
    )
    assert result.success, result.explanation
    assert "FROM users AS u" in result.sql
    assert "u.status = 'active'" in result.sql
    assert "o.status = 'paid'" in result.sql

    wildcard = generate(
        "show u.* from users as u joined with orders as o joined with shipments as s",
        schema(),
    )
    assert wildcard.success, wildcard.explanation
    assert "u.id, u.status, u.tenant_id" in wildcard.sql

    all_alias = generate(
        "show all from users as u joined with orders as o joined with shipments as s",
        schema(),
    )
    assert all_alias.success, all_alias.explanation
    assert "u.id, u.status, u.tenant_id" in all_alias.sql


@pytest.mark.parametrize("text", [
    "show users as u joined with orders as o joined with shipments as s",
    "show u.status from orders as u joined with orders as o joined with shipments as s",
    "show u.status from users as users joined with orders as o joined with shipments as s",
    "show u.status from users as select joined with orders as o joined with shipments as s",
    "show u.status from users as o joined with orders as o joined with shipments as s",
    "show u.status from users as u joined with orders as o joined with shipments as s where users.status = 'active'",
])
def test_base_alias_unsupported_or_colliding_forms_fail_closed(text):
    result = generate(text, schema())
    assert result.success is False
    assert result.sql is None


def test_joined_table_aliases_render_and_qualify_predicates():
    result = generate(
        "show users.status left joined with orders as o left joined with shipments as s "
        "where users.status = 'active' and o.status = 'paid' order by s.region",
        schema(),
    )
    assert result.success, result.explanation
    assert "LEFT JOIN orders AS o" in result.sql
    assert "LEFT JOIN shipments AS s" in result.sql
    assert "users.id = o.user_id" in result.sql
    assert "o.id = s.order_id" in result.sql
    assert "o.status = 'paid'" in result.sql
    assert "ORDER BY s.region ASC" in result.sql


def test_joined_alias_projection_group_aggregate_and_wildcard():
    result = generate(
        "show users.status and o.status and count left joined with orders as o "
        "left joined with shipments as s group by users.status, o.status",
        schema(),
    )
    assert result.success, result.explanation
    assert "SELECT users.status, o.status, COUNT(*) AS count" in result.sql
    assert "GROUP BY users.status, o.status" in result.sql

    wildcard = generate(
        "show users.status and o.* joined with orders as o joined with shipments as s",
        schema(),
    )
    assert wildcard.success, wildcard.explanation
    assert "o.id, o.status, o.tenant_id, o.user_id" in wildcard.sql


@pytest.mark.parametrize("text", [
    "show users as u joined with orders as o joined with shipments as s",
    "show users.status joined with orders o joined with shipments s",
    "show users.status as s joined with orders as o joined with shipments as s",
    "show users.status joined with orders as users joined with shipments as s",
    "show users.status joined with orders as o joined with shipments as o",
    "show users.status joined with orders as select joined with shipments as s",
    "show users.status joined with orders as o joined with shipments as s where orders.status = 'paid'",
])
def test_joined_alias_unsupported_forms_fail_closed(text):
    result = generate(text, schema())
    assert result.success is False
    assert result.sql is None


def test_joined_table_aliases_all_dialects():
    for dialect in DIALECTS:
        result = generate(
            "show users.status joined with orders as o joined with shipments as s "
            "where o.status = 'paid'",
            schema(),
            dialect,
        )
        assert result.success, result.explanation
        assert sqlglot.parse_one(result.sql, read=dialect) is not None


def test_direct_one_edge_alias_routing():
    inner = generate(
        "show users.status joined with orders as o where o.status = 'paid'",
        schema(),
    )
    assert inner.success, inner.explanation
    assert "INNER JOIN orders AS o" in inner.sql
    assert "users.tenant_id = o.tenant_id" in inner.sql
    assert "WHERE o.status = 'paid'" in inner.sql

    left = generate(
        "show users.status left joined with orders as o where o.status = 'paid'",
        schema(),
    )
    assert left.success, left.explanation
    assert "LEFT JOIN orders AS o" in left.sql
    assert "AND o.status = 'paid'" in left.sql

    grouped = generate(
        "show users.status and o.status and count joined with orders as o "
        "group by users.status, o.status",
        schema(),
    )
    assert grouped.success, grouped.explanation
    assert "GROUP BY users.status, o.status" in grouped.sql


def test_direct_one_edge_alias_mixed_and_column_alias_fail():
    for text in (
        "show users.status joined with orders as o where orders.status = 'paid'",
        "show users.status joined with orders as o on orders.id = users.id",
    ):
        result = generate(text, schema())
        assert result.success is False
        assert result.sql is None


def test_schema_column_aliases_render_for_base_and_joined_columns():
    base = generate(
        "show users.status as user_status joined with orders as o",
        schema(),
    )
    assert base.success, base.explanation
    assert "SELECT users.status AS user_status" in base.sql

    joined = generate(
        "show o.status as order_status joined with orders as o",
        schema(),
    )
    assert joined.success, joined.explanation
    assert "SELECT o.status AS order_status" in joined.sql


def test_schema_column_aliases_support_base_from_alias_and_multiple_outputs():
    result = generate(
        "show u.status as user_status and o.status as order_status "
        "from users as u joined with orders as o",
        schema(),
    )
    assert result.success, result.explanation
    assert "SELECT u.status AS user_status, o.status AS order_status" in result.sql


@pytest.mark.parametrize("text", [
    "show users.status as user_status and users.id as USER_STATUS joined with orders as o",
    "show users.status as select joined with orders as o",
    "show users.status as o joined with orders as o",
    "show users.unknown as user_status joined with orders as o",
    "show users.* as user_status joined with orders as o",
    "show users.status joined with orders as o where user_status = 'active'",
    "show users.status as user_status joined with orders as o group by user_status",
    "show users.status as user_status joined with orders as o order by user_status",
])
def test_schema_column_aliases_fail_closed_at_invalid_boundaries(text):
    result = generate(text, schema())
    assert result.success is False
    assert result.sql is None


def test_schema_column_aliases_preserve_distinct_and_aggregate_alias_regression():
    result = generate(
        "show distinct users.status as user_status joined with orders as o",
        schema(),
    )
    assert result.success, result.explanation
    assert "SELECT DISTINCT users.status AS user_status" in result.sql

    aggregate = generate(
        "show users.status and sum(o.id) joined with orders as o group by users.status",
        schema(),
    )
    assert aggregate.success, aggregate.explanation
    assert "SUM(o.id)" in aggregate.sql


def test_schema_column_alias_group_consistency_and_wildcard():
    grouped = generate(
        "show users.status as user_status and count joined with orders as o "
        "group by users.status",
        schema(),
    )
    assert grouped.success, grouped.explanation
    assert "SELECT users.status AS user_status, COUNT(*) AS count" in grouped.sql
    assert "GROUP BY users.status" in grouped.sql

    wildcard = generate(
        "show users.* and o.status as order_status joined with orders as o",
        schema(),
    )
    assert wildcard.success, wildcard.explanation
    assert "o.status AS order_status" in wildcard.sql

    deduped = generate(
        "show users.* and users.status as current_status joined with orders as o",
        schema(),
    )
    assert deduped.success, deduped.explanation
    assert "users.status AS current_status" in deduped.sql
    assert deduped.sql.count("users.status") == 1


def test_schema_column_alias_direct_and_right_join():
    direct = generate(
        "show users.status as user_status joined with orders as o",
        schema(),
    )
    assert direct.success, direct.explanation
    assert "SELECT users.status AS user_status" in direct.sql

    right = generate(
        "show users.status as user_status right joined with orders as o",
        schema(),
    )
    assert right.success, right.explanation
    assert "SELECT users.status AS user_status" in right.sql
    assert "FROM orders AS o" in right.sql


@pytest.mark.parametrize("text", [
    "show users.status as status and sum(status) joined with orders as o group by users.status",
    "show users.status as status joined with orders as o where status = 'active'",
])
def test_schema_column_alias_aggregate_or_same_name_reference_fails(text):
    result = generate(text, schema())
    assert result.success is False
    assert result.sql is None


def test_schema_column_alias_runtime_sqlite():
    connection = sqlite3.connect(":memory:")
    connection.executescript(
        "CREATE TABLE users(tenant_id INTEGER,id INTEGER,status TEXT);"
        "CREATE TABLE orders(tenant_id INTEGER,id INTEGER,user_id INTEGER,status TEXT);"
        "INSERT INTO users VALUES (1,1,'active'),(1,2,'disabled');"
        "INSERT INTO orders VALUES (1,10,1,'paid'),(1,11,2,'paid');"
    )
    result = generate(
        "show users.status as user_status joined with orders as o",
        schema(),
    )
    assert result.success, result.explanation
    rows = connection.execute(result.sql).fetchall()
    assert rows == [("active",), ("disabled",)]
    assert connection.execute(result.sql).description[0][0] == "user_status"


@pytest.mark.parametrize("text", [
    "show users.status as user_status",
    "show users.status as s",
])
def test_schema_column_alias_requires_physical_chain(text):
    result = generate(text, schema())
    assert result.success is False
    assert result.sql is None


@pytest.mark.parametrize("text", [
    "show users.status as user_status",
    "show users.status as user_status joined with orders as o",
])
def test_no_schema_column_alias_fails_closed(text):
    result = generate(text)
    assert result.success is False
    assert result.sql is None


@pytest.mark.parametrize("dialect", DIALECTS)
def test_schema_column_alias_parseability(dialect):
    result = generate(
        "show users.status as user_status joined with orders as o",
        schema(),
        dialect,
    )
    assert result.success, result.explanation
    assert sqlglot.parse_one(result.sql, read=dialect) is not None


@pytest.mark.parametrize("dialect", DIALECTS)
def test_direct_one_edge_alias_parseability(dialect):
    result = generate(
        "show users.status joined with orders as o where o.status = 'paid'",
        schema(),
        dialect,
    )
    assert result.success, result.explanation
    assert sqlglot.parse_one(result.sql, read=dialect) is not None


def test_physical_chain_or_words_in_literals_and_comments_are_ignored():
    result = generate(
        "show users.status left joined with orders left joined with shipments "
        "where orders.status = 'paid OR pending' /* OR orders.status = 'x' */",
        schema(),
    )
    assert result.success, result.explanation
    assert "orders.status = 'paid OR pending'" in result.sql


def test_left_chain_outer_and_joined_or_group_is_split_by_owner():
    result = generate(
        "show users.status left joined with orders left joined with shipments "
        "where users.status = 'active' "
        "and (orders.status = 'paid' or orders.status = 'pending')",
        schema(),
    )

    assert result.success, result.explanation
    assert "SELECT users.status" in result.sql
    assert "WHERE users.status = 'active'" in result.sql
    orders_join = result.sql.split("LEFT JOIN orders ON ", 1)[1].split("LEFT JOIN shipments", 1)[0]
    assert "AND (orders.status = 'paid' OR orders.status = 'pending')" in orders_join
    assert "orders.status = 'paid' OR orders.status = 'pending'" not in result.sql.split("WHERE ", 1)[-1]


def test_left_chain_two_owner_or_groups_keep_outer_and_and_source_order():
    result = generate(
        "show users.status left joined with orders left joined with shipments "
        "where (users.status = 'active' or users.status = 'pending') "
        "and (orders.status = 'paid' or orders.status = 'pending')",
        schema(),
    )

    assert result.success, result.explanation
    assert "WHERE (users.status = 'active' OR users.status = 'pending')" in result.sql
    orders_join = result.sql.split("LEFT JOIN orders ON ", 1)[1].split("LEFT JOIN shipments", 1)[0]
    assert "AND (orders.status = 'paid' OR orders.status = 'pending')" in orders_join
    assert "orders.status = 'paid' OR orders.status = 'pending'" not in result.sql.split("WHERE ", 1)[-1]


def test_inner_chain_two_owner_or_groups_remain_top_level_where():
    result = generate(
        "show users.status joined with orders joined with shipments "
        "where (users.status = 'active' or users.status = 'pending') "
        "and (orders.status = 'paid' or orders.status = 'pending')",
        schema(),
    )

    assert result.success, result.explanation
    assert (
        "WHERE (users.status = 'active' OR users.status = 'pending') "
        "AND (orders.status = 'paid' OR orders.status = 'pending')"
    ) in result.sql
    assert "JOIN orders ON" in result.sql
    assert "JOIN shipments ON" in result.sql


def test_left_chain_target_owner_or_group_is_attached_to_target_join():
    result = generate(
        "show users.status left joined with orders left joined with shipments "
        "where users.status = 'active' "
        "and (shipments.region = 'east' or shipments.region = 'west')",
        schema(),
    )

    assert result.success, result.explanation
    assert "WHERE users.status = 'active'" in result.sql
    shipments_join = result.sql.split("LEFT JOIN shipments ON ", 1)[1]
    assert "AND (shipments.region = 'east' OR shipments.region = 'west')" in shipments_join
    assert "shipments.region = 'east' OR shipments.region = 'west'" not in result.sql.split("WHERE ", 1)[-1]


@pytest.mark.parametrize("operator,pattern", [
    ("LIKE", "p%"),
    ("LIKE", "%p"),
    ("LIKE", "%p%"),
    ("LIKE", "p"),
    ("NOT LIKE", "p%"),
])
def test_left_chain_or_group_preserves_like_operator_and_pattern(operator, pattern):
    result = generate(
        "show users.status left joined with orders left joined with shipments "
        f"where orders.status {operator.lower()} '{pattern}' or orders.status = 'paid'",
        schema(),
    )

    assert result.success, result.explanation
    orders_join = result.sql.split("LEFT JOIN orders ON ", 1)[1].split("LEFT JOIN shipments", 1)[0]
    assert f"(orders.status {operator} '{pattern}'" in orders_join
    assert "OR orders.status = 'paid')" in orders_join


def test_left_chain_like_pattern_does_not_parse_quoted_or_or_comment_as_structure():
    result = generate(
        "show users.status left joined with orders left joined with shipments "
        "where orders.status like 'p% OR q%' /* OR shipments.region = 'west' */",
        schema(),
    )

    assert result.success, result.explanation
    assert "orders.status LIKE 'p% OR q%'" in result.sql
    assert "shipments.region" not in result.sql.split("LEFT JOIN shipments ON ", 1)[1]
