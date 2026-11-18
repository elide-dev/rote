"""Local simulation of the signed acceptance gate for the JVM smoke fixture.

The campaign inventory (binary and index) and shipped anchor are local trust
inputs. Experiment 05 supplies the Ed25519 operator, witnessed log, signed
discovery/bindings/status, consistency proofs and persisted client state.
"""

from hashlib import file_digest
from pathlib import Path
import sys

EXPERIMENT = Path(__file__).resolve().parents[1] / "experiments/05-trust-and-freshness"
sys.path.insert(0, str(EXPERIMENT))
from rote05 import canon, keys, records
from rote05.client import Client, FileStore
from rote05.envelope import open_bounded, record_id
from rote05.world import World


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


class PilotAdmission:
    """One fresh local authority and one persisted client for one inventory item."""

    def __init__(self, purl: str, binary: Path, index: Path, state: Path):
        if state.exists():
            raise ValueError("A new local campaign requires a fresh client-state path")
        state.parent.mkdir(parents=True, exist_ok=True)
        self.purl = purl
        self.world = World(keys.random_signer)
        self.store = FileStore(state)
        self.root = sha256(index)
        self.publication = self.world.publish(
            self.purl, {"rote-jvm-whole-v1": self.root}, artifact_sha256=sha256(binary)
        )
        self.client = Client(self.world.policy, self.world.shipped_anchor,
                             lambda: (self.world.now, 0), self.store)
        self._checkpoint()
        publication = self.publication
        accepted = self.client.accept(
            publication.discovery, self.world.inclusion_for(publication.discovery),
            publication.bundle, self.world.binding_proofs(self.purl, self.world.cp[2]),
        )
        if accepted != [self.root]:
            raise ValueError("Campaign output missing from accepted roots")

        # Read the exact Admission named by the verified Result. accept() validated
        # all envelopes in these bundle bytes and their discovery and signer chain.
        admissions = {}
        admitted_by = None
        for encoded in canon.dec(publication.bundle)["bindings"]:
            body, _ = open_bounded(canon.b64d(encoded), self.world.limits)
            kind, _, predicate = records.parse_statement(body)
            if kind == "admission" and predicate["purl"] == self.purl:
                admissions[record_id(body)] = predicate["sha256"]
            if kind == "result" and predicate["output_root"] == self.root:
                admitted_by = predicate["admission"]
        if admitted_by not in admissions:
            raise ValueError("Accepted index lacks its artifact admission")
        self.artifact = admissions[admitted_by]

    def _checkpoint(self):
        previous = self.client.s["checkpoint"]
        envelope, cosignatures, size = self.world.checkpoint()
        proof = self.world.consistency(previous["size"], size) if previous else None
        self.client.offer_checkpoint(envelope, cosignatures, proof)

    def verify(self, binary: Path, index: Path):
        """Reopen rollback state and gate this use of downloaded bytes."""
        self.client.restart()
        if sha256(binary) != self.artifact:
            raise ValueError("binary digest mismatch")
        if sha256(index) != self.root:
            raise ValueError("index digest mismatch")
        decision = self.client.use(self.root)
        if decision.verdict != "fresh":
            raise ValueError(decision.reason or decision.verdict)

    def withdraw(self):
        self.world.now += 1
        self.world.set_status(self.purl, self.root, state="withdrawn", reason="erroneous-facts")
        self._checkpoint()
        discovery = self.publication.discovery
        self.client.refresh(discovery, self.world.inclusion_for(discovery))
