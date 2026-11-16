Hand-written fixture for `make check` (Rust): `dep.rustdoc.json` is a minimal
rustdoc JSON (format 61) for a crate `dep`; the producer stub generator turns
it into a stub crate, rust-analyzer indexes `app.rs` against that stub only,
and every reference in `expected.json` (`<line>:<token>` → rustdoc URL) must
resolve through the interface table to exactly that URL.
