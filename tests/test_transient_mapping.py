"""The provider→substrate error boundary, on ALL THREE call paths (retry consult, decision 1).

Only `structured_extract` mapped provider failures into `TransientError`. A blip on the ReAct
turn path or the JSON path was therefore a hard failure `retry_domain` never saw, while the same
blip on the extraction path retried cleanly — a boundary that covers one of three doors is not a
boundary. These pin all three, plus the 429 rule.

The 429 rule is a coupling, not a preference: a `RateLimited` is transient (it will pass) but
re-firing at once makes the limit worse, so `retry_domain` retries it ONLY with a `backoff`
configured. The two are one switch so that "retry a 429 immediately" cannot be spelled.

`openai` is an optional import here: `_transient_types()`/`_rate_limit_types()` return `()` when
the SDK is absent, so these tests construct the real exception types when available and skip the
provider-shaped rows when not.
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from effective.domain import AskLLM
from effective.interpreters.openai import (
    GPT5_NANO,
    _retry_after,
    json_complete,
    structured_extract,
)
from effective.layers import RateLimited, TransientError, drive_through, retry_domain

openai = pytest.importorskip("openai", reason="the provider mapping needs the real SDK types")


def _connection_error() -> Exception:
    return openai.APIConnectionError(request=SimpleNamespace())


def _rate_limit_error(headers: dict[str, str] | None = None) -> Exception:
    response = SimpleNamespace(status_code=429, headers=headers or {}, request=SimpleNamespace())
    return openai.RateLimitError("slow down", response=response, body=None)


class _Raises:
    """A client whose every completion call raises `exc`."""

    def __init__(self, exc: Exception) -> None:
        self.exc = exc
        self.calls = 0
        self.chat = SimpleNamespace(completions=self)

    def parse(self, **kwargs):
        self.calls += 1
        raise self.exc

    def create(self, **kwargs):
        self.calls += 1
        raise self.exc


class _Turn(SimpleNamespace):
    pass


# --- door 1: structured_extract (the path that was already mapped) ------------------------


def test_structured_extract_maps_a_connection_error():
    client = _Raises(_connection_error())
    with pytest.raises(TransientError, match="APIConnectionError"):
        structured_extract(client, model="m", messages=[], response_format=_Turn, price=GPT5_NANO)


# --- door 2: json_complete (was UNMAPPED) -------------------------------------------------


def test_json_complete_maps_a_connection_error():
    client = _Raises(_connection_error())
    with pytest.raises(TransientError, match="APIConnectionError"):
        json_complete(client, model="m", messages=[], price=GPT5_NANO)


# --- door 3: the turn caller, covering BOTH subclasses via `__call__` (was UNMAPPED) -------


def test_the_turn_caller_maps_a_connection_error():
    from effective.interpreters.openai import OpenAITurnCaller

    caller = OpenAITurnCaller(_Raises(_connection_error()), system_prompt="s")
    with pytest.raises(TransientError, match="APIConnectionError"):
        caller(AskLLM(messages=[], response_schema=str))


def test_the_llamacpp_caller_maps_through_the_same_door():
    """One `_as_transient` in `__call__` covers every `_complete` subclass — the reason it lives
    there and not in each override."""
    from effective.interpreters.openai import LlamaCppTurnCaller

    caller = LlamaCppTurnCaller(_Raises(_connection_error()), system_prompt="s", model="local")
    with pytest.raises(TransientError, match="APIConnectionError"):
        caller(AskLLM(messages=[], response_schema=str))


# --- the 429 rule -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("headers", "after"),
    [
        ({}, None),
        ({"retry-after": "120"}, 120.0),
        ({"retry-after": "soon"}, None),
    ],
)
def test_a_429_maps_to_RateLimited_which_IS_a_TransientError(headers, after):
    """It carries the seconds the provider's `Retry-After` names, so a retry waits at least as
    long."""
    client = _Raises(_rate_limit_error(headers))
    with pytest.raises(RateLimited) as ei:
        json_complete(client, model="m", messages=[], price=GPT5_NANO)
    assert isinstance(ei.value, TransientError)  # it is transient...
    assert ei.value.after == after


def test_retry_domain_does_NOT_re_fire_a_429_without_a_backoff():
    """...but re-firing at once makes the limit worse, so the default re-raises it unretried."""
    attempts = []

    def base(op):
        attempts.append(op)
        raise RateLimited("429")

    with pytest.raises(RateLimited):
        drive_through([retry_domain(attempts=3)], AskLLM(messages=[], response_schema=str), base)
    assert len(attempts) == 1  # tried once, not four times


def test_retry_domain_DOES_re_fire_a_429_with_a_backoff_and_sleeps_between():
    slept: list[float] = []
    attempts: list[Any] = []

    def base(op):
        attempts.append(op)
        raise RateLimited("429")

    with pytest.raises(RateLimited):
        drive_through(
            [retry_domain(attempts=2, backoff=lambda n: 0.5 * 2**n, sleep=slept.append)],
            AskLLM(messages=[], response_schema=str),
            base,
        )
    assert len(attempts) == 3  # 2 retries + the original
    assert slept == [0.5, 1.0]  # and it waited longer each time


def test_a_plain_transient_still_retries_immediately_by_default():
    """The 429 rule is scoped to 429s: a connection blip keeps its immediate retry."""
    calls = {"n": 0}

    def base(op):
        calls["n"] += 1
        if calls["n"] < 3:
            raise TransientError("blip")
        return "ok"

    result = drive_through(
        [retry_domain(attempts=3)], AskLLM(messages=[], response_schema=str), base
    )
    assert result == "ok"
    assert calls["n"] == 3


def test_no_backoff_sleep_happens_after_the_final_attempt():
    """A backoff between attempts, not a pointless wait before giving up."""
    slept: list[float] = []

    def base(op):
        raise TransientError("blip")

    with pytest.raises(TransientError):
        drive_through(
            [retry_domain(attempts=2, backoff=lambda n: 1.0, sleep=slept.append)],
            AskLLM(messages=[], response_schema=str),
            base,
        )
    assert len(slept) == 2  # between the three attempts, never after the last


# --- the policy, tested directly -----------------------------------------------------------
#
# `wait_before_retry` is module-level precisely so the RULE can be read and checked without
# driving a generator through a trampoline. These rows are the decision table; the tests above
# are the integration.


@pytest.mark.parametrize(
    ("exc", "attempt", "attempts", "backoff", "expected"),
    [
        # exhausted: nothing retries, whatever the exception or config
        (TransientError("x"), 2, 2, None, None),
        (TransientError("x"), 2, 2, lambda n: 1.0, None),
        (RateLimited("x"), 5, 2, lambda n: 1.0, None),
        # no backoff configured: a plain transient re-fires at once...
        (TransientError("x"), 0, 2, None, 0.0),
        # ...but a 429 does not re-fire at all — there is nothing to wait with
        (RateLimited("x"), 0, 2, None, None),
        # backoff configured: both retry, after the configured delay
        (TransientError("x"), 0, 2, lambda n: 0.5 * 2**n, 0.5),
        (RateLimited("x"), 1, 2, lambda n: 0.5 * 2**n, 1.0),
        # the service names its wait: the retry waits at least that long
        (RateLimited("x", after=120), 0, 2, lambda n: 0.5 * 2**n, 120),
        (RateLimited("x", after=0.1), 1, 2, lambda n: 0.5 * 2**n, 1.0),
    ],
)
def test_the_retry_policy_decision_table(exc, attempt, attempts, backoff, expected):
    from effective.layers import wait_before_retry

    assert wait_before_retry(exc, attempt, attempts, backoff) == expected


def test_the_policy_gives_ONE_answer_for_every_reason_to_stop():
    """Exhaustion and un-retryability collapse to the same `None`, which is what lets the layer
    stay mechanical — it never asks *why*, only *whether* and *how long*."""
    from effective.layers import wait_before_retry

    exhausted = wait_before_retry(TransientError("x"), 3, 3, None)
    unretryable = wait_before_retry(RateLimited("x"), 0, 3, None)
    assert exhausted is unretryable is None


class _Mailbox(TransientError):
    pass


class _Model(TransientError):
    pass


@pytest.mark.parametrize(("raised", "tries"), [(_Mailbox, 2), (_Model, 1)])
def test_retry_domain_re_fires_only_the_errors_it_names(raised, tries):
    """A retry can name the errors of one service, so another service's own retries are left to
    it."""
    attempts = []

    def base(op):
        attempts.append(op)
        raise raised("down")

    with pytest.raises(raised):
        drive_through(
            [retry_domain(attempts=1, on=(_Mailbox, RateLimited))],
            AskLLM(messages=[], response_schema=str),
            base,
        )
    assert len(attempts) == tries


NOW = datetime(2026, 10, 21, 7, 26, tzinfo=UTC)


@pytest.mark.parametrize(
    ("named", "after"),
    [
        ("Wed, 21 Oct 2026 07:28:00 GMT", 120.0),
        ("Wed, 21 Oct 2026 07:28:00 -0000", 120.0),
        ("Wed, 21 Oct 2026 07:20:00 GMT", 0.0),
        ("90", 90.0),
        ("Wed, 32 Oct 2026", None),
    ],
)
def test_a_429_waits_the_seconds_its_retry_after_names_as_a_number_or_a_date(named, after):
    throttled = _rate_limit_error({"retry-after": named})
    assert _retry_after(throttled, now=lambda: NOW) == after
