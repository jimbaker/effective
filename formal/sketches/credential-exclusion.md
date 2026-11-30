# No credential reaches the record

**Needs.** [`replay`](replay.md).

**What can go wrong.** A step calls a service with an API key. A run's checkpoints, ledger rows,
results, failures, and telemetry are read long after by others, and a key in any of them is
exposed.

**Claim.** A config names a credential by a reference, `SecretRef`; the handler resolves it to a
`Secret` inside the live step, and the adapter reveals the string to the service alone. In the
model, a run that starts with no revealed string on its tape and no credential in what it has
recorded keeps both so, whatever the provider, *given the trust hypothesis*: no literal the
program writes and no service response holds a revealed string. The code adds a part the model
cannot see: an adapter raises and logs nothing that holds one. And a replay whose every call is on
the tape asks the credential provider nothing.

**Why it holds.** The proof establishes an invariant by induction on the program's instructions:
the tape's values hold no revealed string, and what is recorded holds no credential. A call already
on the tape changes nothing. A live call's response is clean by the hypothesis, so writing it
records no credential, or the write refuses and the refusal names references only, if any. A write
evaluates literals and tape values, both clean. In the model the durable surfaces refuse a
`Secret`, and a failure or a telemetry span shows its reference. The replay theorem is the same
induction: a call on the tape takes the replay branch, which never asks the provider.

**Where it stops.** The exclusion is symbolic: a credential is its own kind of atom in the model,
and that a number an adapter returns is not a key's bytes in disguise is part of the hypothesis.
Equal service responses give equal live-run outputs across providers; differing responses can
differ. The theorems hold whichever references a refusal names, and the code's differs by surface: a
serialization error names none. A telemetry span refuses a secret-bearing pydantic model, where the
model displays its reference.

**Basis.** `exclusion` and `replay_asks_nothing` in `formal/lean/Effective/Secrets.lean`. Each premise
of `exclusion` has a run that leaks without it: `exclusion_needs_the_service`,
`exclusion_needs_the_program`, and `exclusion_needs_a_clean_tape`. Two rejected designs are told
apart: `unwrapping_leaks`, a serializer that writes a `Secret` as its credential, and
`eager_resolution_asks_on_replay`, a run that resolves a call before it reads the tape. The code is `SecretRef`, `Secret`, and the
`SecretRecorded` refusal (`src/effective/config/secrets.py`). `tests/test_secret_conformance.py`
runs the model's rows through the live serializers and durable runs; `tests/test_config_secrets.py`
runs canary credentials end to end. The rest is on the
[correspondence page](../correspondence/credential-exclusion.md).
