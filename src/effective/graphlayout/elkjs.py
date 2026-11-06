"""Re-exports the names of `effective.graph.layout.elkjs`.

At run time this name is the defining module itself, so a patch through it reaches the module.
The module is taken from `sys.modules` by name rather than through its package, because a
package attribute can be rebound: `effective.graph.layout.prepare` is the function `prepare`."""

import sys

from effective.graph.layout.elkjs import *  # noqa: F403
from effective.graph.layout.elkjs import INFRA as INFRA
from effective.graph.layout.elkjs import WORKER as WORKER

sys.modules[__name__] = sys.modules["effective.graph.layout.elkjs"]
