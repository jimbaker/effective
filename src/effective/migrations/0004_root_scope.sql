-- The governance in force over a queue's runs, one append-only revision at a time.
CREATE TABLE root_scope (
    queue VARCHAR NOT NULL,
    revision INTEGER NOT NULL,
    governance JSONB NOT NULL,
    set_by VARCHAR NOT NULL,
    set_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (queue, revision)
);

CREATE FUNCTION root_scope_append_only() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'root_scope is append-only (% blocked)', TG_OP;
END;
$$;
CREATE TRIGGER root_scope_no_mutate BEFORE UPDATE OR DELETE ON root_scope
FOR EACH ROW EXECUTE FUNCTION root_scope_append_only();
