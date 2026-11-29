"""Fresh-code financial checks; never refreshes baselines or uses old sealed replay."""
import argparse
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import unittest


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--momentum-fixture',type=Path,required=True)
    args=parser.parse_args()
    if args.output.exists():raise FileExistsError(args.output)
    args.output.mkdir(parents=True)
    tests=[
        'test_options.OptionTests.test_round_trip_uses_contract_multiplier_and_existing_account',
        'test_options.OptionTests.test_partial_close_retains_correct_remaining_basis_and_nav',
        'test_options.OptionTests.test_worthless_and_cash_settlement_remove_position_once',
        'test_smile.SmileTests.test_cheap_contract_enters_and_exits_on_reference_convergence',
        'test_smile.SmileTests.test_smile_replay_recomputes_decisions_from_frozen_recipe_and_quotes',
        'test_short_options.ShortOptionTests.test_short_premium_is_restricted_and_round_trip_uses_the_same_account',
        'test_short_options.ShortOptionTests.test_maintenance_executes_long_sales_before_pending_short_covers_to_fund_them',
        'test_short_options.ShortOptionTests.test_short_cash_settlement_releases_proceeds_and_posts_signed_payoff',
        'test_short_options.ShortOptionTests.test_short_put_settlement_and_frozen_debt_replay_keep_signed_results',
        'test_delta_hedging.DeltaHedgingTests.test_actual_put_fill_drives_delayed_cash_funded_underlying_hedge_and_flatten',
        'test_delta_hedging.DeltaHedgingTests.test_positive_option_delta_uses_explicit_cash_secured_borrow_in_the_same_account',
        'test_delta_hedging.DeltaHedgingTests.test_causal_daily_cash_interest_reconciles_with_actual_fills_and_native_results',
        'test_delta_hedging.DeltaHedgingTests.test_unpaid_borrow_and_funding_costs_preserve_debt_and_uncovered_underlying',
        'test_package_smile.PackageSmileTests.test_rich_cheap_package_and_delayed_hedge_use_actual_same_account_fills',
        'test_package_smile.PackageSmileTests.test_failed_second_leg_retains_first_fill_and_hedge_until_delayed_unwind',
        'test_package_smile.PackageSmileTests.test_mixed_cash_settlements_close_each_leg_once_and_keep_unliquidated_hedge',
        'test_package_smile.PackageSmileTests.test_combined_carry_insolvency_retains_failed_covers_debt_and_native_replay',
    ]
    with (args.output/'synthetic.log').open('w') as log,contextlib.redirect_stdout(log),contextlib.redirect_stderr(log):
        result=unittest.TextTestRunner(stream=log,verbosity=2).run(unittest.defaultTestLoader.loadTestsFromNames(tests))
    if not result.wasSuccessful() or result.skipped:raise SystemExit('Synthetic option regression failed; inspect synthetic.log')
    root=Path(__file__).resolve().parents[1]
    command=[sys.executable,str(root/'tests/run_real_momentum_integration.py'),'run','--fixture',str(args.momentum_fixture),'--output',str(args.output/'momentum'),'--baseline',str(root/'tests/fixtures/real_momentum_baseline.json')]
    with (args.output/'momentum.log').open('w') as log:
        subprocess.run(command,cwd=root,stdout=log,stderr=subprocess.STDOUT,check=True)
    receipt=dict(status='passed',synthetic_tests=tests,momentum=json.loads((args.output/'momentum/verification.json').read_text()),baseline_policy='Literal financial expectations and protected momentum baseline; no automatic baseline update')
    (args.output/'verification.json').write_text(json.dumps(receipt,indent=2))
    print(args.output/'verification.json')

if __name__=='__main__':main()
