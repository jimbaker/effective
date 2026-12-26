"""Deep research's own pages, in the words of the people who ask it questions.

| page              | shows                                                                      |
|-------------------|----------------------------------------------------------------------------|
| `/`               | what is being researched, what needs attention, and each question answered |
| `/ask`            | a form for a question, and then what it would research and may spend       |
| `/questions/{id}` | one question's answers, the pages that state them, and what was read       |
| `/compare/{id}`   | every subject asked for the same facts, a subject a row                    |

Each reads the run store through `answers`. A question is started, and stopped, by the verbs the
operating pages act through, `run start` and `run cancel`, to which the forms here post. Nothing is
spent before a person starts what `/ask` shows them.
"""

import re
from collections.abc import Sequence
from string.templatelib import Template

from effective.markdown import plain
from effective.operating_api import NotFound, Page, Titled, Visit
from effective.page_parts import Passed, Tile, phase_path, read_again, tiles
from effective.runs import RunState, RunStatus
from examples.deep_research import kestrel
from examples.deep_research.answers import (
    Answers,
    Asked,
    Comparison,
    Fact,
    Question,
    Round,
    Source,
    Value,
    answers,
    comparison,
    facts_id,
    label,
    question_id,
    rounds,
    said,
    series,
    shown,
    slug,
)
from examples.deep_research.deployment import Deployment, deployment
from examples.deep_research.settings import BUDGET, CELL, Research

ASK, QUESTIONS, COMPARE = "/ask", "/questions", "/compare"
READS = ("question list", "question show", "run list", "run show")
"""The verbs a person's roles must grant to read the answers. A search's rounds are shown to one
granted `run history` too."""
COMPARES = (*READS, "question compare")
"""The verbs the comparison needs: it lays out every answer to the same facts."""
ASKS = (*READS, "question request", "run start")
"""The verbs the form needs: it writes the requests, and its button starts them."""

LOOKS = {3: "a quick look", 6: "the usual", 12: "a long look"}
"""How far a question may be taken, by the rounds of searching and reading it is given."""


ROUNDS = re.compile(r"[1-9][0-9]{0,5}")
"""A number of rounds, as the form gives one."""


# --- the home page ------------------------------------------------------------------------


def home(visit: Visit) -> Template:
    held = answers(visit.store, visit.queue)
    under_way = [(one, now) for one in held.questions if (now := one.under_way) is not None]
    trouble = [one for one in held.questions if _trouble(one) is not None]
    answered = [one for one in held.questions if one.answered is not None]
    lost = [run for run in held.rest if run.state is RunState.FAILED]
    waiting = len(trouble) + len(lost)
    figures = [
        Tile(str(waiting), "to look at", "#attention" if waiting else None, urgent=waiting > 0),
        Tile(str(len(under_way)), "being researched"),
        Tile(str(len(answered)), "answered"),
    ]
    asks = t'<p><a class="button" href={visit.to(ASK)}>Ask a question</a></p>'
    attention = [t"<li>{_link(visit, one, held)}: {_trouble(one)}</li>" for one in trouble]
    attention += [
        t"""<li><a href={_operated(visit, run)}>Something this page cannot read</a>:
        it failed.</li>"""
        for run in lost
    ]
    running = [
        t"<li>{_link(visit, one, held)}: {_progress(visit, now)}</li>" for one, now in under_way
    ]
    halted = [
        t"<li>{_link(visit, one, held)}</li>" for one in held.questions if _only_stopped(one)
    ]
    stands = plain(t"{[t'{tile.figure} {tile.counts}. ' for tile in figures]}")
    return t"""{read_again(visit.to("/")) if under_way else ""}
    {asks if visit.may(*ASKS) else ""}<div data-standing={stands}>{tiles(figures)}</div>
    {_listed("Needs a look", attention, at="attention") if attention else ""}
    {_listed("Being researched", running) if running else ""}
    <section><h2>Answered</h2>{_answered(visit, answered, held)}</section>
    {_listed("Stopped before an answer", halted) if halted else ""}
    {_comparisons(visit, held) if visit.may(*COMPARES) else ""}"""


def _only_stopped(question: Question) -> bool:
    """Whether a person stopped the question before it had any answer to show."""
    nothing = question.answered is None and question.under_way is None
    return nothing and question.latest.run.state is RunState.CANCELLED


