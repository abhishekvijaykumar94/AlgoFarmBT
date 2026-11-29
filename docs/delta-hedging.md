# Delta hedging in the option account

An optional `hedge_policy` in the existing `funded-options-v1` spec enables underlying hedges. Omission preserves existing funded/short-option behavior. The same application → Backtest → delayed quote targets → BacktestPortfolio → Portfolio path handles every option and hedge Trade. Portfolio remains the sole account. Native inputs still use DataRepository → typed request/query objects → accept → configured visitor; snapshots, saved definitions, reports and registry reuse existing interfaces.

## Supported policy and products

`option_delta_hedge_v1` supports spot delta per option unit with existing Black-Scholes-Merton analytics, explicit constant risk-free/dividend curves and their source/knowledge time. Contracts remain European, linear and cash-settled in one account/price/settlement currency. Hedge instruments are canonical cash-equity units (`equity_delivery`, multiplier1), with declared lot/tick/fee/slippage economics validated against native metadata. Leveraged, inverse, futures, physical delivery and multi-currency hedge products are rejected. Pricing dividend yield is an analytical input; discrete corporate-action/dividend cash flows and borrow recalls are not modeled in this research version.

Per underlying, aggregate delta is signed actual option contracts × contract multiplier × per-unit delta, plus actual underlying units. The multiplier is applied once. `target_net_delta` and `rebalance_threshold` are in underlying units for each declared underlying, not portfolio currency notionals. Desired underlying units are rounded toward zero to the declared quantity step. All traded options must have a declared supported hedge underlying; unrelated untraded reference contracts can remain in the universe.

The controller observes actual fills/holdings at available event cutoffs. It never substitutes intended option/hedge quantities for holdings. Eligible midprices and underlying observations must satisfy the explicit age/skew limits and curve knowledge bounds. Missing or invalid analytics retain an unavailable-exposure reason and do not create a new hedge. Model/environment, contract, actual quantities, input quotes and cutoffs are retained. Delta/gamma are per price unit; existing vega/rho percentage-point and theta calendar-day conventions are preserved.

Hedge intents use positive execution delay, cancellation and the existing full-fill-or-cancel bid/ask path, with adverse slippage/ticks, actual size and fees. Pending valid hedges are not rescheduled on every packet. Actual option-position changes cancel obsolete pending hedges before underlying execution. Reversals first close actual underlying units, then make another delayed decision from the resulting holdings. Rejected or unfilled hedges preserve real residual exposure and can retry at later events. Ordinary option strategy callers retain their option-position/pending-order interface; an existing smile-strategy smoke test proves the same account route with hedges.

The run retains terminal marks and does not invent a terminal liquidation. Leave enough actual quote events after an option exit for its delayed hedge close. A live hedge at the boundary remains a position, with its exposure and valuation quality visible.

## Explicit financing and capital

`underlying_cash_financing_v1` is a research assumption with no production/exchange-margin claim. Long hedges pay cash and fees from available capital after all existing option and hedge reserves. Short underlying units require the separate `research_cash_secured_borrow_v1` model and a positive assumed borrow-unit limit per underlying. `short_model=reject` with limit0 rejects that direction. Short-option margin alone never authorizes an underlying borrow.

For an underlying short, gross sale proceeds remain restricted in Portfolio. Risk notional is quantity × the larger of observed mark and adverse executable cover ask, rounded upward to currency precision. Opening/maintenance collateral fractions apply to that notional; cover fees are reserved through the same configured cost rule. Requirements and proceeds are added independently to option capital without offsets. Opening cash, fees and reserves are projected before committing a Trade. NAV is cash plus signed option and underlying value; neither restricted collateral nor debt memos are subtracted again.

The existing account maintenance interface runs at available chronological events. Breach/missing required capital state enters persistent reduce-only mode and requests delayed real liquidation. Priority is long sales before short covers, then symbol order. Model-specific liquidation delay is explicit. Missing/stale prices retain actual positions/last-known marks and unknown current valuation; no fill price is fabricated. Funding failures preserve cover obligations. A real long sale can pay its own fee from proceeds and reduce existing debt.

Borrow/funding/cash-interest rates are explicit nonnegative fixed annual research inputs, including explicit zeros. ACT/365F accrual uses elapsed event time and the prior actual event's short-unit notional, negative cash and positive cash, respectively. `positive_cash_balance` includes restricted cash as a declared research interest assumption. A newly arrived mark cannot reprice the preceding interval. Cumulative fractional accrual is retained before posting: costs round up and credits down to currency precision. Financing is posted once to Portfolio cash and realized P&L, separately from execution fees. Warmup history before the trading start cannot earn interest or incur account costs. Unpayable costs record actual negative cash, debt and insolvency with source-event references; unpaid covers retain the real position.

## Complete example

Add this complete object as `hedge_policy` to the ordinary option spec. Every shown parameter is required; unsupported IDs, units, products, financing and underspecified policies fail closed. The dates/source names illustrate explicit synthetic research assumptions, not historical venue verification.

