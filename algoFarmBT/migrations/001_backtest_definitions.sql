CREATE SCHEMA IF NOT EXISTS backtest;
CREATE TABLE backtest.definition_version (
    key text NOT NULL CHECK (key ~ '^[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}$'),
    version integer NOT NULL CHECK (version > 0),
    name text NOT NULL CHECK (length(trim(name)) > 0),
    schema_version text NOT NULL CHECK (schema_version = 'backtest-definition-v1'),
    workflow_kind text NOT NULL CHECK (workflow_kind = 'momentum'),
    configuration jsonb NOT NULL CHECK (jsonb_typeof(configuration) = 'object'),
    source_documents jsonb NOT NULL CHECK (jsonb_typeof(source_documents) = 'object'),
    content_sha256 text NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (key, version)
);
CREATE FUNCTION backtest.reject_definition_change() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'Published backtest definitions are immutable; publish a new version';
END;
$$;
CREATE TRIGGER immutable_definition
    BEFORE UPDATE OR DELETE OR TRUNCATE ON backtest.definition_version
    FOR EACH STATEMENT EXECUTE FUNCTION backtest.reject_definition_change();
