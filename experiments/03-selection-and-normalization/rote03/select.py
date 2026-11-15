"""Selection: admit whole layers under policy, then bind them in a SelectionRoot.

SEL-2: trust policy and status apply to whole layers before any fact is merged;
every exclusion is recorded with its reason, and nothing downstream may read an
excluded layer. MERKLE-8: the descriptor orders entries canonically, drops exact
duplicate entries, and keeps distinct dependency instances distinct even when
their local keys are equal. SEL-1: SelectionRoot is the content identity of the
canonical descriptor (base view, layers and source identities, context, scope,
projection selectors, profiles, selection policy, TrustPolicyId).

Selection policy `producer`: `all` admits every eligible layer of an instance;
`first`/`last` admit only the eligible layer whose (producer, layer) sorts
first/last. Different choices over equal facts give different SelectionRoots
and (if normalization is correct) one NormalizedIndexRoot.
"""

from collections import defaultdict

from .ext import canonical_json
from .model import FACETS, SUPPORTED_SCHEMAS

EXCLUDED_UNSUPPORTED = "unsupported-schema"
EXCLUDED_UNTRUSTED = "untrusted-producer"
EXCLUDED_POLICY = "not-chosen-by-policy"


class Selection:
    __slots__ = ("root", "descriptor", "admitted", "excluded", "closure", "bytes")

    def __init__(self, root, descriptor, admitted, excluded, closure, nbytes):
        self.root, self.descriptor = root, descriptor
        self.admitted, self.excluded, self.closure = admitted, excluded, closure
        self.bytes = nbytes

    def admitted_ids(self):
        return {r["layer"] for r in self.admitted}


def trust_policy_id(hasher, trust):
    return hasher.digest(canonical_json({"trust-policy": trust}))


def select(hasher, catalog, *, closure, context, scope, base_view, profiles, policy, trust,
           status=None):
    status = status or {}
    closure = tuple(sorted(set(closure)))
    in_scope = set(closure)
    unique = {}
    for r in catalog:                       # MERKLE-8: exact duplicate entries drop
        unique.setdefault(r["layer"], r)
    excluded, eligible = [], defaultdict(list)
    for r in sorted(unique.values(), key=lambda r: (r["instance"], r["layer"])):
        if r["instance"] not in in_scope:
            continue
        reason = None
        if r["schema"] not in SUPPORTED_SCHEMAS:
            reason = EXCLUDED_UNSUPPORTED
        elif trust["producers"] != "*" and r["producer"] not in trust["producers"]:
            reason = EXCLUDED_UNTRUSTED
        elif status.get(r["layer"], "active") != "active":
            reason = status[r["layer"]]
        if reason:
            excluded.append({"layer": r["layer"], "instance": r["instance"], "reason": reason})
        else:
            eligible[r["instance"]].append(r)
    admitted = []
    choice = policy["producer"]
    for inst in sorted(eligible):
        rs = sorted(eligible[inst], key=lambda r: (r["producer"], r["layer"]))
        if choice == "all":
            chosen = rs
        elif choice == "first":
            chosen = rs[:1]
        elif choice == "last":
            chosen = rs[-1:]
        else:
            raise ValueError(f"unknown producer policy {choice}")
        ids = {r["layer"] for r in chosen}
        admitted += chosen
        excluded += [{"layer": r["layer"], "instance": inst, "reason": EXCLUDED_POLICY}
                     for r in rs if r["layer"] not in ids]
    excluded.sort(key=lambda e: (e["instance"], e["layer"]))
    descriptor = {
        "base_view": base_view, "context": context, "scope": scope,
        "projection": list(FACETS), "profiles": profiles, "policy": policy,
        "trust_policy": trust_policy_id(hasher, trust), "closure": list(closure),
        "layers": [{"instance": r["instance"], "layer": r["layer"],
                    "source_root": r["source_root"]} for r in admitted],
        "exclusions": excluded,
    }
    data = canonical_json({"selection-descriptor": descriptor})
    return Selection(hasher.digest(data), descriptor, admitted, excluded, closure, len(data))


def instance_inputs(selection):
    """instance -> sorted distinct source roots among admitted layers.

    Distinct layers with one source root carry byte-identical facts; reading the
    content once is an internal cache by content identity and grants nothing
    (MERKLE-13): each layer was admitted on its own.
    """
    out = defaultdict(set)
    for r in selection.admitted:
        out[r["instance"]].add(r["source_root"])
    return {inst: tuple(sorted(s)) for inst, s in out.items()}
