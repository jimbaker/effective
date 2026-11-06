"""Re-exports the names of `effective.graph.view`.

At run time this name is the defining module itself, so a patch through it reaches the module.
The module is taken from `sys.modules` by name rather than through its package, because a
package attribute can be rebound: `effective.graph.layout.prepare` is the function `prepare`."""

import sys

from effective.graph.view import *  # noqa: F403
from effective.graph.view import AWAIT_TAG as AWAIT_TAG
from effective.graph.view import BRANCH as BRANCH
from effective.graph.view import GATHER_TAG as GATHER_TAG
from effective.graph.view import format_cost as format_cost
from effective.graph.view import identity as identity
from effective.graph.view import strip_branches as strip_branches
from effective.graph.view import to_sequence as to_sequence

sys.modules[__name__] = sys.modules["effective.graph.view"]
