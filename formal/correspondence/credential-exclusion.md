# A credential never reaches the record

**Rests on.** *Uses* [`replay`](../sketches/replay.md)'s tape: the run state is a `Tape`, and the
exclusion proof rewrites with `record_other`. A config can hold a `SecretRef` naming the
credential, as [`config-regrouping`](../sketches/config-regrouping.md)'s configs hold any value.

**Claim.** No credential reaches anything a run records or logs: a checkpoint, a ledger row, a
result, an event, the cache, a task failure, telemetry. A replay whose every call is on the tape
asks the credential provider nothing, and so its outputs do not depend on the provider.

**Example.** A step calls a service with an API key. The config holds
`SecretRef(scope="service", name="api", purpose="request")`; the
handler resolves it to a `Secret` inside the live step, and only the adapter reveals the string,
to the service alone. The step's result is checkpointed, and a replay reads it from the tape
without resolving `api` again. Had the adapter returned the revealed string as its result, the
checkpoint would hold it: the trust hypothesis below is what excludes that.

**Statement.** A value is a number, a reference, a `Secret` (a reference and its credential), a
revealed string, or a pair. Each surface writes a value through `serialize` (the durable ones,
which refuse a `Secret`) or `display` (a failure and telemetry, where a `Secret` reads as its
reference), or refuses it (a prompt holding a `Secret`). A credential is its own kind of atom in
what is written. A program is a list of calls and writes, run by `exec` against a tape, a
provider $\kappa$, and a service. The theorems:

- `exclusion`: if no literal in the program and no service response holds a revealed string
  (`NoRevealed`), a run that starts clean ends clean: no recorded output holds a credential atom;
- `replay_asks_nothing`: if every call of the program is on the tape, the run asks the provider
  nothing;
- `replay_independent_of_provider`: under the same premise, two providers give the same run.

**Proof.** `exclusion` is an invariant along the program, by induction on its instructions: "the
tape's values hold no revealed string, and the recorded output no credential atom" (`Clean`) is
kept by each one. A call on the tape changes nothing. A live call's response is free of revealed
strings by hypothesis, so `serialize` writes no credential (`serialize_credFree`), or it refuses
and the refusal names a reference (`refusal_credFree`). A write evaluates an expression whose parts
are literals or tape values, both clean (`eval_noRevealed`), and every surface writes it clean
(`write_excludes`). The replay theorems are inductions of the same shape: on the tape, a call takes
the replay branch, which never reads $\kappa$.

The witnesses show what fails without each hypothesis. `exclusion_needs_the_service`: an adapter
that returns the revealed string puts it on the record. `exclusion_needs_the_program`: so does a
literal that holds one. `exclusion_needs_a_clean_tape`: one already on the tape is copied to the
ledger.
`live_differs_without_equal_responses`: a live run's outputs depend on the provider when the services
answer differently. Two rejected designs are told apart: `unwrapping_leaks`, a serializer that writes
a `Secret` as its credential, and `eager_resolution_asks_on_replay`, a run that resolves a call before
it reads the tape.

What a refusal names is a parameter of the model, `named`: an arbitrary list of references for a
refused value. Exclusion holds for every such function, since a refusal is references only. That a
reference the Python names belongs to the refused value is the conformance tests' to check.

**Anchors.** `formal/lean/Effective/Secrets.lean`: `exec`, `NoRevealed`, `Clean`, `exclusion`,
`serialize_credFree`, `refusal_credFree`, `eval_noRevealed`, `write_excludes`,
`replay_asks_nothing`, `replay_independent_of_provider`, `live_equal_under_equal_responses`,
`revealed_leaks`, `live_differs_without_equal_responses`, and the witnesses above.

**Code.** `src/effective/config/secrets.py`: `SecretRef`, `Secret`, `held`, and
`SecretRecorded`, one of the refusals a durable write raises (Totality below).

**Tests.** `tests/test_secret_conformance.py`: `test_a_surface_writes_what_the_model_says` runs
each surface and value of the vectors through the live serializers, and
`test_a_run_over_a_tape_asks_and_records_what_the_model_says` runs the vectors' programs as
durable runs. `tests/test_config_secrets.py`:
`test_a_run_sends_the_credential_to_the_service_and_records_none_of_it` and
`test_a_replay_resolves_no_credential`, with canary credentials.

**Totality.** `serialize` returns `Option`: a refusal is a value of its type, and every surface
says what it records then (`recorded`: the output, the refusal, or nothing for the cache, which skips
the entry). In the code a durable write raises `SecretRecorded`, which names the reference its walk
met first, or a serialization error, which names none; the rows list every reference a refusal may
name. A telemetry span refuses a secret-bearing pydantic model where the model displays the
reference. `tests/test_secret_conformance.py` checks output correspondence and credential exclusion,
allowing that difference.

**Assumptions.**
- The trust hypothesis: no literal the program writes and no service response holds a revealed
  string (`ProgNoRevealed`, `hsvc`), and, outside the model, an adapter raises and logs nothing
  that holds one. With a clean starting state (`Clean`), it is the premise of `exclusion`; the
  replay theorems need instead that every call is on the tape (`OnTape`).
- The serializers do what `serialize` and `display` say, apart from the differences the Totality
  paragraph lists: held by the canary tests and the vectors, not proved. A prompt's check, `held`,
  searches the supported containers when the prompt is built, so an opaque object, or one changed
  afterward, is outside it.
- Each call's name is distinct, as [`distinct-names`](../sketches/distinct-names.md) has it; the
  vectors name each call once.

**Exclusions.**
- The exclusion is symbolic: a credential is its own kind of atom, and that a number or a
  reference an adapter returns is not a credential's bytes in disguise is part of the trust
  hypothesis.
- Equal service responses give a live run equal outputs across providers
  (`live_equal_under_equal_responses`); differing responses can give different outputs.

**Leads to.** A replay asks nothing because it reads the tape. A retry reads the tape too, which
raises a related question: when does a retry read only the record, and so fail the same way again?
[`futile-retry`](../sketches/futile-retry.md).
