"""Verify the selected arm64 LabsJDK image and matching source archive."""
import hashlib

DIGESTS = {
    "release": "e6d7ce80dfb20e37bd468997dc9fa5dd7d5149a9237ff59af4e2d9d96bc017a0",
    "lib/modules": "853a8aac594b7d7cca8f3fb04312531eaf59cf9beba04b7efaa9a38ddc7e5c94",
    "lib/src.zip": "1e271cadcaf931a571b552dc7199f9f383a79df6c149dc0ff8e517ef321fc674",
    "lib/ct.sym": "ad1cebdb708579f11906cbe7c7f075aaf01887f263c8ad32900040ee09233845",
}


def verify(jdk):
    for name, expected in DIGESTS.items():
        with (jdk / name).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                raise ValueError(f"LabsJDK input mismatch: {name}")
