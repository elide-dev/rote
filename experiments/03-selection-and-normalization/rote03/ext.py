"""Read-only imports from experiment 02 (cut rules, placeholder encoding and hash).

Both the lazy sources and the normalized index are encoded with 02's byte-aware
leaf rule (its `indep-bytes-v0` parameters, set in config) so that every cost
difference comes from selection versus normalization, not from the layout. The
imported files' digests are recorded in every run (`digests()`), so a change in
02 is visible in 03's results instead of silently changing them.
"""

import hashlib
import sys

from . import paths

_FILES = ("rote02/cut.py", "rote02/objects.py")

if not (paths.EXP02 / "rote02" / "cut.py").is_file():
    raise SystemExit("experiment 02 source not found at experiments/02-storage-layout; "
                     "03 imports its cut rules and placeholder encoding read-only")
if str(paths.EXP02) not in sys.path:
    sys.path.insert(0, str(paths.EXP02))

from rote02.cut import CUT_SALT, Rule, recut  # noqa: E402
from rote02.objects import ENCODINGS, HASHES, canonical_json  # noqa: E402


def digests():
    return {f: hashlib.sha256((paths.EXP02 / f).read_bytes()).hexdigest() for f in _FILES}


__all__ = ["CUT_SALT", "ENCODINGS", "HASHES", "Rule", "canonical_json", "digests", "recut"]
