# Reusable study templates

Ticket [#24](https://github.com/abhishekvijaykumar94/algoLibs/issues/24) extends
the existing definition resolver and chronological validation command. These
caller contracts were traced before adding template selectors.

## Existing callers and supported composition

- `run` executes supplied targets through `run_snapshot`; `momentum` constructs
  the existing strategy and runs it through the same Backtest/Portfolio. Saved
  momentum definitions already freeze recipe/spec/source/report inputs and
  optional execution/allocation profiles.
- `validate` owns chronological plan validation, v2/v3 generated chronology,
  training candidate ranking, v3 grid expansion, diagnostics, continuous-account
  execution and canonical JSON/workbook reports. Its existing preview declares
  candidate/fold counts, warmup, windows, assumptions and total evaluations.
  V1 explicit folds retain their existing direct-file execution contract; they
  do not support generated preview or portable replay. Template selection targets
  v2/v3, rather than changing v1 semantics.
- `compare` owns bounded robustness/ablation case plans; `capacity` owns declared
  capital cases with qualified liquidity. They retain their explicit file-input
  contracts. A chronological study template is not accepted as either kind of
  case plan.
- Native validation sources use `DataRepository -> DataRequest.accept -> backend
  visitor`: local DuckDB or registered Parquet files. Each returned price/time/
  canonical identity must equal the qualified snapshot. Qualified availability
  policies remain `strict`, `observed_hourly_cash_for_unready`, or
  `observed_hourly_preserve_state_v1`; resolution never substitutes or repairs
  residual gaps. Ordinary definition/file workflows retain their existing
  qualified-file option; saved study templates require a native repository.
- Report inputs are the existing fixed reference weights, research record,
  report context and trace flag. Metrics, benchmark calculations, labels,
  diagnostic retention and workbook generation remain with the current code.
  There is no new compact retention format.
- Portable validation already freezes native rows/reference metadata, qualified
  prices, recipes/plans/candidates and source code. Offline replay verifies sealed
  inventory, source identity and deterministic financial/selection evidence,
  then calls the same validation runner with its snapshot repository.

The compatible extension uses the existing immutable `backtest.definition_version`
catalogue, query/data objects, accept dispatch and SQLAlchemy visitors for a
separate supported study-template schema/workflow. A template embeds an exact
momentum definition and chronological plan, explicit portability setting and
qualified data/universe/availability contract. Original source documents remain
available. Template publication resolves references once; execution never reads
latest definitions, profiles, sources or universes during an account. No profile
specialization is required: a v1 inline-valued momentum definition suffices.

The shared definition resolver supplies effective recipe/spec/options and the
same qualified native source for ordinary runs and studies. The existing
validation runner remains authoritative for all plan rules, execution budgets,
comparison guards, candidate generation, accounts and reports. Templates add
configuration identity/provenance and selection, not another study engine.

## Publish, preview and execute

First publish a momentum definition using the existing `definitions publish`
command. Both v1 explicit values and v2 definitions with named profiles work.
Native inputs may be a qualified DuckDB file or `definitions publish --parquet`
with a JSON mapping of registered dataset names to concrete local file lists.
Mappings are normalized to absolute paths and each file is pinned by SHA256;
globs, latest-source lookup and runtime registration replacement are unsupported.
The mapping JSON itself is not needed after publication.

Prepare an ordinary supported v2/v3 validation plan. Its recipe hash must identify
the selected definition's original recipe document or its canonical resolved
recipe. Composition binds that declaration to the exact canonical resolved recipe
used by the existing runner; the original plan text is retained separately.

```sh
algofarm-bt-spot definitions migrate
algofarm-bt-spot templates publish --key momentum-holdout --version 1 \
  --name 'Declared momentum holdout' --definition momentum-btc50 --definition-version 1 \
  --plan holdout.json --portable
algofarm-bt-spot templates show --key momentum-holdout --version 1 > template.json
algofarm-bt-spot validate --template momentum-holdout --template-version 1 \
  --dry-run --output preview
algofarm-bt-spot validate --template momentum-holdout --template-version 1 \
  --resolved-plan preview/resolved-plan.json --output study
```

The immutable template embeds the selected definition rather than looking it up
again during execution. It retains explicit data identities, canonical
venue/instrument/symbol universe, interval, qualification availability policy,
plan, options and original plan document. Definition paths, native registrations
and availability/universe must still match at preview and execution. Optional
execution/venue/allocation/account profiles remain embedded with their exact
versions/evidence and fully resolved values. One frozen profile period must cover
every actual training/test account; unsupported in-study rule changes fail.

The ordinary `validate` preview remains authoritative. It contains the resolved
chronology, feature-history windows, candidate coordinates/recipes, assumptions,
planned evaluation count and code/data identities, plus a typed template receipt.
Current v1-v3 limits and allocation/cost comparison guards are not expanded.
New template selection supports v2/v3 holdout/rolling/expanding plans, including
existing explicit candidate ranking and v3 grid search. Bayesian search is not
supported.

## Overrides and report settings

`validate --template-file template.json` uses the same resolver without accessing
the configuration database. `--overrides changes.json` supports only known
`recipe`, `spec`, `options` and `plan` fields, plus a boolean `portable` setting.
Sections update known fields; a plan cannot acquire arbitrary extra settings or
silently switch to an incompatible schema. Profile-owned settings remain fixed.

```json
{"recipe":{"vol_target":"0.25"},"plan":{"name":"Declared sensitivity case"},"options":{"retain_trace":true}}
```

Pass the same overrides to preview and execution. Effective inputs, overrides,
rebound recipe hash and exact template identity are frozen into the existing
resolved plan. A different version, setting, code or source requires a new preview.
No unpinned file/replay/source/report flags may be mixed with template selection;
select explicit overrides instead.

The definition's existing fixed-reference weights, report context, trace flag,
execution delay and qualified auxiliary/liquidity inputs flow to `run_validation`.
Benchmark generation, report schemas and metric definitions remain unchanged.
The validation plan owns hypothesis, test/development designation, prior-trial
attestations, selection objective and statistical seed/settings. Its existing
per-fold research-record construction takes precedence over an ordinary run's
research-record label. Other report-context fields are preserved. Template
identity appears in child run details and parent validation JSON/workbook details.

## Portable replay and integrity

Successful studies retain `common/template.json` and
`common/resolved-template.json` inside the existing sealed validation inventory.
The resolved receipt is also pinned in `resolved-plan.json`. The receipt binds
the embedded definition, original template, exact effective spec/recipe/plan,
overrides, source contract, portability and execution options to the inputs
actually consumed by the existing runner. This adds configuration evidence, not
a second financial calculator or report exporter.

```sh
algofarm-bt-spot validate --replay study --output replay
```

Replay verifies template identities and actual inputs along with the existing
native/source/financial checks. It uses the retained native snapshot repository;
no configuration PostgreSQL connection, original DuckDB/Parquet file, original
qualification directory or input configuration files are needed. The installed
code must match the retained source, as required by existing portable replay.
Credentials are never saved. File hashes are integrity checks, not signatures
certifying the truth of research attestations or profile evidence.

## Integration verification

Public-command PostgreSQL fixtures cover a holdout and a two-fold/two-candidate
grid with one continuous account. Database selection and exported file templates
must match candidates, scores, selections, targets, finances and every workbook
sheet after excluding actual run IDs/timestamps. Other checks cover immutable
versions, changed frozen inputs, Parquet hash drift, profile validity over all
training/test accounts, report diagnostics and receipt tampering.

The recurring real-data integration keeps the protected seven-day baseline and
its five ordinary/profile/offline modes. It additionally runs a saved-template
holdout and portable replay against an equivalent file-input validation control,
with all existing ledger, position, equity and signal comparisons. The first
hour of the original run interval supplies the study's training declaration and
the remaining167 hours are scored. All strategy parameters and the fixture remain
fixed. The file control uses the same declared feature-history window: ordinary
unbounded momentum consumes every supplied historical bar, whereas generated
validation restarts from its explicitly resolved warmup. Those histories must
match for an exact signal/financial comparison.
