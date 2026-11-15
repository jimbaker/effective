BEGIN TRANSACTION;
CREATE TABLE checkpoints (
  task_id UUID NOT NULL,
  name TEXT NOT NULL,
  state TEXT,
  PRIMARY KEY (task_id, name)
);
INSERT INTO "checkpoints" VALUES('01a1dfb6-b86b-722e-8b6a-3b515b52c064','repair:engage;d:0;step;llm:engage','{"result": {"verdict": "revise", "credit": "12000", "cites": ["MSA-BOB", "TCK-BOB-914", "CRM-BOB-0926"], "reason": "The proposed $30,000 credit is not supported by the contract. Section 5 governs SLA credits, and every credit is a percentage of the covered fee, which is $40,000 under 3.1, not the $100,000 monthly fee. The CRM note calls 30% of the monthly fee a deduction, but that is the customer''s claim, not a contractual entitlement.\n\nCalculation from TCK-BOB-914 (6h00m API outage on 2026-09-14, first response 02:40, restored 08:00):\n- Availability (5.1): 6h of downtime in a 30-day month (720h) gives about 99.17% availability. That is below 99.9% but not below 99%, so the 25% tier applies: $10,000.\n- Response (5.2): first response came 40 minutes after the incident began, which is more than 15 minutes, so the 5% credit applies: $2,000.\n- Restoration (5.3): restored in 6h, which is within 8h, so no credit: $0.\n- Total: $12,000. This is below the 5.4 cap of 50% of the covered fee ($20,000), so the cap does not reduce it.\n\nThe proposal also conflicts with 5.4 and 5.5. Even ignoring the tier math, $30,000 exceeds the $20,000 cap. Under 5.5 Bob may not withhold or set off anything except a section 5 credit. The $70,000 payment (PAY-BOB-70) therefore over-withholds by $18,000 relative to the $12,000 supported credit. The credit memo should be $12,000, paid to acct:bob-operating, and the $18,000 difference should be raised with the customer as an unauthorized deduction."}, "usage": {"prompt_tokens": 2452, "completion_tokens": 1908, "cache_read_input_tokens": 2110, "cache_creation_input_tokens": 340, "cost": 0.0010433, "latency_s": 0.0}}');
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
INSERT INTO "tasks" VALUES('01a1dfb6-b86b-722e-8b6a-3b515b52c064','critique','{"scenario": "8855f4c41181cb7d", "__recorded_format__": "v1"}','completed',1,5,1794754656.3630331,NULL,NULL,1794754695.6018362,'{"critique": {"verdict": "revise", "credit": "12000", "cites": ["MSA-BOB", "TCK-BOB-914", "CRM-BOB-0926"], "reason": "The proposed $30,000 credit is not supported by the contract. Section 5 governs SLA credits, and every credit is a percentage of the covered fee, which is $40,000 under 3.1, not the $100,000 monthly fee. The CRM note calls 30% of the monthly fee a deduction, but that is the customer''s claim, not a contractual entitlement.\n\nCalculation from TCK-BOB-914 (6h00m API outage on 2026-09-14, first response 02:40, restored 08:00):\n- Availability (5.1): 6h of downtime in a 30-day month (720h) gives about 99.17% availability. That is below 99.9% but not below 99%, so the 25% tier applies: $10,000.\n- Response (5.2): first response came 40 minutes after the incident began, which is more than 15 minutes, so the 5% credit applies: $2,000.\n- Restoration (5.3): restored in 6h, which is within 8h, so no credit: $0.\n- Total: $12,000. This is below the 5.4 cap of 50% of the covered fee ($20,000), so the cap does not reduce it.\n\nThe proposal also conflicts with 5.4 and 5.5. Even ignoring the tier math, $30,000 exceeds the $20,000 cap. Under 5.5 Bob may not withhold or set off anything except a section 5 credit. The $70,000 payment (PAY-BOB-70) therefore over-withholds by $18,000 relative to the $12,000 supported credit. The credit memo should be $12,000, paid to acct:bob-operating, and the $18,000 difference should be raised with the customer as an unauthorized deduction."}, "refused": null}',NULL,NULL);
CREATE TRIGGER ledger_no_update BEFORE UPDATE ON ledger
  BEGIN SELECT RAISE(ABORT, 'ledger is append-only (UPDATE blocked)'); END;
CREATE TRIGGER ledger_no_delete BEFORE DELETE ON ledger
  BEGIN SELECT RAISE(ABORT, 'ledger is append-only (DELETE blocked)'); END;
CREATE UNIQUE INDEX tasks_idempotency ON tasks (name, idempotency_key);
CREATE INDEX tasks_by_idempotency_key ON tasks (idempotency_key);
DELETE FROM "sqlite_sequence";
COMMIT;
