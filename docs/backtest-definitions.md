# Versioned backtest definitions

A definition records the instructions for an experiment. A run is one execution of those instructions. The initial saved-definition workflow supports the existing ordinary momentum runner. Existing file-based ordinary runs, validation plans and portable-study replay remain supported; reusable validation templates are separate work.

## Storage and execution

PostgreSQL stores one row per `(key, version)` in `backtest.definition_version`. Identity, name, schema version, workflow, content hash and publication time are ordinary columns. The validated configuration and original imported UTF-8 documents are JSONB. Strategy, money/rule, universe and account settings are validated through the same `MomentumRecipe`, `SpotRules` and `SpotRunSpec` used by file inputs. Decimal values remain decimal strings.

The configuration contains the complete recipe including defaults, run specification, qualified price/source references and all supported execution/report options. Optional auxiliary and liquidity inputs are pinned to content identities. Price/signal histories are not stored in the definition table. Database credentials remain in the existing private `postgres_url` environment setting, using the `postgresql+psycopg` driver.

Publication and reads follow `DataRepository -> data/query object -> accept -> SQLAlchemy visitor`. Publication has an insert-only transaction: a repeated identical key/version is idempotent, while different content conflicts. Concurrent publication is protected by the composite primary key. A database trigger rejects updates, deletes and truncation. Changes require a new explicitly selected version; there is no mutable latest-version execution rule.

The definition schema is an explicit application migration through the shared `MigrationRunner`, recorded under `algofarm_bt.definitions` in `ops.application_migration`. Construction/import never applies DDL. Existing legacy trades, holdings and fee-breakdown tables are not modified.

## Publish, preview and run

Install the application and shared library, including their declared PostgreSQL/analytics dependencies. Configure `postgres_url` privately for the intended database. Applying the migration is an explicit deployment step:

```sh
algofarm-bt-spot definitions migrate
algofarm-bt-spot definitions publish \
  --key btc50-momentum --version 1 --name 'Hourly BTC/ETH/SOL momentum' \
  --snapshot /data/qualified-prices \
  --spec run.json --recipe recipe.json --duckdb /data/prices.duckdb
algofarm-bt-spot definitions show --key btc50-momentum --version 1 > definition.json
algofarm-bt-spot momentum --definition btc50-momentum --definition-version 1 \
  --dry-run --output preview
algofarm-bt-spot momentum --definition btc50-momentum --definition-version 1 \
  --resolved-definition preview/resolved-definition.json --output result
```

`publish` also accepts existing `--auxiliary`, paired `--liquidity`/`--liquidity-policy`, `--report-config`, `--trace` and `--execution-delay-bars` settings. A qualified-files source is explicit when `--duckdb` is omitted, preserving the ordinary runner's existing source contract. Native DuckDB runs retain actual query/visitor evidence and must match the qualified prices; there is no fallback reader.

Preview resolves and verifies the definition, effective defaults, data coverage, source identities and current code identity before creating any account. It writes `definition.json`, `resolved-definition.json` and its checksum. Execution requires the same frozen preview. A different definition, override, source or code identity requires an explicit new preview.

The ordinary runner also checks the expected qualified-data, code and liquidity identities against the inputs it actually consumes, closing the handoff between preview verification and execution. Effective overrides are checked for required auxiliary inputs and paired liquidity configuration before a preview can be published.

The existing `run_momentum -> run_snapshot -> Backtest -> Portfolio` path remains responsible for signals, positions, costs, metrics and reports. Successful runs retain definition and frozen-preview attachments inside the ordinary sealed artifact manifest. The snapshot is configuration evidence, not a new result database; searchable execution indexing is separate work.

## Explicit overrides

Use a JSON file with `recipe`, `spec` and/or `options` sections. Each section replaces only named existing top-level fields; structured fields such as instrument rules are replaced as complete values. Unknown sections/keys and conflicting file flags fail. Inputs cannot silently be redirected by an override.

```json
{"recipe":{"vol_target":"0.25"},"spec":{"initial_cash":"20000"}}
```

Pass `--overrides changes.json` to both preview and execution. The exact overrides and effective configuration are frozen separately from the immutable published definition. To change overrides, create a fresh preview; the saved version is never edited.

Supported options are `retain_trace`, `execution_delay_bars`, `fixed_reference_weights`, `report_context` and `liquidity_policy`. Allocation remains the existing supported policy with declared budgets/caps. A 50% BTC signal budget does not purchase 50% BTC at initialization. Unsupported starting holdings and new allocation/model settings are rejected rather than inferred.

## Offline configuration export

An exported definition can be used without PostgreSQL:

```sh
algofarm-bt-spot momentum --definition-file definition.json \
  --dry-run --output offline-preview
algofarm-bt-spot momentum --definition-file definition.json \
  --resolved-definition offline-preview/resolved-definition.json --output offline-result
```

A completed run also retains the definition, resolved snapshot and checksum, so its configuration can be used directly with `--definition-file result/definition.json --resolved-definition result/resolved-definition.json`. Supply the same overrides if that snapshot used overrides. The pinned price/native/auxiliary/liquidity artifacts still need to be available at their declared locators. This does not claim that ordinary definition export embeds or relocates market data; existing portable validation snapshots retain that separate capability.

