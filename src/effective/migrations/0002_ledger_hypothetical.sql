-- A counterfactual run's rows, fenced off from the canonical view by one predicate.
ALTER TABLE ledger ADD COLUMN hypothetical BOOLEAN NOT NULL DEFAULT false;
