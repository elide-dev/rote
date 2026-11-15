//! Experiment 01 canonical Cap'n Proto driver. JSON lines in, JSON lines out.
//!
//!   rote01-capnp encode <schema.json> <cases.jsonl>        {name, root, value, mode?} -> {name, bytes | error}
//!   rote01-capnp decode <schema.json> <cases.jsonl>        {name, root, bytes} -> {name, fast, strict, value?}
//!   rote01-capnp bench  <schema.json> <cases.jsonl> <reps> {name, root, value, query?} -> timing samples
//!
//! `mode` is `strict` (default), `raw` (no host normalization or domain checks; canonicalized)
//! or `raw-noncanonical` (no normalization, arena bytes as built). The raw modes exist only to
//! forge negative vectors.

mod mapping;
mod schema;

pub mod pilot_capnp {
    include!(concat!(env!("OUT_DIR"), "/pilot_capnp.rs"));
}

use capnp::introspect::{Introspect, TypeVariant};
use capnp::schema::StructSchema;
use capnp::{dynamic_struct, dynamic_value, message};
use mapping::{classify, Mapper};
use schema::{fail, Fail, Host, Schema};
use serde_json::{json, Value};
use std::alloc::{GlobalAlloc, Layout, System};
use std::io::{BufRead, Write};
use std::sync::atomic::{AtomicU64, Ordering::Relaxed};
use std::time::Instant;

// ---------------------------------------------------------------- allocation counting

struct Counting;
static ALLOC_BYTES: AtomicU64 = AtomicU64::new(0);
static ALLOC_COUNT: AtomicU64 = AtomicU64::new(0);

unsafe impl GlobalAlloc for Counting {
    unsafe fn alloc(&self, l: Layout) -> *mut u8 {
        ALLOC_BYTES.fetch_add(l.size() as u64, Relaxed);
        ALLOC_COUNT.fetch_add(1, Relaxed);
        System.alloc(l)
    }
    unsafe fn dealloc(&self, p: *mut u8, l: Layout) {
        System.dealloc(p, l)
    }
    unsafe fn alloc_zeroed(&self, l: Layout) -> *mut u8 {
        ALLOC_BYTES.fetch_add(l.size() as u64, Relaxed);
        ALLOC_COUNT.fetch_add(1, Relaxed);
        System.alloc_zeroed(l)
    }
    unsafe fn realloc(&self, p: *mut u8, l: Layout, n: usize) -> *mut u8 {
        ALLOC_BYTES.fetch_add(n as u64, Relaxed);
        ALLOC_COUNT.fetch_add(1, Relaxed);
        System.realloc(p, l, n)
    }
}

#[global_allocator]
static GLOBAL: Counting = Counting;

// ---------------------------------------------------------------- roots

macro_rules! roots {
    ($($name:literal => $m:ident),* $(,)?) => {
        fn root_schemas() -> Vec<StructSchema> {
            vec![$({
                let TypeVariant::Struct(raw) = <pilot_capnp::$m::Owned as Introspect>::introspect().which() else { unreachable!() };
                StructSchema::new(raw)
            }),*]
        }
        fn init_root<'a>(msg: &'a mut message::Builder<message::HeapAllocator>, name: &str) -> dynamic_struct::Builder<'a> {
            match name {
                $($name => dynamic_value::Builder::from(msg.init_root::<pilot_capnp::$m::Builder>()).downcast(),)*
                _ => panic!("unknown root {name}"),
            }
        }
        fn get_root<'a, S: message::ReaderSegments>(msg: &'a message::Reader<S>, name: &str) -> capnp::Result<dynamic_struct::Reader<'a>> {
            Ok(match name {
                $($name => dynamic_value::Reader::from(msg.get_root::<pilot_capnp::$m::Reader>()?).downcast(),)*
                _ => panic!("unknown root {name}"),
            })
        }
    };
}

roots! {
    "Unit" => unit,
    "Header" => header,
    "Declaration" => declaration,
    "RefLeaf" => ref_leaf,
    "Probe" => probe,
}

// ---------------------------------------------------------------- operations

