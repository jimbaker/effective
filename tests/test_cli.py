"""A command line a config stands up: each flag one more layer, `config show` the provenance, every
refusal a `Refusal`."""

from dataclasses import dataclass, field
from string.templatelib import Template
from typing import Any, Literal, Self

import pytest
from pydantic import BaseModel, ConfigDict, Field, model_validator

from effective.cli import (
    CommandCollision,
    Entry,
    FlagCollision,
    NotACommandName,
    command,
    configurable,
    configured,
    group,
    shows_config,
)
from effective.command import Refusal, Report, run
from effective.config.combinator import (
    FLOAT,
    INT,
    SECRET,
    STR,
    Undeclared,
    declare,
    digest,
    given,
    history,
    list_of,
    map_of,
    optional,
    over,
    record,
    union,
)
from effective.config.secrets import SecretRef
from effective.markdown import markdown

REF = SecretRef(scope="firm", name="ledger", purpose="erp")


class Models(BaseModel):
    proposer: str
    critic: str


class Firm(BaseModel):
    case: str
    critic: bool
    erp: str
    budget: float | None
    seeds: list[int]
    models: Models
    limits: dict[str, int]
    password: SecretRef


FIRM = union(
    given("case", "sla-cap"),
    given("critic", True),
    given("erp", "scripted"),
    given("budget", None, optional(FLOAT)),
    given("seeds", [1]),
    given("models.proposer", "scripted"),
    given("models.critic", "scripted"),
    given("limits", {"rounds": 3}, record(rounds=INT)),
    given("password", REF, SECRET),
)


def hole(said: Report | Refusal) -> str:
    """The one value a command's text holds: the run's JSON, or the refusal."""
    assert isinstance(said.text, Template)
    return str(said.text.values[0])


def firm(argv: list[str], config=FIRM) -> Any:
    """What the command returns: the resolved firm, as `run` would receive it, or the refusal."""
    main = command(
        config,
        Firm,
        lambda resolved: Report(t"{resolved.model_dump_json()}"),
        positional=("case",),
        aliases={"odoo": {"erp": "odoo"}, "frugal": {"budget": 1.0, "critic": False}},
    )
    said = main(argv)
    if isinstance(said, Report):
        return Firm.model_validate_json(hole(said))
    return said


def test_no_flags_runs_the_base():
    assert firm([]) == Firm(
        case="sla-cap",
        critic=True,
        erp="scripted",
        budget=None,
        seeds=[1],
        models=Models(proposer="scripted", critic="scripted"),
        limits={"rounds": 3},
        password=REF,
    )


@pytest.mark.parametrize(
    ("argv", "field", "value"),
    [
        (["discount"], "case", "discount"),
        (["-"], "case", "-"),
        (["--case", "-"], "case", "-"),
        (["--case=-file"], "case", "-file"),
        (["--", "-file"], "case", "-file"),
        (["--budget=-1"], "budget", -1.0),
        (["--case", "clean"], "case", "clean"),
        (["--no-critic"], "critic", False),
        (["--budget", "5"], "budget", 5.0),
        (["--seeds", "2", "--seeds", "3"], "seeds", [2, 3]),
        (["--models.critic", "gpt"], "models", Models(proposer="scripted", critic="gpt")),
        (["--limits", '{"rounds": 5}'], "limits", {"rounds": 5}),
        (["--odoo"], "erp", "odoo"),
        (["--frugal"], "budget", 1.0),
        (["--odoo", "--erp", "odoo"], "erp", "odoo"),
    ],
)
def test_a_flag_sets_one_declared_name(argv, field, value):
    assert getattr(firm(argv), field) == value


class Piped(BaseModel):
    source: Literal["-", "file"]
    sources: list[str]


@pytest.mark.parametrize(
    ("argv", "field", "value"),
    [
        (["-"], "source", "-"),
        (["--", "-"], "source", "-"),
        (["--source", "-"], "source", "-"),
        (["file", "--sources", "-"], "sources", ["-"]),
        (["file", "--sources", "a", "--sources", "-"], "sources", ["a", "-"]),
    ],
)
def test_standard_inputs_name_meets_a_choice_and_fills_a_list(argv, field, value):
    config = union(given("source", "file", STR), given("sources", [], list_of(STR)))
    main = command(
        config,
        Piped,
        lambda resolved: Report(t"{resolved.model_dump_json()}"),
        positional=("source",),
    )
    said = main(argv)
    assert isinstance(said, Report)
    assert getattr(Piped.model_validate_json(hole(said)), field) == value


