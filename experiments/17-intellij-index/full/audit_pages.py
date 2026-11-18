"""Classify published cursor ranges by destination availability in the immutable snapshot."""
import argparse
from collections import Counter, defaultdict
from functools import lru_cache
import hashlib
import json
from pathlib import Path


def audit(repo):
    def read(digest):
        return json.loads((repo / "objects" / digest).read_bytes())
    revision, = (repo / "revisions").iterdir()
    digest = revision.read_text().strip()
    manifest = read(digest)
    owners = {unit: read(digest) for unit, digest in manifest["definitions"].items()}
    @lru_cache(maxsize=1024)
    def destinations(page):
        return {symbol: "source" if pos else "binary only" for symbol, pos in read(page).items()}
    @lru_cache(maxsize=131072)
    def classify(owner, symbol):
        if owner is None:
            return "missing origin"
        shard = hashlib.sha256(symbol.encode()).hexdigest()[:2]
        page = owners.get(owner, {}).get(shard)
        return destinations(page).get(symbol, "missing declaration") if page else "missing declaration"
    suites = defaultdict(Counter)
    for file_page in manifest["files"].values():
        for path, entry in read(file_page).items():
            counts = suites[path.split("/")[0]]
            for line in read(entry["sites"]).values():
                # Count disjoint spans with a constant selection across every published column.
                events = defaultdict(Counter)
                for start, width, symbol, owner in line:
                    events[start][owner, symbol] += 1
                    events[start + width][owner, symbol] -= 1
                active = Counter()
                previous = None
                for position, change in sorted(events.items()):
                    if previous is not None and active:
                        outcome = "ambiguous" if len(active) > 1 else classify(*next(iter(active)))
                        counts[outcome] += position - previous
                    active.update(change)
                    active = +active
                    previous = position
    return dict(manifest=digest, unit="published cursor columns", suites=suites)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path)
    args = parser.parse_args()
    print(json.dumps(audit(args.repository), indent=2, sort_keys=True))
