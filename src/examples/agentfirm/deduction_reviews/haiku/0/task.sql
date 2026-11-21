BEGIN TRANSACTION;
CREATE TABLE checkpoints (
  task_id UUID NOT NULL,
  name TEXT NOT NULL,
  state TEXT,
  PRIMARY KEY (task_id, name)
);
INSERT INTO "checkpoints" VALUES('01a1dfb6-9567-71c0-a65d-50ce110a9ee9','repair:engage;d:0;step;llm:engage','{"result": {"verdict": "revise", "credit": "12000", "cites": ["MSA-BOB", "TCK-BOB-914", "CRM-BOB-0926"], "reason": "The proposed $30,000 credit is wrong on both basis and amount. Under MSA-BOB 5.1 through 5.4, every credit is a percentage of the covered fee, which is $40,000 per section 3.1, not the $100,000 monthly fee. The customer''s 30% figure in CRM-BOB-0926 is the monthly-fee basis and is not supported by the contract.\n\nComputing the credits from TCK-BOB-914 (outage 02:00 to 08:00 UTC, 6h, first response 02:40, restored 08:00):\n- Availability (5.1): September has 720 hours, so 6 hours down gives about 99.17% availability. That is below 99.9% but not below 99%, so the 25% tier applies (only the highest tier counts): 25% x $40,000 = $10,000.\n- Response (5.2): first response came 40 minutes after the incident began, which is more than 15 minutes, so the 5% credit applies once: $2,000.\n- Restoration (5.3): restored in 6 hours, under the 8-hour threshold, so no credit.\n- Total before cap: $12,000. The 5.4 cap is 50% of $40,000 = $20,000, so it does not bind.\n\nThe supported credit memo is $12,000. The customer''s $30,000 set-off is also not permitted except as a section 5 credit (5.5), so the $18,000 difference between the customer''s deduction and the supported credit is an underpayment to be collected, not a credit to confirm. The calculation assumes the ticket covers all September API downtime. If other outages occurred that month, total downtime above about 7.2 hours (availability below 99%) would move the availability tier to 50%, which would change the credit, so the September availability record should be checked before the memo is issued."}, "usage": {"prompt_tokens": 2452, "completion_tokens": 1710, "cache_read_input_tokens": 715, "cache_creation_input_tokens": 1735, "cost": 0.00120935, "latency_s": 0.0}}');
CREATE TABLE events (
  name TEXT NOT NULL PRIMARY KEY,
  payload TEXT,
  emitted_at REAL NOT NULL DEFAULT (unixepoch('subsec'))
);
CREATE TABLE ledger (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  event_id TEXT NOT NULL UNIQUE,
  kind TEXT NOT NULL,
  workflow_run_id TEXT,
  payload TEXT NOT NULL,
  recorded_at REAL NOT NULL,
  hypothetical INTEGER NOT NULL DEFAULT 0, -- counterfactual (D); canonical view filters it
  -- WHO wrote the row (`effective.ops.Writer`). Nullable: a direct writer append (a fork's
  -- genesis/seal) has no placement, and rows written before this column existed have none
  -- either — both must keep meaning 'unknown', which the collision check reads as allow.
  writer_task TEXT,
  writer_placement TEXT
);
CREATE TABLE tasks (
  task_id UUID PRIMARY KEY,
  name TEXT NOT NULL,
  params TEXT NOT NULL,
  state TEXT NOT NULL,
  attempt INTEGER NOT NULL DEFAULT 1,
  max_attempts INTEGER NOT NULL DEFAULT 5,
  available_at REAL NOT NULL DEFAULT 0,
  waiting_event TEXT,
  claimed_by TEXT,
  claim_expires_at REAL,
  result TEXT,
  failure TEXT,
  idempotency_key TEXT
);
INSERT INTO "tasks" VALUES('01a1dfb6-9567-71c0-a65d-50ce110a9ee9','critique','{"scenario": "8855f4c41181cb7d", "__recorded_format__": "v1"}','completed',1,5,1794754647.3993909,NULL,NULL,1794754686.3606484,'{"critique": {"verdict": "revise", "credit": "12000", "cites": ["MSA-BOB", "TCK-BOB-914", "CRM-BOB-0926"], "reason": "The proposed $30,000 credit is wrong on both basis and amount. Under MSA-BOB 5.1 through 5.4, every credit is a percentage of the covered fee, which is $40,000 per section 3.1, not the $100,000 monthly fee. The customer''s 30% figure in CRM-BOB-0926 is the monthly-fee basis and is not supported by the contract.\n\nComputing the credits from TCK-BOB-914 (outage 02:00 to 08:00 UTC, 6h, first response 02:40, restored 08:00):\n- Availability (5.1): September has 720 hours, so 6 hours down gives about 99.17% availability. That is below 99.9% but not below 99%, so the 25% tier applies (only the highest tier counts): 25% x $40,000 = $10,000.\n- Response (5.2): first response came 40 minutes after the incident began, which is more than 15 minutes, so the 5% credit applies once: $2,000.\n- Restoration (5.3): restored in 6 hours, under the 8-hour threshold, so no credit.\n- Total before cap: $12,000. The 5.4 cap is 50% of $40,000 = $20,000, so it does not bind.\n\nThe supported credit memo is $12,000. The customer''s $30,000 set-off is also not permitted except as a section 5 credit (5.5), so the $18,000 difference between the customer''s deduction and the supported credit is an underpayment to be collected, not a credit to confirm. The calculation assumes the ticket covers all September API downtime. If other outages occurred that month, total downtime above about 7.2 hours (availability below 99%) would move the availability tier to 50%, which would change the credit, so the September availability record should be checked before the memo is issued."}, "refused": null}',NULL,NULL);
CREATE TRIGGER ledger_no_update BEFORE UPDATE ON ledger
  BEGIN SELECT RAISE(ABORT, 'ledger is append-only (UPDATE blocked)'); END;
CREATE TRIGGER ledger_no_delete BEFORE DELETE ON ledger
  BEGIN SELECT RAISE(ABORT, 'ledger is append-only (DELETE blocked)'); END;
CREATE UNIQUE INDEX tasks_idempotency ON tasks (name, idempotency_key);
CREATE INDEX tasks_by_idempotency_key ON tasks (idempotency_key);
DELETE FROM "sqlite_sequence";
COMMIT;