struct Codec<'s> {
    m: Mapper<'s>,
}

/// Bytes aligned to words, as Cap'n Proto readers require (copied outside timed regions).
fn aligned(bytes: &[u8]) -> Vec<capnp::Word> {
    let mut w = capnp::Word::allocate_zeroed_vec(bytes.len().div_ceil(8));
    capnp::Word::words_to_bytes_mut(&mut w)[..bytes.len()].copy_from_slice(bytes);
    w
}

impl<'s> Codec<'s> {
    fn root_index(&self, root: &str) -> usize {
        self.m.schema.index[root]
    }

    /// Host normalization + arena build. Returns the builder for canonicalization.
    fn build(&self, root: &str, h: &Host, raw: bool) -> Result<message::Builder<message::HeapAllocator>, Fail> {
        let def = self.root_index(root);
        let normalized;
        let h = if raw {
            h
        } else {
            normalized = self.m.norm(&schema::Ty::Ref(def), h)?;
            &normalized
        };
        let mut msg = message::Builder::new_default();
        self.m.put_struct(init_root(&mut msg, root), def, h)?;
        Ok(msg)
    }

    fn canonicalize(msg: message::Builder<message::HeapAllocator>) -> Result<Vec<u8>, Fail> {
        let words = msg.into_reader().canonicalize().map_err(classify)?;
        Ok(capnp::Word::words_to_bytes(&words).to_vec())
    }

    fn encode(&self, root: &str, h: &Host) -> Result<Vec<u8>, Fail> {
        Self::canonicalize(self.build(root, h, false)?)
    }

    /// Alignment + canonical form + Rote semantic walk (no re-encoding).
    fn decode_words(&self, root: &str, words: &[capnp::Word], len: usize) -> Result<Host, Fail> {
        if len > 64 << 20 {
            return fail("limit", "value over the 64 MiB local limit");
        }
        if len % 8 != 0 {
            return fail("malformed", "length is not a whole number of words");
        }
        let bytes = &capnp::Word::words_to_bytes(words)[..len];
        let segs = [bytes];
        let reader = message::Reader::new(message::SegmentArray::new(&segs), self.m.limits);
        if len == 0 || !reader.is_canonical().map_err(classify)? {
            return fail("malformed", "not in Cap'n Proto canonical form");
        }
        let r = get_root(&reader, root).map_err(classify)?;
        self.m.get_struct(self.root_index(root), r).map_err(|e| {
            if e.why.contains("read limit") || e.why.contains("nesting limit") {
                Fail { kind: "limit", why: e.why }
            } else {
                e
            }
        })
    }

    /// ENC-13 literally: strict decode, re-encode, compare bytes.
    fn validate_words(&self, root: &str, words: &[capnp::Word], len: usize) -> Result<Host, Fail> {
        let h = self.decode_words(root, words, len)?;
        let again = self.encode(root, &h)?;
        if again[..] != capnp::Word::words_to_bytes(words)[..len] {
            return fail("malformed", "re-encoding differs (ENC-13)");
        }
        Ok(h)
    }
}

fn hex(b: &[u8]) -> String {
    b.iter().map(|x| format!("{x:02x}")).collect()
}

fn unhex(s: &str) -> Vec<u8> {
    (0..s.len()).step_by(2).map(|i| u8::from_str_radix(&s[i..i + 2], 16).unwrap()).collect()
}

fn outcome<T>(r: &Result<T, Fail>) -> Value {
    match r {
        Ok(_) => json!("ok"),
        Err(e) => json!(e.kind),
    }
}

// ---------------------------------------------------------------- direct-access queries

