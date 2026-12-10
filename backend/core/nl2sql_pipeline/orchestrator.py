"""P8 NL2SQL pipeline: orchestrator (moved from nl2sql_legacy).

``PipelineNL2SQLGenerator`` is the canonical base class the facade
(``backend.core.nl2sql``) extends.  It owns the three-code-path
``generate()`` dispatch:

1. boolean/null fast path
2. template path (relational-keyword bypass)
3. enhanced fallback (G1 named-tables fail-closed gate)

All per-stage logic delegates to the pure stage modules
(``intent``, ``resolution``, ``predicates``, ``aggregations``,
``clause_extract``, ``templates``, ``ir``, ``renderer``, ``dialect``,
``validation``, ``suggestions``).  Instance-method signatures are
unchanged so the facade's ``super()`` overrides resolve exactly as they
did against the legacy class.
"""
import logging
import re
from collections import deque
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any

import sqlglot

from ..column_hint_validation import validate_column_hints
from ..nl2sql_components.boolean_conditions import extract_boolean_conditions
from ..nl2sql_components.evidence import GenerationEvidence
from ..nl2sql_components.mappings import (
    COLUMN_PATTERNS as MAPPING_COLUMN_PATTERNS,
)
from ..nl2sql_components.mappings import (
    KEYWORDS as MAPPING_KEYWORDS,
)
from ..nl2sql_components.mappings import (
    TABLE_PATTERNS as MAPPING_TABLE_PATTERNS,
)
from ..nl2sql_components.relations import JoinSpec, parse_join_spec
from ..nl2sql_components.templates import DEFAULT_QUERY_TEMPLATES, QueryTemplate
from ..nl2sql_components.tokenizer import Tokenizer
from ..nl2sql_pipeline.scanner import mask_nl2sql_non_executable
from ..nl2sql_schema import (
    SchemaContext,
    SchemaRelationshipContext,
    SchemaTableContext,
    SchemaValidationError,
    validate_schema_references,
)
from ..p1_sql_scanner import mask_non_executable
from ..sql_statements import parse_single_sql
from . import ir as _nl2sql_ir
from .aggregate_expressions import (
    BoundAggregateQuery,
    resolve_aggregate_expression_clauses,
)
from .aggregations import extract_aggregations as _pipeline_extract_aggregations
from .clause_extract import (
    check_distinct as _pipeline_check_distinct,
)
from .clause_extract import (
    extract_group_by as _pipeline_extract_group_by,
)
from .clause_extract import (
    extract_limit as _pipeline_extract_limit,
)
from .clause_extract import (
    extract_ordering as _pipeline_extract_ordering,
)
from .dialect import apply_dialect_adjustments as _apply_dialect_adjustments_impl
from .expressions import (
    ColumnRef,
    ExpressionSyntaxError,
    bind_predicate_expression,
    bind_projection_expression,
    collect_columns,
    parse_expression,
    parse_expression_span,
    projection_expression_identity,
    serialize_expression,
    validate_expression_source,
)
from .intent import (
    analyze_intent as _analyze_intent,
)
from .intent import (
    detect_operation as _detect_operation,
)
from .intent import (
    parse_text as _parse_text_impl,
)
from .models import NL2SQLResult
from .predicates import extract_conditions as _extract_conditions_enhanced_impl
from .predicates import parse_predicate_tree
from .projection_expressions import (
    AggregateExpressionClauses,
    find_aggregate_expression_clauses,
    find_projection_expressions,
)
from .renderer import add_limit as _add_limit_impl
from .renderer import render_sql as _render_sql_impl
from .resolution import (
    extract_columns as _pipeline_extract_columns,
)
from .resolution import (
    extract_joins as _pipeline_extract_joins,
)
from .resolution import (
    extract_table as _pipeline_extract_table,
)
from .resolution import (
    extract_table_subject as _pipeline_extract_table_subject,
)
from .resolution import (
    guess_join_key as _pipeline_guess_join_key,
)
from .resolution import (
    has_relational_keyword as _pipeline_has_relational_keyword,
)
from .resolution import (
    named_tables as _pipeline_named_tables,
)
from .subqueries import (
    SubquerySyntaxError,
    parse_subquery_span,
    serialize_subquery,
)
from .suggestions import generate_suggestions as _pipeline_generate_suggestions
from .templates import (
    generate_from_template as _pipeline_generate_from_template,
)
from .templates import (
    template_suggestions as _pipeline_template_suggestions,
)
from .validation import validate_sql as _validate_sql_impl

logger = logging.getLogger(__name__)

# Canonical table_hint identifier rule, shared by the orchestrator (which
# raises ValueError for direct callers) and the API boundary (which
# converts the violation into a 4xx validation error before generation).
SAFE_TABLE_HINT = re.compile(
    r"[A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)*"
)
_UNSUPPORTED_DDL = re.compile(
    r"(?<![\w$])(drop|create|alter|truncate|grant|revoke)(?![\w$])",
    re.IGNORECASE,
)
_UNSUPPORTED_CN_DDL = re.compile(
    r"(?:删除|移除|清空|清除|截断|创建|新建|建立|修改|变更|更改)"
    r"\s*[^\s,，。;；]{0,32}?(?:数据库|数据表|索引|视图|表)"
)
_DATE_INTERVAL = re.compile(
    r"(?:最近|过去|(?<![\w$])(?:last|past)(?![\w$]))\s*(-?\d+)\s*"
    r"(天|日|周|星期|月|年|days?(?![\w$])|weeks?(?![\w$])|"
    r"months?(?![\w$])|years?(?![\w$]))",
    re.IGNORECASE,
)
MAX_NL2SQL_DATE_INTERVAL_DAYS = 36525
_SCHEMA_WHOSE_PREFIX = re.compile(
    r"\bwhose\s+"
    r"([A-Za-z_][A-Za-z0-9_$]*|"
    r"[A-Za-z_][A-Za-z0-9_$]*\.[A-Za-z_][A-Za-z0-9_$]*|"
    r"[A-Za-z_][A-Za-z0-9_$]*\.[A-Za-z_][A-Za-z0-9_$]*\.[A-Za-z_][A-Za-z0-9_$]*)\s+"
    r"(is\s+not|isn't|is|equals|<>|!=|>=|<=|=|>|<)\s*",
    re.IGNORECASE,
)
_SCHEMA_ZERO_COUNT_PATTERNS = (
    re.compile(r"\b(?:including|include)\s+zero(?:s)?\b", re.IGNORECASE),
    re.compile(r"\bwith\s+zero\s+[A-Za-z_][A-Za-z0-9_$]*\b", re.IGNORECASE),
    re.compile(
        r"\b(?:including|include)\s+(?:users|those)\s+with\s+no\s+[A-Za-z_][A-Za-z0-9_$]*\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:including|include)\s+(?:users|those)\s+with\s+zero\s+[A-Za-z_][A-Za-z0-9_$]*\b",
        re.IGNORECASE,
    ),
    re.compile(r"含\s*[0０零]"),
    re.compile(r"(?:包括|包含)\s*没有[\u4e00-\u9fff]{1,12}的用户"),
    re.compile(r"没有[\u4e00-\u9fff]{1,12}的用户也(?:包括|包含)"),
)
_SCHEMA_WHOSE_REJECTED_VALUES = {
    "and", "or", "not", "is", "null", "true", "false", "unknown",
    "select", "from", "where", "group", "order", "by", "limit",
    "current_date", "current_timestamp", "now",
}
_SCHEMA_WHOSE_CJK_CONNECTORS = {"和", "或", "且", "并", "与", "跟", "及"}


@dataclass(frozen=True)
class _SchemaWhoseParsed:
    """Schema-safe lexical result for one whose predicate."""

    raw_column: str
    operator: str
    literal: str
    span: tuple[int, int]


_SCHEMA_JOINED_ON_PREFIX = re.compile(
    r"\b(?:(inner|left|right)\s+)?joined\s+on\b",
    re.IGNORECASE,
)
_SCHEMA_JOINED_ON_OPERAND = re.compile(
    r"[A-Za-z_][A-Za-z0-9_$]*\.[A-Za-z_][A-Za-z0-9_$]*"
    r"(?:\.[A-Za-z_][A-Za-z0-9_$]*)?"
)
_SCHEMA_JOINED_WITH_PREFIX = re.compile(
    r"\b(?:(inner|left|right)\s+)?joined\s+with\s+"
    r"([A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)?)\b",
    re.IGNORECASE,
)
_SCHEMA_DIAGNOSTIC_VALUES = {
    "active", "inactive", "enabled", "disabled", "valid", "invalid",
    "completed", "pending", "paid", "unpaid", "done", "true", "false",
}
_SCHEMA_DIAGNOSTIC_KEYWORDS = {
    "and", "or", "not", "is", "where", "with", "by", "group", "grouped",
    "order", "ordered", "sort", "sorted", "asc", "desc", "ascending",
    "descending", "users", "user", "show", "list", "find", "display",
}
_SCHEMA_DIAGNOSTIC_COLUMN_ALLOWLIST = {
    "password", "nickname", "token", "hash", "bio", "avatar",
}
_SCHEMA_GROUP_LABEL_COLUMNS = {
    "部门": ("department", "dept"),
    "状态": ("status",),
    "类型": ("type",),
    "分类": ("category",),
    "日期": ("date",),
    "地区": ("region",),
    "区域": ("region",),
    "品牌": ("brand",),
    "级别": ("level",),
    "优先级": ("priority",),
}