def _trouble(question: Question) -> str | None:
    """Why someone should look at a question: its latest run failed, or a limit stopped it."""
    latest = question.latest
    if latest.run.state is RunState.FAILED:
        return "something went wrong before it finished."
    if latest.report is not None and latest.report["stopped"] == "budget":
        missing = len(latest.facts) - latest.found
        facts = "fact" if missing == 1 else "facts"
        return plain(t"{_stopped(latest)} {missing} {facts} not settled.") if missing else None
    return None


def _answered(visit: Visit, shown: Sequence[Question], held: Answers) -> Template:
    if not shown:
        return t'<p class="empty">No question has been answered yet.</p>'
    rows = [
        t"""<tr><td>{_link(visit, question, held)}</td>
        <td>{one.found} of {len(one.facts)}</td>
        <td class="amount">{_dollars(one.report["cost"])}</td><td>{one.day}</td></tr>"""
        for question in shown
        if (one := question.answered) is not None and one.report is not None
    ]
    return t"""<div class="rows"><table><thead><tr><th>Question</th><th>Facts found</th>
    <th class="amount">Spent</th><th>Asked
    on</th></tr></thead><tbody>{rows}</tbody></table></div>"""


def _comparisons(visit: Visit, held: Answers) -> Template | str:
    """A link to each comparison: the subjects asked for the same facts, where there are
    several."""
    groups = [group for group in held.compared.values() if len(group) > 1]
    lines = [
        t"""<li><a href={visit.to(plain(t"{COMPARE}/{group[0].wants}"))}>{
            series([question.subject for question in compared.questions])
        }: {held.compares(compared)}</a></li>"""
        for group in groups
        for compared in (comparison(group),)
    ]
    return _listed("Compare", lines) if lines else ""


# --- asking -------------------------------------------------------------------------------


class Unclear(ValueError):
    """What a person typed that no question can be made of: the `field` of the form it is in, and
    words that say what to change."""

    def __init__(self, field: str, said: str) -> None:
        super().__init__(field, said)
        self.field, self.said = field, said

    def __str__(self) -> str:
        return self.said


def wanted_facts(typed: str) -> dict[str, str]:
    """The facts a person asked for, one a line, as `name: what it asks`, or what it asks alone,
    which then names itself. A name is kept as a config holds one (`settings.CELL`)."""
    cells: dict[str, str] = {}
    for line in filter(None, map(str.strip, typed.splitlines())):
        short, colon, asks = line.partition(":")
        called, said = (short.strip(), asks.strip()) if colon else (line, line)
        name = called if CELL.fullmatch(called) else slug(called)
        if not CELL.fullmatch(name) or not said:
            rule = "Begin each fact with a letter, and say what it asks."
            raise Unclear("facts", plain(t"{rule} This one does not: {line}"))
        if name in cells:
            alike = plain(t"Two facts are called {label(name)}. Give each its own name.")
            raise Unclear("facts", alike)
        kept = not colon or called in (name, label(name))
        cells[name] = said if kept else plain(t"{called}: {said}")
    return cells


def _typed(cells: dict[str, str]) -> str:
    """Facts as `wanted_facts` reads them back: as a person calls them, or by their own names where
    that would read back as another question."""
    lines = []
    for name, asks in cells.items():
        called, said = shown(name, asks)
        line = said if called == said else plain(t"{called}: {said}")
        same = wanted_facts(line) == {name: asks}
        lines.append(line if same else plain(t"{name}: {asks}"))
    return "\n".join(lines)


def _limit(typed: str) -> float:
    """A limit in dollars, to the cent, as the page shows it."""
    try:
        dollars = round(float(typed.strip().removeprefix("$")), 2)
    except ValueError:
        dollars = 0.0
    if not 0.01 <= dollars < float("inf"):
        raise Unclear("limit", "Enter an amount in dollars of at least 0.01, such as 1.00.")
    return dollars