```json
{
  "model_id": "option_delta_hedge_v1",
  "delta_convention": "spot_delta_per_option_unit",
  "target_net_delta": "0",
  "rounding": "toward_zero",
  "rebalance_schedule": "every_available_event",
  "rebalance_threshold": "1",
  "max_observation_age_seconds": 1,
  "max_frame_skew_seconds": 1,
  "execution_delay_seconds": 1,
  "cancel_after_seconds": 4,
  "failure_policy": "retain_exposure_retry_next_event",
  "price_source": "mid",
  "pricing_model": "black_scholes_merton",
  "risk_free_rate": "0",
  "dividend_yield": "0",
  "curve_source": "synthetic-flat",
  "curve_observed_at": "2025-12-31T23:58:20+00:00",
  "instruments": [
    {
      "symbol": "UNDERLYING",
      "instrument_id": 2,
      "venue_id": 1,
      "product": "equity_delivery",
      "currency": "USD",
      "multiplier": "1",
      "quantity_step": "1",
      "tick_size": ".01",
      "fee_rate": "0",
      "fixed_fee": "1",
      "slippage_bps": "0",
      "effective_from": "2025-12-31T23:58:20+00:00",
      "known_at": "2025-12-31T23:58:20+00:00"
    }
  ],
  "financing": {
    "model_id": "underlying_cash_financing_v1",
    "short_model": "research_cash_secured_borrow_v1",
    "borrow_limit_units": "1000",
    "opening_collateral_fraction": "1",
    "maintenance_collateral_fraction": ".75",
    "liquidation_delay_seconds": 1,
    "borrow_rate_annual": "0",
    "funding_rate_annual": "0",
    "cash_interest_rate_annual": "0",
    "year_basis": "act_365f",
    "carry_schedule": "every_available_event",
    "borrow_notional_basis": "prior_event_mark",
    "cash_interest_basis": "positive_cash_balance",
    "unfunded_obligations": "negative_cash_records_debt",
    "applicability": "research_assumption"
  }
}
```

Select the ticket28 `capital_policy` independently when opening short options. Its admission and collateral rules remain distinct from the underlying borrow model. Starting accounts remain cash-only with no initial holdings or desired initial allocations.

## Saved configuration and replay

Use existing `profiles publish --kind account` with model `research_hedged_option_account_v1`, option-workflow scope and explicit venue/currency. Its period parameters are `initial_cash`, `cash_quantum`, empty `initial_holdings`, empty `desired_initial_allocations`, `capital_policy` (null or a complete supported option model) and `hedge_policy`. Period evidence/status must declare research assumptions. The same immutable key/version and repository visitor route is used; no new database migration is needed. Frozen profile-owned settings cannot be replaced by a run override.

Publish a signed-target definition using the existing `definitions publish --snapshot ... --spec ... --targets ... --profiles ...` route. Preview with `options --definition KEY --definition-version VERSION --dry-run --output NEW_PREVIEW`, then execute using its `--resolved-definition`. Definitions also support the existing recipe caller; package/relative-value composition remains ticket30. Explicit-target definitions retain ordinary frozen replay and the existing clear rejection from recipe-only study templates.

Resolved previews pin the effective model, profile, targets, code/data identities and numerical environment. `options --replay RUN --output NEW` verifies frozen native inputs and matching code/numerical versions before recomputing the same account. Reconciliation of an offline registry receipt only indexes verified artifacts and never reruns the account.

## Evidence and financial checks

`result.json` retains actual fills/orders, all quantities/bases, account capital, hedge observations and financing events. `hedge.json` is the same canonical `research.json` hedging section, including raw model inputs, actual residual delta, intended rounding residual, actual hedge orders/fills, carry, and option/hedge/financing P&L. Currency valuation rounding is an explicit reconciliation item. Unknown current valuations keep named last-known evidence and quality flags. Approximate Greeks are not an accounting ledger or a claim of isolated volatility alpha.

The existing workbook adds Hedge Exposure, Inputs, Orders, Fills, Financing, PnL and Policy sheets; account capital sheets and legacy summary quality rules remain in place. Registry summaries preserve hedge/carry components and effective snapshots. No insolvent outcome or liability is clipped away.

The existing one-command regression now runs independently worked funded/short/smile/hedge/carry/debt replay cases, then the protected real momentum fixture into a fresh output directory:

```sh
python tests/run_options_regression.py --momentum-fixture /absolute/path/to/momentum-hourly-btc50-v1 --output /new/absolute/output
```

Use the supported project environment and the isolated test database required by the existing harness. It never refreshes the protected baseline:284 fills,169 equity marks,51.57 fees,10011.73 final equity. Representative hedge expectations are9985.08 cash/−14.92 P&L/4 fees for the funded put hedge,9984.94/−15.06/4 for the borrowed call hedge, and9990.45 cash including5.37 interest for the seven-day cash-interest example. All financial posts and reconciliation use the same Portfolio.
