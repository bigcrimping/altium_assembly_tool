"""The test suite: python -m unittest discover -s tests

`discover -s tests` puts this folder on sys.path and imports the modules in it by their own
names. This does the same for whoever imports them as tests.test_…, such as pytest.
"""
import sys
from pathlib import Path

_HERE = str(Path(__file__).parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import support  # noqa: E402,F401  (isolates the tests from the user's settings and files)
