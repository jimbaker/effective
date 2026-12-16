"""`effective.config.carried`: the host resolves a config's stack and spawn fixes it in the run's
params, so a run reads the config it was spawned with, whatever layer is added after, and a new
spawn reads the stack as it stands then."""

import pytest

from effective.config.carried import (
    CONFIG_PARAM,
    ConfigDrift,
    DigestMismatch,
    Uncarried,
    carried,
    config_of,
)
from effective.config.combinator import FLOAT, INT, Undeclared, digest, given, history, union
from effective.config.files import layered
from effective.engines import TaskState

BASE = union(given("workflows.orders.gate", 40.0, FLOAT), given("runtime.batch", 10, INT))


def test_a_run_reads_the_config_it_was_spawned_with_and_a_new_spawn_the_newer_one(engine):
    @engine.register_task("gate")
    def gate(params, ctx):
        config = config_of(params, BASE)
        return [config.value("workflows.orders.gate"), digest(config)]

    deployed = layered(BASE, {"workflows": {"orders": {"gate": 25}}}, layer="deploy/prod.yaml")
    first = engine.spawn("gate", carried({}, deployed))
    rebuilt = layered(deployed, {"workflows": {"orders": {"gate": 5}}}, layer="api:builder")
    second = engine.spawn("gate", carried({}, rebuilt))

    ran = [engine.run_until_result(task) for task in (first, second)]
    assert [done.state for done in ran if done is not None] == [TaskState.COMPLETED] * 2
    assert [done.result for done in ran if done is not None] == [
        [25.0, digest(deployed)],
        [5.0, digest(rebuilt)],
    ]


def test_the_carried_config_names_the_layers_that_set_each_value():
    deployed = layered(BASE, {"workflows": {"orders": {"gate": 25}}}, layer="deploy/prod.yaml")
    rebuilt = layered(deployed, {"workflows": {"orders": {"gate": 5}}}, layer="api:builder")
    params = carried({"case": "x"}, rebuilt)
    assert params["case"] == "x"
    assert params[CONFIG_PARAM]["layers"]["workflows.orders.gate"] == [
        "deploy/prod.yaml",
        "api:builder",
    ]
    assert params[CONFIG_PARAM]["layers"]["runtime.batch"] == []
    assert history(config_of(params, BASE), "workflows.orders.gate") == (
        "deploy/prod.yaml",
        "api:builder",
    )


def test_a_carried_config_whose_values_do_not_match_its_digest_is_refused():
    params = carried({}, BASE)
    params[CONFIG_PARAM]["bindings"]["runtime.batch"] = 11
    with pytest.raises(DigestMismatch):
        config_of(params, BASE)


@pytest.mark.parametrize(
    "changed",
    [
        union(BASE, given("runtime.workers", 2, INT)),
        union(given("workflows.orders.gate", 40.0, FLOAT), given("runtime.batch", 10.0, FLOAT)),
    ],
    ids=["a name the code added", "a schema the code changed"],
)
def test_a_run_whose_code_declares_another_config_is_refused(changed):
    with pytest.raises(ConfigDrift):
        config_of(carried({}, BASE), changed)


def test_a_carried_config_declaring_a_name_the_code_does_not_is_refused():
    params = carried({}, BASE)
    params[CONFIG_PARAM]["schemas"]["ghost"] = None
    with pytest.raises(ConfigDrift):
        config_of(params, BASE)


def test_a_carried_value_for_a_name_the_code_does_not_declare_is_refused():
    params = carried({}, BASE)
    params[CONFIG_PARAM]["bindings"]["ghost"] = 9
    with pytest.raises(Undeclared):
        config_of(params, BASE)


def test_a_run_spawned_with_no_config_is_refused():
    with pytest.raises(Uncarried):
        config_of({"case": "x"}, BASE)