def test_a_secret_reference_takes_json():
    other = SecretRef(scope="firm", name="ledger", purpose="audit")
    assert firm(["--password", other.model_dump_json()]).password == other


@pytest.mark.parametrize(
    ("argv", "says"),
    [
        (["--odoo", "--erp", "live"], "erp is 'live' in one part and 'odoo' in another"),
        (["--frugal", "--critic"], "critic is True in one part and False in another"),
        (["--limits", '{"turns": 5}'], "limits needs a value of"),
        (["--limits", "{"], "limits needs a value of"),
        (["--password", '{"scope": "firm"}'], "password needs a value of"),
        (["--bogus"], "--bogus"),
        (["--seeds", "x"], "--seeds"),
        (["--no-odoo"], "--no-odoo"),
    ],
)
def test_a_refusal_is_a_refusal(argv, says):
    refused = firm(argv)
    assert isinstance(refused, Refusal)
    assert says in hole(refused)


class Regional(Firm):
    model_config = ConfigDict(use_attribute_docstrings=True)
    region: str
    """The region the books are kept in."""


def test_a_hole_the_command_line_leaves_is_refused_naming_its_flag_and_its_help():
    main = command(union(FIRM, declare("region", STR)), Regional, lambda resolved: None)
    refused = main([])
    assert isinstance(refused, Refusal)
    assert isinstance(refused.text, Template)
    assert markdown(refused.text) == "set --region: The region the books are kept in."


class Undescribed(BaseModel):
    region: str
    zone: str


def test_each_flag_the_command_line_must_set_is_refused_in_its_own_paragraph():
    main = command(union(declare("region", STR), declare("zone", STR)), Undescribed, print)
    refused = main([])
    assert isinstance(refused, Refusal)
    assert isinstance(refused.text, Template)
    assert markdown(refused.text) == "set --region\n\nset --zone"


class Flagged(BaseModel):
    flags: dict[str, str]


@pytest.mark.parametrize(
    ("config", "shown"),
    [
        (declare("flags", map_of(STR)), "Default: {}."),
        (given("flags", {"a": "alpha"}, map_of(STR)), 'Default: {"a": "alpha"}.'),
    ],
)
def test_help_shows_a_family_s_members_as_its_default(capsys, monkeypatch, config, shown):
    monkeypatch.setenv("COLUMNS", "200")
    command(config, Flagged, print)(["--help"])
    shown_by = {
        line.split()[1]: line for line in capsys.readouterr().out.splitlines() if "--" in line
    }
    line = shown_by["--flags"]
    assert shown in line
    assert "Required." not in line


def test_help_marks_a_flag_the_command_line_must_set(capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")  # each flag's help on one line
    main = command(union(FIRM, declare("region", STR)), Regional, lambda resolved: None)
    main(["--help"])
    shown = {
        line.split()[1]: line for line in capsys.readouterr().out.splitlines() if "--" in line
    }
    assert "Required." in shown["--region"]
    assert "Required." not in shown["--erp"]


def test_a_hole_the_command_line_fills_resolves():
    holed = union(FIRM, declare("region", STR))
    main = command(holed, Regional, lambda resolved: Report(t"{resolved.region}"))
    said = main(["--region", "eu"])
    assert isinstance(said, Report)
    assert hole(said) == "eu"


def test_a_positional_name_must_be_declared():
    with pytest.raises(Undeclared):
        command(FIRM, Firm, lambda resolved: None, positional=("round",))


def test_show_prints_each_name_its_layers_and_the_digest_and_runs_nothing(capsys):
    ran = []
    main = configurable(command(FIRM, Firm, ran.append, aliases={"odoo": {"erp": "odoo"}}))
    assert run(main, ["config", "show", "--odoo"]) == 0
    shown = capsys.readouterr().out
    assert ran == []
    rows = {
        line.split("|")[1].strip(): line for line in shown.splitlines() if line.startswith("|")
    }
    assert "| cli " in rows["`erp`"]
    assert "| base " in rows["`case`"]
    assert '`"odoo"`' in rows["`erp`"]
    assert "`unbound`" not in shown


def test_show_names_the_digest_of_the_layered_config(capsys):
    main = configurable(command(given("erp", "scripted"), Firm, lambda resolved: None))
    run(main, ["config", "show", "--erp", "odoo"])
    assert f"digest `{digest(given('erp', 'odoo'))}`" in capsys.readouterr().out


def test_show_names_an_unbound_hole(capsys):
    main = configurable(command(declare("seeds", list_of(INT)), Firm, lambda resolved: None))
    run(main, ["config", "show"])
    assert "`unbound`" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("rounds", "said"),
    [(2, Report), (0, Refusal)],
    ids=["a line that validates", "a value the model refuses"],
)
def test_config_check_validates_the_line_and_runs_nothing(rounds, said):
    ran = []
    main = configurable(command(given("rounds", 1), Bounded, ran.append))
    checked = main(["config", "check", "--rounds", str(rounds)])
    assert (type(checked), ran) == (said, [])


