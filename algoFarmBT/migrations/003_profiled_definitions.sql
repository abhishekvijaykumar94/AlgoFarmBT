ALTER TABLE backtest.definition_version DROP CONSTRAINT definition_version_schema_version_check;
ALTER TABLE backtest.definition_version ADD CONSTRAINT definition_version_schema_version_check
    CHECK (schema_version IN ('backtest-definition-v1', 'backtest-definition-v2'));
