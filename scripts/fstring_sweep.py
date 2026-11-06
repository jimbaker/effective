"""`effective.sweeps.fstring`, at the path the lint recipe names."""

import sys

from effective.sweeps.fstring import main

sys.modules[__name__] = sys.modules["effective.sweeps.fstring"]

if __name__ == "__main__":
    sys.exit(main())
