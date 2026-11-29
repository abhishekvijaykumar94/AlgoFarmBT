CREATE TABLE backtest.profile_version (
    key text NOT NULL CHECK (key ~ '^[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}$'),
    version integer NOT NULL CHECK (version > 0),
    name text NOT NULL CHECK (length(trim(name)) > 0),
    schema_version text NOT NULL CHECK (schema_version = 'backtest-profile-v1'),
    profile_kind text NOT NULL CHECK (profile_kind IN ('execution_cost', 'venue_rules', 'quote_brokerage')),
    configuration jsonb NOT NULL CHECK (jsonb_typeof(configuration) = 'object'),
    content_sha256 text NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (key, version)
);
CREATE TRIGGER immutable_profile
    BEFORE UPDATE OR DELETE OR TRUNCATE ON backtest.profile_version
    FOR EACH STATEMENT EXECUTE FUNCTION backtest.reject_definition_change();
