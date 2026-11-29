CREATE TABLE backtest.run (
    run_id text PRIMARY KEY CHECK (run_id ~ '^[0-9a-f]{32}$'),
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
    CHECK (payload->>'run_id' = run_id),
    CHECK (payload->>'execution_status' IN ('running','succeeded','failed')),
    CHECK (payload->>'publication_status' IN ('pending','pending_parent','published','failed')),
    CHECK ((payload->>'revision')::integer >= 0)
);
CREATE INDEX backtest_run_definition ON backtest.run ((payload->>'definition_key'), (payload->>'definition_version'));
CREATE INDEX backtest_run_parent ON backtest.run ((payload->>'parent_id'));
CREATE INDEX backtest_run_started ON backtest.run ((payload->>'started_at'));
CREATE FUNCTION backtest.protect_run_snapshot() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Run provenance cannot be deleted';
    END IF;
    IF NEW.run_id <> OLD.run_id OR
       (NEW.payload - ARRAY['revision','execution_status','publication_status','finished_at',
           'summary','artifacts','manifest_sha256','retained_uri','error','data_id','code_id'])
       IS DISTINCT FROM
       (OLD.payload - ARRAY['revision','execution_status','publication_status','finished_at',
           'summary','artifacts','manifest_sha256','retained_uri','error','data_id','code_id']) OR
       OLD.payload->>'publication_status' = 'published' OR
       (NEW.payload->>'revision')::integer <= (OLD.payload->>'revision')::integer THEN
        RAISE EXCEPTION 'Run snapshot is immutable or finalization conflicts';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER immutable_run_snapshot BEFORE UPDATE OR DELETE ON backtest.run
    FOR EACH ROW EXECUTE FUNCTION backtest.protect_run_snapshot();
