"""The `odoo` tier: a test reaches the live Odoo only when it carries the marker, and the tier
`tests/conftest.py` records holds for each test's setup, call and teardown alone."""

import pytest
from _odoo import odoo
from _tier import RUNNING, running


@pytest.mark.parametrize("odoo", [True, False])
def test_the_tier_holds_while_one_test_runs_and_is_cleared_after(odoo):
    with running(odoo=odoo):
        assert RUNNING.odoo is odoo
    assert RUNNING.odoo is False


def test_an_unmarked_test_that_reaches_the_live_odoo_fails():
    with pytest.raises(pytest.fail.Exception, match="carries the `odoo` marker"):
        odoo()
