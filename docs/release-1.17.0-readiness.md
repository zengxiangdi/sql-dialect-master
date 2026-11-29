# Release 1.17.0 Readiness

Date: 2026-11-29

## Included in this release

1. Same-owner OR / parentheses predicate ownership, plus INNER cross-owner
   OR/NOT and LEFT cross-owner predicates in top-level WHERE.
2. Standalone NOT, nested NOT, NOT groups, and scalar NOT BETWEEN.
3. Deterministic multi-hop wildcard expansion (`show all`, `show all columns`,
   `show *`, `table.*`).
4. Joined-table aliases for physical chains.
5. Uniform multi-hop RIGHT normalization to reversed LEFT chains.
6. Projection isolation and recursive ON owner guards.

## Verification evidence

The release branch is based on main commit `e875399`.

| Check | Release-candidate result |
| --- | --- |
| Full Python test suite | 5407 passed, 38 skipped |
| Backend coverage, minimum 91% | 92.53%, gate passed |
| Per-module coverage, minimum 90% | 8 of 8 guarded modules passed |
| Full-backend Ruff | Clean |
| Full-backend mypy | 0 errors in 268 source files |
| Deprecation-warning strict pytest | Passed |
| Bandit and git diff --check | Passed |
| Physical-chain tests | 266 passed |
| Frontend tests/build | CI verifies version-only frontend change |
| Release metadata / README consistency | Verified for v1.17.0 |

## Predicate contracts

- Precedence: parentheses > NOT > AND > OR.
- Same-owner OR groups preserve parentheses and are never split.
- INNER chains keep cross-owner OR/NOT in WHERE.
- LEFT chains keep same-owner joined groups in the introducing ON.
- LEFT cross-owner groups stay whole in WHERE.
- NOT IN, NOT LIKE, IS NOT NULL, natural-language status negation, and
  NOT EXISTS behavior are preserved.
- Subquery, function, CASE, and unsupported expression forms fail closed.
- No-schema unary NOT / NOT BETWEEN / NOT LIKE fail closed rather than dropping
  negation.

## Wildcard contracts

- Schema-aware only; explicit base table required.
- Expands in chain table order and canonical casefold column order.
- Emits explicit qualified columns; no multi-hop bare `*`.
- 256-column cap; missing metadata fails closed.
- Wildcard + aggregate/GROUP/COUNT fails closed.
- DISTINCT wildcard is allowed only with complete metadata.
- Direct one-edge `SELECT *` remains unchanged.

## Alias contracts

- Joined-table aliases only; base, column, direct one-edge, and no-schema aliases
  remain unsupported.
- Aliases are unique, non-reserved identifiers that do not collide with table
  names.
- Canonical and alias qualifiers for the same aliased table cannot be mixed.
- Alias output is used consistently in FROM/JOIN/ON/WHERE/GROUP/ORDER and
  wildcard expansion.
- Schema finalize validates SQL aliases against canonical schema tables.

## RIGHT contracts

- Uniform 2/3-edge RIGHT chains normalize to reversed LEFT chains.
- The final preserved table becomes FROM.
- Filters remain top-level WHERE, matching the original RIGHT-chain query
  semantics.
- RIGHT aliases and mixed join kinds fail closed.
- Direct one-edge RIGHT is unchanged.

## Known boundaries

- Base aliases, RIGHT aliases, direct one-edge aliases, and column aliases.
- Complex expressions and subqueries.
- No-schema NOT beyond IS NOT NULL and natural-language status negation.
- Native PostgreSQL/MySQL/Oracle/ClickHouse external execution, Redis
  multi-process behavior, GitHub required-check settings, and production
  SPA/API smoke tests remain external verification items.

## Release gate

The release branch is based on `e875399`. The release PR must pass CI,
Quality, Benchmark, CodeQL, README Consistency, Frontend, semantic runtime,
and 3.11/3.12 tests before merge. After merge, tag `v1.17.0` on the release
commit; the tag-triggered Release workflow builds and publishes the GitHub
release, followed by PyPI publication.
