# Backtest runs and retained artifacts

The existing runners register execution metadata through `DataRepository -> BacktestRunObject/BacktestRunQuery -> accept -> SQLAlchemy visitors`. Apply the packaged migration explicitly with the existing command:

```sh
python -m algoFarmBT.backtests.execute_momentum_backtest definitions migrate
```

Configure `postgres_url` privately using the existing `postgresql+psycopg` connection. No credentials are copied into snapshots. Migration 006 adds `backtest.run`; the ingestion `ops.pipeline_run` catalog and legacy trade/order tables remain unchanged.

Each actual momentum, supplied-target, validation, robustness, capacity and portable-replay invocation gets a new execution identity. Dry-run previews do not create financial runs. Child accounts reference the enclosing study, retain their exact settings and inherit its definition/template identity. Training accounts, fold accounts, continuous accounts and rejected cases use the existing related-run workflow. Their final artifact locations account for the parent directory's atomic publication.

The registry's `run_id` is an execution UUID. Existing related-case receipts retain their manifest-content identities; the registry links those through `manifest_sha256` without changing that caller contract.

The row contains immutable input snapshots and their SHA256, frozen definition/profile/template envelopes, supported effective settings, data/code identities, timestamps, canonical summary projections and relative artifact names/hashes under an absolute artifact directory. Summary values come from the existing report JSON, retaining its exact decimal codec and undefined values. The study projection excludes fold/continuous equity paths, daily histories and OOS path segments; aggregate metrics and artifact links retain their canonical values. Signals, targets, fills, positions and equity histories remain in the current files; there is no new SQL financial ledger or metric calculation.

## Inspect runs

```sh
python -m algoFarmBT.backtests.execute_momentum_backtest runs list --definition my-momentum --version 1 --status succeeded
python -m algoFarmBT.backtests.execute_momentum_backtest runs list --started-after 2026-11-25T00:00:00Z --started-before 2026-11-27T00:00:00Z
python -m algoFarmBT.backtests.execute_momentum_backtest runs list --parent-id RUN_ID
python -m algoFarmBT.backtests.execute_momentum_backtest runs show --id RUN_ID
```

`--status` filters execution status. Dates filter invocation start timestamps in UTC (`after` inclusive, `before` exclusive); they do not change the simulated data window. The default limit is 100, with supported bounds 1–1000. `artifact_uri` plus `artifacts` links to the retained report, results, signal/target evidence and source archive. `snapshot_uri` points to the immutable resolved-input receipt.

## Execution, publication and indexing

An adjacent `<run-id>.publication.json` receipt binds the execution ID, parent ID and resolved-input hash to the verified financial manifest before its atomic directory publication. The immutable configuration snapshot is separate. Recovery checks this binding and file integrity without rewriting either receipt. Financial bundles retain their existing deterministic manifest contract: identical financial inputs can produce identical artifact content while actual executions have distinct registry identities.

Execution status is `running`, `succeeded` or `failed`. Publication status is separately `pending`, `pending_parent`, `published` or `failed`. Only complete exports with a verified seal, complete inventory and matching frozen settings become `published`. A study with failed cases can publish a complete failure report while retaining execution status `failed`. A successful child stays `pending_parent` until the enclosing study is published and verified at its final location. Export failures retain the existing staging directory and failure locations.

The legacy quote caller uses its existing Backtest and report exporter. With `--output`, it additionally retains canonical JSON reports, exact quote settings, native-read fingerprints and a verified export manifest. Without `--output`, it preserves the previous in-memory behavior: the execution is indexed, the artifact URI remains null, and publication stays pending because no retained export was requested. Its metadata receipts live under the temporary directory's `algofarm-unexported-runs/.backtest-runs`; use `--output` for durable artifact retention. Native quote reads still use the existing repository reader. Fingerprints identify consumed observations; they do not replace a retained market-data snapshot.

Indexing state is in a durable sidecar receipt under `<output parent>/.backtest-runs/<run-id>.json`, outside the sealed artifact tree. The immutable `<run-id>.snapshot.json` is pinned by the record's resolved-input SHA256. Keep these receipts with retained exports. They allow indexing after a database outage without changing the account results. A missing `postgres_url` means offline execution and an `offline` index receipt. A configured database write failure records `pending` indexing and prints the receipt location to stderr; it does not convert a completed financial run into a failed simulation. List/show report the last indexed lifecycle revision; the receipt is authoritative for newer pending updates.

```sh
python -m algoFarmBT.backtests.execute_momentum_backtest runs reconcile --receipt /absolute/path/.backtest-runs/RUN_ID.json
```

Reconciliation verifies immutable input hashes, export inventory, data/code/settings binding and canonical summaries, then repeats the existing repository write. It also reconciles retained children. It never executes an account, recomputes reports, modifies immutable snapshots, promotes partial exports or automatically renames a failed staging directory. Repeat registration/finalization with the same identity and content is idempotent; conflicting snapshots or published summaries are rejected. A process killed before sealed publication remains pending until there is a verifiable final export; this command does not infer financial success from an incomplete directory.

Catalog changes cannot alter the frozen envelopes in a prior run. Existing exported definitions and portable study replay continue working without the configuration database. Moving an artifact tree changes its operational locator and is not an automatic supported relocation workflow; preserve the recorded paths and sidecars. Historical bulk imports, a dashboard, Bayesian optimization and changes to financial assumptions are outside this enhancement.

## Verification

`tests/test_run_registry.py` exercises the public CLI and real isolated PostgreSQL visitors for ordinary/study/quote paths, final child locations, failed and pending publication, indexing outages, interrupted recovery, repeated finalization, query filters, immutable history, profile-version changes, offline configuration and canonical-summary parity. `tests/run_real_momentum_integration.py run ...` retains the fixed BTC50 fixture and baseline and additionally verifies registration and metadata-only recovery for all five ordinary runs, the template/file/replay studies and their three child accounts.
