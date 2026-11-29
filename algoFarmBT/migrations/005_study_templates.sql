ALTER TABLE backtest.definition_version DROP CONSTRAINT definition_version_schema_version_check;
ALTER TABLE backtest.definition_version DROP CONSTRAINT definition_version_workflow_kind_check;
ALTER TABLE backtest.definition_version ADD CONSTRAINT definition_version_schema_version_check
    CHECK (schema_version IN ('backtest-definition-v1', 'backtest-definition-v2', 'study-template-v1'));
ALTER TABLE backtest.definition_version ADD CONSTRAINT definition_version_workflow_kind_check
    CHECK (workflow_kind IN ('momentum', 'chronological_validation'));
ALTER TABLE backtest.definition_version ADD CONSTRAINT definition_workflow_schema_check
    CHECK ((schema_version = 'study-template-v1') = (workflow_kind = 'chronological_validation'));
