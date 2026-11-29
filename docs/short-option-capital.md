# Short-option research capital

This is a declared research stress model, not verified exchange margin. The supported implementation is `research_option_stress_cash_v1`. The default funded option account remains long-only; signed short targets require this complete, validated policy before any account mutation.

## Products and inputs

European linear cash-settled calls/puts in one account/price/settlement currency. Explicit `admitted_short_rights` selects calls and/or puts; `naked_risk=declared_stress_only` explicitly admits standalone risk, including unbounded calls, within the named research model. Unsupported styles, currencies, policy IDs and offsets fail closed. No multi-leg or underlying offsets are used.

Required numeric inputs: opening and maintenance multipliers (opening ≥ maintenance >0), minimum currency cash per contract >0, nonnegative up/down underlying stress fractions (down ≤1), nonnegative underlying stress addon fraction, and positive integer liquidation delay. Rate/IV calibration is not inferred by this capital model. Quotes/underlying marks must be known and fresh at opening; their actual timestamps/prices are retained.

For each short position, with absolute contracts Q and multiplier M, compute the worst intrinsic payoff at S*(1+up) and S*(1-down). Unit stress is the larger of the adverse executable cover ask and worst intrinsic plus S*addon. Risk notional is max(Q*minimum cash per contract, Q*M*unit stress). Opening/maintenance requirements are risk notional times their respective multipliers, rounded upward to currency precision. All positions are summed independently.

## Premium, fees and NAV

Positive gross opening premium is restricted and released pro rata only on a real cover/settlement. It cannot fund new risk. The financial cost basis remains net premium after entry fees, so realized P&L is correct independently of collateral. Collateral/proceeds memos live in the same Portfolio as the authoritative cash/holdings/trade ledger.

Restricted cash is gross remaining short proceeds + opening risk requirement + cover-fee reserve + per-live-symbol settlement-fee reserve. Cover-fee reserve uses the existing configured option brokerage on stressed risk notional; long positions reserve their settlement fee. Opening checks project cash, fees, signed holdings and all reserves atomically before committing the Trade. Long purchases cannot spend restricted cash. Risk-reducing covers use actual cash and release their own collateral in the same post; they do not require new opening margin.

Available cash is cash minus restricted cash and may be negative; spendable buying power is max(0, available cash). NAV is cash plus signed observed option value. Restricted cash is not subtracted a second time. Entry/cover/settlement fees remain real ledger costs.

## Maintenance and liquidation

At each available chronological market/lifecycle event, compare cash with gross restricted proceeds + maintenance risk + cover/settlement fee reserves, and inspect signed NAV. A breach enters persistent reduce-only mode for the remainder of the run and requests liquidation. Priority is long sales then short covers, each sorted by symbol. Liquidations use the same delayed contract-target/FOK execution path, next actually eligible quotes, adverse ticks/slippage and configured fees. No retrospective or fabricated prices are permitted. Missing quotes/size or insufficient cash preserve positions and log outcomes; pending liquidation orders are not rescheduled every frame. An ordinary pending close is reused only when it is eligible no later than the required liquidation and remains valid through that liquidation window; otherwise the capital action supersedes it.

`maintenance_action=reduce_only_and_liquidate`, `maintenance_schedule=every_available_event`, `liquidation_priority=long_sales_then_short_covers_symbol`, `close_funding=cash_only`, `offset_policy=none` are the initial supported policies.

## Settlement, missing state and insolvency

`settlement_funding=negative_cash_records_debt`: published cash settlement is mandatory and idempotent. A short's cash payoff is negative; the holding/proceeds/reserves are released exactly once. If cash cannot fund payment/fee, negative cash records the unpaid debt, with an explicit obligation and insolvent status. Debt is already in cash/NAV and must not be subtracted again. A real long sale may pay its fee from sale proceeds and reduce existing negative cash without adding debt. Market covers without cash do not fabricate credit/fills; the actual short obligation remains.

`missing_state_policy=retain_last_known_incomplete`: missing/stale state never deletes a holding or its obligation. Retain last known valuation with timestamps and explicit incomplete/current-NAV-unavailable evidence; prohibit increasing risk and attempt liquidation only on valid available quotes. No successful current valuation is claimed from stale marks. Negative equity is retained. A flat, debt-free account after a breach can complete in restricted mode; unresolved liquidation/valuation or debt remains explicitly incomplete/insolvent.

## Caller route and first proof

Application `options` → existing Backtest._run_options → BacktestPortfolio.process_contract_target → Portfolio.update_holdings / settle_option. The model is a pure requirement calculator behind this account interface. Data remains DataRepository → typed requests/accept → configured visitors. Existing result/report/Excel/registry exports are extended; no second account, simulator or backend access path is introduced.