@pytest.mark.parametrize("mode", ["show", "check"])
def test_config_refuses_a_command_that_does_not_stop_at_its_config_before_it_runs(mode):
    ran = []

    def write(argv):
        ran.append(argv)
        return Report(t"wrote")

    main = configurable(group("firm", write=Entry("write", write)))
    assert (type(main(["config", mode, "write"])), ran) == (Refusal, [])


def test_a_wrapper_shows_config_marks_hands_the_mode_on():
    ran = []
    inner = command(given("erp", "x"), Firm, ran.append)
    main = configurable(group("firm", run=Entry("run it", shows_config(lambda argv: inner(argv)))))
    assert isinstance(main(["config", "show", "run"]), Report)
    assert ran == []


@pytest.mark.parametrize("word", ["config", "configs"])
def test_a_group_that_names_config_or_a_typo_of_it_cannot_be_made_configurable(word):
    with pytest.raises(CommandCollision):
        configurable(group("firm", **{word: Entry("its own", command(FIRM, Firm, print))}))


@dataclass(eq=True)
class Unhashable:
    """A command as a callable object that has no hash."""

    ran: list = field(default_factory=list)

    def __call__(self, argv):
        self.ran.append(argv)
        return Report(t"ran")


def test_config_refuses_an_unhashable_command_before_it_runs():
    leaf = Unhashable()
    main = configurable(group("firm", write=Entry("write", leaf)))
    assert (type(main(["config", "show", "write"])), leaf.ran) == (Refusal, [])


def test_shows_config_keeps_a_group_s_words_for_the_collision_check():
    marked = shows_config(group("firm", config=Entry("its own", command(FIRM, Firm, print))))
    with pytest.raises(CommandCollision):
        configurable(marked)


def test_an_empty_group_lists_config_with_no_word():
    listed = configurable(group("firm"))([])
    assert isinstance(listed, Report)
    assert isinstance(listed.text, Template)
    assert "config show|check" in markdown(listed.text)


def test_only_a_group_or_a_built_command_can_be_made_configurable():
    with pytest.raises(ValueError, match="configurable"):
        configurable(lambda argv: Report(t"ran"))


@pytest.mark.parametrize("argv", [["config"], ["config", "--help"]])
def test_config_lists_show_and_check(argv):
    main = configurable(command(given("erp", "x"), Firm, lambda resolved: None))
    listed = main(argv)
    assert isinstance(listed, Report)
    assert isinstance(listed.text, Template)
    assert {"show", "check"} <= set(markdown(listed.text).replace("`", " ").split())


def test_config_takes_show_or_check():
    main = configurable(command(given("erp", "x"), Firm, lambda resolved: None))
    assert isinstance(main(["config", "list"]), Refusal)


def test_a_group_lists_config_beside_its_commands():
    main = configurable(group("firm", run=Entry("run it", command(FIRM, Firm, print))))
    listed = main(["--help"])
    assert isinstance(listed, Report)
    assert isinstance(listed.text, Template)
    assert "config show|check" in markdown(listed.text)


def test_a_refusal_exits_two_on_stderr(capsys):
    main = command(given("erp", "scripted"), Firm, lambda resolved: None)
    assert run(main, ["--erp", "1", "--bogus"]) == 2
    assert "--bogus" in capsys.readouterr().err


class Bounded(BaseModel):
    rounds: int = Field(gt=0)


def test_a_value_the_model_refuses_is_a_refusal():
    main = command(given("rounds", 0), Bounded, lambda resolved: None)
    refused = main([])
    assert isinstance(refused, Refusal)
    assert "rounds" in hole(refused)


class Loose(BaseModel):
    """A model `config show` never resolves to."""


def shown(config, argv, aliases=None) -> dict[str, list[str]]:
    """What `config show` prints, by name: each row's cells after the name."""
    main = configurable(command(config, Loose, lambda resolved: None, aliases=aliases))
    said = main(["config", "show", *argv])
    assert isinstance(said, Report)
    assert isinstance(said.text, Template)
    lines = markdown(said.text).splitlines()
    rows = [[cell.strip() for cell in line.split("|")[1:-1]] for line in lines[2:]]
    return {row[0].strip("`"): row[1:] for row in rows if row and row[0]}


