# Changelog

All notable changes to SQL Dialect Master are documented here.

## [1.22.0] - 2026-12-10

### New

- Added EXISTS/NOT EXISTS and IN/NOT IN subqueries for one-edge physical
  joins, reusing the alias-aware chain ownership path.
- Added single-level correlated EXISTS/NOT EXISTS with outer qualifiers
  allowed only in the inner WHERE and canonical/alias scope isolation.
- Added correlated IN/NOT IN with outer expression + inner correlation owner
  union, LEFT placement, and native NOT IN semantics.
- Added inner alias scope enforcement for one-edge and multi-hop subqueries.

### Fixed

- Kept LEFT cross-owner/unowned correlated subqueries fail closed.
- Kept inner projection correlation, alias shadow, unknown qualifiers, and
  one-edge aliases fail closed where required.
- Upgraded sqlglot 30.38.0, FastAPI 0.165.2, httpx2/httpcore2 2.18.0,
  pydantic-settings 2.16.4, and actions/setup-node 7.2.0.

### Quality

- Full suite: 5862 passed, 38 skipped in the local audit environment.
- Coverage: 92.00%; all 8 guarded modules meet the 90% gate.
- Ruff, mypy, Bandit, strict deprecation warnings, README and release
  consistency checks pass.
- Code scanning: 0 open alerts.

### Notes

- Scalar subqueries and nested/richer inner queries remain future phases.
- No production server, firewall, database, or deployment configuration
  changes are included.

## [1.21.0] - 2026-12-07

### New

- Added a bounded scalar-expression parser module with source spans, owner
  sets, precedence-aware AST, function allowlist/arity, and deterministic
  serialization.
- Added projection expressions, predicate expressions in WHERE/LEFT ON, and
  aggregate/GROUP BY/ORDER BY expressions for physical chains.
- Added GROUP/projection consistency using canonical AST identity.
- Added a bounded subquery parser and integrated EXISTS/NOT EXISTS.
- Added IN/NOT IN subquery integration with outer expression ownership,
  inner aliases, inner WHERE predicates, and native NOT IN semantics.
- Added LEFT expression placement with canonical and aliased qualifiers.
- Added scope isolation and correlation/alias-shadow fail-closed checks.

### Fixed

- Preserved existing scalar predicates, natural-language EXISTS/path/unique,
  projection isolation, count ordering, and aggregate aliases.
- Kept one-edge physical joins with subqueries explicitly fail closed.
- Upgraded filelock to 4.3.0 for dependency-audit remediation.
- Upgraded sqlglot 30.35.0, uvicorn 0.55.0, httpx 0.29.0, and CodeQL actions
  4.39.5 with synchronized lockfile/action pins.

### Quality

- Full suite: 5834 passed, 38 skipped in the local audit environment.
- Coverage: 92.04%; all 8 guarded modules meet the 90% gate.
- Ruff, mypy, Bandit, strict deprecation warnings, README and release
  consistency checks pass.
- Code scanning: 0 open alerts.

### Notes

- Scalar subqueries, correlated subqueries, nested subqueries, and one-edge
  physical joins with subqueries remain explicit unsupported boundaries.
- No production server, firewall, database, or deployment configuration
  changes are included.

## [1.20.0] - 2026-11-30

### New

- Added base and target table aliases for schema-aware direct one-edge
  `joined on`, including `from users as u` and `target orders as o`.
- Routed aliased joined-on plans through alias-aware physical-chain ownership
  so projection, filters, GROUP BY, ORDER BY, aggregates, LEFT ON/WHERE, and
  RIGHT joins use one consistent alias map.
- Added `target` alias declaration parsing without consuming column aliases.

### Fixed

- Kept canonical joined-on and no-alias behavior unchanged.
- Kept canonical/alias qualifier mixing, missing target aliases, duplicate or
  reserved aliases, target aliases outside endpoints, unknown endpoints, and
  no-schema aliases fail closed.
- Preserved existing table-alias, column-alias, direct joined-with, and
  physical-chain behavior.

### Quality

- Full suite: 5489 passed, 38 skipped in the local audit environment.
- Coverage: 92.72%; all 8 guarded modules meet the 90% gate.
- Joined-on tests: 76 passed.
- Ruff, mypy, Bandit, strict deprecation warnings, README and release
  consistency checks pass.
- Code scanning: 0 open alerts.

### Notes

- Complex expressions and subqueries remain a separate parser/design batch.
- No production server, firewall, database, or deployment configuration
  changes are included.

## [1.19.0] - 2026-11-30

### New

- Added schema-aware projection column aliases for physical chains and direct
  one-edge joins, including base/joined table aliases, multiple aliases,
  DISTINCT, and wildcard + explicit alias combinations.
- Column aliases remain output-only: WHERE/GROUP BY/ORDER BY and aggregate
  arguments cannot reference them.
- Group/projection consistency uses the underlying canonical column while the
  SELECT list renders the requested alias.
- Wildcard expansion remains deterministic and does not duplicate an explicitly
  aliased underlying column.

### Fixed

- Kept no-schema column aliases and schema-aware non-chain column aliases fail
  closed instead of silently dropping the alias.
- Kept reserved/duplicate/table-alias-colliding aliases, wildcard aliases, and
  alias references in clauses fail closed.
- Preserved existing aggregate alias behavior.

### Quality

- Full suite: 5460 passed, 38 skipped in the local audit environment.
- Coverage: 92.74%; all 8 guarded modules meet the 90% gate.
- Ruff, mypy, Bandit, strict deprecation warnings, README and release
  consistency checks pass.
- Code scanning: 0 open alerts.

### Notes

- `joined on` aliases, complex expressions, and subqueries remain explicit
  unsupported boundaries.
- No production server, firewall, database, or deployment configuration
  changes are included.

## [1.18.0] - 2026-11-29

### New

- Added base table aliases through explicit `FROM <table> AS <alias>` for
  physical chains, including alias projection, filters, grouping, ordering,
  aggregates, and wildcard expansion.
- Added aliases to multi-hop RIGHT chains after normalization to reversed LEFT.
- Added direct one-edge aliases for INNER, LEFT, and RIGHT `joined with`
  clauses, with the same alias ownership and schema finalize behavior.

### Fixed

- Removed an unused predicate resolver helper that kept a CodeQL
  `py/unused-local-variable` alert open.
- Kept mixed canonical/alias qualifiers, base/column alias collisions, reserved
  aliases, and `joined with ... on ...` fail closed.

