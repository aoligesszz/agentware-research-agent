"""Unit tests (stdlib unittest only -- the repo's zero-dependency rule
applies to tests too). Run from the repo root:

    python3 -m unittest discover -s tests/unit -t . -v
"""

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
