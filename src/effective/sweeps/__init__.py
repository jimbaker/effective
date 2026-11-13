"""The counted gates that run beside `effective.lint`: each finding is recorded in a baseline that
can only shrink.

| module | what it counts |
|---|---|
| `effective.sweeps.fstring` | f-strings outside a t-string processor's render backend |
| `effective.sweeps.flatten` | the same flatten by `+`, `join`, `format` or `%`, and `print` |
| `effective.sweeps.sleep` | waits that name a duration instead of what they wait for |
"""
