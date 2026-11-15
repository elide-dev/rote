"""Shared test setup: the draft config's layout profile and selection defaults."""

from rote03 import config, fixtures, normalize, select
from rote03.tree import MemStore

CFG = config.load()
PROFILE = config.profile(CFG)


class LoggingStore(MemStore):
    """A MemStore that records every ObjectId read."""

    def __init__(self, inner):
        super().__init__()
        self.objs = inner.objs
        self.reads = []

    def get(self, oid):
        self.reads.append(oid)
        return self.objs[oid]


def sel(records, *, closure=fixtures.CLOSURE, policy="all", trust=fixtures.TRUST, status=None,
        context="ctx"):
    return select.select(PROFILE.hasher, records, closure=closure, context=context,
                         scope="closure-v1", base_view="test-base-view",
                         profiles={"layout": PROFILE.identity}, policy={"producer": policy},
                         trust=trust, status=status or {})


def normalizer(sources, out=None, reuse=True, context="ctx"):
    return normalize.Normalizer(PROFILE, sources, out if out is not None else MemStore(),
                                scope="closure-v1", context=context, reuse=reuse)


def hand():
    src = MemStore()
    cat, status = fixtures.hand_catalog(PROFILE, src)
    return src, cat, status
