# Release 1.19.0 Readiness

Date: 2026-11-30

## Included in this release

1. Schema-aware projection column aliases for physical chains and direct
   one-edge joins.
2. Base/joined table alias + column alias composition.
3. Multiple aliases, DISTINCT, wildcard + explicit alias, LEFT/RIGHT, and
   direct one-edge support.
4. No-schema/non-chain alias, clause-reference, aggregate-reference, reserved,
   duplicate, collision, and wildcard-alias fail-closed guards.

## Verification evidence

The release branch is based on main commit `03872f0`.

| Check | Release-candidate result |
| --- | --- |
| Full Python test suite | 5460 passed, 38 skipped |
| Backend coverage, minimum 91% | 92.74%, gate passed |
| Per-module coverage, minimum 90% | 8 of 8 guarded modules passed |
| Full-backend Ruff | Clean |
| Full-backend mypy | 0 errors in 268 source files |
| Deprecation-warning strict pytest | Passed |
| Bandit and git diff --check | Passed |
| Physical-chain tests | 319 passed |
| Code scanning | 0 open alerts |
| Frontend tests/build | CI verifies version-only frontend change |
| Release metadata / README consistency | Verified for v1.19.0 |

## Column alias contracts

- Syntax: explicit qualified projection + `AS alias`.
- Supports base/joined table aliases, multiple aliases, DISTINCT, wildcard +
  explicit alias, INNER/LEFT/RIGHT, and direct one-edge joins.
- Column aliases are output-only; WHERE/GROUP BY/ORDER BY and aggregate
  arguments cannot reference them.
- GROUP/projection consistency uses the underlying canonical column.
- Wildcard expansion remains deterministic; an explicit alias for a
  wildcard-covered column renders once with the alias rather than duplicating.
- Alias identifiers are simple, unique, non-reserved, and cannot collide with
  table aliases.
- No-schema aliases and schema-aware non-chain aliases fail closed.
- Aggregate aliases keep their existing behavior.

## Known boundaries

- `joined on` aliases remain unsupported because the direct joined-on path
  lacks alias-aware ownership and has no stable target-alias grammar.
- Complex expressions and subqueries remain unsupported.
- No-schema NOT beyond `IS NOT NULL` and natural-language status negation
  remains fail closed.
- Native PostgreSQL/MySQL/Oracle/ClickHouse execution, Redis multi-process
  behavior, GitHub required-check settings, and production SPA/API smoke tests
  remain external verification items.

## Release gate

The release branch is based on `03872f0`. The release PR must pass CI, Quality,
Benchmark, CodeQL, README Consistency, Frontend, semantic runtime, and 3.11/3.12
tests before merge. After merge, tag `v1.19.0` on the release commit; the
tag-triggered Release workflow builds and publishes the GitHub release,
followed by PyPI publication.
