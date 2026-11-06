"""Re-exports the names of `effective.graph.layout.prepare`.

At run time this name is the defining module itself, so a patch through it reaches the module.
The module is taken from `sys.modules` by name rather than through its package, because a
package attribute can be rebound: `effective.graph.layout.prepare` is the function `prepare`."""

import sys

from effective.graph.layout.prepare import *  # noqa: F403
from effective.graph.layout.prepare import BADGE_WIDTH as BADGE_WIDTH
from effective.graph.layout.prepare import ICON_WIDTH as ICON_WIDTH
from effective.graph.layout.prepare import MAX_LABEL_CHARS as MAX_LABEL_CHARS
from effective.graph.layout.prepare import MAX_TEXT_WIDTH as MAX_TEXT_WIDTH
from effective.graph.layout.prepare import MIN_TEXT_WIDTH as MIN_TEXT_WIDTH
from effective.graph.layout.prepare import PADDING as PADDING

sys.modules[__name__] = sys.modules["effective.graph.layout.prepare"]
