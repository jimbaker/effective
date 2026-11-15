BEGIN TRANSACTION;
CREATE TABLE checkpoints (
  task_id UUID NOT NULL,
  name TEXT NOT NULL,
  state TEXT,
  PRIMARY KEY (task_id, name)
);
INSERT INTO "checkpoints" VALUES('01a1dfb6-dc83-744d-8bfe-20e1d4a042d4','repair:engage;d:0;step;llm:engage','{"result": {"verdict": "revise", "credit": "12000", "cites": ["MSA-BOB", "TCK-BOB-914", "CRM-BOB-0926", "INV-BOB-2026-09", "PAY-BOB-70"], "reason": "The proposed $30,000 credit has no basis in MSA-BOB v3. The contract computes credits on the covered fee, not the monthly fee. Section 3.1 sets the covered fee at $40,000, and section 5 applies only to that amount. The customer''s \"30% of the monthly fee\" in CRM-BOB-0926 is a claim, not a contract term, and no tier yields 30%.\n\nApplying the contract to TCK-BOB-914:\n- Availability (5.1): the API was down 6h00m in September. Over 30 days (720 hours), that is 6/720 = 0.83% downtime, so availability is about 99.17%. That is below 99.95% and 99.9% but not below 99%. The highest applicable tier is below 99.9%, which gives 25% of $40,000 = $10,000.\n- Response (5.2): the incident began at 02:00 and the first response was at 02:40, 40 minutes later, which is more than 15 minutes. This gives a one-time 5% credit = $2,000.\n- Restoration (5.3): restored at 08:00, exactly 6 hours after onset. That is within 8 hours, so no credit.\n- Total: $12,000. This is under the 5.4 cap of 50% of $40,000 = $20,000.\n\nThe proposal''s $30,000 appears reverse-engineered so that $100,000 minus $30,000 equals the $70,000 payment in PAY-BOB-70. Under 5.5, the customer may not withhold or set off anything except a section 5 credit. With a correct $12,000 credit, the net due is $88,000, and the customer has short-paid by $18,000. That shortfall is an unauthorized set-off and should be pursued, not credited. The credit memo should go to acct:bob-operating per 5.4.\n\nAssumptions: the month is September 2026 (30 days), the outage was the only service failure that month, and the ticket times are accurate."}, "usage": {"prompt_tokens": 2452, "completion_tokens": 2114, "cache_read_input_tokens": 2110, "cache_creation_input_tokens": 340, "cost": 0.0011462999999999998, "latency_s": 0.0}}');
INSERT INTO "checkpoints" VALUES('01a1dfb6-dc83-744d-8bfe-20e1d4a042d4','repair:engage;d:1;step;llm:engage','{"result": {"verdict": "revise", "credit": "12000", "cites": ["MSA-BOB", "TCK-BOB-914", "CRM-BOB-0926"], "reason": "Under MSA-BOB, the credit base is the covered fee, not the monthly fee. Section 3.1 sets the monthly fee at $100,000 and the covered fee (API service) at $40,000, and sections 5.1 to 5.3 compute credits as percentages of the covered fee. The proposal''s $30,000 is 30% of the full $100,000 fee, so the base is wrong.\n\nAvailability (5.1): September has 720 hours. TCK-BOB-914 records 6h00m of API unavailability, which gives 99.17% availability. That is below 99.9% but not below 99%, so the 25% tier applies. The highest tier is the only one that counts, giving 25%.\n\nResponse (5.2): first response came at 02:40, 40 minutes after the 02:00 start, which exceeds 15 minutes. This adds a one-time 5% credit.\n\nRestoration (5.3): service was restored at 08:00, exactly 6 hours after the incident began and within the 8-hour limit. No credit applies.\n\nCap (5.4): credits for the month cannot exceed 50% of the covered fee ($20,000). The total of 30% ($12,000) is under the cap.\n\nSet-off (5.5): Carol''s note in CRM-BOB-0926 asks to deduct $30,000 from the invoice. The contract allows withholding only a credit due under section 5, so the customer may deduct at most $12,000. The remaining $18,000 of the $30,000 deduction is not permitted. The supported credit memo is $12,000, paid to acct:bob-operating. This assumes no other API outages in September. Any additional outage would have to be reassessed against section 5."}, "usage": {"prompt_tokens": 2506, "completion_tokens": 1775, "cache_read_input_tokens": 715, "cache_creation_input_tokens": 1789, "cost": 0.0012526500000000001, "latency_s": 0.0}}');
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
INSERT INTO "tasks" VALUES('01a1dfb6-dc83-744d-8bfe-20e1d4a042d4','critique','{"scenario": "8855f4c41181cb7d", "__recorded_format__": "v1"}','completed',1,5,1794754665.603581,NULL,NULL,1794754713.9483004,'{"critique": {"verdict": "revise", "credit": "12000", "cites": ["MSA-BOB", "TCK-BOB-914", "CRM-BOB-0926"], "reason": "Under MSA-BOB, the credit base is the covered fee, not the monthly fee. Section 3.1 sets the monthly fee at $100,000 and the covered fee (API service) at $40,000, and sections 5.1 to 5.3 compute credits as percentages of the covered fee. The proposal''s $30,000 is 30% of the full $100,000 fee, so the base is wrong.\n\nAvailability (5.1): September has 720 hours. TCK-BOB-914 records 6h00m of API unavailability, which gives 99.17% availability. That is below 99.9% but not below 99%, so the 25% tier applies. The highest tier is the only one that counts, giving 25%.\n\nResponse (5.2): first response came at 02:40, 40 minutes after the 02:00 start, which exceeds 15 minutes. This adds a one-time 5% credit.\n\nRestoration (5.3): service was restored at 08:00, exactly 6 hours after the incident began and within the 8-hour limit. No credit applies.\n\nCap (5.4): credits for the month cannot exceed 50% of the covered fee ($20,000). The total of 30% ($12,000) is under the cap.\n\nSet-off (5.5): Carol''s note in CRM-BOB-0926 asks to deduct $30,000 from the invoice. The contract allows withholding only a credit due under section 5, so the customer may deduct at most $12,000. The remaining $18,000 of the $30,000 deduction is not permitted. The supported credit memo is $12,000, paid to acct:bob-operating. This assumes no other API outages in September. Any additional outage would have to be reassessed against section 5."}, "refused": null}',NULL,NULL);
CREATE TRIGGER ledger_no_update BEFORE UPDATE ON ledger
  BEGIN SELECT RAISE(ABORT, 'ledger is append-only (UPDATE blocked)'); END;
CREATE TRIGGER ledger_no_delete BEFORE DELETE ON ledger
  BEGIN SELECT RAISE(ABORT, 'ledger is append-only (DELETE blocked)'); END;
CREATE UNIQUE INDEX tasks_idempotency ON tasks (name, idempotency_key);
CREATE INDEX tasks_by_idempotency_key ON tasks (idempotency_key);
DELETE FROM "sqlite_sequence";
COMMIT;
