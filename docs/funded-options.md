# Funded European option backtests

The existing public runner supports explicit contract targets for fully premium-funded, long-only European linear cash-settled options. It uses the existing `Backtest -> BacktestPortfolio -> Portfolio` account, Brokerage interface, canonical reporting/Excel writers and run registry. There is no separate options ledger. Short options, hedges, packages and fitted-smile studies belong to subsequent tickets; their requests are not implicitly enabled by the signed legacy ledger.

## Execute and replay

```sh
algofarm-bt-spot options --duckdb /absolute/input.duckdb \
  --spec /absolute/options.json --targets /absolute/targets.json \
  --output /absolute/NEW-output
algofarm-bt-spot options --replay /absolute/NEW-output \
  --output /absolute/ANOTHER-output
```

The module invocation is `python -m algoFarmBT.backtests.execute_momentum_backtest options ...`. The source is read-only. Output paths must be new. Replay accepts only its sealed source directory and output, verifies its complete inventory, requires matching pinned source code, and executes through the native snapshot repository visitor. It does not need the original DuckDB file or PostgreSQL. A deterministic source archive is included for deliberate use of the matching code version.

## Required specification

The JSON object has these explicit fields (unknown fields are rejected):

- `schema`: `funded-options-v1`.
- UTC-aware `start`, `end`, and positive integer `interval_seconds` (report sampling convention; observations can be irregular).
- Decimal-string `initial_cash`, `cash_quantum`, and one `quote_currency`.
- `contracts`: the immutable contract declarations below.
- `execution_profile`: `research_option_quote_fok_v1`.
- Decimal-string `fee_rate`, `fixed_fee`, `settlement_fee`, `slippage_bps`.
- Nonnegative integer `max_quote_age_seconds` and a nonempty list of explicit research `assumptions`.

Each contract requires `symbol`, canonical `instrument_id`, `venue_id`, `underlying_id`, `underlying_venue_id`, `right` (`call`/`put`), decimal-string `strike`, UTC-aware `expiry`, `settlement_time`, `effective_from`, `known_at`, `style=european`, `settlement=cash`, `linearity=linear`, decimal-string `multiplier`, `quantity_step`, `tick_size`, and `currency`. All contracts must share the account currency. Terms must be effective and known at run start; already-expired contracts are rejected. The metadata declaration is a frozen research input, not an inference of past knowledge from current metadata. Canonical option/underlying and venue listing evidence must cover the trading window, and supplied creation/knowledge times cannot be in the future.

Quantity is contracts. The multiplier specifies economic units per contract; the quantity step only restricts admissible holdings and fills. They are not interchangeable. Unsupported exercise/delivery/currency conventions fail before an account starts.

## Native inputs and repository routing

Input preparation uses `DataRepository.query(DataRequest) -> accept -> configured visitor`. It reads `public.instrument`, `public.venue_instrument`, currency records in `public.asset`, synchronized option/underlying `live.quote`, and `public.md_delivery_price` for contracts expiring within the run. Canonical contract and underlying identities and option price/settlement currencies must match the declaration. Referenced feeder definitions are read through the same route; mantissa/exponent multipliers, identity, known time and supplied product terms must agree. Supplied feeder strike/tick and step mantissas are normalized with explicit price/size exponents. When a feeder expiry timestamp is present, the contract must additionally declare `feeder_expiry_unit` as `seconds`, `milliseconds`, `microseconds` or `nanoseconds`; units are never guessed. Feeder underlying IDs must agree with the underlying venue mapping. Conflicts or unverifiable conventions are errors rather than fallback paths.

Quotes require actual bid/ask, sizes and a nonnegative option mark. Underlying execution state requires a fresh positive known mark. Availability is max(event time, receive time). Data through the terminal mark is frozen through the existing repository `prepare` operation in a repeatable-read snapshot; execution reads that snapshot, and changing inputs during preparation is rejected. Code/data identities and actual request evidence are retained.

## Targets and event ordering

Targets are a JSON array, ordered by `(time, id)`. Each item requires `id`, `symbol`, UTC-aware decision `time`, `earliest_execution`, `expires_at`, and decimal-string desired `contracts`. IDs and per-contract decision times must be unique. `time < earliest_execution < expires_at`; desired contracts must be nonnegative and respect the declared increment. The number is a target holding, not an order delta.

A target waits for the first received option quote at/after eligibility and before cancellation/expiry/run end. It executes full-fill-or-cancel against the declared side's size. Missing size is rejected; this first profile does not assume infinite liquidity. A newer decision supersedes an outstanding older target with an explicit order outcome. Cancellation, rejection, supersession and fills remain retained.

At each deterministic timestamp the Backtest ingests newly available packets, processes due lifecycle evidence, admits decisions, executes eligible orders, and marks the account. A decision cannot execute from its own observation because eligibility must be strictly later and the executable quote observation itself must postdate the decision; a repeated old observation arriving later is rejected. Trade execution stops at expiry even when the eventual fixing is not yet published.

## Economics and lifecycle

Buy at ask plus adverse slippage and upward tick rounding; sell at bid minus adverse slippage and downward tick rounding. Premium notional is contracts x multiplier x premium, with existing directional cash rounding. The named research cost model uses the existing Brokerage interface: fee is premium notional x rate + per-fill fixed fee, rounded upward to cash precision. Buy/sell directions and the generic option product are normalized explicitly. This is a research formula, not a claim about venue-specific taxes or historical fee schedules. Settlement fee is separately declared. Cash interest and financing are zero in this fully funded profile.

All mutations occur in Portfolio. Purchase fees enter cost basis; partial closing basis uses existing proportional cash-precision rules. Legitimate zero option marks do not weaken non-option price validation. Settlement is a separate idempotent lifecycle posting: it removes the held contract/basis once, books intrinsic cash payoff and fee, and realizes P&L. It is not a zero-price exchange trade and does not apply trading minimum-notional rules.

For delivery observations this profile explicitly treats `ts` as when that contract's fixing becomes usable, at/after declared settlement time; it must not be an undisclosed backdated publication time. While an expired holding awaits fixing, it remains in the same account and intermediate NAV marks are omitted rather than forward-filled or fabricated. A fixing available later within the run settles then. An unsettled entitlement at run end, or a missing/stale/invalid mandatory held-position quote before expiry, fails the run explicitly; publication never reports it as financially successful.

## Artifacts and registry

Ordinary outputs include exact Decimal `result.json`, resolved `spec.json`, original configuration/targets, `report.json`, `research.json`, `report.xlsx`, native market snapshot, request evidence, source archive and existing manifest/seal. Execution UUIDs remain outside deterministic financial manifests. Reports reconcile account cash, quantity, basis, fees and realized P&L; spot-only asset/episode/signal analytics are not applied to options.

`options` uses the existing registry receipt/publication/index separation. With PostgreSQL absent, successful exports remain usable and receipts are offline. Existing `runs reconcile --receipt ...` verifies frozen configuration/targets/native snapshot settings and publication binding, then indexes metadata without rerunning accounts. Current migrations already admit generic run kinds; no applied migration changes are needed for this explicit-target slice. Versioned saved option definitions and studies remain subsequent work.

The public regression suite covers the 100x-multiplier round trip and zero/300 settlement examples, partial closes, costs/rounding, unsupported terms/directions, conflicting canonical/feeder currencies/terms, stale/invalid quotes, size/cash rejections, future-data isolation, delayed/missing fixing, sealed replay and real isolated-PostgreSQL reconciliation. Existing spot/equity and protected momentum baselines must remain unchanged.
