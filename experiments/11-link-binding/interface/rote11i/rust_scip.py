"""Minimal SCIP (scip.proto) reader and rust-analyzer symbol parser. Stdlib only.

Only the fields this experiment needs are decoded:
  Index.documents(2) -> Document{relative_path(1), occurrences(2), symbols(3),
                                  position_encoding(6)}
  Occurrence{range(1) packed int32, symbol(2), symbol_roles(3)}
  SymbolInformation{symbol(1), kind(5), display_name(6)}
"""

import re

DEFINITION_ROLE = 1


def _varint(buf, i):
    shift = 0
    out = 0
    while True:
        b = buf[i]
        i += 1
        out |= (b & 0x7F) << shift
        if not b & 0x80:
            return out, i
        shift += 7


def fields(buf):
    """Yield (field_number, wire_type, value) for one message."""
    i, n = 0, len(buf)
    while i < n:
        key, i = _varint(buf, i)
        fno, wt = key >> 3, key & 7
        if wt == 0:
            v, i = _varint(buf, i)
        elif wt == 2:
            ln, i = _varint(buf, i)
            v = buf[i:i + ln]
            i += ln
        elif wt == 1:
            v = buf[i:i + 8]
            i += 8
        elif wt == 5:
            v = buf[i:i + 4]
            i += 4
        else:
            raise ValueError(f"unsupported wire type {wt}")
        yield fno, wt, v


def _packed(v, wt):
    if wt == 0:
        return [v]
    out, i = [], 0
    while i < len(v):
        x, i = _varint(v, i)
        if x >= 1 << 31:  # int32 negative (never expected for ranges)
            x -= 1 << 64
        out.append(x)
    return out


def _occurrence(buf):
    rng, sym, roles = [], "", 0
    for f, wt, v in fields(buf):
        if f == 1:
            rng.extend(_packed(v, wt))
        elif f == 2:
            sym = bytes(v).decode()
        elif f == 3:
            roles = v
    if len(rng) == 3:
        rng = [rng[0], rng[1], rng[0], rng[2]]
    return {"range": rng, "symbol": sym, "roles": roles}


def _relationship(buf):
    out = {"symbol": "", "is_implementation": False}
    for f, _wt, v in fields(buf):
        if f == 1:
            out["symbol"] = bytes(v).decode()
        elif f == 3:
            out["is_implementation"] = bool(v)
    return out


def _symbol_info(buf):
    out = {"symbol": "", "kind": 0, "display_name": "", "implements": []}
    for f, _wt, v in fields(buf):
        if f == 1:
            out["symbol"] = bytes(v).decode()
        elif f == 4:
            r = _relationship(v)
            if r["is_implementation"]:
                out["implements"].append(r["symbol"])
        elif f == 5:
            out["kind"] = v
        elif f == 6:
            out["display_name"] = bytes(v).decode()
    return out


def read_index(data):
    """Return [{path, encoding, occurrences, symbols}] for every document."""
    data = memoryview(data)
    docs = []
    for f, _wt, v in fields(data):
        if f != 2:
            continue
        doc = {"path": "", "encoding": 0, "occurrences": [], "symbols": []}
        for g, _w, x in fields(v):
            if g == 1:
                doc["path"] = bytes(x).decode()
            elif g == 2:
                doc["occurrences"].append(_occurrence(x))
            elif g == 3:
                doc["symbols"].append(_symbol_info(x))
            elif g == 6:
                doc["encoding"] = x
        docs.append(doc)
    return docs


# ------------------------------------------------------------------ symbols

# "rust-analyzer cargo <package> <version> <descriptors>"; std crates carry a URL as version.
_DESC = re.compile(r"(`(?:[^`]|``)*`|[^/#.():!\[\]`]+)([/#.:!]|\(\)\.|\(\))?")


def parse_symbol(sym):
    """Split a rust-analyzer SCIP symbol into (package, version, descriptors).

    descriptors: list of (name, suffix) where suffix is one of
    '/' namespace, '#' type, '.' term, '().' method, '!' macro, ':' meta,
    'impl' for an impl block with its bracketed types in name (a tuple).
    Returns None for local symbols.
    """
    if sym.startswith("local "):
        return None
    parts = sym.split(" ", 4)
    if len(parts) < 5:
        return None
    _scheme, _mgr, package, version, rest = parts
    descs = []
    i = 0
    while i < len(rest):
        if rest.startswith("impl#", i):
            i += len("impl#")
            brackets = []
            while i < len(rest) and rest[i] == "[":
                depth, j = 0, i
                while j < len(rest):
                    if rest[j] == "[":
                        depth += 1
                    elif rest[j] == "]":
                        depth -= 1
                        if depth == 0:
                            break
                    j += 1
                brackets.append(rest[i + 1:j].strip("`"))
                i = j + 1
            descs.append((tuple(brackets), "impl"))
            continue
        m = _DESC.match(rest, i)
        if not m or m.end() == i:
            break
        name = m.group(1)
        if name.startswith("`"):
            name = name[1:-1].replace("``", "`")
        descs.append((name, m.group(2) or ""))
        i = m.end()
    return package, version, descs