def asked_for(typed: dict[str, str]) -> list[Research]:
    """The question of each subject `typed` names, or none before the form is sent."""
    if typed.keys().isdisjoint({"subjects", "facts"}):
        return []
    subjects = list(
        dict.fromkeys(filter(None, map(str.strip, typed.get("subjects", "").splitlines())))
    )
    cells = wanted_facts(typed.get("facts", ""))
    if not subjects:
        raise Unclear("subjects", "Say what to research: at least one subject.")
    if not cells:
        raise Unclear("facts", "Say what you want to know: at least one fact.")
    budget = _limit(typed.get("limit", str(BUDGET)))
    look = typed.get("look", "")
    steps = int(look) if ROUNDS.fullmatch(look) else 6
    return [
        Research(
            question=subject,
            cells=cells,
            steps=steps,
            budget=budget,
            pick="worth",
            second_source=True,
            until_settled=True,
        )
        for subject in subjects
    ]


def ask(visit: Visit) -> Template:
    """The form, which asks for this page again with what was typed, and above it what that would
    research, with the button that starts it. Where no question can be made of what was typed, the
    form says why at the field to change."""
    deployed = deployment()
    try:
        questions, unclear = asked_for(dict(visit.asked)), None
    except Unclear as refused:
        questions, unclear = [], refused
    above = _review(visit, deployed, questions) if questions else t""
    return t"""{_fiction(visit) if deployed.world == "kestrel" else ""}{above}
    {_form(visit, "Change it" if questions else "Your question", unclear)}"""


def _fiction(visit: Visit) -> Template:
    """That a demonstration answers from a small fictional web, and a question it can answer."""
    typed = {"subjects": "\n".join(kestrel.PROBES), "facts": _typed(kestrel.FACTS)}
    return t"""<p class="note">This is a demonstration. It searches a small made-up web about two
    space probes, at made-up prices. <a href={visit.to(ASK, **typed)}>Fill in an
    example</a>.</p>"""


def _form(visit: Visit, heading: str, unclear: Unclear | None) -> Template:
    """The form, with what was typed. The field that is `unclear` says so, and the page opens with
    the keyboard in it."""
    wrong = {"aria-invalid": "true", "aria-describedby": "unclear", "autofocus": True}
    marks = {} if unclear is None else {unclear.field: wrong}
    told = {} if unclear is None else {unclear.field: _what_to_change(unclear)}
    asked, chosen = visit.asked, visit.asked.get("look", "6")
    offered = {str(steps): said for steps, said in LOOKS.items()}
    if ROUNDS.fullmatch(chosen):
        offered.setdefault(chosen, plain(t"as before, {chosen} rounds"))
    looks = [
        t"<option value={steps} selected={steps == chosen}>{said}</option>"
        for steps, said in offered.items()
    ]
    return t"""<section><h2>{heading}</h2><form method="get" action={visit.to(ASK)} class="ask">
    <label>What to research, one a line
    <textarea name="subjects" rows="3" required {marks.get("subjects", {})}>{
        asked.get("subjects", "")
    }</textarea>
    <small>A product, a company, a standard. Each is researched on its own.</small></label>
    {told.get("subjects", "")}
    <label>What you want to know, one fact a line
    <textarea name="facts" rows="5" required {marks.get("facts", {})}>{
        asked.get("facts", "")
    }</textarea>
    <small>Give each a short name, then what it asks, such as <em>License: the license its source
    code is released under</em>. Facts with one definite answer work best.</small></label>
    {told.get("facts", "")}
    <label>The most to spend on each, in dollars
    <input name="limit" inputmode="decimal" value={asked.get("limit", _amount(BUDGET))}
    {marks.get("limit", {})}></label>{told.get("limit", "")}
    <label>How long to look <select name="look">{looks}</select></label>
    <button>Review</button></form></section>"""


def _what_to_change(unclear: Unclear) -> Template:
    return t'<p class="note" id="unclear">{unclear.said}</p>'


def _review(visit: Visit, deployed: Deployment, questions: Sequence[Research]) -> Template:
    """What the questions would research and may spend, and the button that starts them. The
    requests each name a key, so pressing it twice starts each question once."""
    first, count = questions[0], len(questions)
    most = _dollars(sum(one.budget for one in questions))
    if count == 1:
        back = visit.to(plain(t"{QUESTIONS}/{question_id(first.question, first.cells)}"))
    else:
        compared = plain(t"{COMPARE}/{facts_id(first.cells)}")
        back = visit.to(compared if visit.may(*COMPARES) else "/")
    records = [
        t"""<input type="hidden" name="record"
        value={deployed.requested(one).model_dump_json()}>"""
        for one in questions
    ]
    wanted = [
        t"<li><b>{called}</b>: {asks}</li>"
        for called, asks in (shown(name, asks) for name, asks in first.cells.items())
    ]
    each = "" if count == 1 else t", {_dollars(first.budget)} for each"
    return t"""<article class="card review"><h2>Ready to start</h2>
    <p>Research <b>{series([one.question for one in questions])}</b> for:</p><ul>{wanted}</ul>
    <p>It is allowed <b>{most}</b>{each}. Once that is spent it asks for nothing more, though
    answers already on their way can add a little. It stops sooner if two sites agree on every
    fact. Nothing has been spent yet.</p>
    <form method="post" action={visit.to("view/run/start")}>{records}
    <input type="hidden" name="back" value={back}><button>Start</button></form></article>"""


