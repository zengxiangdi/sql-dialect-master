# Release 1.20.0 Readiness

Date: 2026-11-30

## Included in this release

1. Base and target table aliases for schema-aware direct one-edge `joined on`.
2. Explicit `target <table> as <alias>` declaration.
3. Alias-aware projection, filters, GROUP BY, ORDER BY, aggregates, LEFT
   ON/WHERE placement, RIGHT joins, and column aliases.
4. Reuse of the alias-aware physical-chain ownership path for aliased
   joined-on plans.

## Verification evidence

The release branch is based on main commit `bf028d3`.

| Check | Release-candidate result |
| --- | --- |
| Full Python test suite | 5489 passed, 38 skipped |
| Backend coverage, minimum 91% | 92.72%, gate passed |
| Per-module coverage, minimum 90% | 8 of 8 guarded modules passed |
| Joined-on tests | 76 passed |
| Full-backend Ruff | Clean |
| Full-backend mypy | 0 errors in 268 source files |
| Deprecation-warning strict pytest | Passed |
| Bandit and git diff --check | Passed |
| Code scanning | 0 open alerts |
| Frontend tests/build | CI verifies version-only frontend change |
| Release metadata / README consistency | Verified for v1.20.0 |

## Joined-on alias contracts

- Base alias syntax: `from users as u`.
- Target alias syntax: `target orders as o` after the equality, before
  WHERE/GROUP/ORDER/LIMIT.
- Supports INNER, LEFT, and RIGHT direct one-edge joined-on.
- Alias-aware projection/filter/GROUP/ORDER/aggregate.
- LEFT base conditions stay WHERE; joined-side conditions stay ON.
- Canonical endpoint equality remains unchanged when no aliases are present.
- Alias map resolves endpoints before canonical schema lookup.
- Canonical/alias mixing, missing target alias, duplicate/reserved/colliding
  aliases, target alias outside endpoints, unknown endpoints, and no-schema
  aliases fail closed.

## Known boundaries

- Complex expressions and subqueries remain unsupported.
- No-schema NOT beyond `IS NOT NULL` and natural-language status negation
  remains fail closed.
- Native PostgreSQL/MySQL/Oracle/ClickHouse execution, Redis multi-process
  behavior, GitHub required-check settings, and production SPA/API smoke tests
  remain external verification items.

## Release gate

The release branch is based on `bf028d3`. The release PR must pass CI, Quality,
Benchmark, CodeQL, README Consistency, Frontend, semantic runtime, and 3.11/3.12
tests before merge. After merge, tag `v1.20.0` on the release commit; the
tag-triggered Release workflow builds and publishes the GitHub release,
followed by PyPI publication.