/// Typed (generated-accessor) queries over already validated canonical bytes.
fn query(words: &[capnp::Word], len: usize, root: &str, q: &Value) -> capnp::Result<i128> {
    let bytes = &capnp::Word::words_to_bytes(words)[..len];
    let segs = [bytes];
    let opts = *message::ReaderOptions::new().traversal_limit_in_words(None);
    let reader = message::Reader::new(message::SegmentArray::new(&segs), opts);
    let kind = q["kind"].as_str().unwrap_or("");
    Ok(match (root, kind) {
        ("Unit", "line-sum") => {
            let u = reader.get_root::<pilot_capnp::unit::Reader>()?;
            if !u.has_references() {
                return Ok(-1);
            }
            u.get_references()?.get_line()?.iter().map(|x| x as i128).sum()
        }
        ("RefLeaf", "line-sum") => reader.get_root::<pilot_capnp::ref_leaf::Reader>()?.get_line()?.iter().map(|x| x as i128).sum(),
        ("Unit", "decl-docs") => {
            let target = q["path"].as_str().unwrap().as_bytes();
            let u = reader.get_root::<pilot_capnp::unit::Reader>()?;
            for d in u.get_declarations()?.iter() {
                if d.has_path() && d.get_path()?.as_bytes() == target {
                    return Ok(if d.has_docs() { d.get_docs()?.as_bytes().len() as i128 } else { -1 });
                }
            }
            -2
        }
        ("Probe", "float-sum") => {
            let p = reader.get_root::<pilot_capnp::probe::Reader>()?;
            if !p.has_floats() {
                return Ok(-1);
            }
            p.get_floats()?.iter().map(f64::to_bits).fold(0i128, |a, b| a.wrapping_add((b >> 32) as i128))
        }
        _ => -3,
    })
}

// ---------------------------------------------------------------- commands

/// One case per line. A line serde_json cannot represent (a lone surrogate escape in a string)
/// becomes a case without a value, which the encoder reports as a host-value refusal.
fn lines(path: &str) -> impl Iterator<Item = Value> {
    let f = std::io::BufReader::new(std::fs::File::open(path).expect("cases file"));
    f.lines().map(|l| {
        let l = l.unwrap();
        serde_json::from_str::<Value>(&l).unwrap_or_else(|e| {
            let root = l.split("\"root\": \"").nth(1).and_then(|r| r.split('"').next()).unwrap_or("Unit").to_string();
            json!({"name": null, "root": root, "value": null, "unparseable": e.to_string()})
        })
    })
}