@pytest.mark.parametrize(
    ("name", "argv"),
    [("a_.b", ["--a_.b", "y"]), ("class", ["--class", "y"]), ("a.b_c", ["--a.b_c", "y"])],
)
def test_every_declared_name_has_its_own_flag(name, argv):
    assert shown(given(name, "x"), argv)[name][:2] == ['`"y"`', "cli"]


def test_an_alias_may_be_any_flag_name():
    aliases = {"fast-mode": {"fast": True}}
    assert shown(given("fast", False), ["--fast-mode"], aliases)["fast"][:2] == ["`true`", "cli"]


@pytest.mark.parametrize(
    ("config", "positional", "aliases"),
    [
        (given("erp", "x"), (), {"erp": {"erp": "y"}}),
        (given("erp", "x"), ("erp", "erp"), {}),
        (given("critic", True), (), {"no-critic": {"critic": True}}),
        (given("until_settled", True), (), {"until-settled": {"until_settled": False}}),
        (given("until_settled", True), (), {"no-until-settled": {"until_settled": True}}),
        (given("until_settled", True), (), {"until_settled": {"until_settled": False}}),
    ],
)
def test_two_flags_of_one_name_are_refused_when_the_command_is_built(config, positional, aliases):
    with pytest.raises(FlagCollision):
        command(config, Loose, lambda resolved: None, positional=positional, aliases=aliases)


def test_show_names_every_layer_a_name_passed_through():
    profiled = over(given("erp", "scripted"), given("erp", "live"), layer="profile")
    layered = over(profiled, given("erp", "odoo"), layer="env")
    assert shown(layered, ["--erp", "x"])["erp"] == ['`"x"`', "profile, env, cli"]


@pytest.mark.parametrize(
    ("layers", "shown_as"),
    [(("z", "a", "z"), "z, a, z"), (("",), '""')],
    ids=["repeated", "empty"],
)
def test_show_prints_each_layer_as_applied(layers, shown_as):
    config = given("x", 0)
    for index, layer in enumerate(layers, start=1):
        config = over(config, given("x", index), layer=layer)
    assert shown(config, [])["x"] == [f"`{len(layers)}`", shown_as]


def test_show_names_no_last_layer_for_two_parts_merged():
    # Two parts reached one value through different layers: which applied last is not recorded,
    # so `config show` lists the layers and names none of them the last.
    live = over(given("erp", "scripted"), given("erp", "odoo"), layer="live")
    pinned = over(given("erp", "scripted"), given("erp", "odoo"), layer="cli")
    assert shown(union(live, pinned), [])["erp"] == ['`"odoo"`', "cli, live"]


def test_configured_hands_the_run_the_layered_config_beside_its_model():
    class Books(BaseModel):
        erp: str

    seen = []
    main = configured(given("erp", "scripted"), Books, lambda *both: seen.append(both))
    main(["--erp", "odoo"])
    ((resolved, layered),) = seen
    assert resolved == Books(erp="odoo")
    assert (layered.value("erp"), history(layered, "erp")) == ("odoo", ("cli",))


type Format = Literal["table", "json"]


class Chosen(BaseModel):
    """A run with a choice, a choice through a `type` alias, a two-word switch and a floor."""

    search: Literal["brave", "tavily"]
    format: Format
    until_settled: bool
    budget: float = Field(ge=0)
    mode: Literal["auto"] | str
    formats: list[Format]
    steps: int

    @model_validator(mode="after")
    def _within(self) -> Self:
        if self.budget > 100:
            raise ValueError("a budget is at most 100")
        return self


CHOSEN = union(
    given("search", "tavily"),
    given("format", "table"),
    given("until_settled", True),
    given("budget", 1.0),
    given("mode", "auto"),
    given("formats", ["table"], list_of(STR)),
    given("steps", 1),
)


def chosen(argv: list[str]) -> Chosen | Refusal:
    """What `CHOSEN`'s command resolves `argv` to, or its refusal."""
    resolved: list[Chosen] = []
    said = command(CHOSEN, Chosen, resolved.append)(argv)
    return said if isinstance(said, Refusal) else resolved[0]


@pytest.mark.parametrize(
    ("argv", "field", "value"),
    [
        (["--search", "brave"], "search", "brave"),
        (["--format", "json"], "format", "json"),
        (["--no-until-settled"], "until_settled", False),
        (["--budget", "2.5"], "budget", 2.5),
        (["--mode", "custom"], "mode", "custom"),
        (["--formats", "json", "--formats", "table"], "formats", ["json", "table"]),
        (["--steps", "3"], "steps", 3),
    ],
)
def test_a_flag_is_its_name_with_hyphens(argv, field, value):
    assert getattr(chosen(argv), field) == value


