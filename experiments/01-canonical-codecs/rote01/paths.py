import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"
RESULTS = ROOT / "results"
SCHEMA = ROOT / "schema" / "pilot-v1.json"
UPSTREAMS = ROOT / "corpus" / "upstreams-v1.toml"
CONFIG = ROOT / "config" / "evaluation-v1.toml"
VECTORS = ROOT / "vectors" / "pilot-v1.json"
TRUFFLEDATA = BUILD / "truffledata" / "src"
JARS = BUILD / "jars"
CLASSES = BUILD / "classes"
GEN = BUILD / "gen"
CAPNP_SCHEMA = GEN / "pilot.capnp"
CAPNP_BIN = BUILD / "cargo-target" / "release" / "rote01-capnp"
INPUTS = BUILD / "inputs.json"