### Quality

- Full suite: 5428 passed, 38 skipped in the local audit environment.
- Coverage: 92.75%; all 8 guarded modules meet the 90% gate.
- Ruff, mypy, Bandit, strict deprecation warnings, README and release
  consistency checks pass.
- Code scanning: 0 open alerts.

### Notes

- Column aliases, `joined on` aliases, complex expressions, and subqueries
  remain explicit unsupported boundaries.
- No production server, firewall, database, or deployment configuration
  changes are included.

## [1.17.0] - 2026-11-29

### New

- Added same-owner OR and parentheses predicate ownership, including
  cross-owner OR for INNER chains and cross-owner LEFT predicates placed as
  whole WHERE expressions.
- Added standalone NOT, nested NOT, NOT groups, and scalar NOT BETWEEN while
  preserving NOT IN, NOT LIKE, IS NOT NULL, natural-language status negation,
  and NOT EXISTS behavior.
- Added deterministic multi-hop wildcard expansion for `show all`,
  `show all columns`, `show *`, and `table.*`, with a 256-column cap and
  explicit qualified columns.
- Added joined-table aliases for physical chains, including alias
  projection/filter/group/order/aggregate and alias wildcard handling.
- Normalized uniform multi-hop RIGHT chains into reversed LEFT chains with
  top-level WHERE filter semantics.
- Kept filter columns out of projections and preserved schema-aware ordinary
  NOT behavior.

### Fixed

- Preserved OR/LIKE patterns and BETWEEN bounds exactly; no implicit wildcard
  injection.
- Kept JOIN ON owner checks recursive across NOT and OR groups.
- Kept no-schema unary NOT/NOT BETWEEN/NOT LIKE fail closed instead of
  dropping negation.
- Kept projection/group consistency, count ordering, and canonical
  qualified output.

### Quality

- Full suite: 5407 passed, 38 skipped in the local audit environment.
- Coverage: 92.53%; all 8 guarded modules meet the 90% gate.
- Ruff, mypy, Bandit, strict deprecation warnings, and README/release
  consistency checks pass.

### Notes

- Base aliases, RIGHT aliases, direct one-edge/column aliases, complex
  expressions, subqueries, and no-schema NOT beyond IS NOT NULL/status
  negation remain explicit unsupported boundaries.
- No production server, firewall, database, or deployment configuration
  changes are included.

## [1.16.0] - 2026-11-28

### New

- Added schema-aware one-hop association counts, including composite subject
  identity, reverse relationships, subject/data filter ownership, count
  ordering, and LIMIT/TOP.
- Completed INNER physical multi-hop JOIN ownership: joined projections,
  filters, scalar IN/BETWEEN/LIKE, aggregates, GROUP BY, ORDER BY, DISTINCT,
  and LIMIT/TOP.
- Added uniform LEFT multi-hop physical chains with per-join `ON` conditions
  and base-owned `WHERE` conditions while preserving null extension.
- Preserved single-PK group-label behavior and kept association count
  precedence separate from existing count paths.

### Fixed

- Upgraded sqlglot to 30.33.0 and adapted Scope union handling.
- Upgraded FastAPI, Starlette, Pydantic, pydantic-settings, certifi, and the
  CodeQL actions to their reviewed versions.
- Kept projection columns isolated from filter/group/order clauses.
- Added group/projection consistency validation and canonical
  `ORDER BY COUNT(*)` rendering.
- Kept mixed outer joins, multi-hop RIGHT, aliases, multi-hop `SELECT *`, OR
  precedence, and complex predicate forms fail closed.

### Quality

- Full suite: 5299 passed, 38 skipped in the local audit environment.
- Coverage: 92.71%; all 8 guarded modules meet the 90% gate.
- Full-backend Ruff and mypy: clean.
- Strict deprecation warnings, Bandit, and release metadata checks pass.

### Notes

- Multi-hop RIGHT, aliases, multi-hop `SELECT *`, OR precedence, and complex
  subquery/expression predicates remain explicit unsupported boundaries.
- No production server, firewall, database, or deployment configuration
  changes are included.

## [1.15.0] - 2026-11-26

### Fixed

- Preserved arithmetic precedence and associativity in Semantic Diff while
  normalizing redundant expression parentheses.
- Scoped `null_semantics` to predicates that actually change, and preserved
  OFFSET/HAVING/comment evidence.
- Scoped Oracle `ROWNUM` rewrites across nested predicates, `NOT`, aggregates,
  windows, and existing FETCH/OFFSET clauses.
- Made unsupported ClickHouse `ARRAY JOIN` shapes fail closed instead of
  dropping aliases, bindings, or left-join row semantics.
- Preserved MySQL `CONCAT` NULL propagation and PostgreSQL integer-division
  behavior when targeting DuckDB.
- Preserved quoted AND/OR/parentheses/comment semantics in ordinary NL2SQL
  WHERE filtering, and kept subject predicates outside EXISTS/NOT EXISTS
  subqueries.
- Preserved path-count string literals and multiline values; rejected
  casefold-conflicting schema columns; refreshed RuleEngine caches after
  direct rule mutations.
- Fixed schema projection masking, table-hint ownership, extra-group
  rejection, and invalid grouped-query rendering.
- Made parser table/column extraction scope-aware across schemas, UNION and
  nested SELECTs; exposed `JOIN USING` columns.
- Added API response models for parse/diff/catalog/type endpoints.
- Restored CORS headers on early 429/413/422/500 responses, request IDs on
  generic 500s, and 5xx HTTP metrics.
- Bounded LLM API deadline and response size; added frontend request snapshot,
  stale-result isolation, strict success response parsing, atomic settings
  save, handoff dialect preservation, and command-palette focus trapping.
- Required all quality workflows before release; added tag-triggered quality
  checks and local release-workflow verification.

### Quality

- Full-backend Ruff and mypy gates: clean.
- Full suite: 5181 passed, 38 skipped in the local audit environment.
- Coverage: 93.63%; all 8 guarded modules >=90%.
- Strict deprecation warning, Bandit, pip check, and release metadata checks
  pass.

### Notes

- Native PostgreSQL/MySQL/Oracle/ClickHouse execution, Redis multi-process
  behavior, GitHub required-check enforcement, and production SPA/API smoke
  checks still require external environments.
- No production server, firewall, database, or deployment configuration
  changes are included.

## [1.14.1] - 2026-11-22

