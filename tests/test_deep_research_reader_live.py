"""What the model that reads for deep research makes of a page, asked of `claude -p` itself: the
prompt's rules are words, so only the model shows whether it keeps them. Each page is a short form
of one a run was misled by. `just claude-test` runs these, and `just test` leaves the `claude` tier
out. A model slips now and then: haiku rejected another project's license in 18 of 20 readings on
2026-12-13. So each page is read three times and judged by what most of the readings say, which
catches a prompt that stops working, and measures no accuracy."""

import shutil
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from effective.api import Effect
from effective.cost import MeteredInterpreter
from effective.domain import CallTool
from effective.handlers.durable import DurableHandler
from effective.interpreters.cli import ClaudePrint
from effective.spend import TokenBudget
from examples.deep_research.kestrel import html_page
from examples.deep_research.research import Lead, read

pytestmark = [
    pytest.mark.claude,
    pytest.mark.skipif(shutil.which("claude") is None, reason="the `claude` command is not here"),
]

CELLS = {
    "license": "the license its source code is released under",
    "storage": "the database it keeps a workflow's state in by default",
}

ANOTHER_S_LICENSE = (
    "https://github.com/restic/rest-server/blob/master/LICENSE",
    "The BSD 2-Clause License Copyright (c) 2015, Bertil Chapuis. All rights reserved. "
    "Redistribution and use in source and binary forms, with or without modification, are "
    "permitted provided that the following conditions are met.",
)
ITS_LICENSE = (
    "https://github.com/restatedev/restate/blob/main/LICENSE",
    "Business Source License 1.1 Parameters Licensor: Restate Software, Inc., Restate GmbH "
    "Licensed Work: Restate. Additional Use Grant: You may make use of the Licensed Work, "
    "but not for a Public Restate Platform Service. Change Date: 4 years after release. "
    "Change License: Apache License, Version 2.0.",
)
NO_DEFAULT = (
    "https://blog.example/durable-execution",
    "DBOS Transact is a library. From then on, DBOS records the progress of each workflow in "
    "Postgres so the program can recover from any failure without repeating completed work.",
)
AN_SDK_S_LICENSE = (
    "https://github.com/restatedev/sdk-go/blob/main/LICENSE",
    "MIT License Copyright (c) 2023 - Restate Software, Inc., Restate GmbH Permission is hereby "
    "granted, free of charge, to any person obtaining a copy of this software.",
)


def no_tool(op: CallTool[Any]) -> Any:
    raise AssertionError(op)  # a reading calls no tool: its page is given


@pytest.mark.parametrize(
    ("subject", "cell", "page", "counted"),
    [
        ("Restate", "license", ANOTHER_S_LICENSE, set()),
        ("Restate", "license", ITS_LICENSE, {"business source license 1.1"}),
        ("DBOS Transact", "storage", NO_DEFAULT, set()),
        ("Restate", "license", AN_SDK_S_LICENSE, set()),
    ],
    ids=[
        "another project's license",
        "its license, with no comment",
        "a database, not a default",
        "its SDK's license, not its own",
    ],
)
def test_the_reader_reports_only_what_a_page_answers_of_the_subject(
    sqlite_app, tmp_path: Path, subject: str, cell: str, page: tuple[str, str], counted: set[str]
):
    def reading() -> Effect[list[str]]:
        finding = yield from read(subject, CELLS, Lead(cell, subject), html_page(*page))
        return [claim.value for claim in finding.claims if claim.cell == cell]

    reader = ClaudePrint("haiku", TokenBudget(tmp_path / "spend", 100_000), estimate=0)
    app = sqlite_app()

    @app.register_task("read")
    def task(_params, ctx):
        return DurableHandler(ctx, MeteredInterpreter(llm=reader, tools=no_tool)).run(reading)

    def once() -> frozenset[str]:
        ended = app.run_until_result(app.spawn("read", {}, max_attempts=1))
        assert ended is not None
        assert ended.state == "completed", ended.failure
        return frozenset(value.removeprefix("the ") for value in ended.result)

    ((most, times),) = Counter(once() for _ in range(3)).most_common(1)
    assert (set(most), times >= 2) == (counted, True)