First public runner fixture: sell1 CALL at1.90, multiplier100, fee1; cover at4.10, fee1. Cash ends9778, realized P&L−222, fees2. At entry, cash10189, marked liability200 and NAV9989. With S100/K100, up/down20%, addon5%, minimum100, opening1/maintenance0.75: opening requirement2500, maintenance1875, gross proceeds190, cover reserve1, restricted2691 and available7498. Full cover releases all collateral. These are independently worked expectations.

Test seams remain the agreed public application runner/artifacts and focused public Portfolio posting interface. Verification includes: insufficient capital/fees, partial covers, explicit reversals, real maintenance liquidation, missing quotes, short settlement/duplicates/debt, immutable profiles/configuration and frozen replay/indexing, plus funded/smile/spot/equity and protected momentum regressions. One independent review follows passing required checks; accepted findings get red/green remediation. No commit/push/main DB migration or tracker state change is inferred.

## Saved accounts and runs

Use the existing `profiles publish --kind account` route with model ID `research_option_stress_cash_account_v1`, option product scope, explicit venue/currency and `research_assumption` validity/evidence periods. Its parameters are `initial_cash`, `cash_quantum`, empty `initial_holdings` / `desired_initial_allocations`, and the complete `capital_policy` below. The account profile owns that policy; frozen definition overrides cannot change it. Existing funded account profiles retain their long-only behavior.

The `funded-options-v1` run spec accepts an optional `capital_policy`. Omission keeps the funded long-only contract. An illustrative complete research policy is:

```json
{
  "model_id": "research_option_stress_cash_v1",
  "admitted_short_rights": [
    "call",
    "put"
  ],
  "naked_risk": "declared_stress_only",
  "opening_multiplier": "1",
  "maintenance_multiplier": ".75",
  "minimum_cash_per_contract": "100",
  "stress_up_fraction": ".20",
  "stress_down_fraction": ".20",
  "stress_addon_fraction": ".05",
  "premium_treatment": "restrict_gross_open_proceeds",
  "offset_policy": "none",
  "maintenance_schedule": "every_available_event",
  "maintenance_action": "reduce_only_and_liquidate",
  "liquidation_priority": "long_sales_then_short_covers_symbol",
  "liquidation_delay_seconds": 1,
  "close_funding": "cash_only",
  "settlement_funding": "negative_cash_records_debt",
  "missing_state_policy": "retain_last_known_incomplete",
  "applicability": "research_assumption"
}
```

Explicit targets use signed contract quantities and require an actual zero-quantity close before reversing. Publish them using `definitions publish --snapshot SNAPSHOT --spec SPEC --targets TARGETS --profiles REFERENCES` with the ordinary key/version/name arguments. The existing option definition schema uses `workflow_kind=option_targets`, `recipe=null` and `options.targets`; recipe definitions retain their existing workflow. Preview with `options --definition KEY --definition-version VERSION --dry-run --output PREVIEW`, then execute with `--resolved-definition PREVIEW/resolved-definition.json` into a new output directory. Only the new forward migration 008 extends the workflow constraint; do not migrate a main database as part of a backtest.

The resolved definition and native snapshot pin the complete account profile, effective policy, targets, code and data identities. `options --replay RUN --output NEW` verifies those frozen inputs and matching source before recomputing the same account. Native reads still dispatch through repository requests/visitors. Registry receipt reconciliation only indexes verified artifacts; it does not execute the account again.

Existing recipe-based option study templates can select this account profile. Explicit-target definitions support ordinary frozen replay; recipe-based chronological templates reject them clearly. Multi-leg netting, delta hedging and short selection by the IV-smile strategy remain the later tickets' scope.

## Evidence and regression command

`result.json` retains the actual signed fills, lifecycle, capital history/events, run status and outstanding obligations. `report.json` includes final capital/reserves, liabilities, debt and valuation quality. The canonical `research.json` adds the `option_capital` section; Excel projects it to Option Capital, Capital Positions, Capital Events, Capital Policy and Option Obligations. Current NAV/returns are unavailable when the retained mark is stale; last-known values keep their timestamps and explicit quality labels. Affected periods are ineligible for current return statistics. Insolvent losses and debt are never clipped.

The existing regression wrapper runs independently worked funded-option, smile and short scenarios, plus the protected real momentum fixture into a fresh destination:

```sh
python tests/run_options_regression.py --momentum-fixture /absolute/path/to/momentum-hourly-btc50-v1 --output /new/absolute/output
```

Use the repository's supported environment and isolated test database when required by the momentum harness. The wrapper never updates the momentum baseline (284 fills, 169 marks, 51.57 fees, 10011.73 final equity).