### Fixed

- Masked SQL literals and comments before NL2SQL structural detection so
  quoted `limit`, `top`, `order by`, `group by`, `distinct`, and aggregate
  words cannot change the generated query.
- Corrected TOP-N + date requests to emit `WHERE -> ORDER BY -> LIMIT` and to
  use the TOP number instead of a date-interval number.
- Prevented schema table mentions and aggregate intent from being polluted by
  quoted or commented table/function names.
- Made intent table/column/operation ordering deterministic across process
  hash seeds.
- Restored no-schema `DISTINCT` / `UNIQUE` projection semantics.
- Kept SQL scanner behavior strict for SQL literals; NL2SQL possessive forms
  now use a dedicated masking wrapper.
- Added explicit request length limits for Convert, Batch, Parse, Diff, and
  NL2SQL fields, returning 422 validation errors instead of a successful
  parse-error response for over-limit fields.
- Added semantic runtime skip gates so CI cannot silently lose Tier A
  PostgreSQL/DuckDB evidence.
- Resolved Starlette TestClient and AnyIO BlockingPortal deprecation warnings
  without warning suppression.

### Quality

- Full-backend Ruff and mypy gates are now enforced in CI.
- Added 105 behavior tests for previously low-coverage core modules.
- Core module coverage is now at least 90% for every guarded module.
- Total backend coverage is 93.58%.
- Semantic test dependency `pytz` is explicit; `httpx2` is test-only.
- TestClient and AnyIO warning checks pass under
  `pytest -W error::DeprecationWarning`.

### Notes

- No schema, database, or production configuration changes.
- No release-blocking dependency vulnerabilities were found.

## [1.14.0] - 2026-11-18

### New

- Added zero-count semantics for schema-aware unique target counts: subject
  identity baselines are preserved with a LEFT JOIN and `COALESCE`, while
  path filters constrain only the count input.
- Added target and intermediate filter ownership for distinct target counts,
  including subject-only zero baselines and source-order path conditions.
- Added count/group ordering for path counts and grouped single-table unique
  counts, including zero-count `COALESCE` ordering and deterministic
  group-identity tie-breakers.
- Added multiple `whose` predicates for schema-aware unique counts, with
  optional repeated `whose`, English/Chinese commas, canonical duplicate
  rejection, structural suffix precedence, and quoted/comment masking.
- Extended schema-aware unique target paths from two relationship steps to
  three, including composite endpoint validation and four-predicate
  three-hop filtering.
- Added explicit physical multi-hop INNER JOIN chains through ordered
  `joined with` syntax, covering two or three relationship edges with
  composite relationship validation and base-owned projection/conditions.

### Fixed

- Preserved one-hop, two-hop, grouped, and previous unique-count behavior
  outside the new zero/filter/ordering/path semantics.
- Masked structured predicate, WHERE, ordering, and group spans before path
  discovery, limit extraction, and condition extraction so quoted values are
  not interpreted as SQL clauses.
- Kept direct joins, LEFT/RIGHT direct joins, nested EXISTS, derived path
  counts, and no-schema output unchanged.
- Kept missing or ambiguous paths, incomplete composite relationships,
  invalid ownership, cycles, repeated tables, unsupported join kinds, and
  unsupported physical-chain shapes fail closed.

### Notes

- Association counts with composite subject identity, multi-hop LEFT/RIGHT
  joins, joined-table projection/filter ownership, physical-chain
  `IN`/`BETWEEN`/`LIKE` filters, and other unsupported physical-chain forms
  remain outside this release.
- No API, dependency, or lockfile dependency changes; the frontend package
  version is aligned with the release.

## [1.13.0] - 2026-11-10

### New

- Extended PathDistinctCountPlan to one-hop direct relationships when the
  subject table has a composite primary key.
- Added subject primary-key group identity and target primary-key identity for
  derived DISTINCT counts over a single JOIN.
- Supported subject-side `whose` and outer LIMIT with INNER non-zero semantics.

### Fixed

- Preserved the single-column subject COUNT(DISTINCT pk) path and two-hop path
  behavior.
- Kept incomplete/multiple relationships, missing primary keys, ordinary WHERE,
  target filters, ORDER BY, zero-count, and physical joins fail closed.
- Kept all no-schema output unchanged.

### Notes

- Association counts with composite subject identity, zero-count / LEFT JOIN
  behavior, target/intermediate filter ownership, outer ORDER BY, and
  multi-hop physical JOIN chains remain outside this release.
- No API, frontend, dependency, or lockfile changes.

## [1.12.0] - 2026-11-10

### New

- Added bounded two-hop unique target counts through PathStep and
  PathDistinctCountPlan.
- Added subject primary-key group identity and target primary-key identity,
  with derived DISTINCT rendering over the JOIN path.
- Required relationship column pairs to cover every primary-key component of
  composite path endpoints.
- Supported subject-side `whose` and outer LIMIT with INNER path semantics.

### Fixed

- Deduplicated repeated targets across multiple path rows and excluded NULL
  identity components.
- Kept single-table distinct counts, EXISTS paths, and all no-schema output
  unchanged.
- Kept missing/ambiguous paths, three-hop paths, ordinary WHERE,
  target/intermediate filters, ORDER BY, zero-count, and physical multi-hop
  JOIN fail closed.

### Notes

- One-hop target unique counts with composite subject identity, zero-count /
  LEFT JOIN behavior, target/intermediate filter ownership, outer ORDER BY,
  and physical multi-hop JOIN chains remain outside this release.
- No API, frontend, dependency, or lockfile changes.

## [1.11.0] - 2026-11-10

### New

- Added derived DISTINCT entity counts for composite primary keys through a
  schema-only DistinctCountPlan in the query IR.
- Added an inner SELECT DISTINCT over group and identity columns, NULL identity
  filtering, and outer COUNT/GROUP BY/ORDER BY/LIMIT rendering.
- Supported WHERE and `whose` conditions inside the derived table while keeping
  grouping, ordering, and limits on the outer query.

### Fixed

- Preserved the existing single-column COUNT(DISTINCT pk) path and all
  no-schema output exactly.
- Kept absent primary keys, joins, relationship paths, non-COUNT aggregates,
  DISTINCT plus unique-count combinations, and aggregate-alias ordering fail
  closed.

### Notes

- Relationship-target unique counts, multi-hop COUNT/GROUP/group-label
  semantics, zero-count / LEFT JOIN behavior, and multi-hop physical JOIN
  chains remain outside this release.
