// Compiles the Cap'n Proto schema that `rote01.capnp_gen` generated from schema/pilot-v1.json.
// The path comes from ROTE01_CAPNP_SCHEMA (set by the Makefile); the `capnp` tool must be the
// version pinned in corpus/upstreams-v1.toml (checked by `make build`).
fn main() {
    let schema = std::env::var("ROTE01_CAPNP_SCHEMA").expect("ROTE01_CAPNP_SCHEMA is not set");
    let path = std::path::Path::new(&schema);
    println!("cargo:rerun-if-env-changed=ROTE01_CAPNP_SCHEMA");
    println!("cargo:rerun-if-changed={}", schema);
    capnpc::CompilerCommand::new()
        .src_prefix(path.parent().unwrap())
        .file(path)
        .run()
        .expect("capnp compile failed");
}
