# IV-smile residual research

The `iv-smile-residual-v1` recipe buys one fully funded long call or put whose implied volatility is below a same-expiry reference. This models a fitted IV residual, rather than the overall IV level, skew or curvature. Unhedged premium returns include spot, time and volatility effects and are not isolated volatility alpha.

Execution follows `CoreTradingStrategy → Backtest → BacktestPortfolio → Portfolio`. The same Portfolio owns cash, cost basis, fees, fills and settlement. Native market inputs follow `DataRepository → DataRequest.accept → backend visitor`; frozen runs use the native snapshot visitor. Definitions, profiles and templates use the existing relational data objects, queries and visitors.

## Recipe contract

Every recipe field is explicit. `quadratic_iv_log_moneyness_v1` fits annual decimal IV against `log(strike / spot)` with equal weights, candidate exclusion, at least three distinct peer coordinates and deterministic Decimal elimination. Peers must have the same underlying, expiry and right. The fit rejects invalid inputs; it performs no silent trimming. The recipe declares candidate/reference universes, minimum peers, warmup frames and refit cadence (currently every frame). Candidate order is earliest eligible expiry then symbol. Fits use only quotes available at the decision time, with explicit quote-age limits on every input and frame-skew limits for each option/underlying pair. The supported v1 analytical domain is 0 < IV ≤ 5, including fitted references; this is a declared implementation bound. Underlying prices use the observed mark. Model arithmetic uses Decimal precision80/ROUND_HALF_EVEN, with precision50 for the fit solver; inversion/Greeks use the recorded float64 library environment.

`black_scholes_merton` with midpoint option prices, a flat risk-free rate and flat dividend yield is the supported model. The curve source and observation time are required and must precede the trading window. These are research assumptions, not automatically verified venue history. IV uses a 365-day year; delta/gamma are per premium unit, vega/rho per percentage point and theta per calendar day.

Entry requires residual ≤ negative entry threshold. Convergence requires residual ≥ negative exit threshold. Sizing is a declared positive contract count respecting quantity increments; at most one funded long position is supported. Stop loss uses actual acquisition cost basis and the executable bid; holding time starts at the observed fill. Roll boundaries trigger closing the old holding first. A replacement requires the account to be flat and a nonexpiring eligible candidate. Delay and cancellation times are explicit; the decision quote is never executable. New-entry validity ends at the roll/minimum-tenor cutoff, and a delay reaching that cutoff cannot create an entry.

## Running and saving

Install `AlgoFarmBT[options]` for the declared pricing libraries and `algoLibs[duckdb]` when reading DuckDB/Parquet inputs. Numerical library versions are frozen in previews and run settings; replay rejects a changed environment before account execution.

Use `algofarm-bt-spot options --duckdb SOURCE --spec SPEC --recipe RECIPE --output NEW_DIRECTORY`. Explicit target-based #26 runs remain available via `--targets`. A completed run freezes native market inputs, recipe/model/curve settings, source code, financial results and research evidence. `options --replay RUN --output NEW_DIRECTORY` recomputes the recipe through the same engine using the frozen native source and requires the archived code identity.

`definitions publish` recognizes the funded option spec and accepts a previously frozen native `--snapshot`. `options --definition KEY --definition-version VERSION --dry-run` produces a resolved preview; execution requires that exact `--resolved-definition`. Exported definitions use `--definition-file`. Supported overrides are frozen; profile-owned values cannot be overridden. Forward migration 007 adds the schema pairing; applied migrations 001–006 remain unchanged.

Option profiles reuse `execution_cost`, `account`, `venue_rules` and `allocation` with models `research_option_premium_cost_v1`, `funded_option_cash_account_v1`, `option_contract_rules_v1` and `smile_fixed_contracts_v1`. They retain immutable key/version identity, validity periods and evidence declarations.

## Chronological studies

Existing `validate` and saved `templates` commands support generated v2 holdout, rolling and expanding schedules for this recipe. Selection is predeclared `frozen_recipe`; accounts reset independently for each fold. Earlier frames warm features without trading or marking the account before the test boundary. For studies spanning contract expiry, explicitly set the spec's `contract_universe_policy` to `declared_history_and_active_v1`; expired declarations remain available as historical identity and can never receive a new executable target. The default `active_at_start_v1` retains the foundation's strict active-contract check. At fold end, positions remain open and are valued with observed option marks; there is no fictitious liquidation, transfer of holdings or compounding across reset folds. Training windows record chronology but do not fit evaluation-wide parameters. The reference is contemporaneous cross-sectional; hyperparameter search and continuous option accounts are unsupported.

Scoring retains the existing inspection-history and development/test eligibility rules. Short synthetic windows cannot produce complete-day risk statistics. Portable study replay recomputes child account artifacts and compares financial evidence; registry reconciliation only indexes retained results and never recalculates accounts.

## Initial limitations

European, linear, cash-settled options in one price/settlement/account currency are supported. Shorts and margin, hedges, multi-leg execution, American exercise, physical delivery, adjusted deliverables, inverse and multicurrency products remain outside this slice. Pricing-model error and discrete execution remain visible in attribution residuals.

## Regression workflow

From the application checkout with its configured isolated `postgres_url`, run:

```bash
python tests/run_options_regression.py \
  --momentum-fixture /Users/clawdbot/dev/backtest-fixtures/momentum-hourly-btc50-v1 \
  --output /absolute/path/to/a/new/regression-directory
```

This runs the funded round trip, partial basis/NAV, settlement and smile expectations afresh through the current code, then calls the existing protected momentum integration. It checks literal independently worked expectations and never refreshes a baseline. Sealed replay additionally checks the archived code and numerical environment; it is not a substitute for running old inputs through newly changed code.