- No API, frontend, dependency, or lockfile changes.

## [1.10.0] - 2026-11-09

### New

- Added optional schema-table `primary_key` metadata with single and composite
  identity validation across API, core, frontend types, and LLM schema payloads.
- Added schema-aware single-table distinct entity counts for explicit
  distinct/unique wording, using `COUNT(DISTINCT primary_key)`.
- Supported distinct counts with and without GROUP BY, plus WHERE and `whose`
  conditions on the selected table.

### Fixed

- Kept ordinary COUNT(*), plain DISTINCT projection, and the no-schema path
  unchanged.
- Kept absent or composite primary keys, joins/relationship paths, non-COUNT
  aggregates, and DISTINCT plus unique-count combinations fail closed.

### Notes

- Composite-primary-key derived DISTINCT counts, relationship-target unique
  counts, multi-hop COUNT/GROUP, zero-count / LEFT JOIN behavior, and
  multi-hop physical JOIN chains remain outside this release.
- No dependency or lockfile changes.

## [1.9.0] - 2026-11-06

### New

- Added composite schema relationships with mutually exclusive legacy and
  `columns` formats, normalized column pairs, full AND join conditions, and
  reverse traversal across all pairs.
- Added two-hop unique shortest simple path resolution for EXISTS and
  NOT EXISTS, with direct relationship preference.
- Added nested EXISTS rendering; NOT EXISTS negates only the outer path.
- Added frontend schema relationship types for legacy and composite shapes.

### Fixed

- Rejected mixed old/new relationship shapes, empty or duplicate column pairs,
  unknown endpoints, and over-budget relationships.
- Kept ambiguous shortest paths, cycles requiring repeated tables, paths longer
  than two hops, filters, GROUP/COUNT/labels, DISTINCT, and physical multi-hop
  joins fail closed.

### Notes

- Multi-hop COUNT/GROUP semantics, filter ownership, multi-hop physical JOIN
  chains, and PK/unique identity metadata remain outside this release.
- The no-schema path is unchanged.
- No dependency or lockfile changes.

## [1.8.0] - 2026-11-05

### New

- Added schema-aware multi-column ORDER BY with comma and `and` separators,
  per-column ASC/DESC directions, qualified subject columns, and a
  five-column limit.
- Added an optional `orderings` list to `QueryIR` while preserving the legacy
  single-column tuple used by the no-schema path.
- Composed multi-column ordering with `whose` and explicit `joined on/with`
  requests when every ordering column belongs to the subject table.
- Allowed multi-column ordering with DISTINCT only when every ordering column
  is present in the explicit projection.

### Fixed

- Kept unknown, duplicate, empty, target-table, function/expression, alias,
  GROUP/COUNT/aggregate, and group-label ordering combinations fail closed.
- Kept all no-schema ordering output unchanged.

### Notes

- Ordering by target-table columns, aggregate aliases, GROUP BY/aggregate
  combinations, and Chinese ordering words remain outside this release.
- No API, frontend, dependency, or lockfile changes.

## [1.7.0] - 2026-11-04

### New

- Added schema-aware diagnostics suggestions for high-confidence unmapped
  references on successful deterministic generation.
- Covered `with <token>`, explicit projection conjunctions, and `by <token>`
  contexts, excluding schema tables and columns, known values, SQL keywords,
  quoted text, and ordinary prose.
- Successful NL2SQL results in the React workspace now display non-empty
  suggestions in an accessible status region.

### Changed

- Diagnostics are deduplicated, text-ordered, and capped at three messages.
- SQL, success, schema_used, explanation, failure suggestions, and the
  no-schema path remain unchanged.

### Notes

- Structured diagnostics API fields, Chinese free-word scanning, metrics-only
  diagnostics, and multi-column ORDER BY remain outside this release.
- No API field changes and no dependency or lockfile changes.

## [1.6.0] - 2026-11-03

### New

- Added schema-aware `whose` predicates for quoted strings, signed numbers,
  NULL, date literals, and single-token CJK values.
- Added explicit `joined on` support for qualified equality conditions with
  INNER/LEFT/RIGHT joins, relationship consistency checks, and a controlled
  no-relationship path.
- Added relationship-backed `joined with` physical joins while preserving bare
  `with` EXISTS semantics.
- Masked explicit predicate and join clauses from projection resolution so
  predicate and ON columns are not auto-selected.

### Fixed

- Kept unknown tables and columns, aliases, complex ON/whose forms, multiple
  relationships, self-joins, and group-plus-join combinations fail closed.

### Notes

- Without a schema, existing behavior is unchanged.
- Diagnostics for unmapped natural-language columns and multi-column ORDER BY
  remain outside this release.
- No API shape changes and no frontend code changes.
- No dependency or lockfile changes.

## [1.5.0] - 2026-10-28

### New

- Added schema-aware projection and DISTINCT resolution with text-order
  columns, case-insensitive and qualified names, safe plural forms, and
  deduplication.
- Added single-column ORDER BY resolution, including ordered by and sorted
  by phrasing; multi-column ordering remains unsupported and fails closed.
- Added schema-aware GROUP BY and COUNT while preserving AVG, SUM, MAX, and
  MIN aggregates.
- Disambiguated entity counts from quantity measures such as inventory or
  purchase quantity.
- Added English `per`/`each` and Chinese `每个`/`各个`/`每位` group labels,
  resolved through explicit columns, forward relationships, and
  label-matching foreign keys.
- Added subject-table selection so group labels are not treated as extra
  joins.

### Fixed

- Prevented implicit GROUP BY for aggregate-only schema requests.
- Preserved non-count aggregates in the schema-aware path.
- Rejected reverse-only relationships and non-matching foreign keys for
  group labels.
- Prevented data words such as 数据, 数据库, and 数字 from becoming COUNT.
- Prevented quoted values from being projected as columns.
- Deduplicated repeated projection columns.

### Security

- Pinned msgpack 1.2.3 for CVE-2026-114613.

### Notes

- Without a schema, existing behavior is unchanged.
- Multi-column ORDER BY, `whose`, and explicit `joined on/with` remain
  outside this release; unsupported forms keep their current behavior.
- No API shape changes and no frontend code changes.

## [1.4.1] - 2026-10-27

### Fixed

- Corrected deterministic NL2SQL status predicates: `inactive`, `not active`,
  `!=`, `<>`, and Chinese `不是/非` now produce the intended comparison.
