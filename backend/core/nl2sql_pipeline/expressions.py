"""Bounded scalar-expression parser for the NL2SQL pipeline.

This module is intentionally independent from the generation pipeline.  It
parses a small, deterministic expression language and keeps source offsets so
later schema-aware stages can attach ownership without reparsing strings.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace

MAX_EXPRESSION_TOKENS = 256
MAX_EXPRESSION_DEPTH = 32
MAX_EXPRESSION_NODES = 512


class ExpressionSyntaxError(ValueError):
    """Raised when input is outside the scalar-expression grammar."""


@dataclass(frozen=True)
class ExpressionToken:
    kind: str
    text: str
    start: int
    end: int


@dataclass(frozen=True)
class ExpressionNode:
    kind: str
    start: int
    end: int
    owner_set: frozenset[str] = field(default_factory=frozenset)


@dataclass(frozen=True)
class ColumnRef(ExpressionNode):
    name: str = ""


@dataclass(frozen=True)
class Literal(ExpressionNode):
    value: str = ""
    literal_kind: str = ""


@dataclass(frozen=True)
class Unary(ExpressionNode):
    operator: str = ""
    operand: ExpressionNode = field(default_factory=lambda: Literal("literal", 0, 0))


@dataclass(frozen=True)
class Binary(ExpressionNode):
    operator: str = ""
    left: ExpressionNode = field(default_factory=lambda: Literal("literal", 0, 0))
    right: ExpressionNode = field(default_factory=lambda: Literal("literal", 0, 0))


@dataclass(frozen=True)
class Function(ExpressionNode):
    name: str = ""
    arguments: tuple[ExpressionNode, ...] = ()


@dataclass(frozen=True)
class Parenthesis(ExpressionNode):
    expression: ExpressionNode = field(default_factory=lambda: Literal("literal", 0, 0))


@dataclass(frozen=True)
class Comparison(ExpressionNode):
    operator: str = ""
    left: ExpressionNode = field(default_factory=lambda: Literal("literal", 0, 0))
    right: ExpressionNode = field(default_factory=lambda: Literal("literal", 0, 0))


@dataclass(frozen=True)
class IsNull(ExpressionNode):
    expression: ExpressionNode = field(default_factory=lambda: Literal("literal", 0, 0))
    negated: bool = False


_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)*")
_NUMBER = re.compile(r"(?:\d+(?:\.\d*)?|\.\d+)")
_FUNCTIONS = {"LOWER": (1, 1), "UPPER": (1, 1), "ABS": (1, 1), "ROUND": (1, 2)}
_COMPARISONS = {"=", "!=", "<>", ">", ">=", "<", "<="}
_BINARY_PRECEDENCE = {"+": 10, "-": 10, "*": 20, "/": 20, "%": 20}
_LINE_END = re.compile(r"[\r\n]")


def _comment_end(text: str, start: int) -> int | None:
    if text.startswith("--", start):
        newline = _LINE_END.search(text, start + 2)
        return newline.end() if newline is not None else len(text)
    if text.startswith("/*", start):
        close = text.find("*/", start + 2)
        if close == -1:
            raise ExpressionSyntaxError("unterminated comment")
        return close + 2
    return None


def _quoted_end(text: str, start: int, *, allow_backslash: bool = False) -> int:
    quote = text[start]
    index = start + 1
    while index < len(text):
        if text[index] == quote:
            if text.startswith(quote * 2, index):
                index += 2
                continue
            return index + 1
        if text[index] == "\\":
            if not allow_backslash:
                raise ExpressionSyntaxError("backslashes in expression literals are unsupported")
            if quote == "'":
                index += 2
                continue
        index += 1
    raise ExpressionSyntaxError("unterminated string literal")


def validate_expression_source(text: str) -> None:
    """Check lexical boundaries across a prompt that uses an expression projection."""
    index = 0
    while index < len(text):
        char = text[index]
        if char == ";":
            raise ExpressionSyntaxError("statement separators are unsupported")
        comment_end = _comment_end(text, index)
        if comment_end is not None:
            index = comment_end
        elif char in "'\"":
            index = _quoted_end(text, index, allow_backslash=True)
        else:
            index += 1


def tokenize_expression(text: str, base_offset: int = 0) -> list[ExpressionToken]:
    """Tokenize a scalar expression while preserving original offsets."""
    tokens: list[ExpressionToken] = []
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char.isspace():
            index += 1
            continue
        if char == ";":
            raise ExpressionSyntaxError("statement separators are unsupported")
        comment_end = _comment_end(text, index)
        if comment_end is not None:
            index = comment_end
            continue
        if len(tokens) >= MAX_EXPRESSION_TOKENS - 1:
            raise ExpressionSyntaxError("expression token limit exceeded")
        if char == "'":
            start = index
            index = _quoted_end(text, index)
            tokens.append(ExpressionToken("STRING", text[start:index], base_offset + start, base_offset + index))
            continue
        if char == '"':
            raise ExpressionSyntaxError("double-quoted identifiers are unsupported")
        if char.isdigit() or (char == "." and index + 1 < length and text[index + 1].isdigit()):
            match = _NUMBER.match(text, index)
            if match is None:
                raise ExpressionSyntaxError("invalid numeric literal")
            index = match.end()
            tokens.append(ExpressionToken("NUMBER", match.group(0), base_offset + match.start(), base_offset + index))
            continue
        if char.isalpha() or char == "_":
            match = _IDENTIFIER.match(text, index)
            if match is None:
                raise ExpressionSyntaxError("invalid identifier")
            index = match.end()
            value = match.group(0)
            kind = "NULL" if value.casefold() == "null" else "IDENT"
            tokens.append(ExpressionToken(kind, value, base_offset + match.start(), base_offset + index))
            continue
        if text.startswith((">=", "<=", "!=", "<>"), index):
            tokens.append(ExpressionToken("OP", text[index:index + 2], base_offset + index, base_offset + index + 2))
            index += 2
            continue
        if char in "+-*/%=><(),":
            kind = "LPAREN" if char == "(" else "RPAREN" if char == ")" else "COMMA" if char == "," else "OP"
            tokens.append(ExpressionToken(kind, char, base_offset + index, base_offset + index + 1))
            index += 1
            continue
        raise ExpressionSyntaxError(f"unsupported character {char!r}")
    tokens.append(ExpressionToken("EOF", "", base_offset + length, base_offset + length))
    return tokens


class _Parser:
    def __init__(self, tokens: list[ExpressionToken]) -> None:
        self.tokens = tokens
        self.index = 0
        self.depth = 0
        self.nodes = 0

    def current(self) -> ExpressionToken:
        return self.tokens[self.index]

    def take(self) -> ExpressionToken:
        token = self.current()
        self.index += 1
        return token

    def expect(self, kind: str, value: str | None = None) -> ExpressionToken:
        token = self.current()
        if token.kind != kind or value is not None and token.text != value:
            raise ExpressionSyntaxError(f"expected {value or kind}")
        self.index += 1
        return token

    def node(self, value: ExpressionNode) -> ExpressionNode:
        self.nodes += 1
        if self.nodes > MAX_EXPRESSION_NODES:
            raise ExpressionSyntaxError("expression node limit exceeded")
        return value

    def parse_nested(self, parse: Callable[[], ExpressionNode]) -> ExpressionNode:
        self.depth += 1
        if self.depth > MAX_EXPRESSION_DEPTH:
            raise ExpressionSyntaxError("expression nesting limit exceeded")
        result = parse()
        self.depth -= 1
        return result

    def parse(self) -> ExpressionNode:
        result = self.parse_boolean()
        if self.current().kind != "EOF":
            raise ExpressionSyntaxError("trailing expression text")
        # Left-associative operator chains grow the AST without parser recursion.
        pending = [(result, 0)]
        while pending:
            node, depth = pending.pop()
            if depth > MAX_EXPRESSION_DEPTH:
                raise ExpressionSyntaxError("expression nesting limit exceeded")
            pending.extend((child, depth + 1) for child in _children(node))
        return result

    def parse_boolean(self) -> ExpressionNode:
        left = self.parse_and()
        while self.current().kind == "IDENT" and self.current().text.casefold() == "or":
            self.take()
            right = self.parse_and()
            left = self.node(Binary("or", left.start, right.end, _owners(left, right), "OR", left, right))
        return left

    def parse_and(self) -> ExpressionNode:
        left = self.parse_not()
        while self.current().kind == "IDENT" and self.current().text.casefold() == "and":
            self.take()
            right = self.parse_not()
            left = self.node(Binary("and", left.start, right.end, _owners(left, right), "AND", left, right))
        return left

    def parse_not(self) -> ExpressionNode:
        if self.current().kind == "IDENT" and self.current().text.casefold() == "not":
            start = self.take().start
            operand = self.parse_nested(self.parse_not)
            return self.node(Unary("unary", start, operand.end, operand.owner_set, "NOT", operand))
        return self.parse_comparison()

    def parse_comparison(self) -> ExpressionNode:
        left = self.parse_arithmetic()
        token = self.current()
        if token.kind == "OP" and token.text in _COMPARISONS:
            operator = self.take().text
            right = self.parse_arithmetic()
            return self.node(Comparison("comparison", left.start, right.end, _owners(left, right), operator, left, right))
        if token.kind == "IDENT" and token.text.casefold() == "is":
            self.take()
            negated = False
            if self.current().kind == "IDENT" and self.current().text.casefold() == "not":
                self.take()
                negated = True
            self.expect("NULL")
            return self.node(IsNull("is_null", left.start, self.tokens[self.index - 1].end, left.owner_set, left, negated))
        return left

    def parse_arithmetic(self, minimum: int = 0) -> ExpressionNode:
        left = self.parse_unary()
        while self.current().kind == "OP" and self.current().text in _BINARY_PRECEDENCE:
            operator = self.current().text
            precedence = _BINARY_PRECEDENCE[operator]
            if precedence < minimum:
                break
            self.take()
            right = self.parse_arithmetic(precedence + 1)
            left = self.node(Binary("binary", left.start, right.end, _owners(left, right), operator, left, right))
        return left

    def parse_unary(self) -> ExpressionNode:
        if self.current().kind == "OP" and self.current().text in "+-":
            token = self.take()
            operand = self.parse_nested(self.parse_unary)
            return self.node(Unary("unary", token.start, operand.end, operand.owner_set, token.text, operand))
        return self.parse_primary()

    def parse_primary(self) -> ExpressionNode:
        token = self.current()
        if token.kind == "LPAREN":
            start = self.take().start
            expression = self.parse_nested(self.parse_boolean)
            close = self.expect("RPAREN")
            return self.node(Parenthesis("parenthesis", start, close.end, expression.owner_set, expression))
        if token.kind == "STRING":
            self.take()
            return self.node(Literal("literal", token.start, token.end, frozenset(), token.text, "string"))
        if token.kind == "NUMBER":
            self.take()
            return self.node(Literal("literal", token.start, token.end, frozenset(), token.text, "number"))
        if token.kind == "NULL":
            self.take()
            return self.node(Literal("literal", token.start, token.end, frozenset(), "NULL", "null"))
        if token.kind == "IDENT":
            self.take()
            if self.current().kind == "LPAREN":
                self.take()
                args: list[ExpressionNode] = []
                if self.current().kind != "RPAREN":
                    while True:
                        args.append(self.parse_nested(self.parse_boolean))
                        if self.current().kind != "COMMA":
                            break
                        self.take()
                close = self.expect("RPAREN")
                return self.node(Function("function", token.start, close.end, _union(args), token.text.upper(), tuple(args)))
            return self.node(ColumnRef("column", token.start, token.end, frozenset(), token.text))
        raise ExpressionSyntaxError("expected expression")


def _union(nodes: list[ExpressionNode] | tuple[ExpressionNode, ...]) -> frozenset[str]:
    return frozenset(owner for node in nodes for owner in node.owner_set)


def _owners(left: ExpressionNode, right: ExpressionNode) -> frozenset[str]:
    return frozenset({*left.owner_set, *right.owner_set})


def parse_expression(text: str, base_offset: int = 0) -> ExpressionNode:
    return _Parser(tokenize_expression(text, base_offset)).parse()


def parse_expression_span(text: str, start: int, end: int) -> ExpressionNode:
    if start < 0 or end < start or end > len(text):
        raise ExpressionSyntaxError("expression span is invalid")
    return parse_expression(text[start:end], start)


def collect_columns(node: ExpressionNode) -> list[ColumnRef]:
    if isinstance(node, ColumnRef):
        return [node]
    result: list[ColumnRef] = []
    for child in _children(node):
        result.extend(collect_columns(child))
    return result


def _children(node: ExpressionNode) -> tuple[ExpressionNode, ...]:
    if isinstance(node, (Unary, Parenthesis, IsNull)):
        return (node.operand,) if isinstance(node, Unary) else (node.expression,)
    if isinstance(node, (Binary, Comparison)):
        return (node.left, node.right)
    if isinstance(node, Function):
        return node.arguments
    return ()


def validate_function_allowlist(node: ExpressionNode) -> None:
    for child in _children(node):
        validate_function_allowlist(child)
    if isinstance(node, Function):
        arity = _FUNCTIONS.get(node.name)
        if arity is None:
            raise ExpressionSyntaxError(f"function {node.name} is not allowed")
        if len(node.arguments) not in range(arity[0], arity[1] + 1):
            raise ExpressionSyntaxError(f"function {node.name} has invalid arity")


def bind_projection_expression(
    node: ExpressionNode,
    resolve_column: Callable[[ColumnRef], tuple[str, str]],
) -> ExpressionNode:
    """Bind column names and propagate canonical owners through a scalar projection."""
    validate_function_allowlist(node)

    def bind(value: ExpressionNode) -> ExpressionNode:
        if isinstance(value, ColumnRef):
            qualified_name, owner = resolve_column(value)
            return replace(value, name=qualified_name, owner_set=frozenset({owner}))
        if isinstance(value, Literal):
            return value
        if isinstance(value, Unary) and value.operator in {"+", "-"}:
            operand = bind(value.operand)
            return replace(value, operand=operand, owner_set=operand.owner_set)
        if isinstance(value, Binary) and value.operator in _BINARY_PRECEDENCE:
            left = bind(value.left)
            right = bind(value.right)
            return replace(value, left=left, right=right, owner_set=_owners(left, right))
        if isinstance(value, Function):
            arguments = tuple(bind(argument) for argument in value.arguments)
            return replace(value, arguments=arguments, owner_set=_union(arguments))
        if isinstance(value, Parenthesis):
            expression = bind(value.expression)
            return replace(value, expression=expression, owner_set=expression.owner_set)
        raise ExpressionSyntaxError("unsupported projection expression")

    return bind(node)


def bind_predicate_expression(
    node: ExpressionNode,
    resolve_column: Callable[[ColumnRef], tuple[str, str]],
) -> ExpressionNode:
    """Bind a comparison or NULL predicate and its scalar expression children."""
    validate_function_allowlist(node)

    def bind(value: ExpressionNode, allow_predicate: bool = False) -> ExpressionNode:
        if isinstance(value, ColumnRef):
            qualified_name, owner = resolve_column(value)
            return replace(value, name=qualified_name, owner_set=frozenset({owner}))
        if isinstance(value, Literal):
            return value
        if isinstance(value, Unary) and value.operator in {"+", "-"}:
            operand = bind(value.operand, allow_predicate)
            return replace(value, operand=operand, owner_set=operand.owner_set)
        if isinstance(value, Binary) and value.operator in _BINARY_PRECEDENCE:
            left = bind(value.left, allow_predicate)
            right = bind(value.right, allow_predicate)
            return replace(value, left=left, right=right, owner_set=_owners(left, right))
        if isinstance(value, Function):
            arguments = tuple(bind(argument, allow_predicate) for argument in value.arguments)
            return replace(value, arguments=arguments, owner_set=_union(arguments))
        if isinstance(value, Parenthesis):
            expression = bind(value.expression, allow_predicate)
            return replace(value, expression=expression, owner_set=expression.owner_set)
        if isinstance(value, Comparison) and allow_predicate:
            left = bind(value.left)
            right = bind(value.right)
            return replace(value, left=left, right=right, owner_set=_owners(left, right))
        if isinstance(value, IsNull) and allow_predicate:
            expression = bind(value.expression)
            return replace(value, expression=expression, owner_set=expression.owner_set)
        raise ExpressionSyntaxError("boolean expression is not a predicate leaf")

    bound = bind(node, True)
    if isinstance(bound, Parenthesis):
        inner = bound.expression
    else:
        inner = bound
    if not isinstance(inner, (Comparison, IsNull)):
        raise ExpressionSyntaxError("predicate expression requires a comparison")
    return bound


def projection_expression_identity(node: ExpressionNode) -> tuple[object, ...]:
    """Identify a bound projection by its tree independently of source spans."""
    if isinstance(node, Parenthesis):
        return projection_expression_identity(node.expression)
    if isinstance(node, ColumnRef):
        return (node.kind, node.name.casefold())
    if isinstance(node, Literal):
        return (node.kind, node.literal_kind, node.value)
    if isinstance(node, Unary):
        return (node.kind, node.operator, projection_expression_identity(node.operand))
    if isinstance(node, Binary):
        return (
            node.kind,
            node.operator,
            projection_expression_identity(node.left),
            projection_expression_identity(node.right),
        )
    if isinstance(node, Function):
        return (node.kind, node.name, tuple(projection_expression_identity(arg) for arg in node.arguments))
    raise ExpressionSyntaxError("unsupported projection expression")


def serialize_expression(node: ExpressionNode) -> str:
    return _serialize(node, 0)


def _serialize(node: ExpressionNode, parent_precedence: int) -> str:
    if isinstance(node, ColumnRef):
        return node.name
    if isinstance(node, Literal):
        return node.value if node.literal_kind != "string" else _normalize_string(node.value)
    if isinstance(node, Parenthesis):
        return f"({_serialize(node.expression, 0)})"
    if isinstance(node, Function):
        return f"{node.name.upper()}({', '.join(_serialize(arg, 0) for arg in node.arguments)})"
    if isinstance(node, IsNull):
        expression = _serialize(node.expression, 30)
        if isinstance(node.expression, Binary):
            expression = _serialize(node.expression, 0)
        return f"{expression} IS {'NOT ' if node.negated else ''}NULL"
    if isinstance(node, Unary):
        operand = _serialize(node.operand, 30)
        # Separate adjacent signs so '--' cannot start a line comment.
        separator = " " if node.operator == "NOT" or operand.startswith(("+", "-")) else ""
        value = f"{node.operator}{separator}{operand}"
    elif isinstance(node, Comparison):
        value = f"{_serialize(node.left, 5)} {node.operator} {_serialize(node.right, 5)}"
    elif isinstance(node, Binary):
        precedence = 20 if node.operator in {"*", "/", "%"} else 10 if node.operator in {"+", "-"} else 2 if node.operator == "AND" else 1
        value = f"{_serialize(node.left, precedence)} {node.operator.upper()} {_serialize(node.right, precedence + 1)}"
    else:
        raise ExpressionSyntaxError("unsupported expression node")
    return f"({value})" if parent_precedence and _precedence(node) < parent_precedence else value


def _precedence(node: ExpressionNode) -> int:
    if isinstance(node, Binary):
        return 20 if node.operator in {"*", "/", "%"} else 10 if node.operator in {"+", "-"} else 2 if node.operator == "AND" else 1
    if isinstance(node, (Comparison, IsNull)):
        return 5
    if isinstance(node, Unary):
        return 30
    return 40


def _normalize_string(value: str) -> str:
    inner = value[1:-1].replace("''", "'")
    return "'" + inner.replace("'", "''") + "'"


__all__ = [
    "Binary", "ColumnRef", "Comparison", "ExpressionNode", "ExpressionSyntaxError",
    "ExpressionToken", "Function", "IsNull", "Literal", "Parenthesis", "Unary",
    "bind_predicate_expression", "bind_projection_expression", "collect_columns", "parse_expression", "parse_expression_span",
    "projection_expression_identity", "serialize_expression",
    "tokenize_expression", "validate_expression_source", "validate_function_allowlist",
]