@pytest.mark.parametrize(
    ("argv", "names"),
    [
        (["--budget", "-1"], "--budget"),
        (["--search", "bing"], "bing"),
        (["--format", "yaml"], "yaml"),
        (["--budget", "101"], "a budget is at most 100"),
        (["--steps", "2.6"], "--steps"),
        (["--steps", "0x2"], "--steps"),
    ],
)
def test_a_value_or_flag_the_command_refuses_is_named(argv, names):
    refused = chosen(argv)
    assert isinstance(refused, Refusal)
    assert isinstance(refused.text, Template)
    assert names in markdown(refused.text)
    assert "--:" not in markdown(refused.text)


def said(name: str, heard: list[str] | None = None):
    """A command that returns its name and the arguments it was given, noting each call in
    `heard`."""

    def reply(argv):
        if heard is not None:
            heard.append(name)
        return Report(t"{name} {' '.join(argv)}")

    return reply


HEARD: list[str] = []
FIRM_CLI = group(
    "firm",
    case=Entry("settle a case", said("case", HEARD)),
    run=Entry(
        "work with runs",
        group(
            "firm run",
            list=Entry("list runs", said("list", HEARD)),
            show=Entry("show a run", said("show", HEARD)),
        ),
    ),
)


@pytest.mark.parametrize(
    ("argv", "reached"),
    [
        (["case", "sla-cap"], "case sla-cap"),
        (["run", "list", "--state", "parked"], "list --state parked"),
        (["run", "show", "019a"], "show 019a"),
        (["run", "show", "--help"], "show --help"),
    ],
)
def test_a_group_hands_the_rest_of_the_line_to_the_command_it_names(argv, reached):
    reply = FIRM_CLI(argv)
    assert isinstance(reply, Report)
    assert isinstance(reply.text, Template)
    assert markdown(reply.text) == reached


@pytest.mark.parametrize(
    ("argv", "listed"),
    [
        ([], {"case": "settle a case", "run": "work with runs"}),
        (["--help"], {"case": "settle a case", "run": "work with runs"}),
        (["-h"], {"case": "settle a case", "run": "work with runs"}),
        (["run"], {"list": "list runs", "show": "show a run"}),
        (["run", "--help"], {"list": "list runs", "show": "show a run"}),
    ],
)
def test_a_group_with_no_command_lists_its_own_commands_and_runs_none(argv, listed):
    HEARD.clear()
    reply = FIRM_CLI(argv)
    assert isinstance(reply, Report)
    assert isinstance(reply.text, Template)
    rows = [line.split("|")[1:3] for line in markdown(reply.text).splitlines() if "`" in line]
    assert {word.strip().strip("`"): help.strip() for word, help in rows} == listed
    assert HEARD == []


@pytest.mark.parametrize("argv", [["runs"], ["run", "lst"], ["--state"]])
def test_a_group_refuses_a_command_it_lacks(argv):
    assert isinstance(FIRM_CLI(argv), Refusal)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("run", "runs"),  # an `s` added
        ("box", "boxes"),  # an `es` added
        ("list", "lost"),  # one letter changed
        ("show", "shwo"),  # two letters swapped
        ("park", "par"),  # one letter dropped
    ],
)
def test_a_group_refuses_two_commands_a_typo_apart(first, second):
    entries = {first: Entry("one", said(first)), second: Entry("other", said(second))}
    with pytest.raises(CommandCollision) as refused:
        group("firm", **entries)
    assert refused.value.pairs == (tuple(sorted((first, second))),)


@pytest.mark.parametrize(
    ("first", "second"), [("run", "root"), ("show", "set"), ("tape", "graph")]
)
def test_a_group_takes_commands_more_than_a_typo_apart(first, second):
    group("firm", **{first: Entry("one", said(first)), second: Entry("other", said(second))})


@pytest.mark.parametrize("word", ["--help", "-h", "Run", "run_list"])
def test_a_group_refuses_a_command_name_that_is_not_a_lower_case_word(word):
    with pytest.raises(NotACommandName):
        group("firm", **{word: Entry("a command", said(word))})


def test_a_group_takes_its_own_parameter_name_as_a_command_name():
    named = group("firm", name=Entry("name a case", said("name")))(["name", "sla-cap"])
    assert isinstance(named, Report)
    assert isinstance(named.text, Template)
    assert markdown(named.text) == "name sla-cap"