- Preserved negative numeric thresholds and quoted string/date literals in
  predicates.
- Prevented text values such as `contains "active"` from injecting unrelated
  status predicates.
- Treat deleted-state phrases such as `已删除`, `未删除`, and `没有删除` as
  read-only predicates instead of DELETE operations.
- Replaced the quoted-predicate regular expression with linear scanning to
  remove a CodeQL high-severity ReDoS risk.

### Notes

- No API changes.
- No schema format changes.
- No dependency or lockfile dependency changes.

## [1.4.0] - 2026-10-26

### New

- Deterministic NL2SQL now grounds generation in an optional request
  schema. Tables, columns, hints, and explicit relationships are resolved
  before rendering, and generated SQL is validated against the schema.
- Added schema-driven EXISTS/NOT EXISTS and INNER/LEFT/RIGHT join
  generation, including reverse relationship traversal.
- Shared SQLGlot table, alias, CTE, and column validation between the
  deterministic and LLM generation paths.

### Changed

- Requests with a schema use the schema-aware enhanced path instead of
  templates.
- Relationship endpoint validation and a 200-relationship cap are
  enforced at the API boundary.
- `schema_used` is true when a successful deterministic or LLM result was
  validated against the supplied schema.

### Fixed

- Single-table queries are no longer falsely rejected when another schema
  table shares an unqualified column name.
- Date fallback rewriting preserves single-quoted literals.
- Unknown mapped tables, ambiguous columns, missing relationships, and
  unsupported join forms now fail closed instead of producing SQL.
- Unexpected schema validation errors are no longer swallowed.

### Notes

- Without a schema, deterministic behavior is unchanged.
- Empty `columns` metadata means the table's columns are unrestricted.
- Natural-language column names outside the deterministic mapping may be
  ignored; use `column_hints` or the LLM path.
- No breaking API changes; all schema fields remain optional.

## [1.3.0] - 2026-10-25

### New

- Added optional schema-aware NL2SQL. A request may include tables,
  columns, and relationships; the LLM prompt is grounded in the schema
  and generated table/column references are validated against it.
- Added `schema_used` to NL2SQL responses.
- Added friendly NL2SQL fallback messages, Copy SQL, and Regenerate
  actions in the React workspace.
- Added conversion-history favorites, All/Favorites filtering, and
  pagination (10 entries per page).

### Changed

- Updated `certifi` to the patched release for GHSA-6q48-6c7w-9gw2.
- Enabled branch coverage with a measured floor; line coverage is about
  94.4% and branch coverage about 92.6%.
- Added progressive mypy checks for six focused core modules in the
  Quality workflow.
- Regenerated runtime and semantic lockfiles with cross-platform markers
  while preserving the pinned core runtime versions.

### Notes

- The optional NL2SQL LLM remains disabled by default; enabling it
  requires a server-side API key.
- Enabling the LLM sends natural-language text and hints to the
  configured provider; schema content is included only when supplied.
- LLM output is validated as a single SELECT/UNION; DML continues to use
  the deterministic generator.
- No breaking API changes: `schema`, `schema_used`, `provider`, `model`,
  and `fallback_reason` are optional additions.
- No changes to the deterministic generator's existing output.

## [1.2.0] - 2026-10-21

### New

- Redesigned the Function encyclopedia with a search/category toolbar,
  result summary, responsive cards, and dialect coverage.
- The Function catalog now loads the full 298 entries and reveals them in
  client-side batches with a Load more button.
- Added an opt-in NL2SQL LLM path compatible with OpenRouter's
  OpenAI-style `/chat/completions` API. It is disabled by default and
  requires server-side configuration.
- Added `provider`, `model`, and `fallback_reason` to NL2SQL responses so
  clients can distinguish deterministic and LLM generation.

### Changed

- NL2SQL and shared native controls (search fields, category selects,
  example chips, textareas, History, Settings, theme options, API-key
  inputs) now share the same visual system.
- The Function detail drawer omits the Parameters section when no
  parameter metadata is available instead of showing an empty state.
- The Types page no longer silently caps the table at 80 rows; it renders
  all matching types and shows a “Showing X of Y” summary.
- Added 41 previously missing CSS classes and dedicated Functions-page
  styles.

### Security / operations

- When the optional LLM path is enabled, natural-language text and hints
  are sent to OpenRouter; the API key remains server-side only.
- LLM output is validated as a single SELECT/UNION for the target dialect;
  DDL, DML, multiple statements, `SELECT INTO`, nested writes, and locking
  statements are rejected.
- LLM failures fall back to the deterministic generator by default and are
  marked with a fixed `fallback_reason`.
- Added optional LLM request, duration, and fallback metrics.
- Added `httpx` as a runtime dependency for the OpenRouter-compatible
  client.

### Notes

- No changes to the deterministic generator's output or to the existing
  `/api/nl2sql` request fields and error envelope.
- No versioned API removals; NL2SQL response additions are optional fields.
- LLM generation is SELECT/UNION-only; DML intents continue to use the
  deterministic generator.

## [1.1.9] - 2026-10-20

### New

- Added a Function detail drawer to the React function encyclopedia. It
  shows parameters, notes, examples, and syntax across all 12 dialects,
  with loading, error, retry, keyboard, and focus-management support.
- Lineage now groups parsed columns under their qualified table, shows
  join relationships and counts, and places unqualified or ambiguous
  columns in a separate bucket.
- Added `POST /api/convert/batch` for ordered, bounded multi-statement
  conversion. Ordinary per-item failures return HTTP 200 with per-item
  errors; request-level errors keep the existing envelope.

### Changed

- Added batch conversion metrics:
  `sdm_transpile_batch_requests_total`,
  `sdm_transpile_batch_items_total`, and
  `sdm_transpile_batch_size`.
- REST batch conversion runs sequentially inside one worker slot and
  shares the request timeout; the SDK async batch remains independently
  bounded.
- Updated README and deployment documentation for the batch endpoint,
  capacity semantics, and metrics.

### Notes

- No changes to the single-statement `/api/convert` contract, error-code
  taxonomy, cache-key semantics, or SDK batch methods.
- No new dependencies in this release.
- Metrics remain per-process.

## [1.1.8] - 2026-10-19

### New

- Added a protected `GET /metrics` Prometheus endpoint. Metrics are
  disabled by default (`SDM_METRICS_ENABLED=false`) and require a
  dedicated `SDM_METRICS_TOKEN` when enabled.
