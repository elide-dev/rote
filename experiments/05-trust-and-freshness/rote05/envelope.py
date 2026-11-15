"""DSSE envelopes over in-toto v1 statements (TRUST-13, DEC-1 recommendation).

The signature covers DSSE's pre-authentication encoding (PAE) of the exact
statement bytes; BindingRecordId is the SHA-256 of those statement bytes.
`open_bounded` is the BOOT-1/BOOT-2 pre-authentication parse: it enforces local
limits before trusting any peer-supplied length and returns only the payload
and signature material, without interpreting the payload.
"""

import json

from . import canon, keys

STATEMENT_TYPE = "https://in-toto.io/Statement/v1"
INTOTO_PAYLOAD = "application/vnd.in-toto+json"
CHECKPOINT_PAYLOAD = "application/vnd.rote.checkpoint+json"
COSIG_PAYLOAD = "application/vnd.rote.cosignature+json"
PREDICATE_PREFIX = "https://rote.invalid/predicate/"   # placeholder namespace


class Refused(Exception):
    """A verification gate failed. `reason` is a stable short code."""

    def __init__(self, reason, detail=""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


def pae(payload_type: str, body: bytes) -> bytes:
    t = payload_type.encode()
    return b"DSSEv1 %d %s %d %s" % (len(t), t, len(body), body)


def seal(body: bytes, signers, payload_type=INTOTO_PAYLOAD) -> bytes:
    msg = pae(payload_type, body)
    sigs = [{"keyid": s.kid, "sig": canon.b64e(s.sign(msg))} for s in signers]
    return canon.enc({"payload": canon.b64e(body), "payloadType": payload_type,
                      "signatures": sigs})


def statement(kind: str, subjects, predicate) -> bytes:
    return canon.enc({"_type": STATEMENT_TYPE,
                      "predicate": predicate,
                      "predicateType": PREDICATE_PREFIX + kind + "/v0",
                      "subject": [{"digest": {"sha256": d}, "name": n} for n, d in subjects]})


def record_id(body: bytes) -> str:
    return canon.hexdigest(body)


def open_bounded(env: bytes, limits, payload_type=INTOTO_PAYLOAD):
    """Return (payload_bytes, [(keyid, sig_bytes)]). Raises Refused."""
    if len(env) > limits["max_envelope_bytes"]:
        raise Refused("limits", f"envelope {len(env)} B")
    try:
        obj = json.loads(env.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise Refused("malformed", str(e)) from None
    if not isinstance(obj, dict) or set(obj) != {"payload", "payloadType", "signatures"}:
        raise Refused("malformed", "envelope fields")
    if obj["payloadType"] != payload_type:
        raise Refused("malformed", f"payloadType {obj['payloadType']!r}")
    sigs = obj["signatures"]
    if not isinstance(sigs, list) or not 1 <= len(sigs) <= limits["max_signatures"]:
        raise Refused("limits", "signature count")
    out = []
    try:
        body = canon.b64d(obj["payload"])
        for s in sigs:
            if not isinstance(s, dict) or set(s) != {"keyid", "sig"}:
                raise Refused("malformed", "signature fields")
            out.append((str(s["keyid"]), canon.b64d(s["sig"])))
    except (ValueError, TypeError) as e:
        raise Refused("malformed", str(e)) from None
    return body, out


def verified_keyids(body: bytes, sigs, trusted: dict, payload_type=INTOTO_PAYLOAD) -> set:
    """Keyids in `trusted` (keyid -> raw pubkey) whose signature over PAE verifies."""
    msg = pae(payload_type, body)
    ok = set()
    for kid, sig in sigs:
        pub = trusted.get(kid)
        if pub is not None and keys.verify(pub, sig, msg):
            ok.add(kid)
    return ok
