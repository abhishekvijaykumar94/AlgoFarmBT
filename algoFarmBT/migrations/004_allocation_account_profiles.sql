ALTER TABLE backtest.profile_version DROP CONSTRAINT profile_version_profile_kind_check;
ALTER TABLE backtest.profile_version ADD CONSTRAINT profile_version_profile_kind_check
    CHECK (profile_kind IN ('execution_cost', 'venue_rules', 'quote_brokerage', 'allocation', 'account'));
