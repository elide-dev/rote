"""Compare the published overload postings to independent compilation across spelling candidates."""
from collections import Counter
import hashlib
import json


def certificates(capture, units, manifest, usages):
    path = capture / "compiler-truth.json"
    if not path.exists():
        return {}
    truth = json.loads(path.read_bytes())
    if set(truth["captured"]) != set(units):
        return {}
    for unit, directory in units.items():
        with (directory / "references.json").open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != truth["captured"][unit]:
                return {}
    result = {}
    owner = "com.oracle.truffle.compiler"
    name = "com.oracle.truffle.compiler.TruffleCompilerRuntime#resolveType(jdk.vm.ci.meta.MetaAccessProvider,java.lang.String"
    for arity, suffix in [(2, ")"), (3, ",boolean)")]:
        symbol = name + suffix
        expected = Counter((file, line, column) for file, line, column, n, role in truth["sites"] if n == arity)
        actual = Counter(tuple(row) for row in usages[owner][symbol])
        missing = list((expected - actual).elements())
        extra = list((actual - expected).elements())
        accounted = not truth["missingCandidateFiles"] and not truth["failures"]
        outstanding = [file for file, row in manifest["files"].items() if row["status"] == "unavailable"]
        result[symbol] = dict(siteCount=sum(expected.values()), complete=accounted and not outstanding and not missing and not extra,
                              allTrackedCandidatesVerified=accounted and not missing and not extra,
                              missingCandidateFiles=truth["missingCandidateFiles"],
                              failedContexts=list(truth["failures"]), missingSites=missing, extraSites=extra,
                              documentationLinks=sum(n == arity and role == "documentation" for _, _, _, n, role in truth["sites"]))
    return {owner: result}