fn time<T>(f: impl FnOnce() -> T) -> (T, u64, u64) {
    let a0 = ALLOC_BYTES.load(Relaxed);
    let t = Instant::now();
    let r = f();
    let ns = t.elapsed().as_nanos() as u64;
    (r, ns, ALLOC_BYTES.load(Relaxed) - a0)
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let doc: Value = serde_json::from_slice(&std::fs::read(&args[2]).expect("schema")).expect("schema json");
    let schema = Schema::load(&doc);
    let codec = Codec { m: Mapper::new(&schema, &root_schemas()) };
    let out = std::io::stdout();
    let mut out = std::io::BufWriter::new(out.lock());
    match args[1].as_str() {
        "encode" => {
            for c in lines(&args[3]) {
                let root = c["root"].as_str().unwrap();
                let ty = schema::Ty::Ref(codec.root_index(root));
                let mode = c["mode"].as_str().unwrap_or("strict");
                let parsed = if c.get("unparseable").is_some() {
                    fail("value", format!("typed value not representable: {}", c["unparseable"]))
                } else {
                    schema::host_from_json(&schema, &ty, &c["value"])
                };
                let r = parsed.and_then(|h| match mode {
                    "strict" => codec.encode(root, &h),
                    "raw" => Codec::canonicalize(codec.build(root, &h, true)?),
                    "raw-noncanonical" => {
                        let msg = codec.build(root, &h, true)?;
                        let segs = msg.get_segments_for_output();
                        Ok(segs.iter().flat_map(|s| s.iter().copied()).collect())
                    }
                    other => panic!("mode {other}"),
                });
                let line = match r {
                    Ok(b) => json!({"name": c["name"], "bytes": hex(&b)}),
                    Err(e) => json!({"name": c["name"], "error": e.kind, "why": e.why}),
                };
                writeln!(out, "{line}").unwrap();
            }
        }
        "decode" => {
            for c in lines(&args[3]) {
                let root = c["root"].as_str().unwrap();
                let ty = schema::Ty::Ref(codec.root_index(root));
                let bytes = unhex(c["bytes"].as_str().unwrap());
                let words = aligned(&bytes);
                let fast = codec.decode_words(root, &words, bytes.len());
                let strict = codec.validate_words(root, &words, bytes.len());
                let mut line = json!({"name": c["name"], "fast": outcome(&fast), "strict": outcome(&strict)});
                if let Err(e) = &strict {
                    line["why"] = json!(e.why);
                }
                if let Ok(h) = &fast {
                    line["value"] = schema::host_to_json(&schema, &ty, h);
                }
                writeln!(out, "{line}").unwrap();
            }
        }
        "bench" => {
            let reps: usize = args[4].parse().unwrap();
            for c in lines(&args[3]) {
                let root = c["root"].as_str().unwrap();
                let ty = schema::Ty::Ref(codec.root_index(root));
                let host = match schema::host_from_json(&schema, &ty, &c["value"]) {
                    Ok(h) => h,
                    Err(e) => {
                        writeln!(out, "{}", json!({"name": c["name"], "error": e.kind, "why": e.why})).unwrap();
                        continue;
                    }
                };
                let bytes = match codec.encode(root, &host) {
                    Ok(b) => b,
                    Err(e) => {
                        writeln!(out, "{}", json!({"name": c["name"], "error": e.kind, "why": e.why})).unwrap();
                        continue;
                    }
                };
                let words = aligned(&bytes);
                let mut samples: std::collections::BTreeMap<&str, Vec<u64>> = Default::default();
                let mut allocs: std::collections::BTreeMap<&str, u64> = Default::default();
                let q = &c["query"];
                let mut answer = Value::Null;
                // One untimed warm-up repetition, then `reps` timed ones.
                for rep in 0..=reps {
                    let (b, t_build, a_build) = time(|| codec.build(root, &host, false).unwrap());
                    let (enc, t_canon, a_canon) = time(|| Codec::canonicalize(b).unwrap());
                    assert_eq!(enc, bytes, "encoding is not deterministic");
                    let (_, t_dec, a_dec) = time(|| codec.decode_words(root, &words, bytes.len()).unwrap());
                    let (_, t_val, a_val) = time(|| codec.validate_words(root, &words, bytes.len()).unwrap());
                    let mut t_q = 0;
                    if !q.is_null() {
                        let (r, t, _) = time(|| query(&words, bytes.len(), root, q).unwrap());
                        t_q = t;
                        answer = json!(r.to_string());
                    }
                    if rep == 0 {
                        allocs = [("encode", a_build + a_canon), ("decode", a_dec), ("validate", a_val)].into_iter().collect();
                        continue;
                    }
                    for (k, v) in [
                        ("build", t_build),
                        ("canonicalize", t_canon),
                        ("encode", t_build + t_canon),
                        ("decode", t_dec),
                        ("validate", t_val),
                        ("access", t_q),
                    ] {
                        samples.entry(k).or_default().push(v);
                    }
                }
                // Packed size: the canonical segment written with standard packing (plus its
                // 8-byte segment table), the delivery form Cap'n Proto users would compress with.
                let packed = {
                    let segs = [&bytes[..]];
                    let reader = message::Reader::new(message::SegmentArray::new(&segs), codec.m.limits);
                    // set_root_canonical needs the whole value in the first segment.
                    let first = (bytes.len() / 8 + 1) as u32;
                    let mut b = message::Builder::new(message::HeapAllocator::new().first_segment_words(first));
                    b.set_root_canonical(get_root(&reader, root).unwrap()).unwrap();
                    let mut v = Vec::new();
                    capnp::serialize_packed::write_message(&mut v, &b).unwrap();
                    v.len()
                };
                let line = json!({
                    "name": c["name"], "bytes": bytes.len(), "packed_bytes": packed,
                    "samples_ns": samples, "alloc_bytes": allocs, "answer": answer,
                });
                writeln!(out, "{line}").unwrap();
            }
        }
        other => panic!("unknown command {other}"),
    }
}