class PipelineNL2SQLGenerator:
    """NL2SQL pipeline base class.

    Identical in behaviour to the legacy ``NL2SQLGenerator`` — it merely
    delegates every per-stage concern to a pure function in the
    ``nl2sql_pipeline`` package so the class body reads as an explicit
    orchestration of the target stages:

        Intent → Entity Resolution → Relation Resolution →
        Predicate Resolution → Query IR → Dialect Renderer →
        AST Validation → Evidence/Confidence
    """

    # Canonical mappings live in nl2sql_components.mappings.
    KEYWORDS = MAPPING_KEYWORDS
    TABLE_PATTERNS = MAPPING_TABLE_PATTERNS
    COLUMN_PATTERNS = MAPPING_COLUMN_PATTERNS

    def __init__(self, default_dialect: str = "hive"):
        """Initialize generator with default dialect and template system."""
        self.default_dialect = default_dialect
        self.tokenizer = Tokenizer()
        self._init_query_templates()

    def _init_query_templates(self) -> None:
        """Initialize prioritized query templates from the canonical module."""
        self.query_templates: list[QueryTemplate] = list(DEFAULT_QUERY_TEMPLATES)
        self.query_templates.sort(key=lambda template: template.priority, reverse=True)

    def _match_templates(
        self, text: str
    ) -> tuple[QueryTemplate | None, dict[str, Any] | None]:
        """Try to match input text against query templates.

        Explicit INSERT/UPDATE/DELETE requests bypass template matching and
        flow through the enhanced semantic builder instead.
        """
        operation = self._detect_operation(text)
        if operation in {"INSERT", "UPDATE", "DELETE"}:
            return None, None
        for template in self.query_templates:
            match_result = template.match(text)
            if match_result:
                logger.debug(
                    "Matched template '%s' with priority %s",
                    template.name,
                    template.priority,
                )
                return template, match_result
        return None, None

    def _tokenize_and_analyze(self, text: str) -> dict[str, Any]:
        """Tokenize text and perform semantic analysis.

        Delegates to ``nl2sql_pipeline.intent.analyze_intent``.
        """
        return _analyze_intent(text)

    def _generate_from_template(
        self,
        template: QueryTemplate,
        match_groups: dict[str, Any],
        analysis: dict[str, Any],
        dialect: str,
        table_hint: str | None,
        column_hints: list[str] | None,
        text_lower: str = "",
        text_original: str = "",
    ) -> NL2SQLResult:
        """Generate SQL from a matched template.

        Delegates to ``nl2sql_pipeline.templates.generate_from_template``.
        """
        return _pipeline_generate_from_template(
            template, match_groups, analysis, dialect,
            table_hint, column_hints,
            text_lower, text_original,
            table_patterns=self.TABLE_PATTERNS,
            column_patterns=self.COLUMN_PATTERNS,
        )

    def _generate_suggestions_for_template(
        self,
        template: QueryTemplate,
        table: str,
        columns: list[str],
        dialect: str,
    ) -> list[str]:
        """Generate suggestions specific to template-based generation.

        Delegates to ``nl2sql_pipeline.templates.template_suggestions``.
        """
        return _pipeline_template_suggestions(template, table, columns, dialect)

    def generate(
        self,
        text: str,
        dialect: str | None = None,
        table_hint: str | None = None,
        column_hints: list[str] | None = None,
        schema: SchemaContext | None = None,
    ) -> NL2SQLResult:
        """Generate SQL from natural language text."""
        # Validate inputs
        if not isinstance(text, str):
            raise TypeError("text must be a string")
        if not text.strip():
            return self._apply_confidence_policy(NL2SQLResult(
                success=False,
                input_text=text,
                dialect=(dialect or self.default_dialect).strip().lower(),
                explanation="Natural-language input cannot be empty",
                suggestions=["Describe the query you want to generate."],
                evidence=GenerationEvidence(),
            ))
        normalized_dialect = (dialect or self.default_dialect).strip().lower()
        from ..config import SUPPORTED_DIALECTS
        if normalized_dialect not in SUPPORTED_DIALECTS:
            raise ValueError(
                f"Unsupported dialect: {dialect}. "
                f"Supported: {', '.join(SUPPORTED_DIALECTS)}"
            )
        normalized_table_hint = (
            table_hint.strip() if isinstance(table_hint, str) else table_hint
        )
        if normalized_table_hint and not SAFE_TABLE_HINT.fullmatch(normalized_table_hint):
            raise ValueError(
                "table_hint must be a simple SQL identifier or dotted identifier"
            )
        column_hints_error = validate_column_hints(column_hints)
        if column_hints_error:
            return NL2SQLResult(
                success=False,
                input_text=text,
                dialect=normalized_dialect,
                explanation=column_hints_error,
                confidence=0.0,
                evidence=GenerationEvidence(),
            )
        # Length guard (from production_hardening)
        from ..config import settings
        max_input_length = getattr(settings, "nl2sql_max_input_length", 8192)
        if len(text) > max_input_length:
            return NL2SQLResult(
                success=False,
                input_text=text[:200] + "...",
                dialect=normalized_dialect,
                explanation=(
                    f"Input text exceeds maximum length of "
                    f"{max_input_length} characters"
                ),
                suggestions=["Please shorten the natural-language query and try again."],
                evidence=GenerationEvidence(),
            )
        executable_intent = mask_nl2sql_non_executable(text)
        raw_exists_requested = bool(
            re.search(r"(?<![\w$])(?:NOT\s+)?EXISTS\s*\(", executable_intent, re.IGNORECASE)
        )
        raw_subquery_requested = bool(re.search(r"\(\s*SELECT\b", executable_intent, re.IGNORECASE))
        raw_in_requested = bool(re.search(r"\b(?:NOT\s+)?IN\s*\(\s*SELECT\b", executable_intent, re.IGNORECASE))
        raw_scalar_requested = bool(re.search(
            r"\(\s*SELECT\s+(?:COUNT|SUM|AVG|MIN|MAX)\s*\(",
            executable_intent, re.IGNORECASE,
        ))
        ddl_match = _UNSUPPORTED_DDL.search(executable_intent)
        cn_ddl_match = _UNSUPPORTED_CN_DDL.search(executable_intent)
        if ddl_match is not None or cn_ddl_match is not None:
            if ddl_match is not None:
                operation = ddl_match.group(1).upper()
            else:
                operation = cn_ddl_match.group(0) if cn_ddl_match is not None else "DDL"
            return NL2SQLResult(
                success=False,
                input_text=text,
                dialect=normalized_dialect,
                explanation=f"DDL operation {operation} is not supported by NL2SQL",
                confidence=0.0,
                suggestions=["Use SELECT, INSERT, UPDATE, or DELETE explicitly."],
                evidence=GenerationEvidence(),
            )
        max_interval_days = getattr(
            settings, "nl2sql_max_date_interval_days", MAX_NL2SQL_DATE_INTERVAL_DAYS,
        )
        for interval_match in _DATE_INTERVAL.finditer(executable_intent):
            raw_value, unit = interval_match.groups()
            if raw_value.startswith("-"):
                return NL2SQLResult(
                    success=False, input_text=text, dialect=normalized_dialect,
                    explanation="Date interval cannot be negative", confidence=0.0,
                    suggestions=["Use a non-negative date interval."], evidence=GenerationEvidence(),
                )
            # Keep the lexical representation bounded too: downstream stages
            # parse this number again. Normal leading zeros are valid, while
            # thousands of zero digits cannot reach an unbounded int().
            if len(raw_value) > 64:
                return NL2SQLResult(
                    success=False, input_text=text, dialect=normalized_dialect,
                    explanation="Date interval representation exceeds the maximum supported length",
                    confidence=0.0, suggestions=["Use a shorter date interval number."],
                    evidence=GenerationEvidence(),
                )
            normalized_amount = raw_value.lstrip("0") or "0"
            amount = (
                max_interval_days + 1
                if len(normalized_amount) > len(str(max_interval_days))
                else int(normalized_amount)
            )
            unit_lower = unit.lower()
            multiplier = 1
            if unit_lower in {"周", "星期", "week", "weeks"}:
                multiplier = 7
            elif unit_lower in {"月", "month", "months"}:
                multiplier = 31
            elif unit_lower in {"年", "year", "years"}:
                multiplier = 366
            if amount * multiplier > max_interval_days:
                return NL2SQLResult(
                    success=False, input_text=text, dialect=normalized_dialect,
                    explanation=(
                        "Date interval exceeds the maximum supported range of "
                        f"{max_interval_days} days"
                    ), confidence=0.0,
                    suggestions=["Use a shorter date interval."], evidence=GenerationEvidence(),
                )
        # Validate an explicitly requested row limit before the extraction
        # stage.  This turns huge numeric literals into a controlled failed
        # generation instead of an uncaught int-conversion exception (500 at
        # the API boundary), and prevents silently dropping the limit.
        try:
            self._extract_limit(executable_intent)
        except ValueError as exc:
            return NL2SQLResult(
                success=False,
                input_text=text,
                dialect=normalized_dialect,
                explanation=str(exc),
                confidence=0.0,
                suggestions=["Use a LIMIT value no greater than 1000000."],
                evidence=GenerationEvidence(),
            )
        dialect = normalized_dialect
        table_hint = normalized_table_hint
        text_lower = text.lower()

        log_text = text[:50].replace("\r", "\\r").replace("\n", "\\n")
        logger.info("NL2SQL: Processing '%s...' for dialect %s", log_text, dialect)
        analysis = self._tokenize_and_analyze(text)
        logger.debug(
            "Token analysis: %d tokens, %d tables, %d columns",
            len(analysis["tokens"]),
            len(analysis["tables"]),
            len(analysis["columns"]),
        )
        # Fail closed for text with no recognized intent, entity, predicate,
        # or time expression.  This prevents arbitrary words from becoming
        # ``SELECT * FROM table_name`` while preserving useful bare period
        # requests such as ``last 7 days`` and ``today``.
        recognized_time = bool(
            re.search(
                r"(?:今天|昨天|前天|明天|本周|本月|本年|"
                r"(?<![\w$])(?:today|yesterday|tomorrow|last|past|recent|"
                r"week|month|year|day)(?![\w$]))",
                executable_intent.lower(),
                re.IGNORECASE,
            )
        )
        recognized_intent = bool(
            analysis.get("tables")
            or analysis.get("columns")
            or analysis.get("operations")
            or extract_boolean_conditions(text)
            or recognized_time
        )
        if schema is not None:
            if not schema.is_valid:
                return self._schema_failure(
                    text, dialect, "The provided schema is invalid."
                )
            schema_tables = self._schema_table_mentions(text, schema)
            recognized_intent = recognized_intent or bool(schema_tables)
        if not recognized_intent:
            return NL2SQLResult(
                success=False,
                input_text=text,
                dialect=dialect,
                explanation="Unable to recognize a SQL intent or supported entity",
                confidence=0.0,
                suggestions=["Mention an operation and table, e.g. 'show all users'."],
                evidence=GenerationEvidence(),
            )

        projection_spans = find_projection_expressions(text, executable_intent)
        try:
            aggregate_clauses = find_aggregate_expression_clauses(text, executable_intent, projection_spans)
        except ValueError:
            return self._schema_failure(text, dialect, "Invalid aggregate, grouping, or ordering expression.")
        if aggregate_clauses is not None and schema is None:
            return self._schema_failure(text, dialect, "Aggregate and clause expressions require schema-aware joins.")
        if raw_scalar_requested:
            projection_spans = None
            aggregate_clauses = None
        predicate_scan_text = executable_intent
        if raw_exists_requested or raw_in_requested:
            raw_predicate_spans = (*self._schema_raw_exists_spans(text), *self._schema_raw_in_spans(text))
            for raw_span in reversed(raw_predicate_spans):
                predicate_scan_text = self._schema_mask_span(predicate_scan_text, raw_span)
        predicate_expression_requested = bool(
            re.search(
                r"\b(?:where|whose)\b[^;]*?(?:[+*/%]|\b(?:lower|upper|abs|round)\s*\()",
                predicate_scan_text,
                re.IGNORECASE,
            )
        ) or bool(
            re.search(r"\b(?:joined\s+with|joined\s+on)\b", executable_intent, re.IGNORECASE)
            and re.search(
                r"\b(?:where|whose)\b[^;]*?\bis\s+(?:not\s+)?null\b",
                predicate_scan_text,
                re.IGNORECASE,
            )
        )
        if raw_in_requested:
            predicate_expression_requested = False
        if aggregate_clauses is None and projection_spans is not None and predicate_expression_requested:
            if len(re.findall(r"\bjoined\s+with\b", executable_intent, re.IGNORECASE)) > 1:
                return self._schema_failure(
                    text, dialect, "Projection and predicate expressions cannot be combined across multi-hop chains."
                )
            projection_spans = None
            predicate_expression_requested = False
        if predicate_expression_requested and schema is None:
            return self._schema_failure(
                text, dialect, "Predicate expressions require schema-aware resolution."
            )
        if raw_exists_requested and schema is None:
            return self._schema_failure(
                text, dialect, "EXISTS subqueries require schema-aware resolution."
            )
        if raw_in_requested and schema is None:
            return self._schema_failure(
                text, dialect, "IN subqueries require schema-aware resolution."
            )
        if raw_scalar_requested and schema is None:
            return self._schema_failure(
                text, dialect, "Scalar subqueries require schema-aware resolution."
            )
        if raw_subquery_requested and not raw_exists_requested and not raw_in_requested and not raw_scalar_requested and schema is None:
            return self._schema_failure(
                text, dialect, "Only EXISTS subqueries are supported in this phase."
            )
        if (projection_spans is not None or predicate_expression_requested) and schema is None:
            return self._schema_failure(
                text, dialect, "Projection expressions require a schema-aware physical join."
            )

        if schema is not None:
            return self._generate_with_schema(
                text,
                text_lower,
                dialect,
                table_hint,
                column_hints,
                analysis,
                schema,
                projection_spans=projection_spans,
                predicate_expression_requested=predicate_expression_requested,
                aggregate_clauses=aggregate_clauses,
                raw_exists_requested=raw_exists_requested,
                raw_subquery_requested=raw_subquery_requested,
                raw_in_requested=raw_in_requested,
                raw_scalar_requested=raw_scalar_requested,
            )

        # The legacy no-schema parser does not retain unary NOT or NOT
        # BETWEEN/IN/LIKE operators; dropping them would change the predicate.
        # Keep the no-schema path fail-closed instead of emitting wrong SQL.
        no_schema_executable = mask_nl2sql_non_executable(text)
        no_schema_negation = re.search(
            r"(?<!\bis\s)\bnot\s*(?:\(\s*)?[A-Za-z_][A-Za-z0-9_$.]*\s*"
            r"(?:=|!=|<>|>=|<=|>|<|\bin\b|\blike\b|\bbetween\b|\bis\b)",
            no_schema_executable,
            re.IGNORECASE,
        ) or re.search(
            r"\b[A-Za-z_][A-Za-z0-9_$.]*\s+not\s+(?:between|like)\b",
            no_schema_executable,
            re.IGNORECASE,
        )
        if no_schema_negation is not None:
            return NL2SQLResult(
                success=False,
                input_text=text,
                dialect=dialect,
                explanation=(
                    "NOT predicates require schema-aware resolution; "
                    "provide a schema so negation is preserved."
                ),
                confidence=0.0,
                suggestions=["Provide schema metadata for NOT predicates."],
                evidence=GenerationEvidence(),
            )

        no_schema_executable_for_aliases = mask_nl2sql_non_executable(text)
        if re.search(
            r"\b[A-Za-z_][A-Za-z0-9_$]*\.[A-Za-z_][A-Za-z0-9_$]*\s+"
            r"as\s+[A-Za-z_][A-Za-z0-9_$]*\b",
            no_schema_executable_for_aliases,
            re.IGNORECASE,
        ):
            return NL2SQLResult(
                success=False,
                input_text=text,
                dialect=dialect,
                explanation=(
                    "Projection column aliases require schema-aware resolution; "
                    "provide a schema so aliases are preserved."
                ),
                confidence=0.0,
                suggestions=["Provide schema metadata for projection aliases."],
                evidence=GenerationEvidence(),
            )
        if re.search(
            r"\b(?:from|joined\s+with|target)\s+[A-Za-z_][A-Za-z0-9_$.]*\s+"
            r"as\s+[A-Za-z_][A-Za-z0-9_$]*\b",
            no_schema_executable_for_aliases,
            re.IGNORECASE,
        ):
            return NL2SQLResult(
                success=False,
                input_text=text,
                dialect=dialect,
                explanation=(
                    "Table aliases require schema-aware resolution; "
                    "provide a schema so aliases are preserved."
                ),
                confidence=0.0,
                suggestions=["Provide schema metadata for table aliases."],
                evidence=GenerationEvidence(),
            )

        boolean_conditions = extract_boolean_conditions(text)
        has_explicit_null_predicate = any(
            keyword in text_lower
            for keyword in [
                "为空",
                "空值",
                "is null",
                "null",
                "empty",
                "非空",
                "不为空",
                "is not null",
                "not null",
                "not empty",
            ]
        )
        if boolean_conditions or has_explicit_null_predicate:
            parsed = self._parse_text(text_lower, text)
            parsed.update(analysis)
            operation = self._detect_operation(text_lower)
            cn_rel_table = self._cn_relation_table(text_lower)
            table: str
            if self._has_relational_keyword(text_lower):
                # Relational subject: 'users who have orders where price = 5'
                # must yield FROM users, not FROM orders.
                table = (
                    table_hint
                    or self._extract_table_subject(text_lower, cn_rel_table)
                    or self._extract_table(text_lower)
                )
            else:
                table = table_hint or self._extract_table(text_lower)
            columns = column_hints if column_hints else self._extract_columns(text_lower)
            conditions = self._extract_conditions_enhanced(text_lower, text)
            aggregations = self._extract_aggregations(text_lower)
            group_by = self._extract_group_by(text_lower)
            ordering = self._extract_ordering(text_lower)
            limit = self._extract_limit(text_lower)
            joins = self._extract_joins(text_lower)
            distinct = self._check_distinct(text_lower)
            sql, explanation, confidence, evidence = self._build_sql_enhanced(
                operation, table, columns, conditions, aggregations,
                group_by, ordering, limit, joins, distinct, dialect,
            )
            if sql is None:
                suggestions = [
                    (
                        "Specify the relationship between tables, e.g., "
                        "'users.id = invoices.user_id'"
                    ),
                ]
            else:
                suggestions = self._generate_suggestions(text, sql, dialect)
            return self._apply_confidence_policy(NL2SQLResult(
                success=sql is not None,
                input_text=text,
                sql=sql,
                dialect=dialect,
                explanation=explanation,
                confidence=confidence,
                evidence=evidence,
                suggestions=suggestions,
                parsed_elements=parsed,
            ))

        # Template selection is structural intent detection.  Quoted values
        # and comments must not make a request look like TOP/aggregate/etc.;
        # template generation still receives the original text below for
        # literal-preserving condition extraction.
        template, match_groups = self._match_templates(executable_intent)
        # If relational keywords detected (D2), bypass templates and use
        # the enhanced path to ensure EXISTS/NOT EXISTS structure instead
        # of a physical JOIN.
        if template and self._has_relational_keyword(text_lower):
            template = None
            logger.debug("NL2SQL: Relational keyword detected, bypassing template matching")
        # A select/simpler template that captures a request naming two
        # tables via Chinese connectives (用户 和 发票) must route to the
        # enhanced path too: the select_with_columns / simple_select
        # templates would silently drop the second table's relationship
        # instead of failing closed.
        elif template and template.name in ("select_with_columns", "simple_select"):
            if len(self._named_tables(text_lower)) >= 2:
                template = None
                logger.debug("NL2SQL: multi-table select captured by select template, bypassing")
        if template and match_groups is not None:
            result = self._generate_from_template(
                template, match_groups, analysis, dialect,
                table_hint, column_hints, text_lower, text,
            )
            result = self._apply_confidence_policy(result)
            if result.success:
                logger.info(
                    "NL2SQL: Template '%s' matched with confidence %.2f",
                    template.name,
                    result.confidence,
                )
                return result

        logger.debug("NL2SQL: Falling back to keyword-based extraction")
        parsed = self._parse_text(text_lower, text)
        parsed.update(analysis)
        operation = self._detect_operation(text_lower)
        columns = column_hints if column_hints else self._extract_columns(text_lower)
        conditions = self._extract_conditions_enhanced(text_lower, text)
        aggregations = self._extract_aggregations(text_lower)
        group_by = self._extract_group_by(text_lower)
        ordering = self._extract_ordering(text_lower)
        limit = self._extract_limit(text_lower)
        joins = self._extract_joins(text_lower)
        distinct = self._check_distinct(text_lower)

        # Table-name ownership (G1): a request that mentions two or more
        # tables is a relational/join request; it only succeeds when every
        # pair between the mentioned tables has a canonical relationship.
        named_tables = self._named_tables(text_lower)
        cn_rel_table = self._cn_relation_table(text_lower)
        if len(named_tables) >= 2:
            # Relational subject-table resolution: when the request carries
            # a relational connective (D2/CN 有<relation>的<subject>), the
            # outer FROM is the subject table, not the relation table the
            # connective names.
            if table_hint is not None:
                table = table_hint
            elif self._has_relational_keyword(text_lower):
                subject_table = self._extract_table_subject(text_lower, cn_rel_table)
                table = subject_table if subject_table is not None else str(named_tables[0])
            else:
                table = str(named_tables[0])
            unresolved = [j for j in joins if j.get("condition") is None]
            if unresolved:
                pair_desc = " ⟷ ".join(
                    [j.get("subject") or table for j in unresolved]
                    + [j["table"] for j in unresolved]
                )
                return self._apply_confidence_policy(NL2SQLResult(
                    success=False,
                    input_text=text,
                    sql=None,
                    dialect=dialect,
                    explanation=(
                        "Unable to safely infer the relationship between the "
                        f"table(s) involved ({pair_desc}). Please provide the "
                        "join condition or schema relationship."
                    ),
                    confidence=0.0,
                    evidence=GenerationEvidence(),
                    suggestions=[
                        (
                            "Specify the relationship between tables, e.g., "
                            "'users.id = invoices.user_id'"
                        ),
                    ],
                ))
        else:
            cn_rel_table = self._cn_relation_table(text_lower)
            if self._has_relational_keyword(text_lower):
                table = (
                    table_hint
                    or self._extract_table_subject(text_lower, cn_rel_table)
                    or "table_name"
                )
            else:
                table = table_hint or self._extract_table(text_lower)

        sql, explanation, confidence, evidence = self._build_sql_enhanced(
            operation, table, columns, conditions, aggregations,
            group_by, ordering, limit, joins, distinct, dialect,
        )
        if sql is None:
            suggestions = [
                (
                    "Specify the relationship between tables, e.g., "
                    "'users.id = invoices.user_id'"
                ),
            ]
        else:
            suggestions = self._generate_suggestions(text, sql, dialect)

        return self._apply_confidence_policy(NL2SQLResult(
            success=sql is not None,
            input_text=text,
            sql=sql,
            dialect=dialect,
            explanation=explanation,
            confidence=confidence,
            evidence=evidence,
            suggestions=suggestions,
            parsed_elements=parsed,
        ))

    @staticmethod
    def _schema_failure(text: str, dialect: str, explanation: str) -> NL2SQLResult:
        return NL2SQLResult(
            success=False,
            input_text=text,
            dialect=dialect,
            sql=None,
            explanation=explanation,
            confidence=0.0,
            suggestions=["Provide an unambiguous table, column, or schema relationship."],
            evidence=GenerationEvidence(),
            schema_used=False,
        )

    @staticmethod
    def _schema_text_match(text: str, pattern: str) -> re.Match | None:
        if pattern.isascii():
            return re.search(
                r"(?<![\w$])" + re.escape(pattern) + r"(?![\w$])",
                text,
                re.IGNORECASE,
            )
        return re.search(re.escape(pattern), text, re.IGNORECASE)

    def _schema_table_mentions(
        self, text: str, schema: SchemaContext
    ) -> list[SchemaTableContext]:
        """Find exact schema names and uniquely mapped existing aliases."""
        executable = mask_nl2sql_non_executable(text)
        found: dict[str, tuple[int, SchemaTableContext]] = {}
        for table in schema.tables:
            match = self._schema_text_match(executable, table.name)
            if match:
                found.setdefault(table.key, (match.start(), table))
        for pattern, mapped_name in self.TABLE_PATTERNS.items():
            if pattern == "order" and re.search(r"\border\b\s+by\b", executable, re.IGNORECASE):
                continue
            candidates = schema.table_candidates(mapped_name)
            if len(candidates) != 1:
                continue
            match = self._schema_text_match(executable, pattern)
            if match:
                table = candidates[0]
                found.setdefault(table.key, (match.start(), table))
        return [table for _, table in sorted(found.values(), key=lambda item: item[0])]

    def _schema_unknown_table_patterns(
        self,
        text: str,
        schema: SchemaContext,
        ignored_spans: tuple[tuple[int, int], ...] = (),
    ) -> list[str]:
        """Return mapped table names mentioned by the request but absent in schema."""
        text = mask_nl2sql_non_executable(text)
        for start, end in ignored_spans:
            text = text[:start] + " " * (end - start) + text[end:]
        unknown: list[str] = []
        for pattern, mapped in self.TABLE_PATTERNS.items():
            if pattern == "order" and re.search(r"\border\b\s+by\b", text, re.IGNORECASE):
                continue
            match = self._schema_text_match(text, pattern)
            if not match:
                continue
            if schema.table_candidates(mapped):
                continue
            if mapped in {"table", "data"}:
                continue
            unknown.append(mapped)
        return sorted(set(unknown))

    def _schema_entity_counter_tables(self, text: str) -> set[str]:
        """Find entity counters without treating data words as counts."""
        text = mask_nl2sql_non_executable(text)
        return {
            mapped for pattern, mapped in self.TABLE_PATTERNS.items()
            if re.search(re.escape(pattern) + r"数(?!据|字|组)", text, re.IGNORECASE)
        }

    def _schema_aggregation_intent(self, text: str) -> bool:
        text = mask_nl2sql_non_executable(text)
        return bool(re.search(
            r"\b(?:number\s+of|count(?:\s+of)?|how\s+many|sum|average|avg|maximum|minimum|max|min)\b|"
            r"统计|数量|多少|几个|总数|个数|条数|件数|行数|人数|记录数|"
            r"平均|总和|汇总|最大|最小|最多|最少",
            text,
            re.IGNORECASE,
        )) or bool(self._schema_entity_counter_tables(text))

    def _schema_resolve_english_group_label(
        self, text: str, schema: SchemaContext
    ) -> tuple[SchemaTableContext, str, tuple[int, int]] | None:
        if not self._schema_aggregation_intent(text):
            return None
        match = re.search(
            r"\b(?:per|each)\s+([A-Za-z_][A-Za-z0-9_$]*)\b",
            text,
            re.IGNORECASE,
        )
        if match is None:
            return None
        label = match.group(1)
        tail = text[match.end():].strip(" \t\r\n,.;，。；")
        if tail and not (
            re.match(
                r"^(?:where|whose|order(?:ed)?\s+by|sort(?:ed)?\s+by|limit|top\s+\d+)\b",
                tail,
                re.IGNORECASE,
            )
            or self._schema_is_zero_count_suffix(tail)
        ):
            raise SchemaValidationError("multiple schema group labels are unsupported")
        return self._schema_resolve_group_label(
            text, label, (match.start(), match.end()), schema
        )

    def _schema_resolve_chinese_group_label(
        self, text: str, schema: SchemaContext
    ) -> tuple[SchemaTableContext, str, tuple[int, int]] | None:
        if not self._schema_aggregation_intent(text):
            return None
        match = re.search(
            r"(?:每个|各个|每位)\s*([\u4e00-\u9fff]{1,8}?)"
            r"(?=的|员工|订单|产品|客户|交易|支付|日志|记录|数量|用户|$)",
            text,
        )
        if match is None:
            return None
        if re.search(r"每个|各个|每位", text[match.end():]):
            raise SchemaValidationError("multiple schema group labels are unsupported")
        return self._schema_resolve_group_label(
            text, match.group(1), (match.start(), match.end()), schema
        )

    def _schema_resolve_group_label(
        self,
        text: str,
        label: str,
        span: tuple[int, int],
        schema: SchemaContext,
    ) -> tuple[SchemaTableContext, str, tuple[int, int]]:
        """Resolve one consumed label without treating its table as a JOIN."""
        masked = text[:span[0]] + " " * (span[1] - span[0]) + text[span[1]:]
        mentioned = self._schema_table_mentions(masked, schema)
        if len(mentioned) != 1:
            raise SchemaValidationError("schema group label subject is ambiguous")
        data_table = mentioned[0]
        column_names = (label, *_SCHEMA_GROUP_LABEL_COLUMNS.get(label, ()))
        column_keys = {name.casefold() for name in column_names}
        direct_columns = {
            column for column in data_table.columns
            if column.casefold() in column_keys
        }
        if len(direct_columns) > 1:
            raise SchemaValidationError("schema group label column is ambiguous")
        if direct_columns:
            return data_table, direct_columns.pop(), span

        label_tables = schema.table_candidates(label)
        if not label_tables:
            mapped_labels = [
                mapped for pattern, mapped in self.TABLE_PATTERNS.items()
                if pattern.casefold() == label.casefold()
            ]
            candidates = [
                candidate
                for mapped in mapped_labels
                for candidate in schema.table_candidates(mapped)
            ]
            label_tables = tuple({candidate.key: candidate for candidate in candidates}.values())
        if len(label_tables) != 1:
            raise SchemaValidationError("schema group label is not a unique table")
        label_table = label_tables[0]
        if label_table.key == data_table.key:
            raise SchemaValidationError("schema group label cannot be the subject table")

        # Only an explicitly declared data-table -> label-table relationship
        # proves that the data table carries the grouping foreign key.  The
        # relationship index also exposes synthetic reverse entries for join
        # resolution, which must not be used here: accepting one would make a
        # request such as "users per order" group users by their primary key.
        relationships = tuple(
            relationship
            for relationship in schema.relationships
            if relationship.from_table.casefold() == data_table.key
            and relationship.to_table.casefold() == label_table.key
        )
        if len(relationships) == 1:
            label_singular = (
                label[:-1] if label.casefold().endswith("s") else label
            )
            table_basename = label_table.name.rsplit(".", 1)[-1]
            table_singular = (
                table_basename[:-1]
                if table_basename.casefold().endswith("s")
                else table_basename
            )
            allowed_foreign_keys = {
                f"{label_singular}_id".casefold(),
                f"{table_singular}_id".casefold(),
                f"{table_basename}_id".casefold(),
            }
            if len(relationships[0].column_pairs) != 1:
                raise SchemaValidationError("composite group-label relationship is unsupported")
            from_column = relationships[0].column_pairs[0][0]
            if from_column.casefold() not in allowed_foreign_keys:
                raise SchemaValidationError(
                    "schema group label relationship has an unsupported foreign key"
                )
            return data_table, from_column, span
        if len(relationships) > 1:
            raise SchemaValidationError("schema group label relationship is ambiguous")

        table_basename = label_table.name.rsplit(".", 1)[-1]
        singular = (
            table_basename[:-1]
            if table_basename.casefold().endswith("s")
            else table_basename
        )
        foreign_keys = [
            column for column in data_table.columns
            if column.casefold() == (singular + "_id").casefold()
        ]
        if len(foreign_keys) > 1:
            raise SchemaValidationError("schema group label foreign key is ambiguous")
        if foreign_keys:
            return data_table, foreign_keys[0], span
        raise SchemaValidationError("schema group label relationship is missing")

    def _schema_resolve_association_count(
        self,
        text: str,
        table_hint: str | None,
        schema: SchemaContext,
        parsed_whose_list: list[_SchemaWhoseParsed],
    ) -> _nl2sql_ir.AssociationCountPlan | None:
        """Resolve a join-backed row association count when a join is needed."""
        executable = mask_nl2sql_non_executable(text)
        match = re.search(
            r"\b(?:count(?:\s+of)?|number\s+of|how\s+many)\s+"
            r"([A-Za-z_][A-Za-z0-9_$]*)\s+per\s+([A-Za-z_][A-Za-z0-9_$]*)\b",
            executable,
            re.IGNORECASE,
        )
        chinese_match = False
        if match is None:
            match = re.search(
                r"(?:统计|计算|数一数)\s*(?:每个|各个|每位)\s*"
                r"([\u4e00-\u9fff]{1,8}?)\s*的\s*([\u4e00-\u9fff]{1,8})",
                executable,
            )
            chinese_match = match is not None
        if match is None:
            match = re.search(
                r"(?:每个|各个|每位)\s*([\u4e00-\u9fff]{1,8}?)\s*有多少\s*([\u4e00-\u9fff]{1,8})",
                executable,
            )
            chinese_match = match is not None
        if match is None:
            return None
        if re.search(r"\b(?:distinct|unique)\b", executable, re.IGNORECASE):
            raise SchemaValidationError("association count cannot use distinct semantics")
        if re.search(r"\b(?:sum|avg|min|max)\s*\(", executable, re.IGNORECASE):
            raise SchemaValidationError("association count supports COUNT only")
        association_whose = parsed_whose_list
        if len(association_whose) <= 1 and len(re.findall(r"\bwhose\b", executable, re.IGNORECASE)) > 0:
            association_whose = self._schema_parse_whose_list(text)
        first_label, second_label = match.groups()
        data_label, subject_label = (
            (second_label, first_label) if chinese_match else (first_label, second_label)
        )
        subject_candidates = schema.table_candidates(subject_label)
        if len(subject_candidates) != 1:
            mapped = [mapped for pattern, mapped in self.TABLE_PATTERNS.items() if pattern.casefold() == subject_label.casefold()]
            subject_candidates = tuple({candidate.key: candidate for name in mapped for candidate in schema.table_candidates(name)}.values())
        if len(subject_candidates) != 1:
            return None
        subject = subject_candidates[0]
        data_candidates = schema.table_candidates(data_label)
        if len(data_candidates) != 1:
            mapped = [mapped for pattern, mapped in self.TABLE_PATTERNS.items() if pattern.casefold() == data_label.casefold()]
            data_candidates = tuple({candidate.key: candidate for name in mapped for candidate in schema.table_candidates(name)}.values())
        if len(data_candidates) != 1:
            return None
        data = data_candidates[0]
        if table_hint:
            hinted = schema.table_candidates(table_hint)
            if len(hinted) != 1 or hinted[0].key != data.key:
                raise SchemaValidationError("association table hint conflicts with data table")
        subject_keys = {column.casefold() for column in subject.primary_key}
        subject_owned = False

        def owner_for(raw_column: str) -> str:
            parts = raw_column.split(".")
            if len(parts) > 1:
                owners = schema.table_candidates(".".join(parts[:-1]))
                if len(owners) != 1 or owners[0].key not in {subject.key, data.key}:
                    raise SchemaValidationError("association predicate owner is invalid")
                return "subject" if owners[0].key == subject.key else "data"
            owners = tuple(
                table for table in (subject, data)
                if schema.canonical_column(table, parts[0]) is not None
            )
            if len(owners) != 1:
                raise SchemaValidationError("association predicate owner is ambiguous")
            return "subject" if owners[0].key == subject.key else "data"

        for parsed in association_whose:
            subject_owned = owner_for(parsed.raw_column) == "subject" or subject_owned

        where_match = re.search(r"\bwhere\b", executable, re.IGNORECASE)
        if where_match is not None:
            where_start = where_match.end()
            boundary = re.search(
                r"\b(?:group(?:ed)?\s+by|order(?:ed)?\s+by|sort(?:ed)?\s+by|limit|top\s+\d+)\b",
                executable[where_start:],
                re.IGNORECASE,
            )
            where_end = where_start + boundary.start() if boundary else len(executable)
            where_original = text[where_start:where_end]
            condition_pattern = re.compile(
                r"(?P<column>[A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)?)\s*"
                r"(?P<operator>IS\s+NOT|IS|!=|<>|>=|<=|=|>|<)\s*"
                r"(?P<literal>'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|-?(?:\d+(?:\.\d*)?|\.\d+)|NULL|[A-Za-z_][A-Za-z0-9_$]*)",
                re.IGNORECASE,
            )
            matches = list(condition_pattern.finditer(where_original))
            if not matches:
                raise SchemaValidationError("association WHERE condition is unsupported")
            consumed = condition_pattern.sub(" ", where_original)
            consumed = re.sub(r"\b(?:and)\b|[,，()]", " ", consumed, flags=re.IGNORECASE)
            if consumed.strip():
                raise SchemaValidationError("association WHERE condition is unsupported")
            subject_owned = any(owner_for(item.group("column")) == "subject" for item in matches) or subject_owned

        order_match = re.search(
            r"\b(?:order(?:ed)?|sort(?:ed)?)\s+by\s+(.+?)(?=\blimit\b|\btop\s+\d+\b|$)",
            executable,
            re.IGNORECASE,
        )
        top_match = re.search(
            r"\b(?:top|first|only)\s+\d+\b|前\s*\d+|\b\d+\s*(?:条|个|行|rows?)\b",
            executable,
            re.IGNORECASE,
        )
        count_ordered = False
        if order_match:
            for item in re.split(r"\s*,\s*|\s+and\s+", order_match.group(1), flags=re.IGNORECASE):
                item_match = re.fullmatch(
                    r"\s*([A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)?)\s*"
                    r"(?:(?:asc|ascending|desc|descending))?\s*",
                    item,
                    re.IGNORECASE,
                )
                if item_match is None:
                    raise SchemaValidationError("association ordering is invalid")
                raw_column = item_match.group(1)
                if raw_column.casefold() == "count":
                    count_ordered = True
                    continue
                if owner_for(raw_column) == "subject":
                    subject_owned = True
                elif len(raw_column.split(".")) == 1:
                    # Data-only ordering may remain on the legacy path, but
                    # an ambiguous owner already fails in owner_for().
                    continue
                else:
                    raise SchemaValidationError("association ordering must use subject identity")
        if top_match is not None and not count_ordered:
            raise SchemaValidationError("association top requires count ordering")
        if len(subject.primary_key) <= 1 and not subject_owned and count_ordered:
            return None
        if len(subject.primary_key) <= 1 and not subject_owned and order_match is not None:
            return None

        if len(subject.primary_key) <= 1 and not subject_owned:
            return None
        if not subject.primary_key:
            raise SchemaValidationError("association subject requires a declared primary key")
        relationship_candidates = schema.relationship_candidates(data.name, subject.name)
        if len(relationship_candidates) != 1:
            raise SchemaValidationError("association relationship is missing or ambiguous")
        relationship = relationship_candidates[0]
        if relationship.from_table.casefold() == data.key:
            pairs = relationship.column_pairs
        else:
            pairs = tuple((to_column, from_column) for from_column, to_column in relationship.column_pairs)
        if {subject_column.casefold() for _, subject_column in pairs} != subject_keys:
            raise SchemaValidationError("association relationship does not cover subject identity")
        if len(pairs) != len(subject.primary_key):
            raise SchemaValidationError("association relationship pair count is incomplete")

        subject_conditions: list[_nl2sql_ir.AssociationCondition] = []
        data_conditions: list[_nl2sql_ir.AssociationCondition] = []

        def add_condition(
            raw_column: str, operator: str, literal: str,
        ) -> None:
            parts = raw_column.split(".")
            if len(parts) > 1:
                owners = schema.table_candidates(".".join(parts[:-1]))
                if len(owners) != 1 or owners[0].key not in {subject.key, data.key}:
                    raise SchemaValidationError("association predicate owner is invalid")
                owner = owners[0]
            else:
                owners = tuple(
                    table for table in (subject, data)
                    if schema.canonical_column(table, parts[0]) is not None
                )
                if len(owners) != 1:
                    raise SchemaValidationError("association predicate owner is ambiguous")
                owner = owners[0]
            canonical = schema.canonical_column(owner, parts[-1])
            if canonical is None:
                raise SchemaValidationError("association predicate column is outside schema")
            normalized_operator = " ".join(operator.split()).upper()
            if normalized_operator == "IS" and literal.upper() != "NULL":
                normalized_operator = "="
            condition = _nl2sql_ir.AssociationCondition(
                owner="subject" if owner.key == subject.key else "data",
                table=owner.name,
                column=canonical,
                operator=normalized_operator,
                literal=literal,
            )
            (subject_conditions if owner.key == subject.key else data_conditions).append(condition)

        for parsed in association_whose:
            add_condition(parsed.raw_column, parsed.operator, parsed.literal)

        where_match = re.search(r"\bwhere\b", executable, re.IGNORECASE)
        if where_match is not None:
            where_start = where_match.end()
            boundary = re.search(
                r"\b(?:group(?:ed)?\s+by|order(?:ed)?\s+by|sort(?:ed)?\s+by|limit|top\s+\d+)\b",
                executable[where_start:],
                re.IGNORECASE,
            )
            where_end = where_start + boundary.start() if boundary else len(executable)
            where_original = text[where_start:where_end]
            condition_pattern = re.compile(
                r"(?P<column>[A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)?)\s*"
                r"(?P<operator>IS\s+NOT|IS|!=|<>|>=|<=|=|>|<)\s*"
                r"(?P<literal>'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|-?(?:\d+(?:\.\d*)?|\.\d+)|NULL|[A-Za-z_][A-Za-z0-9_$]*)",
                re.IGNORECASE,
            )
            matches = list(condition_pattern.finditer(where_original))
            if not matches:
                raise SchemaValidationError("association WHERE condition is unsupported")
            consumed = condition_pattern.sub(" ", where_original)
            consumed = re.sub(r"\b(?:and)\b|[,，()]", " ", consumed, flags=re.IGNORECASE)
            if consumed.strip():
                raise SchemaValidationError("association WHERE condition is unsupported")
            for match_item in matches:
                literal = match_item.group("literal")
                if literal.startswith("'") and literal.endswith("'"):
                    pass
                elif literal.startswith('"') and literal.endswith('"'):
                    literal = "'" + literal[1:-1].replace("'", "''") + "'"
                elif literal.upper() != "NULL" and not literal[0].isdigit() and not literal.startswith("-") and not literal.startswith("."):
                    literal = "'" + literal.replace("'", "''") + "'"
                add_condition(
                    match_item.group("column"),
                    match_item.group("operator"),
                    literal,
                )

        ordering_terms: list[_nl2sql_ir.AggregateOrderingTerm] = []
        order_match = re.search(r"\b(?:order(?:ed)?|sort(?:ed)?)\s+by\s+(.+?)(?=\blimit\b|\btop\s+\d+\b|$)", executable, re.IGNORECASE)
        top_match = re.search(r"\b(?:top|first|only)\s+\d+\b|前\s*\d+|\b\d+\s*(?:条|个|行|rows?)\b", executable, re.IGNORECASE)
        if top_match is not None and order_match is None:
            raise SchemaValidationError("association top requires count ordering")
        if order_match:
            for item in re.split(r"\s*,\s*|\s+and\s+", order_match.group(1), flags=re.IGNORECASE):
                item_match = re.fullmatch(r"\s*([A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)?)\s*(?:(asc|ascending|desc|descending))?\s*", item, re.IGNORECASE)
                if item_match is None:
                    raise SchemaValidationError("association ordering is invalid")
                raw_column, raw_direction = item_match.groups()
                direction = "DESC" if raw_direction and raw_direction.casefold().startswith("desc") else "ASC"
                if raw_column.casefold() == "count":
                    ordering_terms.append(_nl2sql_ir.AggregateOrderingTerm("count", None, direction))
                    continue
                parts = raw_column.split(".")
                if len(parts) > 1 and ".".join(parts[:-1]).casefold() != subject.key:
                    raise SchemaValidationError("association ordering must use subject identity")
                canonical = schema.canonical_column(subject, parts[-1])
                if canonical is None or canonical.casefold() not in subject_keys:
                    raise SchemaValidationError("association ordering must use subject identity")
                ordering_terms.append(_nl2sql_ir.AggregateOrderingTerm("group", canonical, direction))

        return _nl2sql_ir.AssociationCountPlan(
            subject_table=subject.name,
            data_table=data.name,
            relationship_pairs=tuple(pairs),
            subject_identity=tuple(subject.primary_key),
            subject_conditions=tuple(subject_conditions),
            data_conditions=tuple(data_conditions),
            orderings=tuple(ordering_terms),
        )

    def _schema_resolve_table(
        self,
        text: str,
        table_hint: str | None,
        schema: SchemaContext,
    ) -> SchemaTableContext:
        if table_hint:
            candidates = schema.table_candidates(table_hint)
            if len(candidates) == 1:
                return candidates[0]
            raise SchemaValidationError("table hint is not a unique schema table")
        mentioned_tables = self._schema_table_mentions(text, schema)
        if len(mentioned_tables) == 1:
            return mentioned_tables[0]
        if not mentioned_tables:
            if len(schema.tables) == 1:
                return schema.tables[0]
            raise SchemaValidationError("no schema table matched the request")
        raise SchemaValidationError("multiple schema tables matched the request")

    def _schema_resolve_columns(
        self,
        text: str,
        table: SchemaTableContext,
        column_hints: list[str] | None,
        schema: SchemaContext,
        suppress_quantity_token: bool = False,
    ) -> list[str]:
        if column_hints:
            resolved: list[str] = []
            for hint in column_hints:
                parts = hint.split(".")
                target_table = table
                if len(parts) > 1:
                    table_candidates = schema.table_candidates(".".join(parts[:-1]))
                    if len(table_candidates) != 1 or table_candidates[0].key != table.key:
                        raise SchemaValidationError("column hint table is not the selected schema table")
                    target_table = table_candidates[0]
                column_name = parts[-1]
                canonical = schema.canonical_column(target_table, column_name)
                if target_table.has_column_metadata and canonical is None:
                    raise SchemaValidationError("column hint is outside the schema")
                canonical = canonical or column_name
                resolved.append(
                    f"{target_table.name}.{canonical}" if len(parts) > 1 else canonical
                )
            return resolved

        projection_source = text
        if suppress_quantity_token:
            projection_source = re.sub(r"数量", " " * len("数量"), projection_source)
        projection_text = self._schema_projection_text(mask_nl2sql_non_executable(projection_source))
        candidates: list[tuple[int, int, str]] = []
        column_names = list(table.columns)
        for column in column_names:
            variants = [column]
            if not column.casefold().endswith("s"):
                variants.append(column + "s")
            for variant in variants:
                pattern = re.escape(variant)
                if not re.search(r"[\u4e00-\u9fff]", variant):
                    pattern = rf"(?<![\w$]){pattern}(?![\w$])"
                for match in re.finditer(pattern, projection_text, re.IGNORECASE):
                    candidates.append((match.start(), match.end(), column))
                qualified = re.escape(table.name) + r"\." + re.escape(variant)
                for match in re.finditer(qualified, projection_text, re.IGNORECASE):
                    candidates.append((match.start(), match.end(), column))

        mapped_columns = self._extract_columns(projection_text)
        if mapped_columns != ["*"]:
            for mapped_column in mapped_columns:
                canonical = schema.canonical_column(table, mapped_column)
                if canonical is None:
                    raise SchemaValidationError("mapped projection column is outside the schema")
                aliases = [
                    alias for alias, value in self.COLUMN_PATTERNS.items()
                    if value.casefold() == mapped_column.casefold()
                ] + [canonical]
                for alias in aliases:
                    pattern = re.escape(alias)
                    if not re.search(r"[\u4e00-\u9fff]", alias):
                        pattern = rf"(?<![\w$]){pattern}(?![\w$])"
                    for match in re.finditer(pattern, projection_text, re.IGNORECASE):
                        candidates.append((match.start(), match.end(), canonical))

        selected: list[tuple[int, int, str]] = []
        for candidate in sorted(candidates, key=lambda item: (item[0], -(item[1] - item[0]))):
            if any(candidate[0] < existing[1] and existing[0] < candidate[1] for existing in selected):
                continue
            selected.append(candidate)
        if selected:
            deduplicated: list[str] = []
            seen_columns: set[str] = set()
            for _, _, column in selected:
                key = column.casefold()
                if key in seen_columns:
                    continue
                seen_columns.add(key)
                deduplicated.append(column)
            return deduplicated

        columns = self._extract_columns(projection_text)
        if columns == ["*"]:
            for candidate_column in table.columns:
                if self._schema_text_match(projection_text, candidate_column):
                    columns.append(candidate_column)
            if len(columns) > 1:
                columns.remove("*")
        if not table.has_column_metadata:
            return columns
        resolved = []
        for column in columns:
            if column == "*":
                resolved.append(column)
                continue
            canonical = schema.canonical_column(table, column)
            if canonical is None:
                raise SchemaValidationError("column is outside the schema")
            resolved.append(canonical)
        return resolved

    @staticmethod
    def _schema_projection_text(text: str) -> str:
        """Mask explicit ordering in executable text so its columns are not projected."""
        match = re.search(
            r"\b(?:order(?:ed)?|sort(?:ed)?)\s+by\b",
            text,
            re.IGNORECASE,
        )
        if match is None:
            return text
        return text[:match.start()] + " " * (len(text) - match.start())

    def _schema_resolve_ordering(
        self,
        text: str,
        table: SchemaTableContext,
        schema: SchemaContext,
    ) -> list[tuple[str, str]]:
        """Resolve schema-aware ORDER BY targets without changing no-schema extraction."""
        executable = mask_nl2sql_non_executable(text)
        match = re.search(
            r"\b(?:order(?:ed)?|sort(?:ed)?)\s+by\s+",
            executable,
            re.IGNORECASE,
        )
        if match is None:
            has_top = re.search(r"\btop\s+\d+\b", executable, re.IGNORECASE)
            has_top_metric = re.search(
                r"\btop\s+\d+\b.*\bby\b|\bby\b.*\btop\s+\d+\b",
                executable,
                re.IGNORECASE,
            )
            if has_top is not None and has_top_metric is None:
                # A bare TOP phrase supplies a row limit.  Keep the schema
                # path deterministic by using the declared identity column
                # as its fallback ordering when no metric was requested.
                if table.primary_key:
                    return [(table.primary_key[0], "DESC")]
                return []
            legacy = self._extract_ordering(text)
            return [legacy] if legacy else []
        tail = executable[match.end():]
        boundary = re.search(r"\b(?:where|whose|limit)\b", tail, re.IGNORECASE)
        clause = tail[:boundary.start()] if boundary else tail
        if re.search(r"\bor\b|[()\u4e00-\u9fff]", clause, re.IGNORECASE):
            raise SchemaValidationError("unsupported multi-column ordering syntax")
        items = re.split(r"\s*,\s*|\s+and\s+", clause, flags=re.IGNORECASE)
        if not items or any(not item.strip() for item in items) or len(items) > 5:
            raise SchemaValidationError("invalid or excessive ORDER BY columns")
        resolved: list[tuple[str, str]] = []
        seen: set[str] = set()
        identifier = r"[A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*){0,2}"
        item_pattern = re.compile(
            rf"^\s*({identifier})\s*(?:(ascending|descending|asc|desc)\s*)?$",
            re.IGNORECASE,
        )
        for item in items:
            item_match = item_pattern.fullmatch(item)
            if item_match is None:
                raise SchemaValidationError("invalid ORDER BY column")
            raw_column, raw_direction = item_match.groups()
            parts = raw_column.split(".")
            column_name = parts[-1]
            if len(parts) > 1:
                candidates = schema.table_candidates(".".join(parts[:-1]))
                if len(candidates) != 1 or candidates[0].key != table.key:
                    raise SchemaValidationError("ordering column table is not the selected schema table")
            canonical = schema.canonical_column(table, column_name)
            if canonical is None:
                raise SchemaValidationError("ordering column is outside the schema")
            key = canonical.casefold()
            if key in seen:
                raise SchemaValidationError("duplicate ORDER BY column")
            seen.add(key)
            direction = "DESC" if raw_direction and raw_direction.casefold() in {"descending", "desc"} else "ASC"
            resolved.append((canonical, direction))
        return resolved

    def _schema_resolve_path_ordering(
        self,
        text: str,
        table: SchemaTableContext,
        schema: SchemaContext,
        plan: _nl2sql_ir.PathDistinctCountPlan,
        *,
        parsed_whose: _SchemaWhoseParsed | None = None,
        group_span: tuple[int, int] | None = None,
        whose_spans: tuple[tuple[int, int], ...] = (),
    ) -> tuple[_nl2sql_ir.PathOrderingTerm, ...]:
        """Resolve explicit aggregate/group ordering for a path count."""
        executable = mask_nl2sql_non_executable(text)
        if parsed_whose is not None:
            executable = self._schema_mask_span(executable, parsed_whose.span)
        executable = self._schema_mask_spans(executable, whose_spans)
        if group_span is not None:
            executable = self._schema_mask_span(executable, group_span)
        explicit = re.search(
            r"\b(?:order(?:ed)?|sort(?:ed)?)\s+by\s+",
            executable,
            re.IGNORECASE,
        )
        has_top = re.search(r"\btop\s+\d+\b", executable, re.IGNORECASE) is not None
        if explicit is None:
            if has_top or self._schema_has_explicit_ordering(executable):
                raise SchemaValidationError(
                    "path count requires explicit ORDER BY syntax"
                )
            return ()

        tail = executable[explicit.end():]
        boundary = re.search(
            r"\b(?:where|whose|limit|top\s+\d+)\b",
            tail,
            re.IGNORECASE,
        )
        clause = tail[:boundary.start()] if boundary else tail
        if re.search(r"\bor\b|[()\u4e00-\u9fff]", clause, re.IGNORECASE):
            raise SchemaValidationError("unsupported path ordering syntax")
        items = re.split(r"\s*,\s*|\s+and\s+", clause)
        if not items or any(not item.strip() for item in items) or len(items) > 5:
            raise SchemaValidationError("invalid or excessive path ordering")
        identifier = r"[A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*){0,2}"
        item_pattern = re.compile(
            rf"^\s*({identifier})\s*(?:(ascending|descending|asc|desc)\s*)?$",
            re.IGNORECASE,
        )
        group_identity = {
            column.casefold(): column for column in plan.group_identity
        }
        terms: list[_nl2sql_ir.PathOrderingTerm] = []
        seen: set[tuple[str, str]] = set()
        for item in items:
            match = item_pattern.fullmatch(item)
            if match is None:
                raise SchemaValidationError("invalid path ordering term")
            raw_column, raw_direction = match.groups()
            direction = (
                "DESC"
                if raw_direction and raw_direction.casefold() in {"descending", "desc"}
                else "ASC"
            )
            if raw_column.casefold() == "count":
                key = ("count", "")
                if key in seen:
                    raise SchemaValidationError("duplicate path count ordering")
                seen.add(key)
                terms.append(_nl2sql_ir.PathOrderingTerm("count", None, direction))
                continue

            parts = raw_column.split(".")
            column_name = parts[-1]
            if len(parts) > 1:
                owners = schema.table_candidates(".".join(parts[:-1]))
                if len(owners) != 1 or owners[0].key != table.key:
                    raise SchemaValidationError(
                        "path ordering table is not the subject table"
                    )
            canonical = schema.canonical_column(table, column_name)
            if canonical is None or canonical.casefold() not in group_identity:
                raise SchemaValidationError(
                    "path ordering must use subject group identity"
                )
            key = ("group", canonical.casefold())
            if key in seen:
                raise SchemaValidationError("duplicate path group ordering")
            seen.add(key)
            terms.append(
                _nl2sql_ir.PathOrderingTerm("group", group_identity[canonical.casefold()], direction)
            )

        if has_top and not any(term.kind == "count" for term in terms):
            raise SchemaValidationError(
                "path TOP requires explicit count ordering"
            )
        return tuple(terms)

    def _schema_resolve_aggregate_ordering(
        self, text: str, table: SchemaTableContext, schema: SchemaContext,
        group_by: list[str], *, whose_span=None, group_span=None,
        whose_spans: tuple[tuple[int, int], ...] = (),
    ) -> tuple[_nl2sql_ir.AggregateOrderingTerm, ...]:
        executable = mask_nl2sql_non_executable(text)
        if whose_span is not None:
            executable = self._schema_mask_span(executable, whose_span)
        executable = self._schema_mask_spans(executable, whose_spans)
        if group_span is not None:
            executable = self._schema_mask_span(executable, group_span)
        explicit = re.search(r"\b(?:order(?:ed)?|sort(?:ed)?)\s+by\s+", executable, re.IGNORECASE)
        has_top = re.search(r"\btop\s+\d+\b", executable, re.IGNORECASE) is not None
        if explicit is None:
            if has_top or self._schema_has_explicit_ordering(executable):
                raise SchemaValidationError("unique count requires explicit ORDER BY syntax")
            return ()
        tail = executable[explicit.end():]
        boundary = re.search(r"\b(?:where|whose|limit|top\s+\d+)\b", tail, re.IGNORECASE)
        clause = tail[:boundary.start()] if boundary else tail
        if re.search(r"\bor\b|[()\u4e00-\u9fff]", clause, re.IGNORECASE):
            raise SchemaValidationError("unsupported aggregate ordering syntax")
        items = re.split(r"\s*,\s*|\s+and\s+", clause)
        if not items or any(not item.strip() for item in items) or len(items) > 5:
            raise SchemaValidationError("invalid or excessive aggregate ordering")
        pattern = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*){0,2})\s*(?:(ascending|descending|asc|desc)\s*)?$", re.IGNORECASE)
        group_keys = {c.casefold(): c for c in group_by}
        terms = []
        seen = set()
        for item in items:
            match = pattern.fullmatch(item)
            if match is None:
                raise SchemaValidationError("invalid aggregate ordering term")
            raw, raw_direction = match.groups()
            direction = "DESC" if raw_direction and raw_direction.casefold() in {"desc", "descending"} else "ASC"
            if raw.casefold() == "count":
                key = ("count", "")
                if key in seen: raise SchemaValidationError("duplicate aggregate ordering")
                seen.add(key); terms.append(_nl2sql_ir.AggregateOrderingTerm("count", None, direction)); continue
            parts = raw.split(".")
            if len(parts) > 1:
                owners = schema.table_candidates(".".join(parts[:-1]))
                if len(owners) != 1 or owners[0].key != table.key:
                    raise SchemaValidationError("aggregate ordering table is not selected table")
            canonical = schema.canonical_column(table, parts[-1])
            if canonical is None or canonical.casefold() not in group_keys:
                raise SchemaValidationError("aggregate ordering must use group column")
            key = ("group", canonical.casefold())
            if key in seen: raise SchemaValidationError("duplicate aggregate ordering")
            seen.add(key); terms.append(_nl2sql_ir.AggregateOrderingTerm("group", group_keys[canonical.casefold()], direction))
        if has_top and not any(t.kind == "count" for t in terms):
            raise SchemaValidationError("TOP requires explicit count ordering")
        return tuple(terms)

    def _schema_resolve_count_metric(
        self,
        text: str,
        table: SchemaTableContext,
        schema: SchemaContext,
    ) -> tuple[str, str | None] | None:
        text = mask_nl2sql_non_executable(text)
        count_intent = bool(re.search(
            r"统计|数量|多少|几个|总数|个数|条数|件数|行数|人数|记录数|"
            r"\bnumber\s+of\b|\bcount(?:\s+of)?\b|\bhow\s+many\b",
            text,
            re.IGNORECASE,
        ))
        if not count_intent:
            for mapped in self._schema_entity_counter_tables(text):
                candidates = schema.table_candidates(mapped)
                if len(candidates) == 1 and candidates[0].key == table.key:
                    count_intent = True
                    break
        measure_table: str | None = None
        if "库存数量" in text:
            measure_table = "inventory"
        elif "购买数量" in text:
            measure_table = "orders"
        if measure_table is not None:
            if table.name.rsplit(".", 1)[-1].casefold() != measure_table:
                raise SchemaValidationError("quantity measure table is not selected")
            quantity = schema.canonical_column(table, "quantity")
            if quantity is None:
                raise SchemaValidationError("quantity measure is outside the schema")
            return "sum", quantity
        if count_intent:
            return "count", None
        return None

    @staticmethod
    def _schema_unique_count_spans(
        text: str, count_metric: tuple[str, str | None] | None
    ) -> list[tuple[int, int]]:
        """Return explicit unique-count modifiers consumed by schema COUNT."""
        if count_metric is None or count_metric[0] != "count":
            return []
        executable = mask_nl2sql_non_executable(text)
        english = re.compile(
            r"\b(?:count(?:\s+of)?|number\s+of)\s+(?:distinct|unique)\b|"
            r"\b(?:distinct|unique)\s+(?:count(?:\s+of)?|number\s+of)\b",
            re.IGNORECASE,
        )
        spans = [match.span() for match in english.finditer(executable)]
        chinese = re.compile(
            r"(?:不同|去重|唯一)\s*(?:的\s*)?"
            r"[\u4e00-\u9fffA-Za-z0-9_$]{0,12}?"
            r"(?:数量|计数|数)",
        )
        spans.extend(match.span() for match in chinese.finditer(executable))
        return spans

    @staticmethod
    def _schema_has_zero_count_intent(text: str) -> bool:
        """Detect explicit inclusion of subjects with no matching targets."""
        executable = mask_nl2sql_non_executable(text)
        return any(pattern.search(executable) for pattern in _SCHEMA_ZERO_COUNT_PATTERNS)

    @staticmethod
    def _schema_is_zero_count_clause_suffix(text: str) -> bool:
        """Accept only supported outer ordering and limit clauses after a zero marker."""
        suffix = text.strip(" \t\r\n,.;，。；、")
        if not suffix:
            return True
        limit_match = re.search(r"(?:^|\s+)limit\s+\d+\s*$", suffix, re.IGNORECASE)
        if limit_match is not None:
            suffix = suffix[:limit_match.start()].strip(" \t\r\n,.;，。；、")
            if not suffix:
                return True
        ordering = re.fullmatch(
            r"(?:order(?:ed)?|sort(?:ed)?)\s+by\s+(.+)",
            suffix,
            re.IGNORECASE,
        )
        if ordering is None:
            return False
        clause = ordering.group(1)
        if re.search(r"\bor\b|[()\u4e00-\u9fff]", clause, re.IGNORECASE):
            return False
        terms = re.split(r"\s*,\s*|\s+and\s+", clause, flags=re.IGNORECASE)
        identifier = r"[A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*){0,2}"
        item = re.compile(
            rf"^\s*{identifier}\s*(?:(?:ascending|descending|asc|desc)\s*)?$",
            re.IGNORECASE,
        )
        return bool(terms) and all(item.fullmatch(term) is not None for term in terms)

    @staticmethod
    def _schema_is_zero_count_suffix(text: str) -> bool:
        """Check whether a trailing phrase is solely an explicit zero marker."""
        executable = mask_nl2sql_non_executable(text).strip(" \t\r\n,.;，。；、")
        matches = []
        for pattern in _SCHEMA_ZERO_COUNT_PATTERNS:
            match = pattern.match(executable)
            if match is not None:
                matches.append(match)
        if len(matches) != 1:
            return False
        suffix = executable[matches[0].end():].strip(" \t\r\n,.;，。；、")
        return PipelineNL2SQLGenerator._schema_is_zero_count_clause_suffix(suffix)

    @staticmethod
    def _schema_mask_clause_tail(text: str) -> str:
        """Mask clauses following a group label while preserving offsets."""
        match = re.search(
            r"\b(?:where|whose|order(?:ed)?\s+by|sort(?:ed)?\s+by|limit)\b",
            text,
            re.IGNORECASE,
        )
        if match is None:
            return text
        return text[:match.start()] + " " * (len(text) - match.start())

    @staticmethod
    def _schema_mask_condition_suffix(text: str) -> str:
        """Mask executable LIMIT/TOP suffixes before condition extraction."""
        executable = mask_nl2sql_non_executable(text)
        match = re.search(
            r"\b(?:limit|top|first|only)\s+-?\d+\b|"
            r"前\s*-?\d+|\b-?\d+\s*(?:条|个|行|rows?)\b",
            executable,
            re.IGNORECASE,
        )
        if match is None:
            return text
        return text[:match.start()] + " " * (len(text) - match.start())

    def _schema_extract_aggregations(
        self,
        text: str,
        table: SchemaTableContext | None = None,
        schema: SchemaContext | None = None,
        count_metric: tuple[str, str | None] | None = None,
    ) -> list[str]:
        executable = mask_nl2sql_non_executable(text)
        existing = self._extract_aggregations(text)
        if table is not None and schema is not None:
            chain_match = re.search(r"\b(count|sum|avg|min|max)\s*\(\s*distinct\b", executable, re.IGNORECASE)
            if chain_match:
                raise SchemaValidationError("physical chain COUNT(DISTINCT) is unsupported")
        if count_metric is not None and count_metric[0] == "sum":
            return [f"SUM({count_metric[1]})"]
        if count_metric is not None and count_metric[0] == "count" and not any(
            aggregation.upper().startswith("COUNT(") for aggregation in existing
        ):
            existing = [*existing, "COUNT(*) AS count"]
        if table is None or schema is None or not table.has_column_metadata:
            return existing

        group_match = re.search(r"\b(?:group(?:ed)?\s+by|per|each|by)\b", executable, re.IGNORECASE)
        metric_text = executable if group_match is None else executable[:group_match.start()]
        metric_candidates: list[tuple[int, str]] = []
        for column in table.columns:
            pattern = rf"(?<![\w$]){re.escape(column)}(?![\w$])"
            match = re.search(pattern, metric_text, re.IGNORECASE)
            if match:
                metric_candidates.append((match.start(), column))
        if metric_candidates:
            metric = min(metric_candidates, key=lambda item: item[0])[1]
            existing = [
                re.sub(r"^(AVG|SUM|MAX|MIN)\([^)]*\)$", lambda m: f"{m.group(1)}({metric})", aggregation, flags=re.IGNORECASE)
                if re.match(r"^(AVG|SUM|MAX|MIN)\(", aggregation, re.IGNORECASE)
                else aggregation
                for aggregation in existing
            ]
        return existing

    def _schema_resolve_group_by(
        self,
        text: str,
        table: SchemaTableContext,
        schema: SchemaContext,
        aggregations: list[str],
    ) -> list[str]:
        executable = mask_nl2sql_non_executable(text)
        lowered = executable.lower()
        match = re.search(
            r"\b(?:group\s+by|grouped\s+by)\s+"
            r"([A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)?)(.*)$",
            lowered,
            re.IGNORECASE,
        )
        match_kind = "group"
        if (
            match is None
            and aggregations
            and not re.search(r"\b(?:ordered|sorted|order|sort)\s+by\b", lowered)
        ):
            match = re.search(
                r"\b(?:per|each|by)\s+"
                r"([A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)?)(.*)$",
                lowered,
                re.IGNORECASE,
            )
            match_kind = "aggregation-group"
        chinese_group_intent = bool(re.search(r"每个|各个|每位|分组|汇总|按[^\s,，。；]+(?:分组|汇总|统计)", executable))
        if match is None:
            if chinese_group_intent:
                raise SchemaValidationError("schema group column is not explicitly resolvable")
            return []
        raw_column, tail = match.groups()
        if tail.strip(" \t\r\n,.;，。；"):
            raise SchemaValidationError("multiple schema group columns are unsupported")
        parts = raw_column.split(".")
        if len(parts) > 1:
            candidates = schema.table_candidates(".".join(parts[:-1]))
            if len(candidates) != 1 or candidates[0].key != table.key:
                raise SchemaValidationError("group column table is not the selected schema table")
        canonical = schema.canonical_column(table, parts[-1])
        if canonical is None:
            if not table.has_column_metadata and match_kind == "group":
                return [parts[-1]]
            raise SchemaValidationError("group column is outside the schema")
        return [canonical]

    @staticmethod
    def _schema_has_explicit_ordering(text: str) -> bool:
        lowered = mask_nl2sql_non_executable(text).lower()
        phrases = (
            "order by", "ordered by", "sort by", "sorted by",
            "ascending", "descending", "asc", "desc", "sort", "sorted",
            "top", "highest", "lowest", "max", "min",
            "升序", "降序", "排序", "最大", "最小", "最多", "最少",
        )
        for phrase in phrases:
            if phrase.isascii():
                if re.search(r"(?<![\w$])" + re.escape(phrase) + r"(?![\w$])", lowered):
                    return True
            elif phrase in text:
                return True
        return False

    def _schema_resolve_conditions(
        self,
        text: str,
        conditions: list,
        table: SchemaTableContext,
        schema: SchemaContext,
    ) -> list:
        if not conditions or not table.has_column_metadata:
            return conditions
        resolved: list[str] = []
        for condition in conditions:
            rewritten = condition
            if schema.canonical_column(table, "date") is None:
                created_at = schema.canonical_column(table, "created_at")
                if created_at is not None:
                    segments = re.split(r"('(?:''|[^'])*')", rewritten)
                    for index in range(0, len(segments), 2):
                        segments[index] = re.sub(
                            r"(?<![\w$])date(?![\w$])",
                            created_at,
                            segments[index],
                            flags=re.IGNORECASE,
                        )
                    rewritten = "".join(segments)
            resolved.append(rewritten)
        return resolved

    @staticmethod
    def _schema_mask_span(
        text: str, span: tuple[int, int]
    ) -> str:
        start, end = span
        return text[:start] + " " * (end - start) + text[end:]

    @staticmethod
    def _schema_raw_exists_spans(text: str) -> tuple[tuple[int, int], ...]:
        executable = mask_nl2sql_non_executable(text)
        spans: list[tuple[int, int]] = []
        pattern = re.compile(r"(?<![\w$])(?:NOT\s+)?EXISTS\s*\(", re.IGNORECASE)
        for match in pattern.finditer(executable):
            open_index = executable.find("(", match.start(), match.end())
            depth = 0
            end = None
            for index in range(open_index, len(executable)):
                if executable[index] == "(":
                    depth += 1
                elif executable[index] == ")":
                    depth -= 1
                    if depth == 0:
                        end = index + 1
                        break
            if end is None:
                raise SchemaValidationError("EXISTS subquery parentheses are unbalanced")
            spans.append((match.start(), end))
        return tuple(spans)

    @staticmethod
    def _schema_raw_in_spans(text: str) -> tuple[tuple[int, int], ...]:
        executable = mask_nl2sql_non_executable(text)
        spans: list[tuple[int, int]] = []
        pattern = re.compile(r"(?<![\w$])(?:NOT\s+)?IN\s*\(\s*SELECT\b", re.IGNORECASE)
        for match in pattern.finditer(executable):
            open_index = executable.find("(", match.start(), match.end())
            depth = 0
            end = None
            for index in range(open_index, len(executable)):
                if executable[index] == "(":
                    depth += 1
                elif executable[index] == ")":
                    depth -= 1
                    if depth == 0:
                        end = index + 1
                        break
            if end is None:
                raise SchemaValidationError("IN subquery parentheses are unbalanced")
            expression_start = match.start()
            boundary_matches = list(re.finditer(
                r"(?<![\w$])(?:where|and|or)\b",
                executable[:expression_start],
                re.IGNORECASE,
            ))
            if boundary_matches:
                boundary_match = boundary_matches[-1]
                expression_start = boundary_match.end()
            else:
                expression_start = 0
            while expression_start < match.start() and executable[expression_start].isspace():
                expression_start += 1
            spans.append((expression_start, end))
        return tuple(spans)

    @staticmethod
    def _schema_raw_scalar_spans(text: str) -> tuple[tuple[int, int], ...]:
        executable = mask_nl2sql_non_executable(text)
        spans: list[tuple[int, int]] = []
        pattern = re.compile(
            r"\(\s*SELECT\s+(?:COUNT|SUM|AVG|MIN|MAX)\s*\(",
            re.IGNORECASE,
        )
        for match in pattern.finditer(executable):
            depth = 0
            end = None
            for index in range(match.start(), len(executable)):
                if executable[index] == "(":
                    depth += 1
                elif executable[index] == ")":
                    depth -= 1
                    if depth == 0:
                        end = index + 1
                        break
            if end is None:
                raise SchemaValidationError("scalar subquery parentheses are unbalanced")
            spans.append((match.start(), end))
        return tuple(spans)

    def _schema_validate_raw_exists(
        self,
        text: str,
        span: tuple[int, int],
        outer_tables: tuple[SchemaTableContext, ...],
        schema: SchemaContext,
    ) -> str:
        try:
            plan = parse_subquery_span(text, span[0], span[1])
        except SubquerySyntaxError as exc:
            raise SchemaValidationError("raw EXISTS subquery is unsupported") from exc
        candidates = schema.table_candidates(plan.inner_table)
        if len(candidates) != 1:
            raise SchemaValidationError("EXISTS inner table is unknown or ambiguous")
        inner_table = candidates[0]
        outer_names = {table.name.casefold() for table in outer_tables}
        outer_aliases = {table.name.casefold() for table in outer_tables}
        if outer_tables:
            alias_pattern = re.search(r"\bfrom\s+[^\s]+\s+as\s+([A-Za-z_][A-Za-z0-9_$]*)", text[:span[0]], re.IGNORECASE)
            if alias_pattern is not None:
                outer_aliases.add(alias_pattern.group(1).casefold())
                outer_alias_by_key = {outer_tables[0].key: alias_pattern.group(1).casefold()}
            else:
                outer_alias_by_key = {}
        outer_qualifier_alias = next(iter(outer_aliases - outer_names), None)
        rendered_outer_aliases = {
            alias.casefold()
            for alias in re.findall(r"\bfrom\s+[^\s]+\s+as\s+([A-Za-z_][A-Za-z0-9_$]*)", text[:span[0]], re.IGNORECASE)
        }
        if plan.inner_alias is not None:
            alias_key = plan.inner_alias.casefold()
            if alias_key in outer_names or alias_key == inner_table.name.casefold():
                raise SchemaValidationError("EXISTS inner alias shadows outer scope")
        allowed_words = {
            "and", "or", "not", "is", "null", "in", "between", "like", "true", "false",
            "asc", "desc", "lower", "upper", "abs", "round",
        }
        if plan.inner_projection is not None:
            inner_qualifiers = {
                plan.inner_alias.casefold()
                if plan.inner_alias is not None else inner_table.name.casefold()
            }
            for column_ref in collect_columns(plan.inner_projection):
                parts = column_ref.name.split(".")
                if len(parts) > 1:
                    if parts[-2].casefold() not in inner_qualifiers:
                        raise SchemaValidationError("correlated EXISTS projection is unsupported")
                    column_name = parts[-1]
                else:
                    column_name = parts[0]
                if schema.canonical_column(inner_table, column_name) is None:
                    raise SchemaValidationError("EXISTS inner projection column is unknown")
        if plan.inner_condition_text is not None:
            masked = mask_nl2sql_non_executable(plan.inner_condition_text)
            for match in re.finditer(
                r"(?<![\w$])([A-Za-z_][A-Za-z0-9_$]*)(?:\.([A-Za-z_][A-Za-z0-9_$]*))?",
                masked,
            ):
                qualifier, column = match.groups()
                if qualifier.casefold() in allowed_words:
                    continue
                if column is not None:
                    qualifier_key = qualifier.casefold()
                    inner_qualifiers = {
                        plan.inner_alias.casefold()
                        if plan.inner_alias is not None else inner_table.name.casefold()
                    }
                    if qualifier_key not in inner_qualifiers:
                        if qualifier_key not in outer_aliases and qualifier_key not in rendered_outer_aliases:
                            raise SchemaValidationError("correlated EXISTS qualifier is unknown")
                        outer_table = next(
                            (table for table in outer_tables if table.name.casefold() == qualifier_key),
                            outer_tables[0],
                        )
                        if qualifier_key in outer_aliases and qualifier_key not in outer_names:
                            outer_table = next(
                                (item for item in outer_tables if outer_alias_by_key.get(item.key) == qualifier_key),
                                outer_tables[0],
                            )
                        if qualifier_key in rendered_outer_aliases and outer_tables:
                            outer_table = outer_tables[0]
                        outer_column = schema.canonical_column(outer_table, column)
                        if outer_column is None:
                            raise SchemaValidationError("correlated EXISTS outer column is unknown")
                        continue
                    if qualifier_key in inner_qualifiers:
                        if schema.canonical_column(inner_table, column) is None:
                            raise SchemaValidationError("EXISTS inner column is outside schema")
                        continue
                    raise SchemaValidationError("EXISTS inner qualifier is invalid")
                elif schema.canonical_column(inner_table, qualifier) is None and qualifier.casefold() not in allowed_words:
                    raise SchemaValidationError("EXISTS inner column is unknown")
        if plan.kind in {"IN", "NOT_IN"}:
            if plan.outer_expression is None:
                raise SchemaValidationError("IN subquery has no outer expression")
            chain_tables = outer_tables
            def resolve_outer(column: ColumnRef) -> tuple[str, str]:
                owner, canonical = self._schema_chain_resolve_column(
                    column.name.split("."), chain_tables, schema,
                )
                return f"{owner.name}.{canonical}", owner.name
            bound_outer = bind_projection_expression(plan.outer_expression, resolve_outer)
            if not bound_outer.owner_set:
                raise SchemaValidationError("IN subquery outer expression has no owner")
            plan = replace(plan, outer_expression=bound_outer)
        try:
            serialized = serialize_subquery(plan)
            if plan.inner_alias is not None and outer_tables:
                serialized = re.sub(
                    rf"\b{re.escape(plan.inner_alias)}\.",
                    f"{plan.inner_alias}.",
                    serialized,
                )
            if outer_qualifier_alias is not None and outer_tables:
                serialized = re.sub(
                    rf"\b{re.escape(outer_qualifier_alias)}\.",
                    f"{outer_tables[0].name}.",
                    serialized,
                )
            return serialized
        except (SubquerySyntaxError, ExpressionSyntaxError) as exc:
            raise SchemaValidationError("EXISTS subquery serialization failed") from exc

    def _schema_validate_raw_in(
        self,
        text: str,
        span: tuple[int, int],
        outer_tables: tuple[SchemaTableContext, ...],
        schema: SchemaContext,
    ) -> tuple[str, frozenset[str]]:
        try:
            plan = parse_subquery_span(text, span[0], span[1])
        except SubquerySyntaxError as exc:
            raise SchemaValidationError("raw IN subquery is unsupported") from exc
        if plan.kind not in {"IN", "NOT_IN"} or plan.outer_expression is None:
            raise SchemaValidationError("raw IN subquery is invalid")
        candidates = schema.table_candidates(plan.inner_table)
        if len(candidates) != 1:
            raise SchemaValidationError("IN inner table is unknown or ambiguous")
        inner_table = candidates[0]
        outer_names = {table.name.casefold() for table in outer_tables}
        if plan.inner_alias is not None and (
            plan.inner_alias.casefold() in outer_names
            or plan.inner_alias.casefold() == inner_table.name.casefold()
        ):
            raise SchemaValidationError("IN inner alias shadows outer scope")
        inner_qualifiers = {
            plan.inner_alias.casefold()
            if plan.inner_alias is not None else inner_table.name.casefold()
        }
        canonical_qualifier = inner_table.name.casefold()
        if plan.inner_projection is not None:
            for column_ref in collect_columns(plan.inner_projection):
                parts = column_ref.name.split(".")
                if len(parts) > 1 and parts[-2].casefold() not in inner_qualifiers:
                    raise SchemaValidationError("correlated IN projection is unsupported")
                if plan.inner_alias is not None and parts[-2].casefold() == canonical_qualifier:
                    raise SchemaValidationError("canonical inner qualifier is invalid when alias is declared")
                column_name = parts[-1]
                if schema.canonical_column(inner_table, column_name) is None:
                    raise SchemaValidationError("IN inner projection column is unknown")
        correlation_owners: set[str] = set()
        if plan.inner_condition_text is not None:
            allowed_words = {
                "and", "or", "not", "is", "null", "in", "between", "like", "true", "false",
                "asc", "desc", "lower", "upper", "abs", "round",
            }
            masked = mask_nl2sql_non_executable(plan.inner_condition_text)
            for match in re.finditer(
                r"(?<![\w$])([A-Za-z_][A-Za-z0-9_$]*)(?:\.([A-Za-z_][A-Za-z0-9_$]*))?", masked,
            ):
                qualifier, column = match.groups()
                if qualifier.casefold() in allowed_words:
                    continue
                if column is not None:
                    if qualifier.casefold() not in inner_qualifiers:
                        if (
                            plan.inner_alias is not None
                            and qualifier.casefold() == inner_table.name.casefold()
                        ):
                            raise SchemaValidationError(
                                "canonical inner qualifier is invalid when alias is declared"
                            )
                        outer_candidates = tuple(
                            item for item in outer_tables
                            if item.name.casefold() == qualifier.casefold()
                        )
                        if len(outer_candidates) != 1:
                            raise SchemaValidationError("correlated IN qualifier is unknown or ambiguous")
                        if schema.canonical_column(outer_candidates[0], column) is None:
                            raise SchemaValidationError("correlated IN outer column is unknown")
                        correlation_owners.add(outer_candidates[0].name)
                    elif schema.canonical_column(inner_table, column) is None:
                        raise SchemaValidationError("IN inner column is outside schema")
                elif schema.canonical_column(inner_table, qualifier) is None and qualifier.casefold() not in allowed_words:
                    raise SchemaValidationError("IN inner column is unknown")
        if plan.inner_projection is None:
            raise SchemaValidationError("IN inner projection is missing")
        for column_ref in collect_columns(plan.inner_projection):
            parts = column_ref.name.split(".")
            if len(parts) > 1:
                if parts[-2].casefold() not in inner_qualifiers:
                    raise SchemaValidationError("correlated IN projection qualifier is unsupported")
                column_name = parts[-1]
            else:
                column_name = parts[0]
            if schema.canonical_column(inner_table, column_name) is None:
                raise SchemaValidationError("IN inner projection column is unknown")
        def resolve_outer(column: ColumnRef) -> tuple[str, str]:
            owner, canonical = self._schema_chain_resolve_column(
                column.name.split("."), outer_tables, schema,
            )
            return f"{owner.name}.{canonical}", owner.name
        try:
            bound_outer = bind_projection_expression(plan.outer_expression, resolve_outer)
        except (ExpressionSyntaxError, SchemaValidationError) as exc:
            raise SchemaValidationError("IN outer expression is unknown or ambiguous") from exc
        outer_owner_set = bound_outer.owner_set | frozenset(correlation_owners)
        if not outer_owner_set:
            raise SchemaValidationError("IN outer expression has no owner")
        bound_plan = replace(plan, outer_expression=bound_outer)
        try:
            return serialize_subquery(bound_plan), outer_owner_set
        except (SubquerySyntaxError, ExpressionSyntaxError) as exc:
            raise SchemaValidationError("IN subquery serialization failed") from exc

    def _schema_validate_raw_scalar(
        self,
        text: str,
        span: tuple[int, int],
        schema: SchemaContext,
    ) -> str:
        try:
            plan = parse_subquery_span(text, span[0], span[1])
        except SubquerySyntaxError as exc:
            raise SchemaValidationError("scalar subquery is unsupported") from exc
        if plan.kind != "SCALAR_AGGREGATE" or plan.inner_aggregate is None:
            raise SchemaValidationError("scalar subquery requires one aggregate")
        candidates = schema.table_candidates(plan.inner_table)
        if len(candidates) != 1:
            raise SchemaValidationError("scalar subquery table is unknown or ambiguous")
        inner = candidates[0]
        qualifier = plan.inner_alias.casefold() if plan.inner_alias else inner.name.casefold()
        argument_match = re.fullmatch(r"(COUNT|SUM|AVG|MIN|MAX)\((.*)\)", plan.inner_aggregate, re.IGNORECASE)
        if argument_match is None:
            raise SchemaValidationError("scalar aggregate is invalid")
        argument = argument_match.group(2).strip()
        if argument != "*":
            argument_node = parse_expression(argument)
            for column in collect_columns(argument_node):
                parts = column.name.split(".")
                if len(parts) > 1 and parts[-2].casefold() != qualifier:
                    raise SchemaValidationError("correlated scalar projection is unsupported")
                if schema.canonical_column(inner, parts[-1]) is None:
                    raise SchemaValidationError("scalar subquery column is unknown")
        if (
            plan.inner_alias is not None
            and plan.inner_condition_text is not None
            and re.search(
                rf"\b{re.escape(inner.name)}\.[A-Za-z_][A-Za-z0-9_$]*\b",
                mask_nl2sql_non_executable(plan.inner_condition_text),
                re.IGNORECASE,
            )
        ):
            raise SchemaValidationError("canonical scalar inner qualifier is invalid with alias")
        if plan.inner_condition_text is not None:
            condition = mask_nl2sql_non_executable(plan.inner_condition_text)
            allowed = {inner.name.casefold()}
            if plan.inner_alias:
                allowed = {plan.inner_alias.casefold()}
            for match in re.finditer(
                r"(?<![\w$])([A-Za-z_][A-Za-z0-9_$]*)\.([A-Za-z_][A-Za-z0-9_$]*)\b",
                condition,
            ):
                if match.group(1).casefold() not in allowed:
                    raise SchemaValidationError("correlated scalar subquery is unsupported")
                if schema.canonical_column(inner, match.group(2)) is None:
                    raise SchemaValidationError("scalar subquery column is unknown")
        return serialize_subquery(plan)

    def _schema_resolve_raw_exists_conditions(
        self,
        text: str,
        table: SchemaTableContext,
        schema: SchemaContext,
        joins: list[dict],
    ) -> dict[tuple[int, int], str]:
        tables = self._schema_chain_tables(table, joins, schema)
        result: dict[tuple[int, int], str] = {}
        for span in self._schema_raw_exists_spans(text):
            result[span] = self._schema_validate_raw_exists(text, span, tables, schema)
        for span in self._schema_raw_in_spans(text):
            serialized, _ = self._schema_validate_raw_in(text, span, tables, schema)
            result[span] = serialized
        for span in self._schema_raw_scalar_spans(text):
            result[span] = self._schema_validate_raw_scalar(text, span, schema)
        return result

    def _schema_raw_exists_outer_owners(
        self, text: str, table: SchemaTableContext, schema: SchemaContext, joins: list[dict],
    ) -> frozenset[str]:
        outer_tables = self._schema_chain_tables(table, joins, schema)
        owners: set[str] = set()
        for span in self._schema_raw_exists_spans(text):
            plan = parse_subquery_span(text, span[0], span[1])
            if plan.inner_condition_text is None:
                continue
            inner = schema.table_candidates(plan.inner_table)[0]
            qualifiers = {
                plan.inner_alias.casefold()
                if plan.inner_alias else inner.name.casefold()
            }
            for match in re.finditer(r"\b([A-Za-z_][A-Za-z0-9_$]*)\.[A-Za-z_][A-Za-z0-9_$]*\b", plan.inner_condition_text):
                qualifier = match.group(1).casefold()
                if qualifier in qualifiers:
                    continue
                if any(item.name.casefold() == qualifier for item in outer_tables) or any(
                    isinstance(join.get("alias"), str)
                    and join["alias"].casefold() == qualifier
                    for join in joins
                ):
                    owners.add(qualifier)
        return frozenset(owners)

    @staticmethod
    def _schema_qualify_base_condition(condition: str, table: SchemaTableContext) -> str:
        columns = {column.casefold(): column for column in table.columns}
        keywords = {"is", "not", "null", "and", "or", "in", "like", "between", "true", "false"}
        pattern = re.compile(
            r"(?<![\w$.])([A-Za-z_][A-Za-z0-9_$]*)(?=\s*(?:IS\s+NOT|IS|ISN'T|NOT|=|!=|<>|>=|<=|>|<))",
            re.IGNORECASE,
        )
        masked = mask_nl2sql_non_executable(condition)
        matches = list(pattern.finditer(masked))
        for match in reversed(matches):
            key = match.group(1).casefold()
            column = columns.get(key)
            if column is None or key in keywords:
                continue
            start, end = match.span(1)
            condition = condition[:start] + f"{table.name}.{column}" + condition[end:]
        return condition

    def _schema_resolve_chain_where_conditions(
        self,
        text: str,
        original: str,
        table: SchemaTableContext,
        schema: SchemaContext,
        joins: list[dict],
    ) -> list[str]:
        """Map each physical-chain WHERE segment to exactly one base condition."""
        executable = mask_nl2sql_non_executable(original)
        where = re.search(r"\bwhere\b", executable, re.IGNORECASE)
        if where is None:
            whose = re.search(r"\bwhose\b", executable, re.IGNORECASE)
            if whose is not None:
                if re.search(r"\bor\b", executable[whose.end():], re.IGNORECASE):
                    parsed_whose = self._schema_parse_whose_list(original)
                    synthetic = "where " + " or ".join(
                        f"{item.raw_column} {item.operator} {item.literal}"
                        for item in parsed_whose
                    )
                    return self._schema_resolve_chain_where_conditions(
                        synthetic, synthetic, table, schema, joins,
                    )
                else:
                    return []
            if self._extract_conditions_enhanced(text, original):
                raise SchemaValidationError("physical chain conditions have no WHERE mapping")
            if where is None:
                return []
        start, end = where.end(), len(original)
        boundary = re.search(
            r"\b(?:group(?:ed)?\s+by|(?:order(?:ed)?|sort(?:ed)?)\s+by|limit|top)\b",
            executable[start:],
            re.IGNORECASE,
        )
        if boundary is not None:
            end = start + boundary.start()
        boolean_text = executable[start:end]
        raw_exists_text = bool(re.search(r"(?<![\w$])(?:NOT\s+)?EXISTS\s*\(", boolean_text, re.IGNORECASE))
        raw_in_text = bool(re.search(r"\b(?:NOT\s+)?IN\s*\(\s*SELECT\b", boolean_text, re.IGNORECASE))
        raw_scalar_text = bool(re.search(r"\(\s*SELECT\s+(?:COUNT|SUM|AVG|MIN|MAX)\s*\(", boolean_text, re.IGNORECASE))
        predicate_expression_text = bool(
            re.search(
                r"[+*/%]|\b(?:lower|upper|abs|round)\s*\(",
                boolean_text,
                re.IGNORECASE,
            )
        )
        unary_not = re.search(
            r"(?<!\bis\s)\bnot\b(?!\s+(?:in|like|between)\b)",
            boolean_text,
            re.IGNORECASE,
        )
        if (
            re.search(r"\bor\b", boolean_text, re.IGNORECASE)
            or unary_not is not None
            or predicate_expression_text
            or raw_exists_text
            or raw_in_text
            or raw_scalar_text
            or (
                re.search(r"[()]", boolean_text)
                and re.search(r"\band\b|\bor\b", boolean_text, re.IGNORECASE)
            )
        ):
            return self._schema_resolve_chain_boolean_conditions(
                text, original, start, end, table, schema, joins,
            )
        separators: list[re.Match[str]] = []
        depth = 0
        between_pending = False
        for token in re.finditer(r"\(|\)|\bbetween\b|\band\b|[,，]", executable[start:end], re.IGNORECASE):
            value = token.group(0).casefold()
            if value == "(":
                depth += 1
            elif value == ")":
                depth = max(0, depth - 1)
            elif depth == 0 and value == "between":
                between_pending = True
            elif depth == 0 and value == "and":
                if between_pending:
                    between_pending = False
                else:
                    separators.append(token)
            elif depth == 0 and value in {",", "，"}:
                separators.append(token)
        spans: list[tuple[int, int]] = []
        for separator in separators:
            spans.append((start, where.end() + separator.start()))
            start = where.end() + separator.end()
        spans.append((start, end))

        lhs_pattern = re.compile(
            r"\s*([A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)?)\s*"
            r"(?:IS\s+NOT\b|ISN'T\b|IS\b|NOT\s+IN\b|NOT\s+BETWEEN\b|IN\b|BETWEEN\b|NOT\s+LIKE\b|LIKE\b|!=|<>|>=|<=|=|>|<)",
            re.IGNORECASE,
        )
        conditions: list[str] = []
        chain_tables = self._schema_chain_tables(table, joins, schema)
        for start, end in spans:
            source_lhs = lhs_pattern.match(executable[start:end])
            if source_lhs is None:
                raise SchemaValidationError("physical chain WHERE segment cannot be mapped")
            parts = source_lhs.group(1).split(".")
            owner, canonical = self._schema_chain_resolve_column(parts, chain_tables, schema)

            source = original[start:end].strip()
            normalized_source = mask_nl2sql_non_executable(source)
            condition_lhs = lhs_pattern.match(normalized_source)
            if condition_lhs is None:
                raise SchemaValidationError("physical chain WHERE segment cannot be mapped")
            operator_match = re.match(
                r"\s*(IS\s+NOT|IS|NOT\s+IN|NOT\s+BETWEEN|IN|BETWEEN|NOT\s+LIKE|LIKE|!=|<>|>=|<=|=|>|<)\s*",
                normalized_source[condition_lhs.end(1):], re.IGNORECASE,
            )
            if operator_match is None:
                raise SchemaValidationError("physical chain WHERE operator is unsupported")
            operator = " ".join(operator_match.group(1).split()).upper()
            if operator not in {"IN", "NOT IN", "BETWEEN", "NOT BETWEEN", "LIKE", "NOT LIKE"}:
                extracted = self._extract_conditions_enhanced(
                    text[start:end], original[start:end],
                )
                if len(extracted) != 1:
                    raise SchemaValidationError("physical chain WHERE segment requires exactly one condition")
                condition = extracted[0]
                condition_lhs = lhs_pattern.match(mask_nl2sql_non_executable(condition))
                if condition_lhs is None or condition_lhs.group(1).casefold() != canonical.casefold():
                    raise SchemaValidationError("physical chain WHERE condition does not match its segment")
                condition = condition[:condition_lhs.start(1)] + f"{owner.name}.{canonical}" + condition[condition_lhs.end(1):]
                conditions.append(condition)
                continue
            operator_start = condition_lhs.end(1) + operator_match.start()
            operator_end = condition_lhs.end(1) + operator_match.end()
            rhs = source[operator_end:].strip()
            if re.search(r"\bor\b", mask_nl2sql_non_executable(rhs), re.IGNORECASE):
                raise SchemaValidationError("physical chain OR predicates are unsupported")
            if operator in {"IN", "NOT IN"}:
                if not rhs.startswith("(") or not rhs.endswith(")") or re.search(r"\bselect\b", rhs, re.IGNORECASE):
                    raise SchemaValidationError("physical chain IN requires scalar literals")
            elif operator in {"BETWEEN", "NOT BETWEEN"}:
                if not re.fullmatch(r".+\s+AND\s+.+", rhs, re.IGNORECASE | re.DOTALL) or re.search(r"[()]", rhs):
                    raise SchemaValidationError("physical chain BETWEEN requires scalar bounds")
            elif operator in {"LIKE", "NOT LIKE"}:
                like_rhs = re.match(
                    r"\s*(?:NOT\s+LIKE|LIKE)\s+((?:'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"))",
                    source[operator_start:],
                    re.IGNORECASE | re.DOTALL,
                )
                rhs = like_rhs.group(1).strip() if like_rhs is not None else ""
                if not re.fullmatch(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"", rhs.strip()):
                    raise SchemaValidationError("physical chain LIKE requires a string literal")
            elif re.search(r"\b(?:select|between|like|in)\b|[()]", rhs, re.IGNORECASE):
                raise SchemaValidationError("physical chain condition expression is unsupported")
            condition = f"{owner.name}.{canonical} {operator} {rhs}"
            conditions.append(condition)
        return conditions

    def _schema_resolve_chain_boolean_conditions(
        self,
        text: str,
        original: str,
        start: int,
        end: int,
        table: SchemaTableContext,
        schema: SchemaContext,
        joins: list[dict],
    ) -> list[str]:
        executable = mask_nl2sql_non_executable(original[start:end])
        raw_exists_text = bool(re.search(r"(?<![\w$])(?:NOT\s+)?EXISTS\s*\(", executable, re.IGNORECASE))
        raw_in_text = bool(re.search(r"\b(?:NOT\s+)?IN\s*\(\s*SELECT\b", executable, re.IGNORECASE))
        raw_scalar_text = bool(re.search(r"\(\s*SELECT\s+(?:COUNT|SUM|AVG|MIN|MAX)\s*\(", executable, re.IGNORECASE))
        predicate_expression_text = bool(
            re.search(r"[+*/%]|\b(?:lower|upper|abs|round)\s*\(", executable, re.IGNORECASE)
        )
        connector_matches: list[tuple[int, int]] = []
        between_pending = False
        for match in re.finditer(r"\bbetween\b|\band\b|\bor\b", executable, re.IGNORECASE):
            value = match.group(0).casefold()
            if raw_exists_text or raw_in_text or raw_scalar_text:
                depth = executable[:match.start()].count("(") - executable[:match.start()].count(")")
                if depth > 0:
                    continue
            if value == "between":
                between_pending = True
            elif value == "and" and between_pending:
                between_pending = False
            else:
                connector_matches.append((match.start(), match.end()))

        source_segment = original[start:end]

        def trim_gap(left: int, right: int) -> tuple[int, int]:
            while left < right and source_segment[left].isspace():
                left += 1
            while left < right and source_segment[right - 1].isspace():
                right -= 1
            # Peel structural parentheses and unary NOT from the leaf so the
            # predicate-tree tokenizer sees them as boolean syntax, not as
            # part of the already-resolved leaf.
            while left < right:
                changed = False
                while left < right and source_segment[left] == "(":
                    left += 1
                    while left < right and source_segment[left].isspace():
                        left += 1
                    changed = True
                unary = re.match(r"\bNOT\b\s*", source_segment[left:right], re.IGNORECASE)
                if unary is not None:
                    left += unary.end()
                    changed = True
                if not changed:
                    break
            while (
                left < right
                and source_segment[right - 1] == ")"
                and not re.search(r"\b(?:IN|NOT\s+IN)\b", source_segment[left:right], re.IGNORECASE)
                and not re.search(r"\b(?:NOT\s+)?EXISTS\b", source_segment[left:right], re.IGNORECASE)
                and not re.search(r"\(\s*SELECT\s+(?:COUNT|SUM|AVG|MIN|MAX)\s*\(", source_segment[left:right], re.IGNORECASE)
            ):
                right -= 1
                while left < right and source_segment[right - 1].isspace():
                    right -= 1
            return left, right

        leaf_spans: list[tuple[int, int]] = []
        cursor = 0
        for connector_start, connector_end in connector_matches:
            leaf_start, leaf_end = trim_gap(cursor, connector_start)
            if leaf_start >= leaf_end:
                raise SchemaValidationError("physical chain boolean leaf is empty")
            leaf_spans.append((leaf_start, leaf_end))
            cursor = connector_end
        leaf_start, leaf_end = trim_gap(cursor, len(executable))
        if leaf_start >= leaf_end:
            raise SchemaValidationError("physical chain boolean leaf is empty")
        leaf_spans.append((leaf_start, leaf_end))
        if predicate_expression_text and len(leaf_spans) == 1:
            leaf_spans = [(0, len(executable))]

        chain_tables = self._schema_chain_tables(table, joins, schema)
        lhs_pattern = re.compile(
            r"\s*([A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)?)\s*"
            r"(?:IS\s+NOT\b|ISN'T\b|IS\b|NOT\s+IN\b|NOT\s+BETWEEN\b|IN\b|BETWEEN\b|NOT\s+LIKE\b|LIKE\b|!=|<>|>=|<=|=|>|<)",
            re.IGNORECASE,
        )
        leaves: list[tuple[int, int, str, str | None]] = []
        for leaf_start, leaf_end in leaf_spans:
            leaf_text = original[start + leaf_start:start + leaf_end]
            normalized = mask_nl2sql_non_executable(leaf_text)
            if re.match(r"\s*(?:NOT\s+)?EXISTS\s*\(", normalized, re.IGNORECASE):
                local_exists_spans = self._schema_raw_exists_spans(leaf_text)
                if len(local_exists_spans) != 1:
                    raise SchemaValidationError("EXISTS predicate span is invalid")
                local_exists_span = local_exists_spans[0]
                effective_leaf_end = leaf_end
                stripped_leaf = leaf_text.rstrip()
                if local_exists_span[1] < len(stripped_leaf) and stripped_leaf[local_exists_span[1]:] == ")":
                    effective_leaf_end = leaf_start + local_exists_span[1]
                absolute_span = (
                    start + leaf_start + local_exists_span[0],
                    start + leaf_start + local_exists_span[1],
                )
                serialized_exists = self._schema_validate_raw_exists(
                    original, absolute_span, chain_tables, schema,
                )
                correlated_owners = self._schema_raw_exists_outer_owners(
                    original[absolute_span[0]:absolute_span[1]], table, schema, joins,
                )
                exists_owner = next(iter(correlated_owners)) if len(correlated_owners) == 1 else None
                leaves.append((leaf_start, effective_leaf_end, serialized_exists, exists_owner))
                continue
            if re.search(r"\b(?:NOT\s+)?IN\s*\(\s*SELECT\b", normalized, re.IGNORECASE):
                local_in_spans = self._schema_raw_in_spans(leaf_text)
                if len(local_in_spans) != 1:
                    raise SchemaValidationError("IN subquery span is invalid")
                local_in_span = local_in_spans[0]
                absolute_span = (
                    start + leaf_start + local_in_span[0],
                    start + leaf_start + local_in_span[1],
                )
                serialized_in, in_owners = self._schema_validate_raw_in(
                    original, absolute_span, chain_tables, schema,
                )
                in_owner_value = next(iter(in_owners)) if len(in_owners) == 1 else None
                leaves.append((leaf_start, leaf_end, serialized_in, in_owner_value))
                continue
            if re.search(r"\(\s*SELECT\s+(?:COUNT|SUM|AVG|MIN|MAX)\s*\(", normalized, re.IGNORECASE):
                scalar_spans = self._schema_raw_scalar_spans(leaf_text)
                if len(scalar_spans) != 1:
                    raise SchemaValidationError("scalar subquery span is invalid")
                local_start, local_end = scalar_spans[0]
                serialized_scalar = self._schema_validate_raw_scalar(
                    original,
                    (start + leaf_start + local_start, start + leaf_start + local_end),
                    schema,
                )
                condition = leaf_text[:local_start] + serialized_scalar + leaf_text[local_end:]
                condition_lhs = lhs_pattern.match(mask_nl2sql_non_executable(condition))
                if condition_lhs is None:
                    raise SchemaValidationError("scalar subquery comparison is invalid")
                owner, canonical = self._schema_chain_resolve_column(
                    condition_lhs.group(1).split("."), chain_tables, schema,
                )
                condition = (
                    condition[:condition_lhs.start(1)]
                    + f"{owner.name}.{canonical}"
                    + condition[condition_lhs.end(1):]
                )
                leaves.append((leaf_start, leaf_end, condition, owner.name))
                continue
            expression_intent = bool(
                re.search(
                    r"[+*/%]|\b(?:lower|upper|abs|round)\s*\(|\b(?:is\s+null|is\s+not\s+null)\b",
                    normalized,
                    re.IGNORECASE,
                )
            )
            if expression_intent:
                try:
                    expression_node = parse_expression_span(
                        original,
                        start + leaf_start,
                        start + leaf_end,
                    )
                    def resolve_expression_column(column: ColumnRef) -> tuple[str, str]:
                        owner_context, canonical_column = self._schema_chain_resolve_column(
                            column.name.split("."), chain_tables, schema,
                        )
                        return f"{owner_context.name}.{canonical_column}", owner_context.name

                    bound_expression = bind_predicate_expression(
                        expression_node, resolve_expression_column,
                    )
                    rendered_expression = serialize_expression(bound_expression)
                    expression_owners = bound_expression.owner_set
                    if not expression_owners:
                        raise SchemaValidationError("predicate expression has no column owner")
                    owner_value = next(iter(expression_owners)) if len(expression_owners) == 1 else None
                    leaves.append((leaf_start, leaf_end, rendered_expression, owner_value))
                    continue
                except (ExpressionSyntaxError, ValueError, SchemaValidationError):
                    raise SchemaValidationError("physical chain predicate expression is unsupported")
            lhs = lhs_pattern.match(normalized)
            if lhs is None:
                raise SchemaValidationError("physical chain boolean leaf is unsupported")
            owner, canonical = self._schema_chain_resolve_column(
                lhs.group(1).split("."), chain_tables, schema,
            )
            extracted = self._extract_conditions_enhanced(leaf_text, leaf_text)
            if re.search(r"\b(?:LIKE|NOT\s+LIKE)\b", normalized, re.IGNORECASE):
                like_match = re.search(
                    r"\b(?:NOT\s+LIKE|LIKE)\s+(?P<literal>'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\")",
                    leaf_text,
                    re.IGNORECASE,
                )
                if like_match is not None:
                    operator_match = re.search(r"\bNOT\s+LIKE\b|\bLIKE\b", leaf_text, re.IGNORECASE)
                    if operator_match is None:
                        raise SchemaValidationError("physical chain LIKE operator is invalid")
                    extracted = [
                        f"{lhs.group(1)} {'NOT LIKE' if operator_match.group(0).casefold().startswith('not') else 'LIKE'} {like_match.group('literal')}"
                    ]
            if re.search(r"\b(?:IN|NOT\s+IN)\b", normalized, re.IGNORECASE):
                in_match = re.search(
                    r"\b(?:NOT\s+IN|IN)\s*(\([^)]*\))",
                    leaf_text,
                    re.IGNORECASE,
                )
                if in_match is not None:
                    operator_match = re.search(r"\bNOT\s+IN\b|\bIN\b", leaf_text, re.IGNORECASE)
                    if operator_match is None:
                        raise SchemaValidationError("physical chain IN operator is invalid")
                    extracted = [
                        f"{lhs.group(1)} {'NOT IN' if operator_match.group(0).casefold().startswith('not') else 'IN'} {in_match.group(1)}"
                    ]
            between_match = re.search(r"\b(NOT\s+BETWEEN|BETWEEN)\b", normalized, re.IGNORECASE)
            if between_match is not None:
                operator = "NOT BETWEEN" if between_match.group(1).casefold().startswith("not") else "BETWEEN"
                rhs = leaf_text[between_match.end():].strip()
                if not re.fullmatch(r".+\s+AND\s+.+", rhs, re.IGNORECASE | re.DOTALL) or re.search(r"[()]", rhs):
                    raise SchemaValidationError("physical chain BETWEEN requires scalar bounds")
                extracted = [f"{lhs.group(1)} {operator} {rhs}"]
            if extracted and len(extracted) == 1:
                extracted[0] = extracted[0].replace("IN (''", "IN ('", 1)
            if extracted and len(extracted) == 1 and extracted[0].startswith("(") and extracted[0].endswith(")"):
                extracted = [extracted[0][1:-1].strip()]
            if extracted and len(extracted) == 1 and "IN (''" in extracted[0]:
                extracted[0] = extracted[0].replace("IN (''", "IN ('", 1)
            if len(extracted) != 1:
                raise SchemaValidationError("physical chain boolean leaf is ambiguous")
            condition = extracted[0]
            condition_lhs = lhs_pattern.match(mask_nl2sql_non_executable(condition))
            if condition_lhs is None:
                raise SchemaValidationError("physical chain boolean leaf is invalid")
            condition = (
                condition[:condition_lhs.start(1)]
                + f"{owner.name}.{canonical}"
                + condition[condition_lhs.end(1):]
            )
            leaves.append((leaf_start, leaf_end, condition, owner.name))

        tree = parse_predicate_tree(original[start:end], leaves)

        def collect_owners(node) -> set[str]:
            if node.kind == "LEAF":
                return {node.owner or ""}
            result: set[str] = set()
            for child in node.children:
                result.update(collect_owners(child))
            return result

        def serialize(node, parent_kind: str | None = None) -> str:
            if node.kind == "LEAF":
                return node.value or ""
            if node.kind == "PAREN":
                child = serialize(node.children[0])
                return child if child.startswith("(") and child.endswith(")") else f"({child})"
            if node.kind == "NOT":
                child = serialize(node.children[0], "NOT")
                if child.startswith("EXISTS ("):
                    return f"NOT {child}"
                return f"NOT {child}" if child.startswith("(") else f"NOT ({child})"
            rendered = f" {node.kind} ".join(serialize(child, node.kind) for child in node.children)
            if node.kind == "OR" or parent_kind == "AND" and node.kind == "OR":
                return f"({rendered})"
            return rendered

        def groups(node) -> list[tuple[str, str]]:
            if node.kind == "AND":
                result: list[tuple[str, str]] = []
                for child in node.children:
                    result.extend(groups(child))
                return result
            owner_set = collect_owners(node)
            return [("" if len(owner_set) != 1 else next(iter(owner_set)), serialize(node))]

        return [condition for _, condition in groups(tree)]

    @staticmethod
    def _schema_chain_tables(
        table: SchemaTableContext, joins: list[dict], schema: SchemaContext,
    ) -> tuple[SchemaTableContext, ...]:
        base_alias = joins[0].get("subject_alias") if joins else None
        if isinstance(base_alias, str) and base_alias:
            tables = [SchemaTableContext(
                name=base_alias,
                columns=table.columns,
                has_column_metadata=table.has_column_metadata,
                primary_key=table.primary_key,
            )]
        else:
            tables = [table]
        seen_canonical = {table.key}
        for join in joins:
            candidates = schema.table_candidates(join.get("table", ""))
            if len(candidates) != 1 or candidates[0].key in seen_canonical:
                raise SchemaValidationError("physical chain table is not unique")
            seen_canonical.add(candidates[0].key)
            canonical = candidates[0]
            alias = join.get("alias")
            if isinstance(alias, str) and alias:
                tables.append(SchemaTableContext(
                    name=alias,
                    columns=canonical.columns,
                    has_column_metadata=canonical.has_column_metadata,
                    primary_key=canonical.primary_key,
                ))
            else:
                tables.append(canonical)
        return tuple(tables)

    @staticmethod
    def _schema_chain_resolve_column(
        parts: list[str], tables: tuple[SchemaTableContext, ...], schema: SchemaContext,
    ) -> tuple[SchemaTableContext, str]:
        if len(parts) > 1:
            qualifier = ".".join(parts[:-1]).casefold()
            # Alias contexts are the second-and-later sources and are
            # identified by their rendered name, not a schema lookup.
            owner_candidates = tuple(
                table for table in tables if table.name.casefold() == qualifier
            )
            if len(owner_candidates) != 1:
                candidates = schema.table_candidates(".".join(parts[:-1]))
                if (
                    len(candidates) != 1
                    or candidates[0].key not in {table.key for table in tables}
                ):
                    raise SchemaValidationError("physical chain column table is outside the chain")
                owner_candidates = (candidates[0],)
        else:
            owner_candidates = tuple(
                table for table in tables if schema.canonical_column(table, parts[0]) is not None
            )
            if len(owner_candidates) != 1:
                raise SchemaValidationError("physical chain column owner is ambiguous or unknown")
        owner = owner_candidates[0]
        canonical = schema.canonical_column(owner, parts[-1])
        if canonical is None:
            raise SchemaValidationError("physical chain column is outside schema")
        return owner, canonical

    def _schema_resolve_chain_columns(
        self, text: str, table: SchemaTableContext, schema: SchemaContext,
        joins: list[dict], column_hints: list[str] | None,
    ) -> list[str]:
        tables = self._schema_chain_tables(table, joins, schema)
        column_aliases = self._schema_projection_column_aliases(text, tables, schema, joins)
        if column_hints:
            columns: list[str] = []
            for hint in column_hints:
                owner, canonical = self._schema_chain_resolve_column(hint.split("."), tables, schema)
                columns.append(f"{owner.name}.{canonical}")
            return columns
        executable = mask_nl2sql_non_executable(text)
        projection = self._schema_projection_text(executable)
        boundary = re.search(
            r"\b(?:where|whose|group(?:ed)?\s+by|order(?:ed)?\s+by|sort(?:ed)?\s+by|limit|top\s+\d+)\b",
            projection,
            re.IGNORECASE,
        )
        if boundary is not None:
            projection = projection[:boundary.start()]
        projection = re.sub(
            r"\bfrom\s+[A-Za-z_][A-Za-z0-9_$.]*\s+as\s+[A-Za-z_][A-Za-z0-9_$]*\b",
            " ",
            projection,
            flags=re.IGNORECASE,
        )
        wildcard_tables: list[SchemaTableContext] = []
        wildcard_all = bool(re.search(
            r"\b(?:all(?:\s+columns)?)\b|(?<![\w$.])\*(?![\w$])",
            projection,
            re.IGNORECASE,
        ))
        wildcard_matches = list(re.finditer(
            r"\b([A-Za-z_][A-Za-z0-9_$]*)\.\*",
            projection,
            re.IGNORECASE,
        ))
        if wildcard_all or wildcard_matches:
            if re.search(r"\b(?:count|sum|avg|min|max)\s*\(", executable, re.IGNORECASE):
                raise SchemaValidationError("physical chain wildcard cannot combine with aggregate")
            if re.search(r"\bgroup(?:ed)?\s+by\b", executable, re.IGNORECASE):
                raise SchemaValidationError("physical chain wildcard cannot combine with GROUP BY")
            if wildcard_all:
                wildcard_tables = list(tables)
            for match in wildcard_matches:
                wildcard_name = match.group(1).casefold()
                wildcard_table = next(
                    (item for item in tables if item.name.casefold() == wildcard_name),
                    None,
                )
                if wildcard_table is None:
                    raise SchemaValidationError("physical chain wildcard table is outside the chain")
                if wildcard_table.key not in {item.key for item in wildcard_tables}:
                    wildcard_tables.append(wildcard_table)
            expanded = self._schema_expand_chain_wildcards(
                tables, {item.key for item in wildcard_tables},
            )
            seen_expanded = {column.casefold() for column in expanded}
            if len(expanded) > 256:
                raise SchemaValidationError("physical chain wildcard expansion exceeds column limit")

            explicit_projection = re.sub(
                r"\bfrom\s+[A-Za-z_][A-Za-z0-9_$.]*\s+as\s+[A-Za-z_][A-Za-z0-9_$]*\b",
                " ",
                projection,
                flags=re.IGNORECASE,
            )
            explicit_projection = re.sub(
                r"\b(?:show\s+)?(?:all\s+columns|all|everything)(?:\s+[A-Za-z_][A-Za-z0-9_$]*)?\b|"
                r"(?<![\w$])\*[\s]*[A-Za-z_][A-Za-z0-9_$]*\b|"
                r"\b[A-Za-z_][A-Za-z0-9_$]*\.\*",
                " ",
                explicit_projection,
                flags=re.IGNORECASE,
            )
            if not re.search(r"\b(?:show|select)\b", explicit_projection, re.IGNORECASE):
                explicit_projection = "show " + explicit_projection
            explicit_columns = self._schema_resolve_chain_explicit_columns(
                explicit_projection, tables, schema,
            )
            for column in explicit_columns:
                if column == "*":
                    continue
                owner, canonical = self._schema_chain_resolve_column(column.split("."), tables, schema)
                key = f"{owner.key}.{canonical.casefold()}"
                if key not in seen_expanded:
                    seen_expanded.add(key)
                    expanded.append(f"{owner.name}.{canonical}")
            if len(expanded) > 256:
                raise SchemaValidationError("physical chain wildcard expansion exceeds column limit")
            explicit_by_table: dict[str, list[str]] = {}
            for column in explicit_columns:
                if column == "*":
                    continue
                owner, canonical = self._schema_chain_resolve_column(column.split("."), tables, schema)
                value = f"{owner.name}.{canonical}"
                explicit_by_table.setdefault(owner.key, []).append(value)
            ordered: list[str] = []
            for chain_table in tables:
                table_columns = [
                    column for column in expanded
                    if column.casefold().startswith(f"{chain_table.name.casefold()}.")
                ]
                for column in table_columns + explicit_by_table.get(chain_table.key, []):
                    if column not in ordered:
                        ordered.append(column)
            if len(ordered) > 256:
                raise SchemaValidationError("physical chain wildcard expansion exceeds column limit")
            return self._schema_apply_projection_aliases(ordered, column_aliases)
        projection = re.sub(
            r"\b(?:count|sum|avg|min|max)\s*\([^()]*\)",
            lambda match: " " * len(match.group(0)),
            projection,
            flags=re.IGNORECASE,
        )
        refs: list[tuple[int, str]] = []
        for match in re.finditer(
            r"(?<![\w$])([A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)?)(?![\w$])",
            projection,
        ):
            raw = match.group(1)
            if raw.casefold() in {"show", "select", "and", "from"}:
                continue
            try:
                owner, canonical = self._schema_chain_resolve_column(raw.split("."), tables, schema)
            except SchemaValidationError:
                continue
            refs.append((match.start(), f"{owner.name}.{canonical}"))
        deduped: list[str] = []
        for _, column in sorted(refs):
            if column not in deduped:
                deduped.append(column)
        if not deduped:
            mapped_columns = self._extract_columns(projection)
            if mapped_columns == ["*"] or not mapped_columns:
                return ["*"]
            for mapped in mapped_columns:
                owners = tuple(
                    (owner, schema.canonical_column(owner, mapped))
                    for owner in tables
                    if schema.canonical_column(owner, mapped) is not None
                )
                if len(owners) > 1 and re.search(
                    rf"\b(?:show|select)\s+(?:{re.escape(table.name.rsplit('.', 1)[-1])}|user)\s+{re.escape(mapped)}\b",
                    projection,
                    re.IGNORECASE,
                ):
                    base_column = schema.canonical_column(table, mapped)
                    if base_column is not None:
                        owners = ((table, base_column),)
                if len(owners) != 1:
                    raise SchemaValidationError("physical chain projection owner is ambiguous or unknown")
                projection_owner, projection_column = owners[0]
                if projection_column is None:
                    raise SchemaValidationError("physical chain projection column is outside schema")
                deduped.append(f"{projection_owner.name}.{projection_column}")
        return self._schema_apply_projection_aliases(deduped or ["*"], column_aliases)

    @staticmethod
    def _schema_expand_chain_wildcards(
        tables: tuple[SchemaTableContext, ...], selected: set[str],
    ) -> list[str]:
        expanded: dict[str, str] = {}
        for table in tables:
            if table.key not in selected:
                continue
            if not table.has_column_metadata or not table.columns:
                raise SchemaValidationError("physical chain wildcard requires complete column metadata")
            for column in sorted(table.columns, key=lambda value: (value.casefold(), value)):
                qualified = f"{table.name}.{column}"
                expanded.setdefault(qualified.casefold(), qualified)
        return list(expanded.values())

    def _schema_resolve_projection_expressions(
        self,
        text: str,
        executable: str,
        spans: tuple[tuple[int, int], ...],
        table: SchemaTableContext,
        schema: SchemaContext,
        joins: list[dict],
    ) -> list[str]:
        tables = self._schema_chain_tables(table, joins, schema)
        aliases = self._schema_projection_column_aliases(text, tables, schema, joins)
        alias_names = {alias.casefold() for alias in aliases.values()}
        canonical_tables = {
            owner.key: source.casefold()
            for owner, source in zip(tables, [table.name, *(join["table"] for join in joins)], strict=True)
        }
        rendered_tables = {owner.name.casefold(): owner.key for owner in tables}

        def resolve_column(column: ColumnRef) -> tuple[str, str]:
            if column.name.casefold() in alias_names:
                raise SchemaValidationError("projection aliases cannot be expression inputs")
            owner, canonical = self._schema_chain_resolve_column(column.name.split("."), tables, schema)
            return f"{owner.name}.{canonical}", canonical_tables[owner.key]

        wildcard_tables: set[str] = set()
        explicit_items: list[tuple[str, bool]] = []
        seen_expressions: set[tuple] = set()
        for start, end in spans:
            segment = executable[start:end].strip()
            all_columns = re.fullmatch(
                r"(?:all(?:\s+columns)?|\*)"
                r"(?:\s+([A-Za-z_][A-Za-z0-9_$.]*))?",
                segment,
                re.IGNORECASE,
            )
            if all_columns is not None:
                base_name = all_columns.group(1)
                if base_name is not None and base_name.casefold() not in {table.key, tables[0].key}:
                    raise SchemaValidationError("physical chain wildcard base does not match")
                if base_name is None and not re.search(
                    r"\bfrom\s+[A-Za-z_][A-Za-z0-9_$.]*\b", executable, re.IGNORECASE,
                ):
                    raise SchemaValidationError("physical chain wildcard requires an explicit base")
                wildcard_tables.update(owner.key for owner in tables)
                continue
            wildcard = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_$.]*)\.\*", segment)
            if wildcard is not None:
                key = wildcard.group(1).casefold()
                if key not in canonical_tables and key not in rendered_tables:
                    raise SchemaValidationError("physical chain wildcard table is outside the chain")
                wildcard_tables.add(rendered_tables.get(key, key))
                continue
            simple_alias = re.fullmatch(
                r"([A-Za-z_][A-Za-z0-9_$.]*)\s+as\s+[A-Za-z_][A-Za-z0-9_$]*",
                segment,
                re.IGNORECASE,
            )
            if simple_alias is not None:
                end = start + executable[start:end].find(segment) + simple_alias.end(1)
            node = parse_expression_span(text, start, end)
            if isinstance(node, ColumnRef):
                owner, canonical = self._schema_chain_resolve_column(node.name.split("."), tables, schema)
                explicit_items.append((f"{owner.name}.{canonical}", False))
                continue
            resolved = bind_projection_expression(node, resolve_column)
            if joins[0]["type"] == "LEFT" and len(resolved.owner_set) != 1:
                raise SchemaValidationError("LEFT projection expressions require a single owner")
            identity = projection_expression_identity(resolved)
            if identity not in seen_expressions:
                seen_expressions.add(identity)
                explicit_items.append((serialize_expression(resolved), True))

        expanded = self._schema_expand_chain_wildcards(tables, wildcard_tables)
        seen_columns = {column.casefold() for column in expanded}
        columns = self._schema_apply_projection_aliases(expanded, aliases)
        for value, is_expression in explicit_items:
            if is_expression:
                columns.append(value)
            elif value.casefold() not in seen_columns:
                seen_columns.add(value.casefold())
                columns.extend(self._schema_apply_projection_aliases([value], aliases))
        if wildcard_tables and len(columns) > 256:
            raise SchemaValidationError("physical chain wildcard expansion exceeds column limit")
        return columns

    @staticmethod
    def _schema_projection_column_aliases(
        text: str,
        tables: tuple[SchemaTableContext, ...],
        schema: SchemaContext,
        joins: list[dict],
    ) -> dict[str, str]:
        projection = PipelineNL2SQLGenerator._schema_projection_text(
            mask_nl2sql_non_executable(text)
        )
        projection = re.split(
            r"\b(?:(?:left|right|inner)\s+)?joined\s+with\b",
            projection,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0]
        projection = re.sub(
            r"\bfrom\s+[A-Za-z_][A-Za-z0-9_$.]*\s+as\s+[A-Za-z_][A-Za-z0-9_$]*\b",
            " ",
            projection,
            flags=re.IGNORECASE,
        )
        aliases: dict[str, str] = {}
        seen_aliases: set[str] = set()
        reserved = {"select", "from", "where", "group", "order", "by", "and", "or"}
        table_names = {table.name.casefold() for table in tables}
        table_aliases = {
            str(join.get("alias")).casefold()
            for join in joins
            if join.get("alias")
        }
        if re.search(
            r"\b[A-Za-z_][A-Za-z0-9_$]*\.\*\s+as\s+[A-Za-z_][A-Za-z0-9_$]*\b",
            projection,
            re.IGNORECASE,
        ):
            raise SchemaValidationError("wildcard column alias is unsupported")
        for match in re.finditer(
            r"\b([A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)?)\s+as\s+([A-Za-z_][A-Za-z0-9_$]*)\b",
            projection,
            re.IGNORECASE,
        ):
            raw_column, alias = match.groups()
            if alias.casefold() in reserved or alias.casefold() in table_names or alias.casefold() in table_aliases:
                raise SchemaValidationError("projection column alias is reserved or collides")
            owner, canonical = PipelineNL2SQLGenerator._schema_chain_resolve_column(
                raw_column.split("."), tables, schema,
            )
            alias_key = alias.casefold()
            if alias_key in seen_aliases:
                raise SchemaValidationError("projection column alias is duplicated")
            seen_aliases.add(alias_key)
            aliases[f"{owner.key}.{canonical.casefold()}"] = alias
        executable = mask_nl2sql_non_executable(text)
        clause_tail = re.search(
            r"\b(?:where|whose|group(?:ed)?\s+by|order(?:ed)?\s+by|sort(?:ed)?\s+by)\b.*",
            executable,
            re.IGNORECASE | re.DOTALL,
        )
        if clause_tail is not None:
            for alias in aliases.values():
                if re.search(rf"\b{re.escape(alias)}\b", clause_tail.group(0), re.IGNORECASE):
                    raise SchemaValidationError(
                        "projection column aliases are only allowed in SELECT output"
                    )
        for alias in aliases.values():
            if re.search(
                rf"\b(?:count|sum|avg|min|max)\s*\(\s*"
                rf"(?:[A-Za-z_][A-Za-z0-9_$]*\.)?{re.escape(alias)}\s*\)",
                executable,
                re.IGNORECASE,
            ):
                raise SchemaValidationError(
                    "projection column aliases cannot be aggregate arguments"
                )
        return aliases

    @staticmethod
    def _schema_apply_projection_aliases(columns: list[str], aliases: dict[str, str]) -> list[str]:
        rendered: list[str] = []
        for column in columns:
            if column == "*":
                rendered.append(column)
                continue
            parts = column.split(".")
            alias = aliases.get(f"{parts[0].casefold()}.{parts[1].casefold()}") if len(parts) == 2 else None
            rendered.append(f"{column} AS {alias}" if alias else column)
        return rendered

    def _schema_resolve_chain_explicit_columns(
        self,
        projection: str,
        tables: tuple[SchemaTableContext, ...],
        schema: SchemaContext,
    ) -> list[str]:
        refs: list[tuple[int, str]] = []
        for match in re.finditer(
            r"(?<![\w$])([A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)?)(?![\w$])",
            re.sub(
                r"\bAS\s+[A-Za-z_][A-Za-z0-9_$]*\b",
                " ",
                mask_nl2sql_non_executable(projection),
                flags=re.IGNORECASE,
            ),
        ):
            raw = match.group(1)
            if raw.casefold() in {"show", "select", "and", "from", "all", "columns", "distinct", "unique"}:
                continue
            owner, canonical = self._schema_chain_resolve_column(raw.split("."), tables, schema)
            refs.append((match.start(), f"{owner.name}.{canonical}"))
        result: list[str] = []
        for _, column in sorted(refs):
            if column not in result:
                result.append(column)
        return result

    def _schema_resolve_chain_aggregations(
        self,
        aggregations: list[str],
        metric_text: str,
        table: SchemaTableContext,
        schema: SchemaContext,
        joins: list[dict],
    ) -> list[str]:
        """Validate and qualify aggregate arguments for a physical chain."""
        calls = list(re.finditer(
            r"\b(count|sum|avg|min|max)\s*\(\s*"
            r"(\*|[A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)?)\s*\)",
            mask_nl2sql_non_executable(metric_text),
            re.IGNORECASE,
        ))
        explicit = [aggregation for aggregation in aggregations if "(" in aggregation]
        if not calls:
            return aggregations
        if len(calls) != len(explicit):
            raise SchemaValidationError("physical chain aggregate references are ambiguous")
        chain_tables = self._schema_chain_tables(table, joins, schema)
        resolved: list[str] = []
        call_index = 0
        for aggregation in aggregations:
            match = re.match(r"^(COUNT|SUM|AVG|MIN|MAX)\((.*)\)(?:\s+AS\s+(\w+))?$", aggregation, re.IGNORECASE)
            if match is None:
                resolved.append(aggregation)
                continue
            function, _, alias = match.groups()
            _, raw_argument = calls[call_index].groups()
            call_index += 1
            if raw_argument == "*":
                resolved.append(f"{function.upper()}(*)" + (f" AS {alias}" if alias else ""))
                continue
            parts = raw_argument.split(".")
            owner, canonical = self._schema_chain_resolve_column(
                parts, chain_tables, schema,
            )
            resolved.append(f"{function.upper()}({owner.name}.{canonical})" + (f" AS {alias}" if alias else ""))
        return resolved

    def _schema_resolve_chain_group_by(
        self, text: str, table: SchemaTableContext, schema: SchemaContext,
        joins: list[dict], aggregations: list[str],
    ) -> list[str]:
        executable = mask_nl2sql_non_executable(text)
        match = re.search(r"\b(?:group(?:ed)?\s+by)\s+(.+?)(?=\border(?:ed)?\s+by\b|\blimit\b|\btop\s+\d+\b|$)", executable, re.IGNORECASE)
        if match is None:
            return []
        clause = match.group(1).strip()
        if re.search(r"\bor\b|[()\u4e00-\u9fff]", clause, re.IGNORECASE):
            raise SchemaValidationError("physical chain GROUP BY expression is unsupported")
        items = re.split(r"\s*,\s*|\s+and\s+", clause, flags=re.IGNORECASE)
        tables = self._schema_chain_tables(table, joins, schema)
        resolved: list[str] = []
        for item in items:
            parts = item.strip().split(".")
            owner, canonical = self._schema_chain_resolve_column(parts, tables, schema)
            value = f"{owner.name}.{canonical}"
            if value in resolved:
                raise SchemaValidationError("duplicate physical chain GROUP BY column")
            resolved.append(value)
        return resolved

    def _schema_resolve_chain_ordering(
        self, text: str, table: SchemaTableContext, schema: SchemaContext,
        joins: list[dict], aggregations: list[str],
    ) -> list[tuple[str, str]]:
        executable = mask_nl2sql_non_executable(text)
        match = re.search(r"\b(?:order(?:ed)?|sort(?:ed)?)\s+by\s+(.+?)(?=\blimit\b|\btop\s+\d+\b|$)", executable, re.IGNORECASE)
        if match is None:
            return []
        clause = match.group(1).strip()
        if re.search(r"\bor\b|[()\u4e00-\u9fff]|\bNULLS\s+(?:FIRST|LAST)\b", clause, re.IGNORECASE):
            raise SchemaValidationError("physical chain ORDER BY expression is unsupported")
        items = re.split(r"\s*,\s*|\s+and\s+", clause, flags=re.IGNORECASE)
        tables = self._schema_chain_tables(table, joins, schema)
        resolved: list[tuple[str, str]] = []
        seen: set[str] = set()
        for item in items:
            item_match = re.fullmatch(r"\s*([A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)?)\s*(?:(asc|ascending|desc|descending))?\s*", item, re.IGNORECASE)
            if item_match is None:
                raise SchemaValidationError("physical chain ORDER BY column is invalid")
            raw, raw_direction = item_match.groups()
            if raw.casefold() == "count":
                if not aggregations:
                    raise SchemaValidationError("physical chain count ordering requires aggregate")
                canonical = "COUNT(*)" if any(aggregation.upper().startswith("COUNT(*)") for aggregation in aggregations) else "COUNT"
                value = canonical
            else:
                owner, canonical_column = self._schema_chain_resolve_column(raw.split("."), tables, schema)
                value = f"{owner.name}.{canonical_column}"
            key = value.casefold()
            if key in seen:
                raise SchemaValidationError("duplicate physical chain ORDER BY column")
            seen.add(key)
            direction = "DESC" if raw_direction and raw_direction.casefold().startswith("desc") else "ASC"
            resolved.append((value, direction))
        return resolved

    def _schema_parse_whose_one(self, text: str, *, allow_tail: bool = False) -> _SchemaWhoseParsed | None:
        """Parse one schema-safe whose predicate without resolving its owner."""
        executable = mask_nl2sql_non_executable(text)
        match = _SCHEMA_WHOSE_PREFIX.search(executable)
        if match is None:
            return None
        whose_matches = list(_SCHEMA_WHOSE_PREFIX.finditer(executable))
        if len(whose_matches) != 1 and not allow_tail:
            raise SchemaValidationError("multiple whose predicates are unsupported")
        original_match = _SCHEMA_WHOSE_PREFIX.match(text, match.start())
        if original_match is None:
            raise SchemaValidationError("whose predicate is not executable")
        match = original_match
        if re.search(
            r"\b[A-Za-z_][A-Za-z0-9_$]*\.[A-Za-z_][A-Za-z0-9_$]*\s+as\s+[A-Za-z_][A-Za-z0-9_$]*\b",
            text[:match.start()],
            re.IGNORECASE,
        ):
            raise SchemaValidationError("column aliases are unsupported for direct joins")

        raw_column, raw_operator = match.groups()
        position = match.end()
        if position >= len(text):
            raise SchemaValidationError("whose predicate value is missing")
        quote = text[position] if text[position] in "'\"" else None
        if quote is not None:
            position += 1
            value_chars: list[str] = []
            closed = False
            while position < len(text):
                character = text[position]
                if character == "\\" and position + 1 < len(text):
                    value_chars.extend((character, text[position + 1]))
                    position += 2
                    continue
                if character == quote:
                    if position + 1 < len(text) and text[position + 1] == quote:
                        value_chars.append(quote)
                        position += 2
                        continue
                    closed = True
                    position += 1
                    break
                value_chars.append(character)
                position += 1
            if not closed:
                raise SchemaValidationError("whose quoted value is not closed")
            value = "".join(value_chars)
            literal = "'" + value.replace("'", "''") + "'"
            value_end = position
        else:
            numeric = re.match(
                r"-?(?:\d+(?:\.\d*)?|\.\d+)(?![\w$])",
                text[position:],
            )
            if numeric is not None:
                literal = numeric.group(0)
                value_end = position + numeric.end()
            else:
                null_match = re.match(r"null(?![\w$])", text[position:], re.IGNORECASE)
                if null_match is not None:
                    literal = "NULL"
                    value_end = position + null_match.end()
                else:
                    cjk_token = re.match(r"[\u4e00-\u9fff]+", text[position:])
                    if cjk_token is not None:
                        value = cjk_token.group(0)
                        if any(connector in value for connector in _SCHEMA_WHOSE_CJK_CONNECTORS):
                            raise SchemaValidationError("whose CJK value contains a connector")
                        literal = "'" + value.replace("'", "''") + "'"
                        value_end = position + cjk_token.end()
                    else:
                        token = re.match(r"[A-Za-z_][A-Za-z0-9_$]*(?![\w$])", text[position:])
                        if token is None:
                            raise SchemaValidationError("whose value is not a supported literal")
                        value = token.group(0)
                        if value.casefold() in _SCHEMA_WHOSE_REJECTED_VALUES and not (
                            allow_tail and value.casefold() in {"order", "limit"}
                        ):
                            raise SchemaValidationError("whose value is a reserved word")
                        after_token = text[position + token.end():].lstrip()
                        if after_token.startswith("("):
                            raise SchemaValidationError("whose function values are unsupported")
                        literal = "'" + value.replace("'", "''") + "'"
                        value_end = position + token.end()

        operator = raw_operator.casefold()
        if allow_tail:
            operator = " ".join(operator.split())
        if literal == "NULL":
            if operator == "is":
                normalized_operator = "IS"
            elif operator in {"is not", "isn't"}:
                normalized_operator = "IS NOT"
            else:
                raise SchemaValidationError("comparison with NULL is unsupported")
        else:
            normalized_operator = {
                "is": "=", "equals": "=", "is not": "!=", "isn't": "!=",
                "<>": "!=",
            }.get(operator, raw_operator)

        tail = executable[value_end:]
        if not allow_tail and re.search(r"\bor\b|\bwhose\b|[()]", tail, re.IGNORECASE):
            raise SchemaValidationError("complex whose predicates are unsupported")
        stripped_tail = tail.strip()
        if not allow_tail and stripped_tail and not re.match(
            r"^(?:and|order(?:ed)?\s+by|sort(?:ed)?\s+by|limit)\b",
            stripped_tail,
            re.IGNORECASE,
        ) and not self._schema_is_zero_count_suffix(stripped_tail):
            raise SchemaValidationError("unexpected text after whose predicate")
        span = (match.start(), value_end)
        return _SchemaWhoseParsed(raw_column, normalized_operator, literal, span)

    def _schema_parse_whose(self, text: str) -> _SchemaWhoseParsed | None:
        """Keep the original one-whose grammar for general schema requests."""
        return self._schema_parse_whose_one(text)

    @staticmethod
    def _schema_whose_suffix_starts(text: str) -> bool:
        """Recognize a structural suffix without consuming another predicate."""
        return bool(re.match(
            r"(?:order(?:ed)?|sort(?:ed)?)\s+by\b|"
            r"(?:top|limit|first|only)\s+\d+(?![\w$])|"
            r"前\s*\d+|\d+\s*(?:条|个|行|rows?)(?![\w$])",
            text, re.IGNORECASE,
        )) or any(pattern.match(text) is not None for pattern in _SCHEMA_ZERO_COUNT_PATTERNS)

    @staticmethod
    def _schema_validate_whose_suffix(text: str) -> None:
        """Accept complete execution suffixes, never discard another filter."""
        cardinality = r"(?:top|limit|first|only)\s+\d+(?![\w$])|前\s*\d+|\d+\s*(?:条|个|行|rows?)(?![\w$])"
        identifier = r"[A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*){0,2}"
        term = rf"{identifier}(?:\s+(?:ascending|descending|asc|desc))?"
        while text.strip():
            text = text.strip()
            separator = re.match(r"(?:and\b|[,，])\s*", text, re.IGNORECASE)
            if separator is not None:
                text = text[separator.end():]
                if not text:
                    raise SchemaValidationError("incomplete whose suffix")
            zero_matches = [pattern.match(text) for pattern in _SCHEMA_ZERO_COUNT_PATTERNS]
            zero_end = max((match.end() for match in zero_matches if match), default=0)
            if zero_end:
                text = text[zero_end:]
                continue
            order = re.match(r"(?:order(?:ed)?|sort(?:ed)?)\s+by\s+", text, re.IGNORECASE)
            if order is not None:
                tail = text[order.end():]
                boundary = re.search(rf"\b(?:{cardinality})|含\s*[0０零]|\b(?:including|include)\b", tail, re.IGNORECASE)
                clause = tail[:boundary.start()] if boundary else tail
                clause = re.sub(r"(?:\s+and|[,，])\s*$", "", clause, flags=re.IGNORECASE).strip()
                if re.fullmatch(rf"{term}(?:\s*(?:[,，]|\band\b)\s*{term})*", clause, re.IGNORECASE) is None:
                    raise SchemaValidationError("invalid ordering after whose predicate")
                text = tail[boundary.start():] if boundary else ""
                continue
            limit = re.match(cardinality, text, re.IGNORECASE)
            if limit is None:
                raise SchemaValidationError("unexpected text after whose suffix")
            text = text[limit.end():]

    def _schema_parse_whose_list(self, text: str) -> list[_SchemaWhoseParsed]:
        """Scan an AND/comma list for unique counts, anchoring every predicate."""
        executable = mask_nl2sql_non_executable(text)
        first = re.search(r"\bwhose\b", executable, re.IGNORECASE)
        if first is None:
            return []
        if re.search(r"[()]", executable[first.start():], re.IGNORECASE):
            raise SchemaValidationError("OR and nested whose predicates are unsupported")
        parsed: list[_SchemaWhoseParsed] = []
        offset = first.start()
        span_start = offset
        while True:
            # Masked comments act like whitespace; source offsets never change.
            while offset < len(text) and executable[offset].isspace():
                offset += 1
            marker = re.match(r"whose\b", executable[offset:], re.IGNORECASE)
            if marker is not None:
                offset += marker.end()
                while offset < len(text) and executable[offset].isspace():
                    offset += 1
            prefix = "whose "
            synthetic = prefix + text[offset:]
            # A later valid whose must never rescue an invalid current term.
            if _SCHEMA_WHOSE_PREFIX.match(mask_nl2sql_non_executable(synthetic)) is None:
                raise SchemaValidationError("connector must be followed by a valid predicate")
            item = self._schema_parse_whose_one(synthetic, allow_tail=True)
            if item is None:
                raise SchemaValidationError("whose predicate is invalid")
            end = offset + item.span[1] - len(prefix)
            parsed.append(_SchemaWhoseParsed(
                item.raw_column, item.operator, item.literal, (span_start, end),
            ))
            if len(parsed) > 4:
                # Resolve canonical duplicates before reporting the bound, but
                # stop lexical work as soon as the request is certainly invalid.
                break
            offset = end
            while offset < len(text) and executable[offset].isspace():
                offset += 1
            if offset == len(text):
                break
            # Only AND and the two supported commas introduce another term.
            connector = re.match(r"and\b|or\b|[,，]", executable[offset:], re.IGNORECASE)
            if connector is not None:
                span_start = offset
                offset += connector.end()
                while offset < len(text) and executable[offset].isspace():
                    offset += 1
                if offset == len(text):
                    raise SchemaValidationError("whose connector has no predicate or suffix")
            elif not self._schema_whose_suffix_starts(executable[offset:]):
                raise SchemaValidationError("whose predicates require AND or comma")
            if self._schema_whose_suffix_starts(executable[offset:]):
                self._schema_validate_whose_suffix(executable[offset:])
                break
            if connector is None:
                raise SchemaValidationError("unexpected text after whose predicate")
        return parsed

    @staticmethod
    def _schema_mask_spans(text: str, spans: tuple[tuple[int, int], ...]) -> str:
        for start, end in spans:
            text = text[:start] + " " * (end - start) + text[end:]
        return text

    @staticmethod
    def _schema_whose_literal_key(literal: str) -> object:
        # Decimal equality is exact (including 1 == 1.0); never normalize with
        # the ambient precision, which could round a large identity value.
        if literal == "NULL":
            return None
        if literal.startswith("'"):
            return literal[1:-1].replace("''", "'")
        return Decimal(literal)

    def _schema_resolve_whose(
        self,
        text: str,
        table: SchemaTableContext,
        schema: SchemaContext,
    ) -> tuple[str, tuple[int, int]] | None:
        """Resolve one schema-aware ``whose`` predicate for a selected table."""
        parsed = self._schema_parse_whose(text)
        if parsed is None:
            return None
        return self._schema_resolve_selected_whose(parsed, table, schema), parsed.span

    @staticmethod
    def _schema_resolve_selected_whose(
        parsed: _SchemaWhoseParsed, table: SchemaTableContext, schema: SchemaContext,
    ) -> str:
        parts = parsed.raw_column.split(".")
        column_name = parts[-1]
        if len(parts) > 1:
            candidates = schema.table_candidates(".".join(parts[:-1]))
            if len(candidates) != 1 or candidates[0].key != table.key:
                raise SchemaValidationError("whose column table is not the selected table")
        canonical = schema.canonical_column(table, column_name)
        if canonical is None:
            if table.has_column_metadata:
                raise SchemaValidationError("whose column is outside the schema")
            canonical = column_name
        return f"{canonical} {parsed.operator} {parsed.literal}"

    def _schema_resolve_joined_on(
        self,
        text: str,
        table_hint: str | None,
        schema: SchemaContext,
    ) -> tuple[SchemaTableContext, list[dict], tuple[int, int]] | None:
        """Resolve one schema-aware qualified equality after ``joined on``."""
        executable = mask_nl2sql_non_executable(text)
        prefixes = list(_SCHEMA_JOINED_ON_PREFIX.finditer(executable))
        if not prefixes:
            return None
        if re.search(r"\bjoined\s+with\b", executable, re.IGNORECASE):
            raise SchemaValidationError("mixed joined-on and joined-with clauses are unsupported")
        if len(prefixes) != 1:
            raise SchemaValidationError("multiple joined-on clauses are unsupported")
        if re.search(r"\b(?:per|each)\b|每个|各个|每位", executable, re.IGNORECASE):
            raise SchemaValidationError("joined-on with group labels is unsupported")
        prefix = prefixes[0]
        original_prefix = _SCHEMA_JOINED_ON_PREFIX.match(text, prefix.start())
        if original_prefix is None:
            raise SchemaValidationError("joined-on clause is not executable")
        prefix = original_prefix
        kind = (prefix.group(1) or "inner").upper()
        before_text = text[:prefix.start()]
        base_alias_match = re.search(
            r"\bfrom\s+([A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)?)\s+as\s+"
            r"([A-Za-z_][A-Za-z0-9_$]*)\b",
            before_text,
            re.IGNORECASE,
        )
        base_alias = base_alias_match.group(2) if base_alias_match else None
        base_alias_table = base_alias_match.group(1) if base_alias_match else None
        before_mentions = self._schema_table_mentions(before_text, schema)
        if table_hint:
            subject_candidates = schema.table_candidates(table_hint)
            if len(subject_candidates) != 1:
                raise SchemaValidationError("joined-on subject hint is ambiguous")
            subject = subject_candidates[0]
        elif before_mentions:
            subject = before_mentions[0]
        else:
            raise SchemaValidationError("joined-on subject is missing")
        if base_alias_table is not None and base_alias_table.casefold() != subject.key:
            raise SchemaValidationError("joined-on base alias does not match subject")

        remainder = executable[prefix.end():]
        left_match = _SCHEMA_JOINED_ON_OPERAND.match(remainder.lstrip())
        if left_match is None:
            raise SchemaValidationError("joined-on left endpoint is invalid")
        left_start = prefix.end() + (len(remainder) - len(remainder.lstrip()))
        left_raw = left_match.group(0)
        after_left = remainder.lstrip()[left_match.end():]
        equals = re.match(r"\s*=\s*", after_left)
        if equals is None:
            raise SchemaValidationError("joined-on requires one equality")
        right_offset = left_start + left_match.end() + equals.end()
        right_match = _SCHEMA_JOINED_ON_OPERAND.match(executable[right_offset:])
        if right_match is None:
            raise SchemaValidationError("joined-on right endpoint is invalid")
        right_raw = right_match.group(0)
        value_end = right_offset + right_match.end()

        tail = executable[value_end:]
        target_alias_match = re.match(
            r"\s+target\s+([A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)?)\s+as\s+"
            r"([A-Za-z_][A-Za-z0-9_$]*)\b",
            tail,
            re.IGNORECASE,
        )
        target_alias = target_alias_match.group(2) if target_alias_match else None
        target_alias_table = target_alias_match.group(1) if target_alias_match else None
        if target_alias_match:
            value_end += target_alias_match.end()
            tail = executable[value_end:]
        stripped_tail = tail.strip()
        if stripped_tail and not re.match(
            r"^(?:where|whose|group(?:ed)?\s+by|order(?:ed)?\s+by|sort(?:ed)?\s+by)\b",
            stripped_tail,
            re.IGNORECASE,
        ):
            raise SchemaValidationError("unexpected text after joined-on equality")

        alias_to_table: dict[str, SchemaTableContext] = {}
        if base_alias:
            alias_to_table[base_alias.casefold()] = subject
        if target_alias and target_alias_table:
            target_candidates = schema.table_candidates(target_alias_table)
            if len(target_candidates) != 1:
                raise SchemaValidationError("joined-on target alias table is not unique")
            alias_to_table[target_alias.casefold()] = target_candidates[0]
        if base_alias and target_alias and base_alias.casefold() == target_alias.casefold():
            raise SchemaValidationError("joined-on aliases must be unique")
        reserved_aliases = {
            "select", "from", "where", "group", "order", "having", "limit",
            "join", "left", "right", "inner", "outer", "on", "as", "and", "or",
            "not", "in", "between", "like", "is", "null", "true", "false",
            "target",
        }
        schema_table_names = {table.name.casefold() for table in schema.tables}
        for alias in (base_alias, target_alias):
            if alias is None:
                continue
            if alias.casefold() in reserved_aliases:
                raise SchemaValidationError("joined-on alias is a reserved keyword")
            if alias.casefold() in schema_table_names:
                raise SchemaValidationError("joined-on alias collides with a table name")

        def resolve_endpoint(raw: str) -> tuple[SchemaTableContext, str]:
            parts = raw.split(".")
            table_name = ".".join(parts[:-1])
            candidates = schema.table_candidates(table_name)
            table = candidates[0] if len(candidates) == 1 else alias_to_table.get(table_name.casefold())
            if table is None:
                raise SchemaValidationError("joined-on table is not unique")
            column = schema.canonical_column(table, parts[-1])
            if column is None:
                raise SchemaValidationError("joined-on column is outside the schema")
            return table, column

        left_table, left_column = resolve_endpoint(left_raw)
        right_table, right_column = resolve_endpoint(right_raw)
        if base_alias and re.match(rf"{re.escape(subject.name)}\.", left_raw, re.IGNORECASE) or base_alias and re.match(rf"{re.escape(subject.name)}\.", right_raw, re.IGNORECASE):
            raise SchemaValidationError("joined-on cannot mix canonical and aliased subject qualifiers")
        if left_table.key == right_table.key:
            raise SchemaValidationError("self joined-on is unsupported")
        endpoint_tables = {left_table.key, right_table.key}
        if subject.key not in endpoint_tables:
            raise SchemaValidationError("joined-on subject is not an endpoint")
        target_keys = endpoint_tables - {subject.key}
        if len(target_keys) != 1:
            raise SchemaValidationError("joined-on target is ambiguous")
        target = right_table if right_table.key in target_keys else left_table
        if target_alias and target_alias_table is not None:
            target_candidate = schema.table_candidates(target_alias_table)
            if len(target_candidate) != 1 or target_candidate[0].key != target.key:
                raise SchemaValidationError("joined-on target alias is outside endpoint")
        endpoint_qualifiers = {
            left_table.key: left_raw.split(".")[0].casefold(),
            right_table.key: right_raw.split(".")[0].casefold(),
        }
        if base_alias and endpoint_qualifiers.get(subject.key) == subject.name.casefold():
            raise SchemaValidationError("joined-on cannot mix canonical and aliased subject qualifiers")
        if target_alias and endpoint_qualifiers.get(target.key) == target.name.casefold():
            raise SchemaValidationError("joined-on cannot mix canonical and aliased target qualifiers")
        mentions = self._schema_table_mentions(text, schema)
        if {table.key for table in mentions} - endpoint_tables:
            raise SchemaValidationError("joined-on contains an extra table")

        raw_relationships = [
            relationship for relationship in schema.relationships
            if {
                relationship.from_table.casefold(), relationship.to_table.casefold()
            } == endpoint_tables
        ]
        if raw_relationships:
            def matches_relationship(relationship) -> bool:
                if len(relationship.column_pairs) != 1:
                    return False
                from_column, to_column = relationship.column_pairs[0]
                declared = {
                    (relationship.from_table.casefold(), from_column.casefold()),
                    (relationship.to_table.casefold(), to_column.casefold()),
                }
                supplied = {
                    (left_table.key, left_column.casefold()),
                    (right_table.key, right_column.casefold()),
                }
                if base_alias:
                    supplied = {
                        (subject.key, left_column.casefold()) if qualifier.casefold() == base_alias.casefold() else item
                        for qualifier, item in [
                            (left_raw.split(".")[0], (left_table.key, left_column.casefold())),
                            (right_raw.split(".")[0], (right_table.key, right_column.casefold())),
                        ]
                    }
                return declared == supplied

            if sum(matches_relationship(item) for item in raw_relationships) != 1:
                raise SchemaValidationError("joined-on does not match a unique relationship")

        def render_qualifier(owner: SchemaTableContext) -> str:
            if owner.key == subject.key and base_alias:
                return base_alias
            if owner.key == target.key and target_alias:
                return target_alias
            return owner.name

        if target_alias and target_alias_table and target.key != target_alias_table.casefold():
            raise SchemaValidationError("joined-on target alias is outside endpoint")
        condition = (
            f"{render_qualifier(left_table)}.{left_column} = "
            f"{render_qualifier(right_table)}.{right_column}"
        )
        span = (prefix.start(), value_end)
        return subject, [{
            "type": kind,
            "table": target.name,
            "subject": subject.name,
            "condition": condition,
            "relational": False,
            "join_spec": JoinSpec(kind=kind, matched_text="joined on"),
            **({"alias": target_alias} if target_alias else {}),
            **({"subject_alias": base_alias} if base_alias else {}),
        }], span

    def _schema_resolve_joined_with(
        self,
        text: str,
        table_hint: str | None,
        schema: SchemaContext,
    ) -> tuple[SchemaTableContext, list[dict], tuple[int, int]] | None:
        """Resolve one relationship-backed physical ``joined with`` clause."""
        executable = mask_nl2sql_non_executable(text)
        matches = list(_SCHEMA_JOINED_WITH_PREFIX.finditer(executable))
        if not matches:
            return None
        if len(matches) != 1 or re.search(r"\bjoined\s+on\b", executable, re.IGNORECASE):
            raise SchemaValidationError("multiple or mixed joined clauses are unsupported")
        match = matches[0]
        original_match = _SCHEMA_JOINED_WITH_PREFIX.match(text, match.start())
        if original_match is None:
            raise SchemaValidationError("joined-with clause is not executable")
        match = original_match
        if re.search(
            r"\b(?:per|each|group\s+by|grouped\s+by)\b|每个|各个|每位",
            executable,
            re.IGNORECASE,
        ):
            raise SchemaValidationError("joined-with grouping is unsupported")

        kind = (match.group(1) or "inner").upper()
        if re.search(r"\b(?:show|select)\b[^\n]*\b[A-Za-z_][A-Za-z0-9_$]*\.[A-Za-z_][A-Za-z0-9_$]*\s+as\s+[A-Za-z_][A-Za-z0-9_$]*\b", text[:match.start()], re.IGNORECASE):
            raise SchemaValidationError("column aliases are unsupported for direct joins")
        target_name = match.group(2)
        target_candidates = schema.table_candidates(target_name)
        if len(target_candidates) != 1:
            raise SchemaValidationError("joined-with target is not unique")
        target = target_candidates[0]
        before_mentions = self._schema_table_mentions(text[:match.start()], schema)
        if table_hint:
            subject_candidates = schema.table_candidates(table_hint)
            if len(subject_candidates) != 1:
                raise SchemaValidationError("joined-with subject hint is ambiguous")
            subject = subject_candidates[0]
        elif before_mentions:
            subject = before_mentions[0]
        else:
            raise SchemaValidationError("joined-with subject is missing")
        if self._schema_text_match(text[:match.start()], target_name):
            raise SchemaValidationError("joined-with target is repeated before the clause")
        before_keys = {table.key for table in before_mentions}
        if before_keys - {subject.key, target.key}:
            raise SchemaValidationError("joined-with contains an extra table")
        if subject.key == target.key:
            raise SchemaValidationError("self joined-with is unsupported")

        tail = executable[match.end():]
        stripped_tail = tail.strip()
        if stripped_tail and not re.match(
            r"^(?:where|whose|order(?:ed)?\s+by|sort(?:ed)?\s+by)\b",
            stripped_tail,
            re.IGNORECASE,
        ):
            raise SchemaValidationError("unexpected text after joined-with target")
        relationships = [
            relationship for relationship in schema.relationships
            if {
                relationship.from_table.casefold(), relationship.to_table.casefold()
            } == {subject.key, target.key}
        ]
        if len(relationships) != 1:
            raise SchemaValidationError("joined-with relationship is not unique")
        relationship = relationships[0]
        condition = " AND ".join(
            f"{relationship.from_table}.{from_column} = {relationship.to_table}.{to_column}"
            for from_column, to_column in relationship.column_pairs
        )
        span = (match.start(), match.end())
        return subject, [{
            "type": kind,
            "table": target.name,
            "subject": subject.name,
            "condition": condition,
            "relational": False,
            "join_spec": JoinSpec(kind=kind, matched_text="joined with"),
        }], span

    def _schema_diagnostic_suggestions(
        self,
        text: str,
        table: SchemaTableContext,
        schema: SchemaContext,
        columns: list[str],
        existing: list,
    ) -> list:
        """Return high-confidence unmapped-column suggestions for schema success."""
        if not table.has_column_metadata:
            return list(existing)
        masked = mask_nl2sql_non_executable(text)
        schema_tables = {candidate.key for candidate in schema.tables}
        table_aliases = {
            pattern.casefold() for pattern in self.TABLE_PATTERNS
        } | {
            mapped.casefold() for mapped in self.TABLE_PATTERNS.values()
        }
        schema_columns = {column.casefold() for column in table.columns}
        mapped_aliases = {
            alias.casefold(): canonical
            for alias, canonical in self.COLUMN_PATTERNS.items()
        }
        warnings: list[tuple[int, str]] = []
        seen: set[str] = set()

        def add_warning(position: int, token: str, *, projection: bool = False) -> None:
            key = token.casefold()
            if key in seen or key in schema_columns:
                return
            canonical = mapped_aliases.get(key)
            if canonical is not None and canonical.casefold() in schema_columns:
                return
            message = (
                f'Possible projection term "{token}" was not resolved against the selected schema table.'
                if projection else
                f'Possible unmapped column reference: "{token}". '
                "Provide it in column_hints if it is a schema column."
            )
            seen.add(key)
            warnings.append((position, message))

        # Strong identifier contexts: `with token` and `by snake_case`.
        for match in re.finditer(
            r"\b(?:with|by)\s+([A-Za-z_][A-Za-z0-9_$]*)",
            masked,
            re.IGNORECASE,
        ):
            token = match.group(1)
            lowered = token.casefold()
            if lowered in _SCHEMA_DIAGNOSTIC_KEYWORDS | _SCHEMA_DIAGNOSTIC_VALUES:
                continue
            if schema.table_candidates(token) or lowered in schema_tables:
                continue
            if lowered in table_aliases:
                continue
            if schema.canonical_column(table, token) is not None:
                continue
            if lowered in mapped_aliases and mapped_aliases[lowered].casefold() in schema_columns:
                continue
            if match.group(0).casefold().startswith("by ") and "_" not in token:
                continue
            add_warning(match.start(1), token)

        # Explicit projection conjunctions: only mapped aliases after a
        # show/list/display marker, before any predicate/clause boundary.
        projection_marker = re.search(r"\b(?:show|list|display|select)\b", masked, re.IGNORECASE)
        if projection_marker:
            boundary = re.search(
                r"\b(?:where|whose|order(?:ed)?\s+by|sort(?:ed)?\s+by|group(?:ed)?\s+by)\b",
                masked[projection_marker.end():],
                re.IGNORECASE,
            )
            projection_end = (
                projection_marker.end() + boundary.start()
                if boundary is not None else len(masked)
            )
            for alias, canonical in sorted(self.COLUMN_PATTERNS.items(), key=lambda item: -len(item[0])):
                if canonical.casefold() in schema_columns:
                    continue
                aliases = [alias]
                if alias.isascii() and not alias.casefold().endswith("s"):
                    aliases.append(alias + "s")
                for candidate_alias in aliases:
                    expression = re.escape(candidate_alias)
                    if not re.search(r"[\u4e00-\u9fff]", candidate_alias):
                        expression = rf"(?<![\w$]){expression}(?![\w$])"
                    for match in re.finditer(expression, masked[projection_marker.end():projection_end], re.IGNORECASE):
                        add_warning(
                            projection_marker.end() + match.start(),
                            alias,
                            projection=True,
                        )
            projection_slice = masked[projection_marker.end():projection_end]
            for token_match in re.finditer(
                r"[A-Za-z_][A-Za-z0-9_$]*", projection_slice
            ):
                token = token_match.group(0)
                lowered = token.casefold()
                if (
                    lowered in _SCHEMA_DIAGNOSTIC_KEYWORDS
                    or lowered in _SCHEMA_DIAGNOSTIC_VALUES
                    or lowered in table_aliases
                    or lowered in schema_tables
                    or lowered in schema_columns
                ):
                    continue
                mapped_canonical: str | None = mapped_aliases.get(lowered)
                if mapped_canonical is not None and mapped_canonical.casefold() in schema_columns:
                    continue
                if mapped_canonical is None and (
                    "_" not in token and lowered not in _SCHEMA_DIAGNOSTIC_COLUMN_ALLOWLIST
                ):
                    continue
                add_warning(
                    projection_marker.end() + token_match.start(),
                    mapped_canonical or token,
                    projection=True,
                )

        warnings.sort(key=lambda item: item[0])
        diagnostic_messages = [message for _, message in warnings[:3]]
        combined: list = []
        for suggestion in [*existing, *diagnostic_messages]:
            if suggestion not in combined:
                combined.append(suggestion)
        return combined[:3]

    def _schema_resolve_joins(
        self,
        text: str,
        table_hint: str | None,
        schema: SchemaContext,
        *,
        whose_spans: tuple[tuple[int, int], ...] = (),
    ) -> tuple[SchemaTableContext, list[dict]]:
        relationship_text = self._schema_mask_spans(text, whose_spans)
        mentions = self._schema_table_mentions(relationship_text, schema)
        if len(mentions) < 2:
            return self._schema_resolve_table(text, table_hint, schema), []

        if table_hint:
            subject_candidates = schema.table_candidates(table_hint)
            if len(subject_candidates) != 1:
                raise SchemaValidationError("table hint is not a unique schema table")
            subject = subject_candidates[0]
        else:
            cn_relation = self._cn_relation_table(relationship_text.lower())
            if cn_relation:
                relation_candidates = schema.table_candidates(cn_relation)
                subject_candidates_list = [
                    table for table in mentions
                    if not relation_candidates or table.key != relation_candidates[0].key
                ]
                if len(subject_candidates_list) != 1:
                    raise SchemaValidationError("relationship subject is ambiguous")
                subject = subject_candidates_list[0]
            else:
                subject = mentions[0]

        def raw_edges_between(left: str, right: str) -> list:
            return [
                relationship for relationship in schema.relationships
                if {relationship.from_table.casefold(), relationship.to_table.casefold()}
                == {left.casefold(), right.casefold()}
            ]

        def condition_for(relationship, left: str, right: str) -> str:
            if relationship.from_table.casefold() == left.casefold():
                pairs = relationship.column_pairs
                return " AND ".join(
                    f"{relationship.from_table}.{from_column} = {relationship.to_table}.{to_column}"
                    for from_column, to_column in pairs
                )
            return " AND ".join(
                f"{relationship.to_table}.{to_column} = {relationship.from_table}.{from_column}"
                for from_column, to_column in relationship.column_pairs
            )

        def shortest_path(target: SchemaTableContext) -> list[tuple[SchemaTableContext, str]] | None:
            adjacency: dict[str, list[tuple[SchemaRelationshipContext, str]]] = {}
            for edge in schema.relationships:
                left = edge.from_table.casefold()
                right = edge.to_table.casefold()
                adjacency.setdefault(left, []).append((edge, right))
                adjacency.setdefault(right, []).append((edge, left))
            queue: deque[tuple[SchemaTableContext, list[tuple[SchemaTableContext, str]]]] = deque([(subject, [])])
            candidates: list[list[tuple[SchemaTableContext, str]]] = []
            while queue:
                current, path = queue.popleft()
                if len(path) >= 2:
                    continue
                for edge, next_name in adjacency.get(current.key, ()):
                    next_candidates = schema.table_candidates(next_name)
                    if len(next_candidates) != 1:
                        continue
                    next_table = next_candidates[0]
                    if next_table.key in {table.key for table, _ in path} or next_table.key == subject.key:
                        continue
                    next_path = [*path, (next_table, condition_for(edge, current.name, next_table.name))]
                    if next_table.key == target.key:
                        candidates.append(next_path)
                    else:
                        queue.append((next_table, next_path))
            if not candidates:
                return None
            shortest = min(len(path) for path in candidates)
            shortest_paths = [path for path in candidates if len(path) == shortest]
            if len(shortest_paths) != 1:
                raise SchemaValidationError("schema relationship path is ambiguous")
            return shortest_paths[0]

        lowered = relationship_text.lower()
        relational = self._has_relational_keyword(lowered)
        unsupported_outer = (
            re.search(r"\bouter\s+join\b", lowered)
            and not re.search(r"\b(?:left|right)\s+outer\s+join\b", lowered)
        )
        unsupported_qualifier = (
            re.search(
                r"\bnatural\s+(?:(?:left|right|inner|outer)\s+){0,2}join\b",
                lowered,
            )
            or re.search(r"\b(?:left|right|inner)?\s*(?:semi|anti)\s+join\b", lowered)
            or re.search(r"\blateral\s+join\b", lowered)
            or any(phrase in relationship_text for phrase in ("自然连接", "半连接", "反连接", "横向连接"))
        )
        if (
            re.search(r"\bfull(?:\s+outer)?\s+join\b", lowered)
            or unsupported_outer
            or re.search(r"\bcross\s+join\b", lowered)
            or unsupported_qualifier
            or any(phrase in relationship_text for phrase in ("全连接", "交叉连接"))
        ):
            raise SchemaValidationError("unsupported schema-aware join type")
        join_spec = parse_join_spec(relationship_text)
        if not relational and join_spec is None:
            raise SchemaValidationError("multiple tables lack explicit relationship intent")
        if relational:
            if any(
                keyword in lowered
                for keyword in ["without", "not have", "no ", "没有任何", "没有"]
            ):
                join_type = "NOT EXISTS"
            else:
                join_type = "EXISTS"
        else:
            if re.search(r"\bleft\s+outer\s+join\b", lowered):
                join_type = "LEFT"
                join_spec = JoinSpec(kind="LEFT", matched_text="left outer join")
            elif re.search(r"\bright\s+outer\s+join\b", lowered):
                join_type = "RIGHT"
                join_spec = JoinSpec(kind="RIGHT", matched_text="right outer join")
            else:
                if join_spec is None:
                    raise SchemaValidationError("unsupported schema-aware join type")
                if join_spec.kind not in {"JOIN", "INNER", "LEFT", "RIGHT"}:
                    raise SchemaValidationError("unsupported schema-aware join type")
                join_type = "INNER" if join_spec.kind == "JOIN" else join_spec.kind

        joins: list[dict] = []
        for related in mentions:
            if related.key == subject.key:
                continue
            raw_candidates = raw_edges_between(subject.name, related.name)
            condition = None
            if len(raw_candidates) > 1:
                raise SchemaValidationError("schema relationship is ambiguous")
            if len(raw_candidates) == 1:
                condition = condition_for(raw_candidates[0], subject.name, related.name)
                joins.append({
                    "type": join_type,
                    "table": related.name,
                    "subject": subject.name,
                    "condition": condition,
                    "relational": relational,
                    "join_spec": join_spec,
                })
                continue
            if not relational:
                raise SchemaValidationError("multi-hop physical joins are unsupported")
            path = shortest_path(related)
            if path is None:
                raise SchemaValidationError("schema relationship path is missing")
            joins.append({
                "type": join_type,
                "table": related.name,
                "subject": subject.name,
                "condition": path[0][1],
                "path": [{"table": table.name, "condition": edge_condition} for table, edge_condition in path],
                "relational": True,
                "join_spec": join_spec,
            })
        return subject, joins

    def _schema_resolve_physical_join_chain(
        self,
        text: str,
        table_hint: str | None,
        schema: SchemaContext,
        *,
        projection_expressions: bool = False,
        aggregate_expressions: bool = False,
        subquery_expressions: bool = False,
    ) -> tuple[SchemaTableContext, list[dict], tuple[int, int]] | None:
        """Resolve an explicit linear INNER or uniform LEFT join chain."""
        executable = mask_nl2sql_non_executable(text)
        edge_pattern = re.compile(
            r"\b(?:(left|right|inner)\s+)?joined\s+with\s+"
            r"([A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)?)\b"
            r"(?:\s+as\s+([A-Za-z_][A-Za-z0-9_$]*))?",
            re.IGNORECASE,
        )
        first_edge = edge_pattern.search(executable)
        if first_edge is None:
            return None
        chain_start = first_edge.start()
        edge_text = (
            r"\b(?:(left|right|inner)\s+)?joined\s+with\s+"
            r"([A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)?)\b"
            r"(?:\s+as\s+([A-Za-z_][A-Za-z0-9_$]*))?"
        )
        chain_match = re.match(
            rf"({edge_text}(?:\s+{edge_text}){{0,2}})",
            executable[chain_start:],
            re.IGNORECASE,
        )
        if chain_match is None:
            if len(list(edge_pattern.finditer(executable))) <= 1:
                return None
            raise SchemaValidationError("physical join chain must contain one to three edges")
        edge_matches = list(re.finditer(edge_text, chain_match.group(1), re.IGNORECASE))
        if len(edge_matches) not in {1, 2, 3}:
            raise SchemaValidationError("physical join chain must contain one to three edges")
        expression_query = projection_expressions or aggregate_expressions or subquery_expressions
        if len(edge_matches) == 1 and edge_matches[0].group(3) is None and not expression_query:
            # Preserve the existing direct one-edge path when no alias is used.
            return None
        edge_kinds = [
            (match.group(1) or "inner").upper()
            for match in edge_matches
        ]
        if len(set(edge_kinds)) != 1:
            raise SchemaValidationError("physical join chain kinds must be uniform")
        chain_kind = edge_kinds[0]
        if chain_kind not in {"INNER", "LEFT", "RIGHT"}:
            raise SchemaValidationError("physical join chain kind is unsupported")
        if expression_query and chain_kind == "RIGHT":
            raise SchemaValidationError("RIGHT join expressions are unsupported")
        if chain_kind == "INNER" and any(match.group(1) for match in edge_matches) and not (
            expression_query and len(edge_matches) == 1
        ):
            raise SchemaValidationError("explicit INNER physical chain syntax is unsupported")
        tail_start = chain_start + chain_match.end()
        if edge_pattern.search(executable[tail_start:]) is not None:
            raise SchemaValidationError("physical join chain must contain two or three edges")
        before = executable[:chain_start]
        before_mentions = self._schema_table_mentions(before, schema)
        if re.search(r"\b(?:full|outer|natural|cross|semi|anti|lateral)\b", executable, re.IGNORECASE):
            raise SchemaValidationError("only INNER physical join chains are supported")
        base_alias_match = re.search(
            r"\bfrom\s+([A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)?)\s+"
            r"as\s+([A-Za-z_][A-Za-z0-9_$]*)\b",
            before,
            re.IGNORECASE,
        )
        base_alias = base_alias_match.group(2) if base_alias_match is not None else None
        base_alias_table = base_alias_match.group(1) if base_alias_match is not None else None
        before_without_base_alias = (
            before[:base_alias_match.start()] + before[base_alias_match.end():]
            if base_alias_match is not None
            else before
        )
        projection_alias_text = re.sub(
            r"\b([A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)?)\s+as\s+[A-Za-z_][A-Za-z0-9_$]*\b",
            r"\1",
            before_without_base_alias,
            flags=re.IGNORECASE,
        )
        if not aggregate_expressions and re.search(
            r"\bas\s+[A-Za-z_][A-Za-z0-9_$]*\b", projection_alias_text, re.IGNORECASE,
        ):
            raise SchemaValidationError("physical chain column aliases are unsupported")
        if re.search(r"\b(?:where|whose|group(?:ed)?\s+by|order(?:ed)?\s+by)\b[^\n]*\bas\s+[A-Za-z_][A-Za-z0-9_$]*\b", executable[tail_start:], re.IGNORECASE):
            raise SchemaValidationError("column aliases are only allowed in projection")
        names = [
            match.group(2) for match in edge_matches
        ]
        edge_aliases = [
            match.group(3) for match in edge_matches
        ]
        alias_projection_mentions = False
        if not before_mentions:
            alias_mentions = {
                match.group(1).casefold()
                for match in re.finditer(
                    r"\b([A-Za-z_][A-Za-z0-9_$]*)\.[A-Za-z_][A-Za-z0-9_$]*\b",
                    before,
                )
            }
            alias_tables = [
                schema.table_candidates(name)
                for name, alias in zip(names, edge_aliases, strict=True)
                if isinstance(alias, str) and alias.casefold() in alias_mentions
            ]
            before_mentions = [candidates[0] for candidates in alias_tables if len(candidates) == 1]
            alias_projection_mentions = bool(before_mentions)
            if not before_mentions:
                raise SchemaValidationError("physical join chain has no base")
        chain_name_keys = {name.casefold() for name in names}
        explicit_from = re.search(
            r"\bfrom\s+([A-Za-z_][A-Za-z0-9_$.]*)", before, re.IGNORECASE,
        ) if aggregate_expressions else None
        from_candidates = schema.table_candidates(explicit_from[1]) if explicit_from else ()
        if explicit_from and (len(from_candidates) != 1 or from_candidates[0].key in chain_name_keys):
            raise SchemaValidationError("physical chain FROM table is invalid")
        if len(before_mentions) > 1:
            wildcard_base_syntax = re.search(
                r"\b(?:show|select)\s+(?:(?:distinct|unique)\s+)?(?:all(?:\s+columns)?|\*)\s+"
                r"[A-Za-z_][A-Za-z0-9_$]*\b",
                before,
                re.IGNORECASE,
            ) is not None
            for mention in before_mentions:
                if mention.key in chain_name_keys:
                    continue
                if wildcard_base_syntax or from_candidates and mention.key == from_candidates[0].key:
                    continue
                if re.search(rf"\b{re.escape(mention.name)}\.", before, re.IGNORECASE) is None:
                    raise SchemaValidationError("physical chain base mentions are not qualified")
        explicit_bases = [] if alias_projection_mentions else [mention for mention in before_mentions if mention.key not in chain_name_keys]
        if len(explicit_bases) > 1:
            raise SchemaValidationError("physical chain base is ambiguous")
        if explicit_bases:
            base = explicit_bases[0]
        elif chain_kind == "INNER":
            predecessors = [
                candidate
                for candidate in schema.tables
                if candidate.key not in chain_name_keys
                and len(schema.relationship_candidates(candidate.name, names[0])) == 1
            ]
            if alias_projection_mentions:
                predecessors = [candidate for candidate in predecessors if candidate.key != before_mentions[0].key]
                predecessors = [
                    candidate for candidate in predecessors
                    if any(
                        edge.from_table.casefold() == candidate.key
                        and edge.to_table.casefold() == names[0].casefold()
                        for edge in schema.relationships
                    )
                ]
            if len(predecessors) != 1:
                raise SchemaValidationError("physical chain base is ambiguous")
            base = predecessors[0]
        elif expression_query:
            predecessors = [
                candidate
                for candidate in schema.tables
                if candidate.key not in chain_name_keys
                and len(schema.relationship_candidates(candidate.name, names[0])) == 1
            ]
            if len(predecessors) != 1:
                raise SchemaValidationError("physical chain base is ambiguous")
            base = predecessors[0]
        else:
            raise SchemaValidationError("LEFT physical chain requires an explicit base table")
        names.insert(0, base.name)
        if base_alias_table is not None and base_alias_table.casefold() != base.name.casefold():
            raise SchemaValidationError("physical chain base alias does not match the base table")
        aliases: list[str | None] = [base_alias, *edge_aliases]
        used_aliases: set[str] = set()
        chain_table_keys = {name.casefold() for name in names}
        reserved_aliases = {
            "select", "from", "where", "group", "order", "having", "limit",
            "join", "left", "right", "inner", "outer", "on", "as", "and", "or",
            "not", "in", "between", "like", "is", "null", "true", "false",
        }
        for alias in aliases:
            if alias is None:
                continue
            alias_key = alias.casefold()
            if alias_key in reserved_aliases:
                raise SchemaValidationError("physical chain alias is a reserved keyword")
            if alias_key in used_aliases:
                raise SchemaValidationError("physical chain aliases must be unique")
            if alias_key in chain_table_keys:
                raise SchemaValidationError("physical chain alias collides with a table name")
            used_aliases.add(alias_key)
        match_start = chain_start
        match_end = tail_start
        if not 2 <= len(names) <= 4:
            raise SchemaValidationError("physical join chain must contain one to three edges")
        chain_name_keys = {name.casefold() for name in names}
        if any(mention.key not in chain_name_keys for mention in before_mentions):
            raise SchemaValidationError("physical chain projection references an extra table")
        tail = executable[match_end:]
        if re.search(r"\bjoined\s+on\b", tail, re.IGNORECASE) or re.match(
            r"\s*(?:on|using)\b", tail, re.IGNORECASE,
        ):
            raise SchemaValidationError("physical join chain is too long or mixed")
        tail_mentions = self._schema_table_mentions(tail, schema)
        chain_keys = set(names)
        if any(mention.key not in chain_keys for mention in before_mentions):
            raise SchemaValidationError("physical chain projection references an extra table")
        if any(mention.key not in chain_keys for mention in tail_mentions):
            raise SchemaValidationError("physical chain tail mentions an extra table")
        if re.search(r"\b(?:left|right|full|outer|natural|cross|semi|anti|lateral)\s+join\b", executable, re.IGNORECASE):
            raise SchemaValidationError("unsupported physical join kind")
        if table_hint:
            candidates = schema.table_candidates(table_hint)
            if len(candidates) != 1 or candidates[0].key != names[0].casefold():
                raise SchemaValidationError("table hint conflicts with physical chain base")
        tables: list[SchemaTableContext] = []
        for name in names:
            candidates = schema.table_candidates(name)
            if len(candidates) != 1:
                raise SchemaValidationError("physical chain table is not unique")
            table = candidates[0]
            if table.key in {item.key for item in tables}:
                raise SchemaValidationError("physical chain repeats a table")
            tables.append(table)

        qualifiers = {
            name.casefold(): (alias or name)
            for name, alias in zip(names, aliases, strict=True)
        }

        def qualified_name(table: SchemaTableContext) -> str:
            return qualifiers.get(table.key, table.name)

        def orient(edge, left, right):
            if edge.from_table.casefold() == left.key:
                pairs = edge.column_pairs
            else:
                pairs = tuple((to_col, from_col) for from_col, to_col in edge.column_pairs)
            if len(left.primary_key) > 1 and not {p[0].casefold() for p in pairs}.issuperset(c.casefold() for c in left.primary_key):
                raise SchemaValidationError("physical chain relationship misses composite source identity")
            if len(right.primary_key) > 1 and not {p[1].casefold() for p in pairs}.issuperset(c.casefold() for c in right.primary_key):
                raise SchemaValidationError("physical chain relationship misses composite target identity")
            return " AND ".join(
                f"{qualified_name(left)}.{a} = {qualified_name(right)}.{b}"
                for a, b in pairs
            )

        joins: list[dict] = []
        from itertools import pairwise

        normalized_tables = list(reversed(tables)) if chain_kind == "RIGHT" else tables
        normalized_aliases = (
            list(reversed(aliases)) if chain_kind == "RIGHT" else aliases
        )
        normalized_join_kind = "LEFT" if chain_kind == "RIGHT" else chain_kind
        for index, (left, right) in enumerate(pairwise(normalized_tables), start=1):
            edges = schema.relationship_candidates(left.name, right.name)
            if len(edges) != 1:
                raise SchemaValidationError("physical chain relationship is missing or ambiguous")
            join = {
                "type": normalized_join_kind,
                "table": right.name,
                "subject": normalized_tables[0].name,
                "condition": orient(edges[0], left, right),
                "relational": False,
                "join_spec": JoinSpec(kind=normalized_join_kind, matched_text="joined with"),
            }
            if normalized_aliases[index] is not None:
                join["alias"] = normalized_aliases[index]
            if normalized_join_kind == "LEFT" and chain_kind != "RIGHT":
                join["on_conditions"] = []
            joins.append(join)
        if joins and normalized_aliases[0] is not None:
            joins[0]["subject_alias"] = normalized_aliases[0]
        return normalized_tables[0], joins, (match_start, match_end)

    def _schema_resolve_path_whose(
        self,
        parsed: _SchemaWhoseParsed,
        subject: SchemaTableContext,
        path_steps: tuple[_nl2sql_ir.PathStep, ...],
        schema: SchemaContext,
    ) -> tuple[str | None, _nl2sql_ir.PathCondition | None]:
        """Resolve one whose predicate against the validated path tables."""
        path_tables = [subject]
        path_tables.extend(
            schema.table_candidates(step.to_table)[0]
            for step in path_steps
            if len(schema.table_candidates(step.to_table)) == 1
        )
        if len(path_tables) != len(path_steps) + 1:
            raise SchemaValidationError("path table is not unique")

        parts = parsed.raw_column.split(".")
        column_name = parts[-1]
        if len(parts) > 1:
            owners = schema.table_candidates(".".join(parts[:-1]))
            if len(owners) != 1:
                raise SchemaValidationError("whose column table is not unique")
            owner = owners[0]
            if owner.key not in {table.key for table in path_tables}:
                raise SchemaValidationError("whose column table is outside the path")
        else:
            owner_candidates = [
                table for table in path_tables
                if schema.canonical_column(table, column_name) is not None
            ]
            if len(owner_candidates) != 1:
                raise SchemaValidationError("whose column owner is ambiguous or unknown")
            owner = owner_candidates[0]

        canonical = schema.canonical_column(owner, column_name)
        if canonical is None:
            raise SchemaValidationError("whose column is outside the path schema")
        predicate = f"{owner.name}.{canonical} {parsed.operator} {parsed.literal}"
        if owner.key == subject.key:
            return predicate, None
        return None, _nl2sql_ir.PathCondition(
            table=owner.name,
            column=canonical,
            operator=parsed.operator,
            literal=parsed.literal,
        )

    def _schema_resolve_multihop_unique_path(
        self,
        text: str,
        table_hint: str | None,
        schema: SchemaContext,
        *,
        include_zero: bool = False,
        whose_span: tuple[int, int] | None = None,
        whose_spans: tuple[tuple[int, int], ...] = (),
    ) -> tuple[SchemaTableContext, tuple[_nl2sql_ir.PathStep, ...], tuple[int, int]] | None:
        """Resolve one bounded two-hop path for a subject-grouped unique count."""
        if not self._schema_unique_count_spans(text, ("count", None)):
            return None
        executable = mask_nl2sql_non_executable(text)
        group_match = re.search(
            r"\b(?:per|each)\s+([A-Za-z_][A-Za-z0-9_$]*)\b",
            executable,
            re.IGNORECASE,
        )
        if group_match is None:
            group_match = re.search(
                r"(?:每个|各个|每位)\s*([\u4e00-\u9fff]{1,8}?)"
                r"(?=的|数量|数|$)",
                executable,
            )
        if group_match is None:
            return None
        label = group_match.group(1)
        if table_hint:
            subject_candidates = schema.table_candidates(table_hint)
        else:
            subject_candidates = schema.table_candidates(label)
            if not subject_candidates:
                mapped = {
                    pattern: table
                    for pattern, table in self.TABLE_PATTERNS.items()
                    if pattern.casefold() == label.casefold()
                }
                subject_candidates = tuple(
                    candidate
                    for table_name in mapped.values()
                    for candidate in schema.table_candidates(table_name)
                )
                if not subject_candidates:
                    return None
        if len(subject_candidates) != 1:
            raise SchemaValidationError("multi-hop group subject is not unique")
        subject = subject_candidates[0]
        if not subject.primary_key:
            raise SchemaValidationError("multi-hop group subject has no primary key")

        masked_group = self._schema_mask_span(executable, group_match.span())
        if whose_span is not None:
            masked_group = self._schema_mask_span(masked_group, whose_span)
        for span in whose_spans:
            masked_group = self._schema_mask_span(masked_group, span)
        mentions = self._schema_table_mentions(masked_group, schema)
        target_candidates = tuple(table for table in mentions if table.key != subject.key)
        if len(target_candidates) != 1:
            raise SchemaValidationError("multi-hop target table is not unique")
        target = target_candidates[0]
        if not target.primary_key:
            raise SchemaValidationError("multi-hop target has no primary key")

        def complete_edge(edge, left: SchemaTableContext, right: SchemaTableContext) -> bool:
            if left.key == edge.from_table.casefold():
                pairs = edge.column_pairs
            else:
                pairs = tuple((to_column, from_column) for from_column, to_column in edge.column_pairs)
            if len(left.primary_key) > 1 and not {
                pair[0].casefold() for pair in pairs
            }.issuperset(column.casefold() for column in left.primary_key):
                return False
            return not (
                len(right.primary_key) > 1
                and not {
                    pair[1].casefold() for pair in pairs
                }.issuperset(column.casefold() for column in right.primary_key)
            )

        def oriented_step(edge, left: SchemaTableContext, right: SchemaTableContext):
            if edge.from_table.casefold() == left.key:
                pairs = edge.column_pairs
            else:
                pairs = tuple((to_column, from_column) for from_column, to_column in edge.column_pairs)
            return _nl2sql_ir.PathStep(left.name, right.name, tuple(pairs))

        direct = schema.relationship_candidates(subject.name, target.name)
        if len(direct) > 1:
            raise SchemaValidationError("direct multi-hop target relationship is ambiguous")
        if direct:
            if len(subject.primary_key) == 1 and not include_zero:
                return None
            if not complete_edge(direct[0], subject, target):
                raise SchemaValidationError("direct relationship does not cover composite identity")
            return subject, (oriented_step(direct[0], subject, target),), group_match.span()

        adjacency: dict[str, list[tuple[SchemaRelationshipContext, str]]] = {}
        for edge in schema.relationships:
            left = edge.from_table.casefold()
            right = edge.to_table.casefold()
            adjacency.setdefault(left, []).append((edge, right))
            adjacency.setdefault(right, []).append((edge, left))
        queue: deque[tuple[SchemaTableContext, list[_nl2sql_ir.PathStep]]] = deque([(subject, [])])
        paths: list[list[_nl2sql_ir.PathStep]] = []
        shortest_length: int | None = None
        expansions = 0
        while queue:
            current, path = queue.popleft()
            if shortest_length is not None and len(path) >= shortest_length:
                continue
            if len(path) >= 3:
                continue
            for edge, next_name in adjacency.get(current.key, ()):
                candidates = schema.table_candidates(next_name)
                if len(candidates) != 1:
                    continue
                next_table = candidates[0]
                if next_table.key == subject.key or any(
                    step.to_table.casefold() == next_table.key for step in path
                ):
                    continue
                expansions += 1
                if expansions > 4096:
                    raise SchemaValidationError("multi-hop path search budget exceeded")
                if not complete_edge(edge, current, next_table):
                    continue
                next_path = [*path, oriented_step(edge, current, next_table)]
                if next_table.key == target.key:
                    paths.append(next_path)
                    shortest_length = len(next_path) if shortest_length is None else shortest_length
                else:
                    if shortest_length is None or len(next_path) < shortest_length:
                        queue.append((next_table, next_path))
        if not paths:
            raise SchemaValidationError("multi-hop target path is missing")
        shortest_length = min(len(path) for path in paths)
        shortest = [path for path in paths if len(path) == shortest_length]
        if shortest_length not in {2, 3} or len(shortest) != 1:
            raise SchemaValidationError("multi-hop target path is ambiguous or unsupported")
        return subject, tuple(shortest[0]), group_match.span()

    def _schema_finalize(
        self, result: NL2SQLResult, schema: SchemaContext
    ) -> NL2SQLResult:
        if not result.success or not result.sql:
            result.schema_used = False
            return result
        try:
            statement = parse_single_sql(result.sql, result.dialect)
            validate_schema_references(
                statement,
                schema,
                reject_ambiguous_unqualified=True,
            )
        except (SchemaValidationError, sqlglot.errors.SqlglotError, ValueError):
            return self._schema_failure(
                result.input_text,
                result.dialect,
                "Generated SQL could not be validated against the provided schema.",
            )
        result.schema_used = True
        return result

    def _generate_with_schema(
        self,
        text: str,
        text_lower: str,
        dialect: str,
        table_hint: str | None,
        column_hints: list[str] | None,
        analysis: dict,
        schema: SchemaContext,
        *,
        projection_spans: tuple[tuple[int, int], ...] | None = None,
        predicate_expression_requested: bool = False,
        aggregate_clauses: AggregateExpressionClauses | None = None,
        raw_exists_requested: bool = False,
        raw_subquery_requested: bool = False,
        raw_in_requested: bool = False,
        raw_scalar_requested: bool = False,
    ) -> NL2SQLResult:
        """Generate through the enhanced path with strict schema resolution."""
        try:
            aggregate_bound: BoundAggregateQuery | None = None
            executable_text = mask_nl2sql_non_executable(text)
            zero_count_intent = self._schema_has_zero_count_intent(text)
            unique_whose_scope = bool(self._schema_unique_count_spans(text, ("count", None)))
            physical_chain_requested = re.search(
                r"\b(?:(?:left|right|inner)\s+)?joined\s+with\b",
                executable_text,
                re.IGNORECASE,
            ) is not None
            raw_exists_spans: tuple[tuple[int, int], ...] = ()
            raw_in_spans: tuple[tuple[int, int], ...] = ()
            raw_scalar_spans: tuple[tuple[int, int], ...] = ()
            if raw_subquery_requested and not raw_exists_requested and not raw_in_requested and not raw_scalar_requested:
                raise SchemaValidationError("unsupported scalar subquery")
            if raw_exists_requested:
                if zero_count_intent or unique_whose_scope or (
                    self._has_relational_keyword(executable_text) and not raw_exists_requested
                ):
                    raise SchemaValidationError("EXISTS subqueries conflict with another query shape")
                raw_exists_spans = self._schema_raw_exists_spans(text)
            if raw_in_requested:
                raw_in_spans = self._schema_raw_in_spans(text)
            if raw_scalar_requested:
                raw_scalar_spans = self._schema_raw_scalar_spans(text)
            resolution_text = text
            for raw_span in reversed((*raw_exists_spans, *raw_in_spans, *raw_scalar_spans)):
                resolution_text = self._schema_mask_span(resolution_text, raw_span)
            if aggregate_clauses is not None:
                validate_expression_source(text)
                if (
                    column_hints
                    or zero_count_intent
                    or unique_whose_scope
                    or re.search(
                        r"(?<![\w$.])(?:exists|union|intersect|except|having|over|using|"
                        r"who\s+(?:have|has)|without)(?![\w$.])",
                        executable_text, re.IGNORECASE,
                    )
                ):
                    raise SchemaValidationError("aggregate and clause expressions conflict with another query shape")
                projection_spans = None
            if (raw_exists_requested or raw_in_requested or raw_scalar_requested) and re.search(
                r"\b(?:right|full|outer)\s+joined\b|\bjoined\s+on\b", executable_text, re.IGNORECASE,
            ):
                raise SchemaValidationError("EXISTS subqueries are unsupported for this join shape")
            if projection_spans is not None and predicate_expression_requested:
                projection_spans = None
            if predicate_expression_requested:
                validate_expression_source(text)
            if projection_spans is not None:
                validate_expression_source(text)
                if (
                    column_hints
                    or zero_count_intent
                    or unique_whose_scope
                    or re.search(
                        r"(?<![\w$.])(?:exists|union|intersect|except|having|over|using)(?![\w$.])",
                        executable_text,
                        re.IGNORECASE,
                    )
                ):
                    raise SchemaValidationError("projection expressions conflict with another query shape")
            if predicate_expression_requested and (
                zero_count_intent or unique_whose_scope
            ):
                raise SchemaValidationError("predicate expressions conflict with another query shape")
            if unique_whose_scope or physical_chain_requested:
                parsed_whose_list = self._schema_parse_whose_list(text)
            else:
                parsed_whose = self._schema_parse_whose(text)
                parsed_whose_list = [parsed_whose] if parsed_whose is not None else []
            whose_spans = tuple(item.span for item in parsed_whose_list)
            joined_on_resolution = self._schema_resolve_joined_on(
                resolution_text, table_hint, schema
            )
            physical_chain_resolution = None
            if joined_on_resolution is not None and (
                aggregate_clauses is not None
                or any(join.get("alias") or join.get("subject_alias") for join in joined_on_resolution[1])
            ):
                # Reuse the alias-aware chain ownership path instead of the
                # canonical direct joined-on resolver.
                for join in joined_on_resolution[1]:
                    if join.get("type") == "LEFT":
                        join.setdefault("on_conditions", [])
                physical_chain_resolution = joined_on_resolution
                joined_on_resolution = None
            if joined_on_resolution is None and physical_chain_resolution is None:
                physical_chain_resolution = self._schema_resolve_physical_join_chain(
                    resolution_text, table_hint, schema, projection_expressions=projection_spans is not None,
                    aggregate_expressions=aggregate_clauses is not None,
                    subquery_expressions=raw_exists_requested or raw_in_requested or raw_scalar_requested,
                )
            if aggregate_clauses is not None and (
                physical_chain_resolution is None
                or any(join["type"] not in {"INNER", "LEFT"} for join in physical_chain_resolution[1])
                or re.search(r"\bright\s+joined\b", executable_text, re.IGNORECASE)
            ):
                raise SchemaValidationError("aggregate and clause expressions require INNER or LEFT physical joins")
            if predicate_expression_requested and physical_chain_resolution is None:
                physical_chain_resolution = self._schema_resolve_physical_join_chain(
                    resolution_text, table_hint, schema, projection_expressions=True,
                    subquery_expressions=raw_exists_requested or raw_in_requested or raw_scalar_requested,
                )
            if projection_spans is not None and physical_chain_resolution is None:
                raise SchemaValidationError("projection expressions require a schema-aware physical join")
            if predicate_expression_requested and physical_chain_resolution is None and joined_on_resolution is None:
                raise SchemaValidationError("predicate expressions require schema-aware joins")
            if physical_chain_resolution is not None and re.search(
                r"\bcount\s*\(\s*distinct\b|\b(?:count\s+distinct|count\s+unique)\b",
                executable_text,
                re.IGNORECASE,
            ):
                raise SchemaValidationError("physical chain cannot combine with distinct count")
            joined_with_resolution = None
            if joined_on_resolution is None and physical_chain_resolution is None:
                joined_with_resolution = self._schema_resolve_joined_with(
                    resolution_text, table_hint, schema
                )
            if physical_chain_resolution is None and re.search(
                r"\b[A-Za-z_][A-Za-z0-9_$]*\.[A-Za-z_][A-Za-z0-9_$]*\s+"
                r"as\s+[A-Za-z_][A-Za-z0-9_$]*\b",
                executable_text,
                re.IGNORECASE,
            ):
                raise SchemaValidationError(
                    "projection column aliases require physical-chain ownership"
                )
            multihop_unique_resolution = None
            if (
                joined_on_resolution is None
                and physical_chain_resolution is None
                and joined_with_resolution is None
            ):
                multihop_unique_resolution = self._schema_resolve_multihop_unique_path(
                    text,
                    table_hint,
                    schema,
                    include_zero=zero_count_intent,
                    whose_spans=whose_spans,
                )
            if unique_whose_scope and len(parsed_whose_list) > (
                4 if multihop_unique_resolution is not None
                and len(multihop_unique_resolution[1]) == 3
                else 3
            ):
                raise SchemaValidationError("too many whose predicates for this shape")
            association_count_plan = None
            if not unique_whose_scope:
                association_count_plan = self._schema_resolve_association_count(
                    text, table_hint, schema, parsed_whose_list,
                )
            label_resolution = None
            if (
                joined_on_resolution is None
                and physical_chain_resolution is None
                and joined_with_resolution is None
                and multihop_unique_resolution is None
                and association_count_plan is None
            ):
                label_resolution = self._schema_resolve_english_group_label(executable_text, schema)
                if label_resolution is None:
                    label_resolution = self._schema_resolve_chinese_group_label(executable_text, schema)
            ignored_label_spans = (label_resolution[2],) if label_resolution else ()
            unknown_tables = self._schema_unknown_table_patterns(
                text, schema, ignored_spans=ignored_label_spans
            )
            if unknown_tables:
                return self._schema_failure(
                    text,
                    dialect,
                    "The request references tables outside the provided schema.",
                )
            if association_count_plan is not None:
                if (
                    zero_count_intent
                    or (self._has_relational_keyword(executable_text) and not raw_exists_requested)
                    or re.search(r"\b(?:joined\s+with|joined\s+on)\b", executable_text, re.IGNORECASE)
                    or self._check_distinct(executable_text)
                ):
                    raise SchemaValidationError("association count conflicts with another query shape")
                limit = self._extract_limit(executable_text)
                sql, explanation, confidence, evidence = self._build_sql_enhanced(
                    "SELECT",
                    association_count_plan.subject_table,
                    ["*"],
                    [],
                    [],
                    [],
                    None,
                    limit,
                    [],
                    False,
                    dialect,
                    association_count_plan=association_count_plan,
                )
                result = self._apply_confidence_policy(NL2SQLResult(
                    success=sql is not None,
                    input_text=text,
                    sql=sql,
                    dialect=dialect,
                    explanation=explanation,
                    confidence=confidence,
                    evidence=evidence,
                    suggestions=(self._generate_suggestions(text, sql, dialect) if sql is not None else []),
                    parsed_elements=analysis,
                ))
                finalized = self._schema_finalize(result, schema)
                return finalized
            joined_on_span = None
            joined_with_span = None
            chain_span = None
            chain_executable_text = None
            if physical_chain_resolution is not None:
                table_context, joins, chain_span = physical_chain_resolution
                metric_text = self._schema_mask_span(text_lower, chain_span)
                chain_executable_text = self._schema_mask_span(
                    mask_nl2sql_non_executable(text_lower), chain_span
                )
            elif joined_on_resolution is not None:
                table_context, joins, joined_on_span = joined_on_resolution
                metric_text = self._schema_mask_span(text_lower, joined_on_span)
            elif joined_with_resolution is not None:
                table_context, joins, joined_with_span = joined_with_resolution
                metric_text = self._schema_mask_span(text_lower, joined_with_span)
            elif multihop_unique_resolution is not None:
                table_context, path_steps, group_span = multihop_unique_resolution
                joins = []
                metric_text = self._schema_mask_span(text_lower, group_span)
            elif label_resolution is not None:
                table_context = label_resolution[0]
                label_group_column = label_resolution[1]
                joins = []
                start, end = label_resolution[2]
                metric_text = text_lower[:start] + " " * (end - start) + text_lower[end:]
            else:
                table_context, joins = self._schema_resolve_joins(
                    resolution_text, table_hint, schema, whose_spans=whose_spans,
                )
                metric_text = text_lower
            if raw_exists_requested or raw_in_requested or raw_scalar_requested:
                self._schema_resolve_raw_exists_conditions(text, table_context, schema, joins)
                if raw_exists_requested and joins and "on_conditions" in joins[0]:
                    chain_tables = self._schema_chain_tables(table_context, joins, schema)
                    correlated = self._schema_raw_exists_outer_owners(text, table_context, schema, joins)
                    if len(correlated) == 0:
                        raise SchemaValidationError("unowned EXISTS is unsupported in LEFT physical chains")
                    if len(correlated) > 1:
                        raise SchemaValidationError("correlated EXISTS crosses LEFT owners")
            if raw_exists_spans or raw_in_spans or raw_scalar_spans:
                metric_text = self._schema_mask_spans(
                    metric_text, (*raw_exists_spans, *raw_in_spans, *raw_scalar_spans),
                )
            whose_conditions: list[str] = []
            path_conditions: list[_nl2sql_ir.PathCondition] = []
            seen_predicates: set[tuple[str, str, str, object]] = set()
            for item in parsed_whose_list:
                if multihop_unique_resolution is not None:
                    subject, path_steps, _ = multihop_unique_resolution
                    subject_condition, path_condition = self._schema_resolve_path_whose(
                        item, subject, path_steps, schema,
                    )
                    if path_condition is not None:
                        owner = path_condition.table.casefold()
                        column = path_condition.column.casefold()
                        path_conditions.append(path_condition)
                    else:
                        if subject_condition is None:
                            raise SchemaValidationError("whose predicate has no resolved owner")
                        owner = subject.key
                        column = subject_condition[:-len(f" {item.operator} {item.literal}")].casefold()
                        whose_conditions.append(subject_condition)
                else:
                    if physical_chain_resolution is not None:
                        owner_context, canonical = self._schema_chain_resolve_column(
                            item.raw_column.split("."),
                            self._schema_chain_tables(table_context, joins, schema),
                            schema,
                        )
                        condition = f"{owner_context.name}.{canonical} {item.operator} {item.literal}"
                    else:
                        condition = self._schema_resolve_selected_whose(item, table_context, schema)
                    owner = table_context.key
                    column = condition[:-len(f" {item.operator} {item.literal}")].casefold()
                    whose_conditions.append(condition)
                if unique_whose_scope:
                    key = (owner, column, item.operator, self._schema_whose_literal_key(item.literal))
                    if key in seen_predicates:
                        raise SchemaValidationError("duplicate canonical whose predicate")
                    seen_predicates.add(key)
            if unique_whose_scope and len(parsed_whose_list) > (
                4 if multihop_unique_resolution is not None
                and len(multihop_unique_resolution[1]) == 3
                else 3
            ):
                raise SchemaValidationError("too many whose predicates for this shape")
            condition_text = text_lower
            condition_original = text
            if aggregate_bound is not None:
                pass
            elif projection_spans is not None:
                condition_text = self._schema_mask_spans(condition_text, projection_spans)
                condition_original = self._schema_mask_spans(condition_original, projection_spans)
            if joined_on_span is not None:
                condition_text = self._schema_mask_span(condition_text, joined_on_span)
                condition_original = self._schema_mask_span(condition_original, joined_on_span)
            elif joined_with_span is not None:
                condition_text = self._schema_mask_span(condition_text, joined_with_span)
                condition_original = self._schema_mask_span(condition_original, joined_with_span)
            elif chain_span is not None:
                condition_text = self._schema_mask_span(condition_text, chain_span)
                condition_original = self._schema_mask_span(condition_original, chain_span)
            metric_text = self._schema_mask_spans(metric_text, whose_spans)
            whose_boolean_tail = bool(
                parsed_whose_list
                and any(
                    re.search(r"\bor\b", mask_nl2sql_non_executable(text)[item.span[1]:], re.IGNORECASE)
                    for item in parsed_whose_list
                )
            )
            if not whose_boolean_tail:
                condition_text = self._schema_mask_spans(condition_text, whose_spans)
                condition_original = self._schema_mask_spans(condition_original, whose_spans)
            count_metric = self._schema_resolve_count_metric(
                text_lower, table_context, schema
            )
            if raw_scalar_requested:
                count_metric = None
            if multihop_unique_resolution is not None and count_metric is None:
                count_metric = ("count", None)
            unique_count_spans = self._schema_unique_count_spans(
                text_lower, count_metric
            )
            unique_count_intent = bool(unique_count_spans)
            if unique_count_intent:
                executable_conditions = mask_nl2sql_non_executable(condition_original)
                if multihop_unique_resolution is not None and re.search(
                    r"(?<![\w$.])where(?![\w$.])", executable_conditions, re.IGNORECASE,
                ):
                    raise SchemaValidationError("path unique count only supports whose predicates")
                clause_match = re.search(
                    r"\b(?:order(?:ed)?\s+by|sort(?:ed)?\s+by|top\s+\d+|limit\s+\d+|first\s+\d+|only\s+\d+)\b|前\s*\d+|\b\d+\s*(?:条|个|行|rows?)\b",
                    executable_conditions,
                    re.IGNORECASE,
                )
                if clause_match is not None:
                    start = clause_match.start()
                    condition_text = condition_text[:start] + " " * (len(condition_text) - start)
                    condition_original = condition_original[:start] + " " * (len(condition_original) - start)
            if zero_count_intent and (
                not unique_count_intent or multihop_unique_resolution is None
            ):
                raise SchemaValidationError(
                    "zero-count requests require a unique-count path and group label"
                )
            if aggregate_clauses is not None:
                chain_tables = self._schema_chain_tables(table_context, joins, schema)

                def resolve_aggregate_column(column: ColumnRef) -> tuple[str, str]:
                    owner, canonical = self._schema_chain_resolve_column(
                        column.name.split("."), chain_tables, schema,
                    )
                    return f"{owner.name}.{canonical}", owner.name

                def expand_aggregate_wildcards(
                    spans: tuple[tuple[int, int], ...],
                ) -> list[str]:
                    selected = {item.key for item in chain_tables}
                    if not spans:
                        raise SchemaValidationError("aggregate wildcard has no source")
                    return self._schema_expand_chain_wildcards(chain_tables, selected)

                aggregate_bound = resolve_aggregate_expression_clauses(
                    text,
                    executable_text,
                    aggregate_clauses,
                    resolve_aggregate_column,
                    expand_aggregate_wildcards,
                    left_join=bool(joins and joins[0].get("type") == "LEFT"),
                    distinct=self._check_distinct(executable_text),
                    table_qualifiers={item.name.casefold() for item in chain_tables},
                )
                columns = aggregate_bound.columns
            if aggregate_bound is not None:
                pass
            elif projection_spans is not None:
                columns = self._schema_resolve_projection_expressions(
                    text, executable_text, projection_spans, table_context, schema, joins,
                )
            elif physical_chain_resolution is not None:
                projection_metric_text = metric_text
                where_in_metric = re.search(r"\b(?:where|whose)\b", projection_metric_text, re.IGNORECASE)
                if where_in_metric is not None:
                    projection_metric_text = self._schema_mask_span(
                        projection_metric_text,
                        (where_in_metric.start(), len(projection_metric_text)),
                    )
                columns = self._schema_resolve_chain_columns(
                    projection_metric_text, table_context, schema, joins, column_hints,
                )
            else:
                columns = self._schema_resolve_columns(
                    metric_text,
                    table_context,
                    column_hints,
                    schema,
                    suppress_quantity_token=count_metric is not None,
                )
            if raw_scalar_requested:
                scalar_columns = [
                    self._schema_validate_raw_scalar(
                        text, span, schema,
                    )
                    for span in raw_scalar_spans
                    if re.search(
                        r"\b(?:where|whose|group(?:ed)?\s+by|order(?:ed)?\s+by)\b",
                        executable_text[:span[0]],
                        re.IGNORECASE,
                    ) is None
                ]
                columns = [column for column in columns if column != "*"]
                columns.extend(scalar_columns)
            if physical_chain_resolution is not None:
                conditions = self._schema_resolve_chain_where_conditions(
                    condition_text, condition_original, table_context, schema, joins,
                )
            else:
                if label_resolution is not None:
                    condition_text = self._schema_mask_condition_suffix(condition_text)
                    condition_original = self._schema_mask_condition_suffix(condition_original)
                condition_executable = mask_nl2sql_non_executable(condition_text)
                has_not_predicate_syntax = re.search(
                    r"(?<!\bis\s)\bnot\s*(?:\(\s*)?[A-Za-z_][A-Za-z0-9_$.]*\s*"
                    r"(?:=|!=|<>|>=|<=|>|<|\bin\b|\blike\b|\bbetween\b|\bis\b)",
                    condition_executable,
                    re.IGNORECASE,
                ) or re.search(
                    r"\b[A-Za-z_][A-Za-z0-9_$.]*\s+not\s+(?:between|like|in)\b",
                    condition_executable,
                    re.IGNORECASE,
                )
                if raw_exists_requested or raw_in_requested or (
                    not joins
                    and re.search(r"\b(?:where|whose)\b", condition_text, re.IGNORECASE)
                    and has_not_predicate_syntax is not None
                ):
                    conditions = self._schema_resolve_chain_where_conditions(
                        condition_text,
                        condition_original,
                        table_context,
                        schema,
                        [],
                    )
                else:
                    conditions = self._schema_resolve_conditions(
                        condition_text,
                        self._extract_conditions_enhanced(condition_text, condition_original),
                        table_context,
                        schema,
                    )
            ordinary_conditions = list(conditions)
            subject_conditions: list[str] = []
            if whose_conditions and any(join.get("relational") for join in joins):
                subject_conditions = [
                    f"{table_context.name}.{condition}" for condition in whose_conditions
                ]
            elif whose_conditions:
                conditions = [*conditions, *whose_conditions]
            if physical_chain_resolution is not None:
                if parsed_whose_list and not ordinary_conditions:
                    pass
                for item in parsed_whose_list if not whose_boolean_tail else []:
                    whose_owner, whose_column = self._schema_chain_resolve_column(
                        item.raw_column.split("."),
                        self._schema_chain_tables(table_context, joins, schema),
                        schema,
                    )
                    item_condition = f"{whose_owner.name}.{whose_column} {item.operator} {item.literal}"
                    if item_condition not in conditions:
                        conditions.append(item_condition)
                conditions = [
                    condition
                    for condition in conditions
                ]
                if joins and "on_conditions" in joins[0]:
                    if raw_exists_requested:
                        owner_set = self._schema_raw_exists_outer_owners(
                            text, table_context, schema, joins,
                        )
                        if not owner_set or len(owner_set) > 1:
                            raise SchemaValidationError("correlated EXISTS owner is unresolved or crosses LEFT owners")
                        owner_name = next(iter(owner_set))
                        owner_join = next(
                            (
                                join for join in joins
                                if (
                                    isinstance(join.get("alias"), str)
                                    and join["alias"].casefold() == owner_name.casefold()
                                ) or join.get("table", "").casefold() == owner_name.casefold()
                            ),
                            None,
                        )
                        if owner_join is not None:
                            owner_join.setdefault("on_conditions", []).extend(
                                condition for condition in conditions if "EXISTS" in condition.upper()
                            )
                            conditions = [
                                condition for condition in conditions
                                if "EXISTS" not in condition.upper()
                            ]
                    chain_tables = self._schema_chain_tables(table_context, joins, schema)
                    table_by_key = {item.key: item for item in chain_tables}
                    joins_by_key = {}
                    for join in joins:
                        joins_by_key[join["table"].casefold()] = join
                        alias = join.get("alias")
                        if isinstance(alias, str) and alias:
                            joins_by_key[alias.casefold()] = join
                    base_conditions: list[str] = []
                    for condition in conditions:
                        executable_condition = mask_nl2sql_non_executable(condition)
                        if raw_in_requested and re.search(
                            r"\b(?:NOT\s+)?IN\s*\(\s*SELECT\b", executable_condition, re.IGNORECASE,
                        ):
                            _, in_owners = self._schema_validate_raw_in(
                                condition, (0, len(condition)), chain_tables, schema,
                            )
                            condition_owners = {owner.casefold() for owner in in_owners}
                        else:
                            condition_owners = {
                                owner.casefold()
                                for owner in re.findall(
                                    r"\b([A-Za-z_][A-Za-z0-9_$]*)\.[A-Za-z_][A-Za-z0-9_$]*\b",
                                    executable_condition,
                                )
                            }
                        if not condition_owners:
                            if raw_in_requested:
                                raise SchemaValidationError("IN outer expression owner is unresolved")
                            raise SchemaValidationError(
                                "LEFT physical chain condition owner is unresolved"
                            )
                        if len(condition_owners) != 1:
                            if raw_in_requested:
                                raise SchemaValidationError("IN outer expression crosses owners")
                            if predicate_expression_requested and re.search(
                                r"[+*/%]|\b(?:LOWER|UPPER|ABS|ROUND)\s*\(",
                                executable_condition,
                                re.IGNORECASE,
                            ):
                                raise SchemaValidationError(
                                    "LEFT physical chain condition crosses owners"
                                )
                            base_conditions.append(condition)
                            continue
                        owner_table = table_by_key.get(next(iter(condition_owners)))
                        if owner_table is None:
                            raise SchemaValidationError(
                                "LEFT physical chain condition table is outside chain"
                            )
                        base_alias = joins[0].get("subject_alias") if joins else None
                        if owner_table.key == table_context.key or (
                            isinstance(base_alias, str)
                            and base_alias
                            and owner_table.key == base_alias.casefold()
                        ):
                            base_conditions.append(condition)
                            continue
                        owner_join = joins_by_key.get(owner_table.key)
                        if owner_join is None:
                            raise SchemaValidationError(
                                "LEFT physical chain condition join is unresolved"
                            )
                        owner_join["on_conditions"].append(condition)
                    conditions = base_conditions
            parsed = self._parse_text(text_lower, text)
            parsed.update(analysis)
            operation = self._detect_operation(text_lower)
            aggregations = self._schema_extract_aggregations(
                metric_text, table_context, schema, count_metric
            )
            if raw_scalar_requested:
                aggregations = []
            if aggregate_bound is not None:
                aggregations = aggregate_bound.aggregations
            if physical_chain_resolution is not None:
                if aggregate_bound is None:
                    aggregations = self._schema_resolve_chain_aggregations(
                        aggregations, metric_text, table_context, schema, joins
                    )
                if columns == ["*"] and not aggregations:
                    raise SchemaValidationError(
                        "multi-hop physical chains require explicit base-table projection"
                    )
                columns = [column for column in columns if column != "*"]
                if not columns:
                    columns = ["*"]
            group_source_text = chain_executable_text or text_lower
            group_source_for_group = group_source_text
            if not unique_count_intent and physical_chain_resolution is not None:
                group_clause_match = re.search(
                    r"\b(?:order(?:ed)?|sort(?:ed)?)\s+by\b|\blimit\b|\btop\s+\d+\b",
                    group_source_text,
                    re.IGNORECASE,
                )
                if group_clause_match is not None:
                    group_source_for_group = self._schema_mask_span(
                        group_source_text,
                        (group_clause_match.start(), len(group_source_text)),
                    )
            projection_columns = columns
            group_by = (
                aggregate_bound.group_by
                if aggregate_bound is not None
                else []
                if multihop_unique_resolution is not None
                else [label_group_column]
                if label_resolution is not None
                else self._schema_resolve_chain_group_by(
                    group_source_for_group, table_context, schema, joins, aggregations,
                )
                if physical_chain_resolution is not None
                else self._schema_resolve_group_by(
                    self._schema_mask_clause_tail(text_lower)
                    if unique_count_intent
                    else group_source_for_group,
                    table_context,
                    schema,
                    aggregations,
                )
            )
            if physical_chain_resolution is not None and aggregate_bound is None:
                group_match = re.search(r"\bgroup(?:ed)?\s+by\b(.+?)(?=\border(?:ed)?\s+by\b|\blimit\b|\btop\s+\d+\b|$)", group_source_text, re.IGNORECASE)
                group_clause = group_match.group(1) if group_match else ""
                for column in group_by:
                    if "." not in column and any(
                        schema.canonical_column(schema.table_candidates(join["table"])[0], column) is not None
                        for join in joins
                    ) and not re.search(
                        rf"\b{re.escape(table_context.name)}\.{re.escape(column)}\b",
                        group_clause,
                        re.IGNORECASE,
                    ):
                        raise SchemaValidationError("physical chain group column is ambiguous")
                group_by = [column if "." in column else f"{table_context.name}.{column}" for column in group_by]
                projected_non_aggregate = [
                    column.split(" AS ", 1)[0].strip()
                    for column in projection_columns
                    if not re.search(r"\b(?:COUNT|SUM|AVG|MIN|MAX)\s*\(", column, re.IGNORECASE)
                ]
                if group_by and projection_columns != ["*"] and any(
                    column not in group_by for column in projected_non_aggregate
                ):
                    raise SchemaValidationError("physical chain projection must be grouped")
                if aggregations and not group_by and projection_columns != ["*"] and projected_non_aggregate:
                    raise SchemaValidationError(
                        "physical chain aggregate requires grouped projection"
                    )
            distinct = self._check_distinct(group_source_text)
            distinct_count_plan = None
            path_distinct_count_plan = None
            if unique_count_intent:
                if len(unique_count_spans) != 1:
                    raise SchemaValidationError(
                        "multiple unique count phrases are unsupported"
                    )
                consumed = text_lower
                for span in unique_count_spans:
                    consumed = self._schema_mask_span(consumed, span)
                if self._check_distinct(consumed):
                    raise SchemaValidationError(
                        "unique count cannot be combined with DISTINCT projection"
                    )
                if joins:
                    raise SchemaValidationError(
                        "unique count with relationships is unsupported"
                    )
                if multihop_unique_resolution is not None:
                    if ordinary_conditions:
                        raise SchemaValidationError(
                            "path unique count only supports whose predicates"
                        )
                    subject, path_steps, _ = multihop_unique_resolution
                    path_distinct_count_plan = _nl2sql_ir.PathDistinctCountPlan(
                        subject_table=subject.name,
                        path_steps=tuple(path_steps),
                        group_identity=tuple(subject.primary_key),
                        target_identity=tuple(
                            schema.table_candidates(path_steps[-1].to_table)[0].primary_key
                        ),
                        exclude_null_identity=True,
                        include_zero=zero_count_intent,
                        path_conditions=tuple(path_conditions),
                    )
                if len(table_context.primary_key) == 0:
                    raise SchemaValidationError(
                        "unique count requires a declared primary key"
                    )
                if any(
                    not aggregation.upper().startswith("COUNT(")
                    for aggregation in aggregations
                ):
                    raise SchemaValidationError(
                        "unique count cannot combine with non-COUNT aggregation"
                    )
                if path_distinct_count_plan is not None:
                    aggregations = []
                elif len(table_context.primary_key) == 1:
                    aggregations = [
                        f"COUNT(DISTINCT {table_context.primary_key[0]}) AS count"
                    ]
                else:
                    aggregations = []
                    distinct_count_plan = _nl2sql_ir.DistinctCountPlan(
                        tuple(table_context.primary_key),
                        exclude_null_identity=True,
                    )
                distinct = False
            if any(join.get("path") for join in joins) and (
                conditions or subject_conditions or aggregations or group_by
                or label_resolution is not None or distinct
            ):
                raise SchemaValidationError(
                    "multi-hop paths cannot be combined with filters or aggregation"
                )
            ordering_candidates: list[tuple[str, str]] = []
            aggregate_orderings = None
            masked_unique_text = self._schema_mask_spans(mask_nl2sql_non_executable(text_lower), whose_spans)
            if label_resolution is not None:
                masked_unique_text = self._schema_mask_span(masked_unique_text, label_resolution[2])
            if unique_count_intent and re.search(
                r"\b(?:order(?:ed)?|sort(?:ed)?)\s+by\b", masked_unique_text, re.IGNORECASE,
            ) and re.search(
                r"\b(?:first|only)\s+\d+|前\s*\d+|\b\d+\s*(?:条|个|行|rows?)(?![\w$])",
                masked_unique_text, re.IGNORECASE,
            ):
                raise SchemaValidationError("non-top limit aliases cannot combine with ordering")
            if path_distinct_count_plan is not None:
                path_orderings = self._schema_resolve_path_ordering(
                    text_lower,
                    table_context,
                    schema,
                    path_distinct_count_plan,
                    whose_spans=whose_spans,
                    group_span=(
                        multihop_unique_resolution[2]
                        if multihop_unique_resolution is not None
                        else None
                    ),
                )
                path_distinct_count_plan = replace(
                    path_distinct_count_plan,
                    path_orderings=path_orderings,
                )
            elif unique_count_intent and group_by:
                aggregate_orderings = self._schema_resolve_aggregate_ordering(
                    text_lower, table_context, schema, group_by,
                    whose_spans=whose_spans,
                    group_span=(label_resolution[2] if label_resolution is not None else None),
                )
            elif unique_count_intent and self._schema_has_explicit_ordering(masked_unique_text):
                raise SchemaValidationError("unique scalar count ordering is unsupported")
            elif unique_count_intent:
                pass
            else:
                if label_resolution is None and association_count_plan is None:
                    label_resolution = self._schema_resolve_english_group_label(executable_text, schema)
                    if label_resolution is None:
                        label_resolution = self._schema_resolve_chinese_group_label(executable_text, schema)
                chain_has_explicit_ordering = (
                    aggregate_bound is None and re.search(r"\b(?:order(?:ed)?|sort(?:ed)?)\s+by\b", group_source_text, re.IGNORECASE)
                    is not None
                    if physical_chain_resolution is not None
                    else self._schema_has_explicit_ordering(group_source_text)
                )
                if label_resolution is not None and re.search(
                    r"\b(?:order(?:ed)?|sort(?:ed)?)\s+by\s+count\b",
                    group_source_text,
                    re.IGNORECASE,
                ):
                    direction_match = re.search(
                        r"\bcount\s+(asc|ascending|desc|descending)\b",
                        group_source_text,
                        re.IGNORECASE,
                    )
                    direction = (
                        "DESC"
                        if direction_match and direction_match.group(1).casefold().startswith("desc")
                        else "ASC"
                    )
                    ordering_candidates = [("count", direction)]
                else:
                    ordering_candidates = (
                    self._schema_resolve_chain_ordering(
                        group_source_text, table_context, schema, joins, aggregations,
                    )
                    if physical_chain_resolution is not None and chain_has_explicit_ordering
                    else self._schema_resolve_ordering(group_source_text, table_context, schema)
                    if chain_has_explicit_ordering
                    else []
                    )
                if physical_chain_resolution is not None:
                    order_match = re.search(r"\b(?:order(?:ed)?|sort(?:ed)?)\s+by\b(.+?)(?=\blimit\b|\btop\s+\d+\b|$)", group_source_text, re.IGNORECASE)
                    order_clause = order_match.group(1) if order_match else ""
                    for column, _ in ordering_candidates:
                        if "." not in column and any(
                            schema.canonical_column(schema.table_candidates(join["table"])[0], column) is not None
                            for join in joins
                        ) and not re.search(
                            rf"\b{re.escape(table_context.name)}\.{re.escape(column)}\b",
                            order_clause,
                            re.IGNORECASE,
                        ):
                            raise SchemaValidationError("physical chain ordering column is ambiguous")
                    ordering_candidates = [
                        (
                            column
                            if "." in column or column.casefold() in {"count", "count(*)"}
                            else f"{table_context.name}.{column}",
                            direction,
                        )
                        for column, direction in ordering_candidates
                    ]
            if aggregate_bound is not None:
                ordering_candidates = aggregate_bound.orderings
            if aggregate_bound is None and path_distinct_count_plan is None and len(ordering_candidates) > 1 and (
                group_by or aggregations or label_resolution is not None
            ):
                raise SchemaValidationError(
                    "multi-column ORDER BY combinations are unsupported"
                )
            if aggregate_bound is None and path_distinct_count_plan is None and len(ordering_candidates) > 1 and distinct:
                if columns == ["*"]:
                    raise SchemaValidationError(
                        "DISTINCT * cannot be combined with multi-column ORDER BY"
                    )
                projected = {
                    column.rsplit(".", 1)[-1].casefold()
                    for column in columns
                }
                if any(column.casefold() not in projected for column, _ in ordering_candidates):
                    raise SchemaValidationError(
                        "DISTINCT ORDER BY columns must be projected"
                    )
            ordering = (
                ordering_candidates[0]
                if path_distinct_count_plan is None and len(ordering_candidates) == 1
                else None
            )
            orderings = (
                ordering_candidates
                if path_distinct_count_plan is None and len(ordering_candidates) > 1
                else None
            )
            if physical_chain_resolution is not None and ordering_candidates and ordering is None and aggregate_bound is None:
                ordering = ordering_candidates[0]
                orderings = None
            if unique_count_intent and not group_by and path_distinct_count_plan is None:
                ordering = None
                orderings = None
                aggregate_orderings = None
            if path_distinct_count_plan is not None:
                masked_path_text = self._schema_mask_spans(mask_nl2sql_non_executable(text_lower), whose_spans)
                if multihop_unique_resolution is not None:
                    masked_path_text = self._schema_mask_span(
                        masked_path_text,
                        multihop_unique_resolution[2],
                    )
                limit = self._extract_limit(masked_path_text)
            else:
                if unique_count_intent:
                    limit = self._extract_limit(masked_unique_text)
                else:
                    limit = self._extract_limit(group_source_text)
            render_columns = ["*"] if aggregations and not group_by else columns
            sql, explanation, confidence, evidence = self._build_sql_enhanced(
                operation,
                table_context.name,
                render_columns,
                conditions,
                aggregations,
                group_by,
                ordering,
                limit,
                joins,
                distinct,
                dialect,
                orderings=orderings,
                distinct_count_plan=distinct_count_plan,
                path_distinct_count_plan=path_distinct_count_plan,
                aggregate_orderings=aggregate_orderings,
                subject_conditions=subject_conditions,
            )
            result = self._apply_confidence_policy(NL2SQLResult(
                success=sql is not None,
                input_text=text,
                sql=sql,
                dialect=dialect,
                explanation=explanation,
                confidence=confidence,
                evidence=evidence,
                suggestions=(
                    self._generate_suggestions(text, sql, dialect)
                    if sql is not None else []
                ),
                parsed_elements=parsed,
            ))
            finalized = self._schema_finalize(result, schema)
            if finalized.success and finalized.schema_used:
                finalized.suggestions = self._schema_diagnostic_suggestions(
                    text,
                    table_context,
                    schema,
                    columns,
                    list(finalized.suggestions),
                )
            return finalized
        except (SchemaValidationError, ValueError) as exc:
            logger.debug("schema generation rejected: %s", exc, exc_info=True)
            return self._schema_failure(
                text,
                dialect,
                "The request could not be resolved unambiguously against the provided schema.",
            )

    @staticmethod
    def _parameter_metadata(sql: str | None, dialect: str) -> tuple[str | None, list[str]]:
        """Return the placeholder style and ordered placeholders in DML SQL."""
        if not sql:
            return None, []
        executable_sql = mask_non_executable(sql, dialect=dialect)
        if not re.match(r"\s*(?:INSERT|UPDATE|DELETE)\b", executable_sql, re.IGNORECASE):
            return None, []
        patterns = {
            "postgres": (r"(?<![\w$])\$\d+(?![\w$])", "numeric"),
            "redshift": (r"(?<![\w$])\$\d+(?![\w$])", "numeric"),
            "oracle": (r"(?<![\w$]):\d+(?![\w$])", "numeric"),
            "tsql": (r"(?<![\w$])@p\d+(?![\w$])", "named"),
            "mysql": (r"(?<![\w$])%s(?![\w$])", "format"),
        }
        pattern, style = patterns.get(dialect, (r"\?", "qmark"))
        placeholders = re.findall(pattern, executable_sql, re.IGNORECASE)
        return (style if placeholders else None), placeholders

    def _apply_confidence_policy(self, result: NL2SQLResult) -> NL2SQLResult:
        """Make the configured confidence threshold affect success status."""
        from ..config import settings

        if result.success and result.confidence < settings.nl2sql_confidence_threshold:
            result.success = False
            result.sql = None
            result.explanation = (
                f"Generated SQL confidence {result.confidence:.2f} is below the "
                f"configured threshold {settings.nl2sql_confidence_threshold:.2f}. "
                + result.explanation
            )
        result.parameter_style, result.parameters = self._parameter_metadata(
            result.sql, result.dialect
        )
        return result

    def _parse_text(self, text_lower: str, original: str) -> dict:
        """Parse and extract all elements from text.

        Delegates to ``nl2sql_pipeline.intent.parse_text``.
        """
        return _parse_text_impl(text_lower, original)

    def _detect_operation(self, text: str) -> str:
        """Detect SQL operation type from text.

        Delegates to ``nl2sql_pipeline.intent.detect_operation``.
        """
        return _detect_operation(text)

    def _extract_table(self, text: str) -> str:
        """Extract table name from text.

        Delegates to ``nl2sql_pipeline.resolution.extract_table``.
        """
        return _pipeline_extract_table(text, self.TABLE_PATTERNS)

    def _extract_table_subject(
        self, text: str, relational_context: str = ""
    ) -> str | None:
        """Extract the subject table (first appearing in text) for D2 relational queries.

        Delegates to ``nl2sql_pipeline.resolution.extract_table_subject``;
        ``relational_context`` excludes the already-resolved relation table
        from the subject slot so '查询有订单的用户' returns 'users', not
        'orders'.
        """
        return _pipeline_extract_table_subject(
            text, self.TABLE_PATTERNS, relational_context
        )

    def _named_tables(self, text: str) -> list:
        """Return the distinct table names the text mentions.

        Delegates to ``nl2sql_pipeline.resolution.named_tables``.
        """
        return _pipeline_named_tables(text, self.TABLE_PATTERNS)

    def _extract_columns(self, text: str) -> list:
        """Extract column names from text.

        Delegates to ``nl2sql_pipeline.resolution.extract_columns``.
        """
        return _pipeline_extract_columns(text, self.COLUMN_PATTERNS)

    def _extract_conditions_enhanced(self, text: str, original: str) -> list:
        """Extract WHERE conditions with enhanced parsing including boolean expressions.

        Delegates to ``nl2sql_pipeline.predicates.extract_conditions``.
        """
        return _extract_conditions_enhanced_impl(text, original, self.COLUMN_PATTERNS)

    def _extract_aggregations(self, text: str) -> list:
        """Extract aggregation functions from text.

        Delegates to ``nl2sql_pipeline.aggregations.extract_aggregations``.
        """
        return _pipeline_extract_aggregations(text, self.COLUMN_PATTERNS)

    def _extract_group_by(self, text: str) -> list:
        """Extract GROUP BY columns from text.

        Delegates to ``nl2sql_pipeline.clause_extract.extract_group_by``.
        """
        return _pipeline_extract_group_by(text, self.COLUMN_PATTERNS, self.TABLE_PATTERNS)

    def _extract_ordering(self, text: str) -> tuple[str, str] | None:
        """Extract ORDER BY clause from text.

        Delegates to ``nl2sql_pipeline.clause_extract.extract_ordering``.
        """
        return _pipeline_extract_ordering(text, self.COLUMN_PATTERNS)

    def _extract_limit(self, text: str) -> int | None:
        """Extract LIMIT value from text.

        Delegates to ``nl2sql_pipeline.clause_extract.extract_limit``.
        """
        return _pipeline_extract_limit(text)

    def _extract_joins(self, text: str) -> list:
        """Extract JOIN information from text.

        Delegates to ``nl2sql_pipeline.resolution.extract_joins``.
        Detects relational existence patterns (e.g., "users who have orders")
        and returns structured join contexts for EXISTS-based SQL generation.
        """
        return _pipeline_extract_joins(text, self.TABLE_PATTERNS)

    def _cn_relation_table(self, text: str) -> str:
        """Return the CN relational connective's table (orders, products, ...)
        when present in ``text``; otherwise ""."""
        import re as _re

        from ..nl2sql_components.relations import _CN_REL_TABLES
        for modifier, rel_table in _CN_REL_TABLES.items():
            if _re.search(r"(?:有|没有任何|没有)" + _re.escape(modifier), text):
                return rel_table
        return ""

    def _guess_join_key(self, table1: str, table2: str) -> str | None:
        """Guess the join key between two tables.

        Delegates to ``nl2sql_pipeline.resolution.guess_join_key``.
        Returns None for unknown relationships instead of guessing.
        """
        return _pipeline_guess_join_key(table1, table2)

    def _check_distinct(self, text: str) -> bool:
        """Check if DISTINCT is needed.

        Delegates to ``nl2sql_pipeline.clause_extract.check_distinct``.
        """
        return _pipeline_check_distinct(text)

    def _has_relational_keyword(self, text: str) -> bool:
        """Check if text contains relational existence keywords (D2).

        Delegates to ``nl2sql_pipeline.resolution.has_relational_keyword``.
        """
        return _pipeline_has_relational_keyword(text)

    def _build_sql_enhanced(
        self,
        operation,
        table,
        columns,
        conditions,
        aggregations,
        group_by,
        ordering,
        limit,
        joins,
        distinct,
        dialect,
        orderings=None,
        distinct_count_plan=None,
        path_distinct_count_plan=None,
        association_count_plan=None,
        aggregate_orderings=None,
        subject_conditions=None,
    ) -> tuple:
        """Build SQL statement from extracted components.

        Delegates to ``nl2sql_pipeline.renderer.render_sql``.
        Fail-closed behaviour (unresolved join → success=False) is
        enforced by ``render_sql``.
        """
        ir = _nl2sql_ir.build_ir(
            operation, table, columns, conditions, aggregations,
            group_by, ordering, limit, joins, distinct, dialect,
            orderings=orderings,
            distinct_count_plan=distinct_count_plan,
            path_distinct_count_plan=path_distinct_count_plan,
                association_count_plan=association_count_plan,
            aggregate_orderings=aggregate_orderings,
            subject_conditions=subject_conditions,
        )
        return _render_sql_impl(ir)

    def _validate_generated_sql(self, sql: str, dialect: str) -> float:
        """Validate generated SQL syntax and return confidence adjustment.

        Delegates to ``nl2sql_pipeline.validation.validate_sql``.
        """
        return _validate_sql_impl(sql, dialect)

    def _add_limit(self, sql: str, limit: int, dialect: str) -> str:
        """Add LIMIT clause with dialect-specific syntax.

        Delegates to ``nl2sql_pipeline.renderer.add_limit``.
        """
        return _add_limit_impl(sql, limit, dialect)

    def _apply_dialect_adjustments(self, sql: str, dialect: str) -> str:
        """Apply dialect-specific syntax adjustments.

        Delegates to ``nl2sql_pipeline.dialect.apply_dialect_adjustments``
        (moved unchanged — executable-region-aware regex rewriter).
        """
        return _apply_dialect_adjustments_impl(sql, dialect)

    def _generate_suggestions(self, text: str, sql: str, dialect: str) -> list:
        """Generate improvement suggestions.

        Delegates to ``nl2sql_pipeline.suggestions.generate_suggestions``.
        """
        return _pipeline_generate_suggestions(text, sql, dialect)

    def _extract_conditions(self, text: str) -> list:
        """Backward-compatible alias for enhanced condition extraction."""
        return self._extract_conditions_enhanced(text, text)

    def _build_sql(
        self,
        operation,
        table,
        columns,
        conditions,
        aggregations,
        ordering,
        limit,
        dialect,
    ) -> tuple:
        """Backward-compatible alias for enhanced SQL building."""
        return self._build_sql_enhanced(
            operation, table, columns, conditions, aggregations,
            [], ordering, limit, [], False, dialect,
        )
