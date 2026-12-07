# Release 1.21.0 Readiness

Date: 2026-12-07

## Included in this release

1. Bounded scalar-expression parser with source spans, owner sets,
   precedence-aware AST, function allowlist/arity, and deterministic
   serialization.
2. Projection, predicate (WHERE/LEFT ON), aggregate, GROUP BY, and ORDER BY
   expression ownership for physical chains.
3. Canonical AST identity for projection/group consistency.
4. Bounded subquery parser with EXISTS/NOT EXISTS and IN/NOT IN integration.
5. Outer/inner scope isolation, alias-shadow rejection, correlation fail-closed,
   and LEFT expression placement.
6. Dependency/security maintenance: filelock 4.3.0, sqlglot 30.35.0,
   uvicorn 0.55.0, httpx 0.29.0, CodeQL actions 4.39.5.

## Verification evidence

The release branch is based on main commit `6fb937b`.

| Check | Release-candidate result |
| --- | --- |
| Full Python test suite | 5834 passed, 38 skipped |
| Backend coverage, minimum 91% | 92.04%, gate passed |
| Per-module coverage, minimum 90% | 8 of 8 guarded modules passed |
| Full-backend Ruff | Clean |
| Full-backend mypy | 0 errors in 279 source files |
| Deprecation-warning strict pytest | Passed |
| Bandit and git diff --check | Passed |
| Code scanning | 0 open alerts |
| Frontend tests/build | CI verifies version-only frontend change |
| Release metadata / README consistency | Verified for v1.21.0 |

## Expression contracts

- Function allowlist: LOWER, UPPER, ABS, ROUND with arity checks.
- Arithmetic precedence, unary signs, parentheses, comparison, and IS NULL.
- Projection expression ownership; wildcard dedupe by canonical identity.
- WHERE and LEFT ON placement: base WHERE, joined ON, cross-owner LEFT fail
  closed.
- Aggregate/GROUP/ORDER expressions and projection/group AST consistency.
- Canonical qualifiers work with and without table aliases.
- Unsupported CASE/subquery where not in scope, CAST/date/interval/COALESCE,
  window/CTE/derived, no-schema expressions fail closed.

## Subquery contracts

- EXISTS / NOT EXISTS and IN / NOT IN (SELECT ...).
- Single-level, non-correlated, single-table inner source.
- Optional inner alias; inner/outer scope isolation; alias shadow fail closed.
- EXISTS projection fixed to SELECT 1; IN projection single scalar expression.
- Inner WHERE scalar predicates, booleans, IN/BETWEEN/LIKE.
- NOT IN preserves native NULL three-valued semantics.
- LEFT base WHERE / joined ON placement; unowned EXISTS and cross-owner IN fail
  closed.
- Scalar/correlated/nested subqueries and one-edge physical joins with subqueries
  remain unsupported.

## Known boundaries

- Scalar subqueries, correlated subqueries, nested subqueries.
- One-edge physical joins with subqueries.
- No-schema expressions/subqueries.
- Native PostgreSQL/MySQL/Oracle/ClickHouse execution, Redis multi-process
  behavior, GitHub required-check settings, and production SPA/API smoke tests
  remain external verification items.

## Release gate

The release branch is based on `6fb937b`. The release PR must pass CI, Quality,
Benchmark, CodeQL, README Consistency, Frontend, semantic runtime, and 3.11/3.12
tests before merge. After merge, tag `v1.21.0` on the release commit; the
tag-triggered Release workflow builds and publishes the GitHub release,
followed by PyPI publication.
