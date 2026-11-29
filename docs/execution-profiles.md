# Execution and venue profiles

Ticket [#22](https://github.com/abhishekvijaykumar94/algoLibs/issues/22)
extends the saved momentum definition resolver introduced by #21. It does not
change financial formulas or introduce another execution engine.

## Traced consumers and persistence

`execute_momentum_backtest.main` → saved definition resolver → `run_momentum`
→ `run_snapshot` → `Backtest.from_prepared` → `BacktestPortfolio` is the prepared
spot route. `SpotRules` supplies proportional and fixed fees, adverse slippage,
lot/tick precision and minimum notional. The existing portfolio rounds notional
and fees to cash precision, applies fees to buys and sells, rounds adverse prices
to ticks and checks affordability. There are no spot fee caps or fee minimums
in this model. Those parameters are rejected rather than silently ignored.
`execution_delay_bars` remains an existing Backtest option. The separate
`research_lagged_volume_v1` model consumes the existing `LiquidityPolicy` and a
qualified, pinned liquidity snapshot; observed current-bar volume remains an
ex-post diagnostic.

`execute_moving_average_backtest.main` uses the quote contract: `QuoteDataSource`
→ `Backtest` → `BacktestPortfolio._broker_fee` → `AngelBrokingBrokerage`.
That boundary deliberately converts transaction values to floats and passes an
`InstrumentType.EQUITY_DELIVERY` enum. Some legacy tax methods compare string
instrument/side names while the broker's brokerage method compares enums. This
ticket preserves those contracts and their existing behavior; it does not
certify tax calculations. Crypto spot never calls that broker.

The original `brokerage_fees` table stores a trade's calculated fee breakdown;
it is not a reusable fee schedule. Profiles use the application-owned
`backtest.profile_version` table. Publication and lookup use `DataRepository`,
profile data/query objects, `accept`, SQLAlchemy visitors and the existing
SQLAlchemy manager. Immutable publication shares the definition publication
primitive and conflict handling. Market data continues through its existing
repository visitors. Explicit application migrations use the existing
`MigrationRunner` namespace; constructing a repository never performs DDL.

## Historical meaning

A profile has a safe key, explicit integer version, name, kind, schema and content
checksum. Configuration contains an allowlisted model ID, scope
(`venue_id`, `product`, `quote_currency`) and nonoverlapping validity periods.
Each period stores exact parameters, status, evidence and `[valid_from, valid_to)`
bounds. Null bounds mean unbounded research assumptions. One period must cover
the entire trading interval; gaps and runs crossing a rule boundary fail before
execution. The engine cannot switch fee/rule schedules inside a run.

Evidence contains `source_id`, `sha256`, `observed_at`, `applicability`, and `note`.
`verified_historical` requires bounded dates, a document checksum, observation
timestamp and declared `historical` applicability. `research_assumption` requires
an explicit note and may refer to `research`, `current` or `historical` material.
Current venue metadata is never automatically labelled verified history. These
are provenance declarations, not an automated certification of document truth.
No credentials, arbitrary model imports, connection strings or live rate lookup
are supported configuration fields. Reference metadata qualification/repair
remains [#9](https://github.com/abhishekvijaykumar94/algoLibs/issues/9); this resolver
pins and validates supplied rules against qualified market identities.

## Resolution and replay

Publish profiles with the existing spot entry point's `profiles publish` command;
read an explicit version with `profiles show`. `definitions publish --profiles`
accepts a JSON mapping such as:

```json
{"execution_cost":{"key":"research-costs","version":1},"venue_rules":{"key":"research-spot-rules","version":1}}
```

Profile fields take precedence over their owned inline fields. Cost profiles own
all instrument costs, execution model, delay and liquidity policy. Venue profiles
own lot/tick/minimum-notional fields, and bind symbol plus canonical instrument ID
to the scoped venue/product. The data manifest must agree. Non-owned fields
(cash, run dates, recipe, qualified inputs) retain their existing contracts.
Original recipe/spec documents remain available separately.

For example, the complete cost configuration file can contain:

```json
{
  "model_id": "research_bar_next_open_v1",
  "scope": {"venue_id": 1, "product": "spot", "quote_currency": "USDT"},
  "periods": [{
    "valid_from": null, "valid_to": null, "status": "research_assumption",
    "evidence": {"source_id": "declared-research", "sha256": null,
      "observed_at": null, "applicability": "research", "note": "Research scenario, not verified historical rates."},
    "parameters": {"fee_rate": "0.001", "fixed_fee": "0", "slippage_bps": "5",
      "execution_delay_bars": 0, "liquidity_policy": null}
  }]
}
```

```sh
algofarm-bt-spot definitions migrate
algofarm-bt-spot profiles publish --key research-costs --version 1 \
  --name 'Declared research costs' --kind execution_cost --config costs.json
algofarm-bt-spot profiles show --key research-costs --version 1
algofarm-bt-spot definitions publish --key momentum-profiled --version 1 \
  --name 'Profile-backed momentum' --snapshot "$QUALIFIED_PRICES" \
  --spec spec.json --recipe recipe.json --profiles references.json
```

For venue rules, use model `spot_instrument_rules_v1`, kind `venue_rules`, the
same scope/evidence structure, and period parameters
`{"instruments":[{"symbol":"BTCUSDT","instrument_id":1,"lot_size":"0.000001","tick_size":"0.01","min_notional":"10"}]}`.
Supply every run instrument with its actual qualified identity; the IDs above
are examples. The lagged-volume cost model requires
`liquidity_policy` containing `max_participation`, `impact_coefficient_bps`, and
`max_age_seconds`, plus `definitions publish --liquidity` pointing to its qualified
snapshot. Omit inline `--liquidity-policy` and delay flags when using a cost profile.

A profiled definition uses `backtest-definition-v2` and embeds full immutable
profile envelopes. Existing v1 definitions retain their shape and checksum.
Preview and execution revalidate the embedded profiles and their applicability;
offline replay needs no configuration database. Explicit overrides may not
change profile-owned parameters. Publish a new definition/version instead.
The resolved definition artifact and existing research run-details context
include the exact profiles, source evidence and checksums.

The quote example accepts `--broker-profile KEY --broker-profile-version N`, or
`--broker-profile-file` containing an exported profile envelope or the completed
run's `broker-profile.json`. A completed receipt also pins instrument reference
evidence and run bounds; replay rejects changes to those identities or dates.
It accepts only
`angel_quote_v1`, product `equity_delivery`, currency `INR`, and the canonical
quote source's venue. The caller uses `QuoteDataSource.instrument_metadata` to
read `public.venue_instrument`, `public.instrument` and `public.asset` through the
existing native repository reader. The supported equity contract requires venue
asset class `equity`, canonical instrument class `EQUITY` (or `SPOT` with an
`EQUITY` base asset), and explicit INR fiat quote/price currency. A declared
settlement currency must also be INR fiat. Missing or incompatible canonical
metadata fails before constructing a Backtest or creating the output directory.
These identity checks do not certify historical fee terms or repair metadata.
`--output` freezes the selected terms and instrument
identities before trading in `broker-profile.json`, then uses the existing
research/workbook report exporters. There is no new quote backtest definition
schema. The legacy promotion implementation is unchanged and is not exposed by
this profile model.

`angel_quote_v1` requires all existing parameters explicitly: `delivery_rate`,
`delivery_min`, `per_order_cap`, `intraday_rate`, `futures_fixed`, `options_fixed`,
`stt_delivery`, `stt_intraday`, `stt_futures`, `stt_options`, `exchange_equity`,
`exchange_futures`, `exchange_options`, `sebi_rate`, `gst_rate`, `stamp_delivery`,
`stamp_intraday`, `stamp_futures`, `stamp_options`, and `dp_sell`. Inputs are exact
decimal strings (or integers); the established quote calculation converts them
to floats and retains its existing rounding. The enum/string caveat above still
applies. Spot profiles never use these fields.
