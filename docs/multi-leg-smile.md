# Hedged long/short smile packages

`iv-smile-relative-value-v1` extends the existing smile strategy with a cheap long/rich short pair. It runs through the same options application, Backtest chronology, pending targets, BacktestPortfolio and authoritative Portfolio as funded options, short options and hedges. Native inputs retain DataRepository, typed query/request objects, accept dispatch and the configured visitors. There is no package account, alternate simulator, direct backend reader or new optimizer.

The initial products remain European, linear, cash-settled options in one account/price/settlement currency. Each entry pair has the same canonical underlying/underlying venue, expiry and right. Cash-equity hedge units and their separate research financing follow [delta hedging](delta-hedging.md). American/physical/inverse/multi-currency products, cross-right/expiry packages and unsupported collateral offsets are rejected.

## Enable the complete workload

Use the existing `funded-options-v1` spec with complete `capital_policy` and `hedge_policy` from [short-option capital](short-option-capital.md) and [delta hedging](delta-hedging.md). Add this complete package policy:

```json
{
  "model_id": "sequential_option_package_v1",
  "ordering": "long_sales_short_covers_buys_short_sales_then_symbol",
  "execution_schedule": "one_leg_per_available_event",
  "failure_policy": "cancel_remaining_unwind_actual",
  "reentry_after_failure": "halt_new_packages_for_run",
  "unwind_delay_seconds": 1,
  "unwind_cancel_after_seconds": 4,
  "capital_model": "standalone_additive_v1",
  "hedge_model": "actual_positions_existing_policy",
  "max_active_packages": 1,
  "applicability": "research_assumption"
}
```

Every field is required and frozen. Unknown IDs, atomic/simultaneous execution, netting, invalid delays and incomplete models fail before account execution. Simultaneous exchange execution is not claimed. This version supports sequential research execution only.

Keep the full existing [smile recipe](iv-smile-research.md), changing `schema` to `iv-smile-relative-value-v1`, `max_positions` to 2, and declaring at least one eligible cheap/rich candidate pair and its reference symbols. `contracts` is the positive contract count for each strategy leg; signed targets are +contracts for cheap and −contracts for rich. Lot sizes, multipliers and all costs remain in code and declared instrument/account rules. Every candidate must have supported short-right and hedge admission, even if a particular run generates no rich signal. The old `iv-smile-residual-v1` recipe remains supported.

The existing contemporaneous quadratic reference fit, explicit curves, peer exclusion, warmup, residual thresholds, observation age/skew and numerical provenance are reused. Entry requires a residual at or below −entry_residual and another at or above +entry_residual. The eligible pair is selected deterministically by nearest expiry, cheap symbol and rich symbol. Current signal inputs must be available at the decision cutoff; future packets cannot revise earlier fits or targets.

```sh
python -m algoFarmBT.backtests.execute_momentum_backtest options --duckdb /absolute/native.duckdb --spec /absolute/spec.json --recipe /absolute/recipe.json --output /new/absolute/run
```

## Group contracts and execution

Existing ContractTarget records add `group_id`, persistent `package_id`, `leg_id`, `group_action` and `related_group_id`. Ordinary signed contract quantity, decision time, earliest execution and cancellation time remain unchanged. All legs of a group have unique symbol/leg identities and shared timing, action, package and relationship. Entry requires a complete signed pair. An initial entry has group_id=package_id and no parent. Exit/unwind targets have quantity 0 and reference a known prior action for owned package legs. A roll exit retains the old package; its later-expiry replacement has a new package ID and references that roll exit.

Explicit IDs remain unchanged. Recovery, hedge and liquidation generators reserve distinct run-local IDs against declared and generated targets; package order association also checks the actual symbol. Internal names cannot overwrite a user leg or attach its identity to a different asset.

Explicit grouped targets use the ordinary `options --targets` interface and saved target definitions. Under a package policy, ungrouped option targets are rejected before account execution. Grouped targets without a supported policy are also rejected. Whole-group structural validation precedes execution; actual ownership/admission is checked at the event cutoff. Another package cannot supersede an actual or pending package. A stale old exit cannot close or cancel a later owner of the same contract.

One next leg can execute per group at an available event. Priority is long sales, short covers, long purchases, short sales, then symbol. A fresh post-decision quote update for that leg, adequate bid/ask size, price precision and actual costs are required. Missing next-leg packets wait until the declared group deadline; cancellation runs on the common event clock even if no packet arrives exactly then. Each fill posts through the existing Portfolio path. A failed later leg does not roll back an earlier fill.

Capital uses existing standalone additive option and underlying requirements, with no package offsets. Before each real fill, Portfolio checks current cash, premiums, fees, all actual partial legs, existing hedge positions, restricted proceeds and reserves. Pending option or hedge intents grant no cash, collateral, exposure or netting credit. Cash is not pre-reserved for unfilled future legs under this sequential model; the next leg can fail its real capital check, leaving actual partial exposure. This assumption is explicit in the named policy. Short-option permission does not authorize underlying borrowing.

Any group failure cancels its remaining legs and halts new package entries for the rest of the run. Actually held package legs receive delayed unwind targets. Failed unwinds retain real holdings and can retry with the declared positive delay/deadline while executable; boundary or missing-price failures remain obligations. Existing hedging measures actual signed option fills and underlying units throughout partial entry, exit and recovery. A desired completed pair or a pending hedge is never substituted for holdings.

