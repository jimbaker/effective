-- The ledger: the canonical, append-only record of a workflow's decisions.
CREATE TABLE ledger (
    seq BIGSERIAL PRIMARY KEY,
    event_id VARCHAR NOT NULL,
    kind VARCHAR NOT NULL,
    workflow_run_id VARCHAR,
    payload JSONB NOT NULL,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_ledger_event_id UNIQUE (event_id)
);
CREATE INDEX ix_ledger_workflow_run_id ON ledger (workflow_run_id);

-- Append-only: an UPDATE or a DELETE raises, for the table's owner too.
CREATE FUNCTION ledger_append_only() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'ledger is append-only (% blocked)', TG_OP;
END;
$$;
CREATE TRIGGER ledger_no_mutate BEFORE UPDATE OR DELETE ON ledger
FOR EACH ROW EXECUTE FUNCTION ledger_append_only();
