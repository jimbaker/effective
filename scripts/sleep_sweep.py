"""`effective.sweeps.sleep`, at the path the lint recipe names."""

import sys

from effective.sweeps.sleep import main

sys.modules[__name__] = sys.modules["effective.sweeps.sleep"]

if __name__ == "__main__":
    sys.exit(main())