# --- one question -------------------------------------------------------------------------


def question(visit: Visit) -> Titled:
    held = answers(visit.store, visit.queue)
    found = next((one for one in held.questions if one.id == visit.named["question"]), None)
    if found is None:
        raise NotFound("No question with this address has been asked.")
    latest, answered = found.latest, found.answered
    under_way = found.under_way
    told = t"" if answered is None else _told(visit, answered)
    earlier = (
        t"""<p class="note">What follows was found when it was asked on {answered.day}.</p>"""
        if answered is not None and answered is not latest
        else ""
    )
    compared = (
        t"""<p><a href={visit.to(plain(t"{COMPARE}/{found.wants}"))}>Compare it with the others
        asked for the same facts</a></p>"""
        if len(held.compared[found.wants]) > 1 and visit.may(*COMPARES)
        else ""
    )
    runs = [t"<li><a href={_operated(visit, one.run)}>{_run(one)}</a></li>" for one in found.asked]
    stands = TOLD.get((under_way or latest).run.state, "")
    body = t"""{read_again(_here(visit)) if under_way is not None else ""}
    <div data-standing={stands}>{_standing(visit, under_way or latest)}</div>{earlier}{told}
    {_ask_again(visit, found) if under_way is None and visit.may(*ASKS) else ""}
    {compared}
    <section><h2>For an operator</h2><ul>{runs}</ul></section>
    <p><a href={visit.to("/")}>Every question</a></p>"""
    return Titled(held.named(found), body)


TOLD = {
    RunState.PARKED: "The search is waiting to go on",
    RunState.COMPLETED: "The search has finished",
    RunState.FAILED: "Something went wrong before the search finished",
    RunState.CANCELLED: "The search was stopped",
}
"""What a person who hears the page is told when a question's search comes to this state."""


def _standing(visit: Visit, latest: Asked) -> Template:
    """What the latest run is doing, when it has no answer to show."""
    match latest.run.state:
        case RunState.COMPLETED:
            return t""
        case RunState.FAILED:
            return t"""<p class="note refused">Something went wrong before it finished. What it had
            read is kept, so asking for the same facts again does not pay for it twice.</p>"""
        case RunState.CANCELLED:
            return t"""<p class="note">It was stopped before it finished. What it had read is kept,
            so asking for the same facts again does not pay for it twice.</p>"""
        case _:
            stop = (
                t"""<form method="post" action={visit.to("view/run/cancel")} hx-boost="true">
                <input type="hidden" name="task" value={str(latest.run.task_id)}>
                <input type="hidden" name="back" value={_here(visit)}>
                <button class="outline">Stop</button></form>"""
                if visit.may("run cancel")
                else ""
            )
            return t'<div class="note">The research is {_progress(visit, latest)}{stop}</div>'


def _progress(visit: Visit, one: Asked) -> str:
    """How far a run under way has got, by its rounds for a reader who may see them."""
    if one.run.state is RunState.READY:
        return "waiting for its turn to start."
    if not visit.may("run history"):
        return "under way."
    done = rounds(visit.store, visit.queue, one.run.task_id)
    read = len({url for each in done for url in each.read})
    pages = "page" if read == 1 else "pages"
    at, most = max(len(done), 1), one.wanted.steps
    return plain(t"on round {at} of at most {most}, with {read} {pages} read so far.")


