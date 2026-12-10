# Release 1.22.0 Readiness

Date: 2026-12-10

## Included in this release

1. One-edge physical joins with EXISTS/NOT EXISTS and IN/NOT IN subqueries.
2. Single-level correlated EXISTS/NOT EXISTS.
3. Single-level correlated IN/NOT IN with outer expression + correlation
   owner union.
4. Inner alias scope enforcement across one-edge and multi-hop subqueries.
5. Dependency maintenance: sqlglot 30.38.0, FastAPI 0.165.2, httpx2/httpcore2
   2.18.0, pydantic-settings 2.16.4, actions/setup-node 7.2.0.

## Verification evidence

The release branch is based on main commit `fa3c1f3`.

| Check | Release-candidate result |
| --- | --- |
| Full Python test suite | 5862 passed, 38 skipped |
| Backend coverage, minimum 91% | 92.00%, gate passed |
| Per-module coverage, minimum 90% | 8 of 8 guarded modules passed |
| Full-backend Ruff | Clean |
| Full-backend mypy | 0 errors in 279 source files |
| Deprecation-warning strict pytest | Passed |
| Bandit and git diff --check | Passed |
| Code scanning | 0 open alerts |
| Frontend tests/build | CI verifies version-only frontend change |
| Release metadata / README consistency | Verified for v1.22.0 |

## Subquery contracts

- One-edge and multi-hop INNER/LEFT EXISTS/IN subqueries.
- Correlated EXISTS/NOT EXISTS with outer qualifiers only in inner WHERE.
- Correlated IN/NOT IN with outer expression + inner correlation owner union.
- INNER multiple owners -> WHERE.
- LEFT base owner -> WHERE; joined owner -> corresponding ON.
- LEFT cross-owner/unowned fail closed.
- Inner alias/canonical scope, alias shadow, unknown qualifiers, inner
  projection correlation, and NOT IN native semantics enforced.
- Natural-language EXISTS/path/unique behavior preserved.

## Known boundaries

- Scalar subqueries.
- Nested subqueries and richer inner queries (JOIN/UNION/CTE/derived/window/
  aggregate/GROUP/ORDER).
- No-schema expressions/subqueries.
- Native external database execution, Redis multi-process, GitHub
  required-check settings, and production SPA/API smoke remain external
  verification items.

## Release gate

The release branch is based on `fa3c1f3`. The release PR must pass CI, Quality,
Benchmark, CodeQL, README Consistency, Frontend, semantic runtime, and 3.11/3.12
tests before merge. After merge, tag `v1.22.0` on the release commit; the
tag-triggered Release workflow builds and publishes the GitHub release,
followed by PyPI publication.
