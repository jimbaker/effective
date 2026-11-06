"""Re-exports the names of `effective.graph.layout.validate`.

At run time this name is the defining module itself, so a patch through it reaches the module.
The module is taken from `sys.modules` by name rather than through its package, because a
package attribute can be rebound: `effective.graph.layout.prepare` is the function `prepare`."""

import sys

from effective.graph.layout.validate import *  # noqa: F403

sys.modules[__name__] = sys.modules["effective.graph.layout.validate"]