def _told(visit: Visit, one: Asked) -> Template:
    """What a finished run found, why it stopped, and what it spent; and, for a person granted
    `run history`, what it searched for and read."""
    if one.report is None:
        return t""
    read = t""
    if visit.may("run history"):
        looked = rounds(visit.store, visit.queue, one.run.task_id)
        found = [_passed(n, each) for n, each in enumerate(looked, 1)]
        read = t"""<details><summary>What it read, round by
        round</summary>{phase_path(found)}</details>"""
    figures = [
        Tile(plain(t"{one.found} of {len(one.facts)}"), "facts found"),
        Tile(_dollars(one.report["cost"]), plain(t"spent of {_dollars(one.wanted.budget)}")),
    ]
    return t"""{tiles(figures)}
    <section><h2>What it found</h2><div class="facts">{[_fact(fact) for fact in one.facts]}</div>
    </section>
    <section><h2>How it looked</h2><p>{_stopped(one)}</p>{read}</section>"""


def _stopped(one: Asked) -> str:
    """Why a finished run stopped."""
    match one.ended:
        case "settled":
            return "It stopped because two sites agree on every fact."
        case "steps":
            return "It stopped after the last round it was given."
        case "leads":
            return "It stopped because it ran out of places to look."
        case "budget":
            return "It stopped because it had spent what it was allowed."
        case _:
            return (
                "It stopped at a limit all questions share. Ask the person who looks after this"
                " service for more."
            )


def _fact(fact: Fact) -> Template:
    """A fact's answer with the pages that state it, or why it has none with what they say."""
    asks = t'<h3>{fact.name}</h3><p class="asks">{fact.asks}</p>'
    if fact.settled is not None:
        others = [_value(value, "small") for value in fact.others]
        rest = (
            t"<details><summary>Other sites say otherwise</summary>{others}</details>"
            if others
            else ""
        )
        return t'<article class="card">{asks}{_value(fact.settled, "answer")}{rest}</article>'
    said = [_value(value, "answer") for value in fact.others]
    return t"""<article class="card">{asks}<p class="unsettled">Not settled. {fact.unsettled}{
        ":" if said else "."
    }</p>{said}</article>"""


def _value(value: Value, size: str) -> Template:
    quotes = [t"<li><q>{source.quote}</q> {_page(source)}</li>" for source in value.sources]
    return t"<p class={size}>{value.said}</p><ul>{quotes}</ul>"


def _page(source: Source, named: str | None = None) -> Template:
    """A page by its site, linked when a browser may open its address."""
    said = named or source.site
    return t'<a href={source.href} rel="noopener noreferrer" target="_blank">{said}</a>'


def _passed(n: int, each: Round) -> Passed:
    """The search's round `n`: what it searched for, and the pages it read."""
    searched = [t"<li>Searched for <q>{query}</q></li>" for query in each.searched]
    if each.empty:
        many = "One search" if each.empty == 1 else plain(t"{each.empty} searches")
        searched.append(t"<li>{many} found nothing.</li>")
    if each.unread:
        many = "One page" if each.unread == 1 else plain(t"{each.unread} pages")
        searched.append(t"<li>{many} could not be read.</li>")
    pages = [t"<li>Read {_page(Source(url, ''), url)}</li>" for url in each.read]
    return Passed(plain(t"Round {n}"), t"<ul>{searched}{pages}</ul>")


def allowed_again(one: Asked) -> tuple[float, int]:
    """The dollars and the look another try starts from: what this one had, and more of whichever
    stopped it."""
    budget, steps, report = one.wanted.budget, one.wanted.steps, one.report or {}
    if report.get("refused") == "budget":
        budget *= 2
    if report.get("stopped") == "steps":
        steps = next((most for most in LOOKS if most > steps), steps)
    return budget, steps


def _ask_again(visit: Visit, found: Question) -> Template:
    """A link to the form, filled in as the question was last asked."""
    budget, look = allowed_again(found.latest)
    typed = {
        "subjects": found.subject,
        "facts": _typed(found.latest.wanted.cells),
        "limit": _amount(budget),
        "look": str(look),
    }
    return t"""<p><a class="button" href={visit.to(ASK, **typed)}>Ask again</a>
    <small>You can change it first. What it read is kept, so the same facts cost little to ask
    for again. Other facts may mean reading the pages again.</small></p>"""


# --- comparing subjects -------------------------------------------------------------------