- Exposed HTTP request counts and latency, rate-limit rejections, worker
  capacity/rejections/timeouts, transpile results, and transpiler cache
  statistics.
- Added `BoundedWorkerPool.stats()` with lock-protected counters.

### Changed

- Added CI coverage reporting with `pytest --cov=backend` and a
  `fail_under = 93` floor.
- Added contract tests for validators, parser, type mapping, and function
  lookup; total line coverage is now about 94%.
- Added `prometheus-client` as a runtime dependency.

### Notes

- Metrics are per-process in this release; multiprocess aggregation is a
  follow-up for multi-worker deployments.
- `/metrics` is outside `/api/*`, uses its own token, and never includes
  SQL, table/column names, client IPs, request IDs, query strings, or
  error text.
- No public API, SDK signature, error code, response field, or cache-key
  semantics changed.

## [1.1.7] - 2026-10-19

### New

- React workspace handoff: History entries can be reopened in Convert or
  Diff, NL2SQL output can be sent to Diff, and successful conversions can
  open Diff directly.
- Semantic Diff, Query Analysis, and Lineage now expose dialect selectors;
  selected dialects are mirrored in URL query parameters and restored on
  refresh.
- Added `docs/deployment.md` with reverse-proxy, trusted-proxy, auth/CORS,
  rate-limiting, health-probe, cache/security-header, and operational
  guidance.

### Changed

- Added `SDM_TRUSTED_PROXIES` (empty by default). `X-Forwarded-For` is only
  trusted when the direct peer is inside the configured networks; invalid
  or catch-all networks fail startup.
- Rate limiting and structured logs now share one resolved client identity.
- The in-memory rate-limit store uses a monotonic clock; Redis keeps
  server-side TTL semantics.
- Added response cache policy: SQL-bearing POST responses and health probes
  are `no-store`; public catalog GETs use `private, max-age=60`; stats and
  root use `private, max-age=15`.
- `X-XSS-Protection` is now `0`; CSP and HSTS remain the responsibility of
  the static frontend, reverse proxy, or TLS terminator.

### Performance / Observability

- The transpiler benchmark now reports per-statement latency for sync and
  async runs, and the CI benchmark summary prints those values.

### Notes

- No public API, SDK signature, error code, response field, or cache-key
  semantics changed.
- Docker/containerization and strict cross-platform lockfile regeneration
  remain deferred.

## [1.1.6] - 2026-10-18

### Performance

- Compatibility-note evidence now reuses a per-call AST context instead of
  reparsing the same SQL for each construct check. A representative
  mysql → postgres conversion drops from 7 to 2 `sqlglot.parse_one` calls,
  and the compatibility-notes stage share falls from 48.80% to 17.31%
  (no cache, security disabled, validation enabled).
- MySQL conversions skip the AST normalization pass when no candidate
  construct is present; target-mysql conversions skip it entirely.
- The GROUP_CONCAT dynamic-separator guard performs a lexical prefilter
  before parsing.
- Security validation caches raw and prepared parse results within one
  call while preserving every fail-closed default.

### Fixed

- Frontend localStorage reads, writes, and JSON parsing are guarded against
  quota and parse failures.
- Conversion history is bounded by serialized size; truncated entries are
  marked and cannot be copied as incomplete SQL.
- Active drafts preserve the full value up to the backend's 100,000-character
  limit instead of being silently truncated at 20,000 characters.
- The displayed frontend version is injected at build time from
  `frontend-react/package.json`, and README consistency checks now validate
  package.json and package-lock versions.

### Changed

- `requirements-lock.txt` is regenerated from the runtime, dev, and qa extras;
  unused Streamlit-era transitive dependencies are removed while the
  build/upload toolchain is pinned.
- Type and function catalog docstrings reference the canonical JSON data files
  instead of hardcoded counts.

### Notes

- No public API, SDK signature, error code, response field, or cache-key
  semantics changed.

## [1.1.5] - 2026-10-17

### New

- Added `POST /api/diff` semantic-equivalence checks for source and target SQL
  with both dialects; parse failures return `status="parse_error"` instead of
  a 4xx response. The React semantic diff page now uses the real classifications.
- React NL2SQL now accepts the existing `column_hints` field as comma-separated
  column hints.
- React function library categories load dynamically from
  `/api/functions/categories` with a built-in fallback.

### Changed

- 5xx capacity and timeout responses now expose string error codes
  (`SERVICE_UNAVAILABLE` / `REQUEST_TIMEOUT`) consistently with 4xx responses.
- `/api/types` always returns an array; the React type model no longer supports
  the old dictionary/array dual shape.
- Removed the retired Streamlit frontend; React is the sole product frontend.

### Fixed

- JSON rule rewrites no longer truncate nested arguments in `JSON_EXTRACT` and
  `PARSE_JSON`.
- Fail-closed `STRING_AGG` dynamic-separator conversions no longer retain
  contradictory success compatibility notes.
- `CONCAT` is no longer misclassified as context-sensitive; equivalent CONCAT
  queries remain `equivalent`.

### Performance

- Rule application now prefilters and caches applicable rules by dialect pair.
- MySQL `--` parser preprocessing now uses one linear scan instead of repeated
  O(n²) replacement.
- `/api/parse` uses an in-process LRU cache, and function search uses LRU/TTL
  caching.
- Worker-pool shutdown is idempotent, with explicit shutdown support outside
  ASGI, and readiness probes share one cache source.

## [1.1.4] - 2026-10-13

### Correctness and behavior changes

- NL2SQL rejects empty, unrecognized, and unsupported DDL requests. DROP is
  never mapped to DELETE; English operation words no longer imply column
  names (`update` no longer introduces a `date` assignment).
- All natural-language date windows are checked against
  `SDM_NL2SQL_MAX_DATE_INTERVAL_DAYS` (default 36525). The configured
  `SDM_NL2SQL_CONFIDENCE_THRESHOLD` (default 0.6) now controls whether
  generation succeeds; below-threshold requests return `success=False` and
  `sql=null`.
- NL2SQL responses add `parameter_style`, ordered `parameters`, and
  `evidence`; `parameters` contains placeholder markers, not bound values
  (for example `['$1', '$2']`). DML output is still a template requiring
  caller-supplied values.
- Parser, semantic Diff, and static workspaces require one bounded statement;
  a trailing delimiter followed by a comment is accepted consistently.