Original recipe/spec text is preserved without newline normalization in `source_documents`. This matters because older validation plans hash recipe-file bytes. New definition-envelope hashes do not replace or rewrite legacy plan hashes. Runtime source/data identities are observed and verified, not accepted as arbitrary caller declarations.

## Verification and local database inventory

The public-command integration suite is `test_backtest_definitions`. It uses the existing guarded `ALGOFARM_TEST_POSTGRES_URL` convention: an isolated loopback database named `algofarm_migration_test`. It exercises actual PostgreSQL, migrations, repository visitors, DuckDB, ordinary-run financial equivalence, risk inputs, reports, offline configuration execution, invalid/stale inputs, concurrent publication and database immutability. It never uses the main `algofarm` database as a mutation-test target.

The preceding read-only inventory found a local `algofarm` database with legacy orders, trades, holdings and per-trade fee breakdowns. No dedicated definition catalog existed, and the generic operational run catalog was empty at inspection. The current momentum CLI exported results to artifact directories. The legacy trade ORM and database columns also differed; this delivery deliberately does not migrate those unrelated tables.

## Fixed real-data integration check after subsequent tickets

`tests/run_real_momentum_integration.py` runs one fixed parameter combination through the existing public command. It publishes and reads a PostgreSQL definition, previews it, runs it through the native DuckDB visitor, executes the equivalent file-input control, and executes the exported configuration with `postgres_url` removed. It also publishes reusable cost, venue, allocation and account profiles, runs a profile-backed definition and replays that definition offline. All five modes must agree on financial results, targets, canonical reports and signal reports. Profile evidence, checksums and cash-only initialization details must survive the existing run-details/artifact exports. See [execution profiles](execution-profiles.md) and [allocation/account profiles](allocation-account-profiles.md).

The fixed case uses BTC/ETH/SOL hourly data from 1 January 2026 00:00 UTC to 8 January 2026 00:00 UTC, with 2,560 observed pre-run bars from 16 September 2025 08:00 UTC. It retains the six existing horizons/weights, MACD signal span 9, smoothing span 6, volatility target 0.50, 50/25/25 signal budgets, 10,000 USDT cash start, 10 bps proportional fees and 5 bps adverse slippage. IV/regime/breaker adjustments retain their existing disabled-ablation settings. Exact configuration copies are in `tests/fixtures/real_momentum_recipe.json` and `real_momentum_run.json`.

The immutable local fixture is `/Users/clawdbot/dev/backtest-fixtures/momentum-hourly-btc50-v1`. Its 8,184 native asset-bars were read through the existing Parquet repository visitor and requalified through `qualify_price_bars` against the retained published Binance archives/checksums. Fixture seeding uses the same isolated DuckDB setup pattern as existing integration tests. Original historical inputs are unchanged; the fixture is stored separately from generated backtest results.

From the application checkout, use the backtest Python environment with the active application/library checkouts on `PYTHONPATH`. Set `postgres_url` privately to an isolated local PostgreSQL database named `algofarm_migration_test`; the verifier refuses other database targets. The current reusable cluster is on loopback port 55421.

```sh
PYTHONPATH="$PWD:../algoLibs:$PWD/tests" python3 tests/run_real_momentum_integration.py run \
  --fixture /Users/clawdbot/dev/backtest-fixtures/momentum-hourly-btc50-v1 \
  --output /Users/clawdbot/dev/backtest-runs/momentum-integration-N \
  --baseline tests/fixtures/real_momentum_baseline.json
```

Choose a new output directory each time. The command exits nonzero on a failed assertion and retains ordinary run artifacts. It checks source/fixture integrity, actual visitor receipts, nonzero signal targets for every asset, all six horizons, fills and positions, integer-lot/tick/fee/cash/cost-basis/equity reconciliation through the existing independent `spot_ledger_audit`, workbook creation, and every sealed artifact hash. It also compares fixed economic fingerprints and audited counts against the saved baseline. Source-code identity is retained in each run but excluded from the economic comparison so later code changes can be tested against the same expected outcome.

Initial execution and a second execution using the unchanged baseline both passed: 284 fills, 169 equity marks, 8,181 captured signal points, final equity 10,011.73 USDT and fees 51.57 USDT. Each three-mode verification took about 33 seconds on the development machine. Result directories are `momentum-integration-20261125-01` and `momentum-integration-20261125-02` under the local backtest-runs directory.

The baseline is not refreshed by normal runs. `--establish-baseline` is only for deliberate initial creation and refuses to overwrite an existing file. After later tickets, keep the market fixture and economic parameters fixed and extend the wiring assertions for the new behavior. Investigate any changed fingerprint before deliberately versioning a new baseline.

The verifier also exercises [study templates](study-templates.md): a saved holdout,
an equivalent file-input validation control with identical warmup bounds, and
portable replay. This additional167-hour scored interval reserves the first hour
for the training declaration; it does not replace or refresh the seven-day baseline.

To recreate a separately versioned fixture using the existing retained source material:

```sh
python3 tests/run_real_momentum_integration.py prepare \
  --source "$QUALIFIED_RESEARCH_ROOT" --parquet "$PARQUET_MAPPING_JSON" \
  --recipe tests/fixtures/real_momentum_recipe.json \
  --spec tests/fixtures/real_momentum_run.json --output "$NEW_FIXTURE_DIRECTORY"
```