def compare(visit: Visit) -> Titled:
    every = answers(visit.store, visit.queue)
    held = every.compared.get(visit.named["facts"])
    if not held:
        raise NotFound("No question with these facts has been asked.")
    compared = comparison(held)
    rows = [
        t"<tr><td>{_link(visit, one)}{_asked_on(one)}</td>{_row(one, compared)}</tr>"
        for one in compared.questions
    ]
    here = visit.to(plain(t"{COMPARE}/{visit.named['facts']}"))
    going = sum(one.under_way is not None for one in held)
    again = read_again(here) if going else ""
    stands = plain(t"{going} still being researched")
    heads = [t"<th>{head}</th>" for head in compared.heads]
    body = t"""{again}<div class="rows" data-standing={stands}><table><thead><tr>
    <th>Subject</th>{heads}</tr>
    </thead><tbody>{rows}</tbody></table></div>
    <p><a href={visit.to("/")}>Every question</a></p>"""
    return Titled(plain(t"Compared: {every.compares(compared)}"), body)


def _asked_on(one: Question) -> Template | str:
    """When a subject's answer was asked, if a later time it was asked has none."""
    if one.asked_on is None:
        return ""
    return t'<br><span class="note">{one.asked_on}</span>'


def _row(one: Question, compared: Comparison) -> Template | list[Template]:
    if facts := compared.row(one):
        return [_cell(fact) for fact in facts]
    return t'<td colspan={len(compared.cells)} class="empty">{one.standing}</td>'


def _cell(fact: Fact) -> Template:
    if fact.settled is None:
        return t'<td class="empty">{said(fact)}</td>'
    return t"<td>{said(fact)}</td>"


# --- what the pages share -----------------------------------------------------------------


def _link(visit: Visit, one: Question, held: Answers | None = None) -> Template:
    """A question's link: its subject, or, on a page of questions that ask for other facts, what
    it goes by among those `held`."""
    name = one.subject if held is None else held.named(one)
    return t"<a href={visit.to(plain(t'{QUESTIONS}/{one.id}'))}>{name}</a>"


def _operated(visit: Visit, run: RunStatus) -> str | None:
    return visit.to_run(str(run.task_id))


def _here(visit: Visit) -> str:
    """The address of the question's page shown."""
    return visit.to(plain(t"{QUESTIONS}/{visit.named['question']}"))


def _listed(heading: str, lines: Sequence[Template], at: str | None = None) -> Template:
    return t"<section id={at}><h2>{heading}</h2><ul>{lines}</ul></section>"


def _dollars(amount: float) -> str:
    return plain(t"${amount:,.2f}")


def _amount(dollars: float) -> str:
    return plain(t"{dollars:.2f}")


def _run(one: Asked) -> str:
    """A run by when it was asked, to the minute, and its state."""
    hour = "" if one.at is None else t" at {one.at:%H:%M} UTC"
    return plain(t"Asked on {one.day}{hour}, {one.run.state}")


STYLE = """
.amount { text-align: right; }
.ask { display: grid; gap: var(--space-5); max-width: 44rem; }
.ask input, .ask select { max-width: 14rem; display: block; }
.ask button { justify-self: start; }
.ask small, p > small { color: var(--muted-foreground); font-weight: 400; }
.card { padding: var(--space-5); margin-block: 0 var(--space-4); max-width: 48rem; }
.card h2, .card h3 { margin-top: 0; }
.review { border-top: 3px solid var(--primary); margin-block: var(--space-4) var(--space-8); }
.card p { margin-block: var(--space-1) var(--space-3); }
.card ul { margin: 0 0 var(--space-3); overflow-wrap: anywhere; }
.asks { color: var(--muted-foreground); }
.answer { font-size: var(--text-4); font-weight: 600; overflow-wrap: anywhere; }
.unsettled { color: var(--warning); font-weight: 600; }
details > .path { margin: var(--space-4) var(--space-6); }
.note form { margin-top: var(--space-3); }
"""
"""The pages' styles, over `effective.theme`'s variables."""

PAGES = (
    Page("/", "Questions", home, needs=READS, style=STYLE),
    Page(ASK, "Ask a question", ask, needs=ASKS, style=STYLE),
    Page(plain(t"{QUESTIONS}/{{question}}"), "One question", question, needs=READS, style=STYLE),
    Page(plain(t"{COMPARE}/{{facts}}"), "Compared", compare, needs=COMPARES, style=STYLE),
)
"""The pages `deep-research serve` serves beside the operating pages."""

__all__ = ["PAGES"]