Account maintenance and mandatory settlements take precedence over strategy intent. The existing persistent reduce-only, long-sale-before-cover liquidation and signed insolvency behavior are retained. Capital cancellation of a partial group also invokes its entry halt. Forced capital orders remain the existing account orders; package reporting attributes their posted leg P&L to the actual opening owner. Borrow/funding/cash-interest inputs and causal rounding are unchanged from the hedge model.

## Exits, rolls and boundaries

Convergence closes the actual package when every held long residual has reached −exit_residual and every held short residual has reached +exit_residual. An executable-price loss limit on either leg exits the package: a long compares bid value with actual acquisition basis; a short compares ask cover cost with its actual net premium basis. Holding time starts at each real fill, so the first actual leg can trigger the package limit. Stop, expiry/roll and time limits do not depend on having a usable current fit.

Limits and convergence can cancel an unfinished entry and close only its actually held legs. Already pending exits/unwinds remain pending rather than being rescheduled perpetually. Rolls first close the old actual legs, then consider a strictly later eligible expiry. A failed old close retains that position and prevents replacement entry. Each remaining leg settles independently at its actual published cash fixing; zero and nonzero outcomes do not erase other option or hedge obligations.

Terminal marks do not invent liquidation. If a delayed action cannot execute before cancellation/expiry/run end, the decision is reported as censored and actual exposure remains. Leave enough real subsequent quote events for both sequential option exits and delayed hedge closure. `package.status=closed` means its option legs are flat; a shared hedge can still be open, and the account can remain incomplete or insolvent.

## Saved profiles, studies and replay

Existing account profiles add model `research_package_option_account_v1`. Parameters are `initial_cash`, `cash_quantum`, empty initial holdings/allocations, and complete `capital_policy`, `hedge_policy`, `package_policy`. Validity/evidence must declare research assumptions. The existing allocation kind adds `smile_pair_fixed_contracts_v1` with `contracts` and `max_positions=2`. Account-owned policies and allocation values cannot be changed by run overrides. These are model extensions within the existing repository/profile schema; no new migration is required.

Publish, preview and run through the existing definitions interface. Recipe, group/capital/hedge/fit settings, profiles, targets, native input identity, source and numerical environment are frozen. File and database definitions agree financially. The existing study-template workflow carries the complete definition into ordinary child runs, with parent/child registry identities, seals and offline receipts preserved. Native replay works after the original database is removed. Changed sealed inputs or numerical/source identity reject replay. Registry reconciliation indexes verified artifacts and never recomputes accounts.

Option studies support v2 independent-reset holdout, rolling and expanding windows with either a frozen recipe or the existing bounded `training_rank` candidate selection. Capital, costs, universe, contract sizing, pricing/curve assumptions and fold accounting stay fixed during comparison. Threshold/model choices are selected only from the declared training trials, with the existing objective, minimum complete training days, hash tie-break, budget and failure policy. Training/selection cutoffs and every trial remain visible. Evaluation quotes cannot influence an earlier selection. Contemporaneous peer fits during evaluation are causal signal observations, not evaluation-trained hyperparameters. Continuous accounts and v3 option grid search are unsupported in this delivery; existing spot workflows are unchanged.

## Evidence and verification

`result.json` retains group targets and actual group history alongside ordinary fills, capital, financing, settlement and obligations. `packages.json` is exactly the canonical `research.json` packages section. It includes identities, partial/failed/completed group states, actual positions, option leg/package P&L, premiums, fees, capital/carry, fit inputs, aggregate actual Greeks and approximate attribution. Existing workbook projections add Package Summary, Packages, Legs, Events, Orders, Fills and Policy sheets. Registry summaries retain package counts/model/P&L plus the same sealed artifacts.

Per-package P&L comprises its posted option legs. Underlying hedge P&L and financing are shared account components and are not fabricated as separate package accounts. Package option totals + underlying + financing + explicit currency valuation rounding reconcile exactly to Portfolio's change in NAV. Missing current valuation stays unavailable, with named last-known evidence retained; closed known option P&L remains known. Greek approximation retains an explicit residual containing underlying, costs, fills, financing and model error. It does not claim isolated volatility alpha.

The synthetic rich/cheap case buys the cheap call for400+1 fee, sells the rich call for987−1, later sells the cheap for795−1 and covers the rich for591+1. Option P&L is393+394=787. Its real two-unit underlying hedge costs2 in fees, producing785 account P&L,6 total fees and20785 final cash from20000. The failed-second-leg case retains its first fill/hedge until actual unwind and ends at19994,−6 P&L and4 fees. The insolvency stress retains−112122 cash,−112912 NAV and112122 debt instead of clipping losses.

The existing one-command regression includes combined package, partial failure, mixed settlement and insolvency replay scenarios, then runs protected real momentum into a fresh directory:

```sh
python tests/run_options_regression.py --momentum-fixture /absolute/path/to/momentum-hourly-btc50-v1 --output /new/absolute/output
```

Use the supported project environment and isolated integration-test database. Never refresh the protected baseline:284 fills,169 equity marks,51.57 fees,10011.73 final equity. Keep package source fixed while financial checks execute.
