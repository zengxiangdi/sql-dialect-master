# Release 1.18.0 Readiness

Date: 2026-11-29

## Included in this release

1. Base table aliases through explicit `FROM <table> AS <alias>` for physical
   chains.
2. Aliases on normalized multi-hop RIGHT chains.
3. Direct one-edge aliases for INNER, LEFT, and RIGHT `joined with` clauses.
4. CodeQL cleanup: removed an unused predicate resolver helper.

## Verification evidence

The release branch is based on main commit `100793b`.

| Check | Release-candidate result |
| --- | --- |
| Full Python test suite | 5428 passed, 38 skipped |
| Backend coverage, minimum 91% | 92.75%, gate passed |
| Per-module coverage, minimum 90% | 8 of 8 guarded modules passed |
| Full-backend Ruff | Clean |
| Full-backend mypy | 0 errors in 268 source files |
| Deprecation-warning strict pytest | Passed |
| Bandit and git diff --check | Passed |
| Physical-chain tests | 287 passed |
| Code scanning | 0 open alerts |
| Frontend tests/build | CI verifies version-only frontend change |
| Release metadata / README consistency | Verified for v1.18.0 |

## Alias contracts

- Base alias syntax requires explicit `FROM <table> AS <alias>`.
- Joined-table aliases remain supported on INNER, LEFT, and RIGHT chains.
- Direct one-edge `joined with` aliases are supported for INNER/LEFT/RIGHT.
- Aliases must be unique, non-reserved, and not collide with table names.
- Canonical and alias qualifiers for the same aliased table cannot be mixed.
- Alias output is used consistently in FROM/JOIN/ON/WHERE/GROUP/ORDER,
  aggregates, and wildcard expansion.
- Alias wildcard expansion is deterministic and bounded at 256 columns.
- Schema finalize validates SQL aliases against canonical schema tables.
- RIGHT aliases normalize to reversed LEFT with preserved qualifiers.

## Code scanning

The open CodeQL `py/unused-local-variable` alert from the chain predicate
resolver was removed; the repository reports 0 open code-scanning alerts.

## Known boundaries

- Column aliases and `joined on` aliases remain unsupported.
- Complex expressions and subqueries remain unsupported.
- No-schema NOT beyond `IS NOT NULL` and natural-language status negation
  remains fail closed.
- Native PostgreSQL/MySQL/Oracle/ClickHouse execution, Redis multi-process
  behavior, GitHub required-check settings, and production SPA/API smoke tests
  remain external verification items.

## Release gate

The release branch is based on `100793b`. The release PR must pass CI, Quality,
Benchmark, CodeQL, README Consistency, Frontend, semantic runtime, and 3.11/3.12
tests before merge. After merge, tag `v1.18.0` on the release commit; the
tag-triggered Release workflow builds and publishes the GitHub release,
followed by PyPI publication.
