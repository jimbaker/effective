-- Who wrote a row: the task and the placement of its op. A row with no writer has neither.
ALTER TABLE ledger ADD COLUMN writer_task VARCHAR;
ALTER TABLE ledger ADD COLUMN writer_placement VARCHAR;