- Cached conversion results and lookup results no longer share mutable lists
  or dictionaries with subsequent callers.
- Function categories are validated with HTTP 400 for unknown values;
  explicit SDK search `limit=0` returns no results. Type comparison accepts
  the same aliases as type mapping.
- NL2SQL edits invalidate displayed results; Diff defaults to PostgreSQL →
  MySQL. Invalid history fields and navigation payloads are normalized or
  rejected. History now includes failed conversions and their error reasons.
- Frontend statuses and colors use one vocabulary. SQL editors preserve
  edits across reruns without competing widget defaults.

### Operations and release validation

- `SDM_API_KEY` is disabled by default. When configured, `/api/*` requests
  require `X-API-Key` or `Authorization: Bearer <key>`; missing or invalid
  credentials receive 401. Health probes retain their separate access policy.
- Bounded CPU workers and queues (`SDM_API_WORKERS=4`,
  `SDM_API_QUEUE_SIZE=4` by default) prevent timed-out requests from releasing
  capacity prematurely. Busy calls receive 503 with `Retry-After: 1`; timeouts
  receive 504 with request correlation. Timeout stops waiting, while the
  running thread retains its slot until completion.
- Public SQL safety validation delegates to the canonical implementation;
  dialect-aware rewrites preserve MySQL `#` comments.
- Release metadata, Changelog, package data, and the installed SDK are checked
  before publishing. React is the sole product frontend; the retired Python UI
  is excluded from runtime dependencies and wheel contents. GitHub Release
  waits for CI at the tagged commit; PyPI consumes the exact same verified
  GitHub artifacts.
- Developer tooling uses the project `.venv`; build and Twine are included
  in the QA extra. CodeGraph indexes are ignored by Git.

### Changed

- `BoundedWorkerPool.shutdown()` 现为幂等: 重复调用不再抛 RuntimeError, 而是一次性关闭后静默返回。依赖旧重复-shutdown 报错语义的调用方需改为单一 shutdown 点。经检索, 仓库内无调用方依赖旧报错语义。
- 退役的 Streamlit/Python `frontend/` 前端及其专属测试已移除，React workspace 现在是唯一产品前端。
- 新增 `POST /api/diff` 语义 SQL 比较端点，返回等价性状态、差异分类和结构化发现。
- `/api/parse` 增加有界请求级结果缓存；readiness 探针改用单一缓存来源，避免镜像状态漂移。

## [1.1.3] - 2026-10-12

### API and security hardening

- API parsing now rejects empty, multi-statement, and empty-statement SQL
  inputs with a validation error instead of silently analyzing only the first
  statement.
- CPU-heavy conversion, parsing, and NL2SQL work runs outside the async event
  loop and observes the configured request timeout.
- Request-size, rate-limit, Redis timeout, readiness-token, cache cleanup, and
  SQL security boundary handling were hardened, including MySQL ``#`` comments.
- Configuration values are validated at startup; parser length limits fall
  back to the transpiler limit and logging settings are applied consistently.

### NL2SQL behavior changes

- DML templates now emit target-specific parameter markers: PostgreSQL and
  Redshift use ``$n``, Oracle uses ``:n``, T-SQL uses ``@pN``, and MySQL uses
  ``%s``. These statements remain parameterized templates; callers must bind
  values before execution.
- Generated SQL that fails target-dialect validation is now reported as
  ``success=False`` instead of being returned as a successful result.
- ``LIMIT 0`` is preserved. Negative and excessively large limits are
  rejected instead of being silently dropped or producing an unbounded query.

### Frontend behavior changes

- Convert, Diff, Batch, History, NL2SQL, Command Palette, Query Analysis, and
  Lineage state transitions now invalidate stale results and handle malformed
  session state safely.
- Streamlit widget callbacks prevent Swap, Format, and Clear from raising
  widget-state exceptions.
- Lineage preserves schema, aliases, and self-joins with unique Mermaid IDs;
  Query Analysis recognizes aggregate functions without GROUP BY.
- Runtime verification is clearly marked unavailable until a database
  connection is configured.

### Packaging and compatibility

- The supported sqlglot range is now ``>=30.18.0,<31.0.0``.
- The installed package includes the Streamlit entry module and exposes the
  ``sdm-streamlit`` console command for launching the UI from any directory.
- DML parameter markers and strict multi-statement parsing are intentional
  behavior changes for callers that previously relied on generic ``?``
  markers or first-statement-only parsing.

### Verification

- Full test suite: 2779 passed, 6 skipped (PostgreSQL-dependent locally).
- Ruff correctness checks, Python compilation, wheel/sdist build, installed
  wheel smoke test, and Streamlit page smoke tests passed.

## [1.1.2] - 2026-10-11

### NL2SQL correctness (B1)

- Aggregate columns now resolve to the user's named metric — "average price
  grouped by category" produces ``AVG(price)``, never ``AVG(age)``.
- Plural English time ranges (``last 3 weeks`` / ``last 2 months`` /
  ``last 1 year``) keep their unit in both the SQL and the explanation.
- Top-N + filter inputs emit WHERE → GROUP BY → ORDER BY → LIMIT in order,
  with the threshold bound to the operator word (``前10条金额大于100`` → ``> 100``).
- Multiple known relations compose into one WHERE via AND-ed EXISTS clauses.
- Chinese relational intent (``查询有订单的用户``) produces real
  EXISTS / NOT EXISTS end-to-end; unknown pairs (``查询有发票的用户``) fail
  closed with ``success=False`` and an explicit explanation.

### STRING_AGG / cache / compatibility evidence / configuration (B2)

- Dynamic ``STRING_AGG`` separators that MySQL cannot express fail closed
  instead of being quoted into malformed literals; the original SQL is
  preserved byte-for-byte and never silently rewritten.
- Rule-cache signatures cover every behavior-affecting rule field
  (``function_name``, ``structured_replacement``, ``structured_replacer``,
  ``full_sql_rewriter``), including callable identity — rule-set swaps
  invalidate the cache; unchanged rules keep a stable version.
- Compatibility notes split source-construct advisories (source SQL) from
  conversion-result claims (verified against the final SQL, through the
  executable mask with identifier boundaries, AST type/clause evidence, and
  per-SELECT-level TOP/LIMIT distinction).
- Redis rate-limit backend and URL now flow through ``AppSettings``
  (``rate_limit_backend`` Literal, ``redis_url`` SecretStr); no raw env
  reads, no silent downgrade to memory.

### API and core contracts (B3)

