# Allocation and account profiles

Ticket [#23](https://github.com/abhishekvijaykumar94/algoLibs/issues/23) extends the
immutable profile resolver from #22. The following caller contracts were traced
before adding selectors.

## Existing behavior and smallest compatible extension

Prepared momentum uses `MomentumRecipe.symbol_budgets`, `weight_caps`,
`allocation_policy` and `rebalance`. `_State.update` sizes each causal forecast
using its budget, positive forecast, volatility target/realised volatility and
optional regime/breaker multipliers, then caps and rounds the weight down. It
does not redistribute unused budgets. `MomentumStrategy` emits existing
`SpotTarget` objects. `Backtest.from_prepared` schedules them and the existing
`BacktestPortfolio` resolves quantities, cash constraints, costs and rebalances.
It does not call the legacy `AllocationStrategy` to calculate those weights.

The quote moving-average example constructs `NaiveAllocationStrategy(capital,
buffer, max_tickers)`. Its existing implementation uses a fixed allocation based
on initial capital/max tickers (or the buffer-derived minimum), limited by current
cash minus the buffer; it returns a fraction of current cash. It is not a
maximum-count guard on simultaneous holdings. `BacktestPortfolio.process_signal`
uses this allocator and the existing affordability search. This path accepts
the existing legacy quote broker and numerical contracts.

`Portfolio.__init__` initializes cash and an empty `current_holdings` dictionary.
Prepared execution likewise constructs a fresh portfolio from `SpotRunSpec`.
Neither public backtest constructor accepts starting positions with corresponding
cash, acquisition price, cost basis and mark state. Direct mutation of holdings
or fabricated opening trades would bypass that contract. Desired initial
allocations and starting holdings are therefore unsupported requests, and must
be rejected explicitly rather than interpreted as signal budgets. A future
starting-position enhancement needs a validated opening ledger/valuation state,
cash reconciliation and report/audit support through Backtest/Portfolio.

The extension reuses `backtest.profile_version`, immutable publication,
`BacktestProfileQuery`/`BacktestProfileObject`, repository visitors, and the
definition resolver. An additive application migration expands the supported
profile kinds. No old migration or published profile/definition is rewritten.
Profiles map supported identifiers to the current sizing/account implementations;
they do not store formulas or Python import paths. Existing candidate validation
continues to reject changes to budgets, caps, allocation, rebalance and
annualisation across a comparison. New allocation algorithms and starting-position
engine work remain outside this ticket.

## Supported profile models

Profiles retain the key/version/name/checksum, scoped venue/product/currency,
nonoverlapping validity periods and evidence contract documented in
[execution profiles](execution-profiles.md). A single period must cover the run.

| Kind | Model ID | Product/currency | Period parameters |
| --- | --- | --- | --- |
| allocation | `long_only_budget_capped_no_redistribution_v1` | spot / matching run currency | `symbol_budgets`, `weight_caps`, `rebalance` |
| account | `cash_spot_account_v1` | spot / matching run currency | `initial_cash`, `cash_quantum`, `initial_holdings: {}`, `desired_initial_allocations: {}` |
| allocation | `legacy_naive_v1` | equity_delivery / INR | `cash_buffer`, `max_tickers` |
| account | `legacy_quote_cash_account_v1` | equity_delivery / INR | `initial_cash`, `cash_quantum: null`, `initial_holdings: {}`, `desired_initial_allocations: {}` |

Exact decimal strings or integers are required for money/weights. Budgets and
caps have unique matching symbols, `0 < cap <= budget <= 1`, and total budgets
at most one. Rebalance must be a boolean; changing its value preserves the
existing target semantics. The legacy max-ticker parameter is a positive integer,
and the nonnegative cash buffer must be smaller than initial cash. The legacy
account uses its existing unquantized cash contract; selecting a cash quantum is
rejected, rather than silently ignored. Borrowing, shorting, additional allocation
algorithms and arbitrary import paths/formulas are not supported selectors.

### Cash-only 50/25/25 momentum example

Allocation configuration:

```json
{
  "model_id": "long_only_budget_capped_no_redistribution_v1",
  "scope": {"venue_id": 1, "product": "spot", "quote_currency": "USDT"},
  "periods": [{
    "valid_from": null, "valid_to": null, "status": "research_assumption",
    "evidence": {"source_id": "research-account", "sha256": null, "observed_at": null,
      "applicability": "research", "note": "Declared research signal budgets; not opening holdings."},
    "parameters": {"symbol_budgets": {"BTCUSDT": "0.50", "ETHUSDT": "0.25", "SOLUSDT": "0.25"},
      "weight_caps": {"BTCUSDT": "0.50", "ETHUSDT": "0.25", "SOLUSDT": "0.25"}, "rebalance": true}
  }]
}
```

Account configuration uses the same scope, period and evidence structure with
`model_id: "cash_spot_account_v1"` and parameters:

```json
{"initial_cash":"10000","cash_quantum":"0.01","initial_holdings":{},"desired_initial_allocations":{}}
```

Publish using the existing profile commands, then select explicit versions:

```sh
algofarm-bt-spot definitions migrate
algofarm-bt-spot profiles publish --key btc50-budgets --version 1 \
  --name 'BTC50 ETH25 SOL25 signal budgets' --kind allocation --config allocation.json
algofarm-bt-spot profiles publish --key usdt-cash --version 1 \
  --name 'USDT cash account' --kind account --config account.json
```

`references.json`:

```json
{"allocation":{"key":"btc50-budgets","version":1},"account":{"key":"usdt-cash","version":1}}
```

```sh
algofarm-bt-spot definitions publish --key momentum-btc50 --version 1 \
  --name 'Cash-only BTC50 momentum' --snapshot "$QUALIFIED_PRICES" \
  --spec spec.json --recipe recipe.json --profiles references.json
algofarm-bt-spot momentum --definition momentum-btc50 --definition-version 1 \
  --dry-run --output preview
algofarm-bt-spot momentum --definition momentum-btc50 --definition-version 1 \
  --resolved-definition preview/resolved-definition.json --output run
```

Allocation profiles own the recipe's allocation policy/budgets/caps/rebalance;
account profiles own initial cash and cash precision. Account currency must match
the run's declared currency; incompatible profiles fail. Original imported
recipe/spec text remains available separately. All selected profiles are embedded
in the immutable definition, and explicit overrides cannot replace profile-owned
values. Non-owned signal parameters retain their existing override contract.

The preview's `allocation_account` section and existing research run-details
context state the resolved cash/precision, signal budgets/caps, rebalance flag,
empty desired initial allocations and empty actual initial holdings. Signal budgets
are sizing limits. The first eligible causal signal and existing execution rules
determine actual purchases; 50% BTC is not purchased simply because its budget is
50%. Successful runs retain these details and the original profile evidence in
their sealed artifacts. Exported definitions replay without the configuration DB.

### Legacy quote example

Use `legacy_naive_v1` with `{"cash_buffer":"1000","max_tickers":5}` and
`legacy_quote_cash_account_v1` with
`{"initial_cash":"100000","cash_quantum":null,"initial_holdings":{},"desired_initial_allocations":{}}`.
Both require scope `equity_delivery`/`INR` and the actual canonical venue. Select
their published versions with the quote module's `--profiles references.json`.
The existing canonical equity/INR metadata checks from #22 also apply here.

`--output` freezes `allocation-account.json` before Backtest construction/trading
and includes it in the existing research/workbook run details. Replay with
`--setup-file allocation-account.json`; no configuration database is needed, but
the quote source and its canonical reference metadata are still required. Replay
revalidates embedded profile versions/parameters, identities and run bounds.
When a brokerage profile was also selected, supply its separate
`--broker-profile-file broker-profile.json` to replay those costs too. With no
profile selectors the original quote example's defaults remain in effect.

## Repeatable verification

`tests/test_allocation_account_profiles.py` exercises the public spot/quote
commands and real PostgreSQL/DuckDB visitors. The independent integer ledger
audit now uses the run's cash quantum, retaining its separate rational-arithmetic
checks of fills, positions, basis, fees and equity.

`tests/run_real_momentum_integration.py` retains the protected hourly BTC/ETH/SOL
fixture and fixed economic baseline. The profile-backed definition uses a new
explicit version containing cost, venue, allocation and account profiles. The
earlier cost/venue-only published version remains immutable. All five ordinary,
file and offline modes must produce the same financial fingerprints, while
profile previews/reports explicitly show cash-only initialization and 50/25/25
signal budgets. No historical grid or new optimization experiment is performed.