- ``TypeMapper.map_type`` reports ``mapping_status`` (``mapped`` /
  ``unsupported`` / ``source_unavailable`` / ``unknown_type`` /
  ``unknown_dialect``); ``N/A → N/A`` is never success.
- Parser ``args_count`` counts actual expression operands, not AST arg fields.
- Illegal ``table_hint`` values are 4xx validation errors at the API
  boundary (before any generation), while direct orchestrator calls keep
  their explicit ValueError.
- The statement splitter now honors T-SQL standalone ``GO`` batches and keeps
  Oracle PL/SQL blocks (including nested CASE / IF / LOOP / WHILE) as single
  statements with exact content preservation.

### Frontend correctness (B4)

- Semantic Diff receives the original source SQL and the real conversion
  result (never a self-comparison); the NL2SQL page no longer offers a
  meaningless self-diff.
- Type mapping status recognizes ``N/A`` before equality — both-missing
  cells are never labelled ``exact``.
- Template code blocks render raw SQL (no HTML-escaped entities).
- The SQL editor no longer passes unsupported widget parameters.
- ``export_theme`` serializes the frozen ``ColorTokens`` dataclass to stable,
  validated JSON.

### Testing and documentation (B5)

- Release-gate independent semantic expectations cover NL2SQL values,
  transpiler target structures, TypeMapper targets, splitter boundaries and
  frontend navigation payloads.
- CHANGELOG and CONTRIBUTING reflect the current repository structure.

### Verification boundary

Static SQL-structure verification (sqlglot parse/AST evidence) covers the
12-dialect conversion matrix.  Runtime evidence exists only where a real
engine executes in CI (DuckDB in-process; PostgreSQL when available);
native MySQL / Oracle / T-SQL execution is not claimed in this release.

## [1.1.0] - 2026-09-21

### Added

- **D1: Parameterized VARCHAR/VARCHAR2 precision support** — TypeMapper now parses `VARCHAR2(2000)`, `NVARCHAR(MAX)`, `CHAR(100)` etc. and returns `precision` field in results. Precision-aware warnings added for Oracle 4000/32767 limits, TSQL NVARCHAR 4000 limit, and MySQL row-size soft limits. `NVARCHAR` and `NCHAR` added as canonical types with full 12-dialect mappings.
- **D2: Relational NL2SQL queries** — `EXISTS` / `NOT EXISTS` generation for pattern phrases like "users who have orders", "customers with orders", "users without orders". Known relationships (users↔orders, customers↔orders, orders↔products, employees↔departments, users↔transactions, orders↔payments) use explicit join-key mappings. Unknown relationships fail safely with `success=False` and explicit explanation requiring user-provided join condition. Date conditions in combined queries (D2+D3) are scoped inside the EXISTS subquery.
- **D3: Date arithmetic semantic completion** — Added `tomorrow`/`明天` support. Added bare period expressions: `last week` (rolling 7 days), `last month` (calendar -1 month via `ADD_MONTHS`), `last year` (calendar -1 year). Fixed template path to inject date conditions into generated SQL. Calendar-relative semantics for month/year (`ADD_MONTHS`) vs rolling semantics for days/weeks (`DATE_SUB`) now documented and tested.

### Security & Architecture

- **Eliminated all runtime monkey patches** — `batch_validation.py`, `input_validation.py` deleted; validation now lives natively in `SQLTranspiler.transpile()`.
- **Removed hardening/patch/fix compatibility layers** — no hidden import-side-effects remain.
- **Frontend XSS remediation** — all user-supplied HTML escaped via `_esc()`; replaced raw `navigator.clipboard.writeText()` with native `st.copy_button()`.
- **Canonical conversion paths** — all 4 key methods verified to live in their canonical modules:
  - `SQLTranspiler.transpile/batch_transpile/batch_transpile_async` → `backend.core.transpiler`
  - `NL2SQLGenerator._extract_conditions_enhanced` → `backend.core.nl2sql_legacy`
  - `TransformRule.apply` → `backend.core.rules`

### Semantic Fixes

- **NL2SQL IN predicate lost** — fixed regex-based `IN`/`NOT IN` extraction in `_extract_conditions_enhanced`.
- **NL2SQL spurious ORDER BY** — changed substring `"order" in text` to `\b` word-boundary matching; "orders" table name no longer triggers false ORDER BY.
- **NL2SQL duplicate status conditions** — `in_matched_columns` set prevents redundant `status = 'active'` when `status IN (...)` was already matched.
- **False compatibility notes** — `LISTAGG → ARRAY_JOIN(COLLECT_LIST())` and `CONNECT BY → WITH RECURSIVE` notes now filtered when the transformation was not actually applied (sqlglot-native conversions).
- **CONCAT NULL semantics** — added `CONCAT` to `_CONTEXT_SENSITIVE_FUNCTIONS`; classified as `potentially_different` with explicit compatibility note documenting PostgreSQL vs MySQL NULL behavior difference.

### TypeMapper

- Added `DATETIME` type mapping (`mysql` → `TIMESTAMP` in postgres).

### Documentation

- Added `RELEASE_READINESS.md` with full engineering, semantic, runtime, and security gate evidence.

## [1.0.1] - 2026-09-15

### Added

- 12×12 SQL dialect conversion coverage matrix with target-dialect validation.
- Semantic regression coverage for NL2SQL and cross-dialect conversion.
- Deterministic rule ordering, selector normalization, pattern validation, and conflict detection.
- Statement-level security validation for stacked SQL statements.
- Rule-aware transpilation caching, async batch conversion, and benchmark coverage.
- Stable machine-readable `error_code` values across core transpiler and API responses.
- Runtime validation for packaged function/type JSON configuration.
- Wheel/package-data validation and installed-wheel smoke testing in CI.
- Python 3.11/3.12 CI coverage with compile and distribution checks.

### Fixed

- Cache LRU updates no longer evict unrelated entries when replacing an existing key.
- Cached `None` values are distinguished from cache misses.
- Explicitly supplied cache instances are preserved by `CachedFunction`.
- Rule dialect selectors now ignore surrounding whitespace and case.
- CI actions were upgraded to current major versions (`checkout@v5`, `setup-python@v6`).
- Cache configuration now requires a positive `cache_max_size`.

### Compatibility

- The default `security_block_dangerous` setting remains disabled for backward compatibility.
- API error responses retain existing HTTP status behavior while exposing the stable `error_code` field.
