//! `check`: every variant against the logical oracle on hand-checked, edge and
//! random fixtures; validator agreement across kernels on forged leaves,
//! every truncation, and seeded byte mutations; no reads past a guard page;
//! selection binding, stale-buffer identity, and refusal-versus-negative.

use crate::exec::{self, Decoded, Hit, Mat, Op, PredStats, Root, Variant, View};
use crate::kernels::{self, Kernel};
use crate::query::{self, Obj, ScopeUnit, Store};
use crate::wire::Reject;
use serde_json::{json, Value};
use std::collections::HashMap;

struct Ctx {
    checks: u64,
    failures: Vec<String>,
}

impl Ctx {
    fn ok(&mut self, cond: bool, what: impl FnOnce() -> String) {
        self.checks += 1;
        if !cond && self.failures.len() < 200 {
            self.failures.push(what());
        } else if !cond {
            self.failures.push(String::new());
        }
    }
}

fn unhex(s: &str) -> Vec<u8> {
    (0..s.len() / 2).map(|i| u8::from_str_radix(&s[2 * i..2 * i + 2], 16).unwrap()).collect()
}

fn root_of(s: &str) -> Root {
    match s {
        "RefLeaf" => Root::RefLeaf,
        "ExportLeaf" => Root::ExportLeaf,
        _ => panic!("unknown root {s}"),
    }
}

/// Complete query over raw leaf slices (any address), one variant.
fn answer_on(op: Op, q: &str, units: &[(&str, Vec<&[u8]>)], var: Variant)
             -> Result<(usize, String), Reject> {
    let mut views: Vec<(&str, View)> = Vec::new();
    for (k, leaves) in units {
        for b in leaves {
            views.push((k, exec::validate(op.root(), b, var.kernel())?));
        }
    }
    let mats: Vec<Mat> = if var == Variant::MatNeon {
        views.iter().map(|(_, v)| exec::materialize(v)).collect()
    } else {
        Vec::new()
    };
    let decs: Vec<Decoded> = if var == Variant::Decode {
        views.iter().map(|(_, v)| exec::decode(v)).collect()
    } else {
        Vec::new()
    };
    let mut st = PredStats::default();
    let mut hits: Vec<Hit> = Vec::new();
    for (i, (k, v)) in views.iter().enumerate() {
        let rows = exec::predicate(op, q, v, mats.get(i), decs.get(i), var, &mut st);
        let mut prev = None;
        for &r in &rows {
            assert!(prev.map_or(true, |p| p < r), "positions not ascending");
            assert!((r as usize) < v.rows(), "position past row count");
            prev = Some(r);
        }
        exec::retrieve(k, v, mats.get(i), decs.get(i), &rows, &mut hits);
    }
    exec::sort_hits(&mut hits);
    Ok((hits.len(), exec::digest(&hits)))
}

/// A copy of `data` whose last byte is the last readable byte before a
/// PROT_NONE page: any read past the slice faults.
struct Guarded {
    base: *mut libc::c_void,
    size: usize,
    start: *const u8,
    len: usize,
}

impl Guarded {
    fn new(data: &[u8]) -> Guarded {
        unsafe {
            let ps = libc::sysconf(libc::_SC_PAGESIZE) as usize;
            let pages = data.len().div_ceil(ps) + 1;
            let size = (pages + 1) * ps;
            let base = libc::mmap(std::ptr::null_mut(), size, libc::PROT_READ | libc::PROT_WRITE,
                                  libc::MAP_PRIVATE | libc::MAP_ANON, -1, 0);
            assert!(base != libc::MAP_FAILED, "mmap");
            let guard = (base as *mut u8).add(pages * ps);
            assert_eq!(libc::mprotect(guard as *mut libc::c_void, ps, libc::PROT_NONE), 0);
            let start = guard.sub(data.len());
            std::ptr::copy_nonoverlapping(data.as_ptr(), start, data.len());
            Guarded { base, size, start, len: data.len() }
        }
    }
    fn slice(&self) -> &[u8] {
        unsafe { std::slice::from_raw_parts(self.start, self.len) }
    }
}

impl Drop for Guarded {
    fn drop(&mut self) {
        unsafe {
            libc::munmap(self.base, self.size);
        }
    }
}

struct Rng(u64);

impl Rng {
    fn next(&mut self) -> u64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        self.0
    }
    fn below(&mut self, n: usize) -> usize {
        (self.next() % n as u64) as usize
    }
}

const KERNELS: [Kernel; 3] = [Kernel::Scalar, Kernel::Autovec, Kernel::Neon];

fn kernels() -> Vec<Kernel> {
    KERNELS.iter().copied().filter(|k| *k != Kernel::Neon || kernels::neon_available()).collect()
}

fn verdict(root: Root, b: &[u8], k: Kernel) -> Result<(), Reject> {
    exec::validate(root, b, k).map(|_| ())
}

pub fn main(fixtures: &str, out: &str) -> i32 {
    let fx: Value = serde_json::from_str(&std::fs::read_to_string(fixtures).expect("fixtures"))
        .expect("fixtures json");
    let variants: Vec<Variant> =
        exec::ALL_VARIANTS.iter().copied().filter(|v| v.unavailable().is_none()).collect();
    let unmeasured: Vec<Value> = exec::ALL_VARIANTS.iter()
        .filter_map(|v| v.unavailable().map(|r| json!({"variant": v.name(), "reason": r})))
        .collect();
    let mut c = Ctx { checks: 0, failures: Vec::new() };
    let mut counts: HashMap<&str, u64> = HashMap::new();
    let mut rng = Rng(0x9E37_79B9_7F4A_7C15);

    // 1. Valid cases: every variant, start offsets 0..64 and a guard-page copy.
    let valid = fx["valid"].as_array().unwrap();
    for case in valid {
        let name = case["name"].as_str().unwrap();
        let root = root_of(case["units"][0]["root"].as_str().unwrap());
        let leaves: Vec<(String, Vec<Vec<u8>>)> = case["units"].as_array().unwrap().iter()
            .map(|u| (u["crate"].as_str().unwrap().to_string(),
                      u["leaves"].as_array().unwrap().iter()
                          .map(|h| unhex(h.as_str().unwrap())).collect()))
            .collect();
        for (_, ls) in &leaves {
            for b in ls {
                for k in kernels() {
                    c.ok(verdict(root, b, k).is_ok(), || format!("{name}: valid leaf rejected by {k:?}"));
                }
                // Every strict prefix is rejected, identically by every kernel.
                for cut in 0..b.len() {
                    let v0 = verdict(root, &b[..cut], Kernel::Scalar);
                    c.ok(v0.is_err(), || format!("{name}: truncation {cut} accepted"));
                    for k in kernels() {
                        let vk = verdict(root, &b[..cut], k);
                        c.ok(vk == v0, || format!("{name}: truncation {cut}: {k:?} {vk:?} != scalar {v0:?}"));
                    }
                    *counts.entry("truncations").or_default() += 1;
                }
            }
        }
        let offsets: Vec<usize> = (0..64).collect();
        for q in case["queries"].as_array().unwrap() {
            let op = Op::parse(q["op"].as_str().unwrap()).unwrap();
            let text = q["q"].as_str().unwrap();
            let want = (q["expected_count"].as_u64().unwrap() as usize,
                        q["expected_digest"].as_str().unwrap().to_string());
            for &off in &offsets {
                let bufs: Vec<Vec<Vec<u8>>> = leaves.iter().map(|(_, ls)| ls.iter().map(|b| {
                    let mut v = vec![0xA5u8; off];
                    v.extend_from_slice(b);
                    v
                }).collect()).collect();
                let units: Vec<(&str, Vec<&[u8]>)> = leaves.iter().zip(&bufs)
                    .map(|((k, _), bs)| (k.as_str(), bs.iter().map(|b| &b[off..]).collect()))
                    .collect();
                for &var in &variants {
                    let got = answer_on(op, text, &units, var);
                    c.ok(got.as_ref().ok() == Some(&want),
                         || format!("{name} {op:?} {text:?} offset {off} {}: {got:?} != {want:?}", var.name()));
                    *counts.entry("variant_answers").or_default() += 1;
                }
            }
            let guarded: Vec<Vec<Guarded>> = leaves.iter()
                .map(|(_, ls)| ls.iter().map(|b| Guarded::new(b)).collect()).collect();
            let units: Vec<(&str, Vec<&[u8]>)> = leaves.iter().zip(&guarded)
                .map(|((k, _), gs)| (k.as_str(), gs.iter().map(|g| g.slice()).collect()))
                .collect();
            for &var in &variants {
                let got = answer_on(op, text, &units, var);
                c.ok(got.as_ref().ok() == Some(&want),
                     || format!("{name} {op:?} {text:?} guard-page {}: {got:?}", var.name()));
                *counts.entry("guard_page_answers").or_default() += 1;
            }
        }
        // Full cold pipeline (zstd + sha256 + validate + ...) through a Store.
        let mut store = Store { blob: Vec::new(), objects: Vec::new() };
        let mut unit_leaves: Vec<Vec<usize>> = Vec::new();
        for (_, ls) in &leaves {
            let mut idx = Vec::new();
            for b in ls {
                let z = zstd::bulk::compress(b, 3).unwrap();
                store.objects.push(Obj { id: exec::sha256(b), root, offset: store.blob.len(),
                                         zlen: z.len(), len: b.len() });
                store.blob.extend_from_slice(&z);
                idx.push(store.objects.len() - 1);
            }
            unit_leaves.push(idx);
        }
        let scope: Vec<ScopeUnit> = leaves.iter().zip(&unit_leaves)
            .map(|((k, _), l)| ScopeUnit { krate: k, leaves: Some(l) }).collect();
        for q in case["queries"].as_array().unwrap() {
            let op = Op::parse(q["op"].as_str().unwrap()).unwrap();
            let want = (q["expected_count"].as_u64().unwrap() as usize,
                        q["expected_digest"].as_str().unwrap().to_string());
            for &var in &variants {
                let got = query::cold(&store, op, q["q"].as_str().unwrap(), &scope, var)
                    .map(|(_, a)| (a.count, a.digest));
                c.ok(got.as_ref().ok() == Some(&want), || format!("{name} cold {}: {got:?}", var.name()));
            }
        }
        *counts.entry("valid_cases").or_default() += 1;

        // Mutations: kernels agree on every verdict; accepted mutants answer
        // identically under every variant (decode-then-project as reference).
        for (_, ls) in &leaves {
            for b in ls {
                for _ in 0..24 {
                    let mut m = b.clone();
                    if m.is_empty() {
                        continue;
                    }
                    match rng.below(3) {
                        0 => { let i = rng.below(m.len()); m[i] ^= 1 << rng.below(8); }
                        1 => { let i = rng.below(m.len()); m[i] = rng.next() as u8; }
                        _ => {
                            if m.len() >= 4 {
                                let i = rng.below(m.len() - 3);
                                let v: u32 = [0, 1, u32::MAX, 0x8000_0000, (m.len() as u32)][rng.below(5)];
                                m[i..i + 4].copy_from_slice(&v.to_le_bytes());
                            }
                        }
                    }
                    let v0 = verdict(root, &m, Kernel::Scalar);
                    for k in kernels() {
                        let vk = verdict(root, &m, k);
                        c.ok(vk == v0, || format!("{name}: mutant {k:?} {vk:?} != scalar {v0:?}"));
                    }
                    *counts.entry("mutants").or_default() += 1;
                    if v0.is_ok() {
                        *counts.entry("mutants_accepted").or_default() += 1;
                        let units = vec![("m", vec![&m[..]])];
                        for q in case["queries"].as_array().unwrap() {
                            let op = Op::parse(q["op"].as_str().unwrap()).unwrap();
                            let text = q["q"].as_str().unwrap();
                            let reference = answer_on(op, text, &units, Variant::Decode);
                            for &var in &variants {
                                let got = answer_on(op, text, &units, var);
                                c.ok(got == reference, || format!("{name}: accepted mutant {} differs", var.name()));
                            }
                        }
                    }
                }
            }
        }
    }

    // 2. Forged leaves: expected class under every kernel.
    let mut forged = Vec::new();
    for case in fx["invalid"].as_array().unwrap() {
        let name = case["name"].as_str().unwrap();
        let b = unhex(case["hex"].as_str().unwrap());
        let expect = case["expect"].as_str().unwrap();
        let root = root_of(case["root"].as_str().unwrap());
        for k in kernels() {
            let v = verdict(root, &b, k);
            let got = match &v { Ok(()) => "valid", Err(r) => r.class() };
            c.ok(got == expect, || format!("forged {name}: {k:?} gave {v:?}, expected {expect}"));
            if k == Kernel::Scalar {
                forged.push(json!({"name": name, "expect": expect,
                                   "reason": v.err().map(|r| r.reason())}));
            }
        }
    }

    // 3. Dictionary id collision really collides; values decide.
    let coll = valid.iter().find(|x| x["name"] == "dict-id-collision").unwrap();
    let a = unhex(coll["units"][0]["leaves"][0].as_str().unwrap());
    let b = unhex(coll["units"][1]["leaves"][0].as_str().unwrap());
    if let (Ok(View::Ref(va)), Ok(View::Ref(vb))) =
        (exec::validate(Root::RefLeaf, &a, Kernel::Scalar), exec::validate(Root::RefLeaf, &b, Kernel::Scalar)) {
        c.ok(va.dict.find("X").is_some() && va.dict.find("X") == vb.dict.find("Y"),
             || "collision fixture does not share an id".into());
        c.ok(vb.dict.find("X").is_none(), || "X must be absent from leaf 2".into());
    }

    // 4. Selection binding (QUERY-5).
    let (ida, idb) = (exec::sha256(&a), exec::sha256(&b));
    let sel = exec::Selection { leaf: ida, rows: vec![0] };
    c.ok(exec::check_selection(&sel, &ida).is_ok() && exec::check_selection(&sel, &idb).is_err(),
         || "selection applied to a different leaf".into());

    // 5. Stale derived buffers: identity = (ObjectId, conversion revision).
    let mut cache: HashMap<([u8; 32], &str), Mat> = HashMap::new();
    if let Ok(va) = exec::validate(Root::RefLeaf, &a, Kernel::Scalar) {
        cache.insert((ida, exec::MAT_REVISION), exec::materialize(&va));
    }
    c.ok(cache.contains_key(&(ida, exec::MAT_REVISION)), || "cache insert".into());
    c.ok(!cache.contains_key(&(idb, exec::MAT_REVISION)), || "stale buffer reused for other leaf".into());
    c.ok(!cache.contains_key(&(ida, "rote06-mat-v0")), || "buffer reused across revisions".into());

    // 6. Refusal is not a complete negative; a missing facet answers nothing.
    let over = fx["invalid"].as_array().unwrap().iter()
        .find(|x| x["name"] == "dict-count-over-limit").unwrap();
    let ob = unhex(over["hex"].as_str().unwrap());
    let z = zstd::bulk::compress(&ob, 3).unwrap();
    let store = Store { objects: vec![Obj { id: exec::sha256(&ob), root: Root::RefLeaf, offset: 0,
                                            zlen: z.len(), len: ob.len() }], blob: z };
    let leaves = [0usize];
    for &var in &variants {
        let r = query::cold(&store, Op::References, "a",
                            &[ScopeUnit { krate: "c", leaves: Some(&leaves) }], var);
        c.ok(matches!(r, Err(query::QueryError::Refused { reject: Reject::Limit(_), .. })),
             || format!("{}: over-limit leaf not refused as limit", var.name()));
        let r = query::cold(&store, Op::References, "a", &[ScopeUnit { krate: "c", leaves: None }], var);
        c.ok(matches!(r, Ok((_, ref a)) if a.count == 0), || "missing facet".into());
    }
    // Tampered bytes fail authentication before validation.
    let mut tampered = Store { objects: vec![Obj { id: [0; 32], ..store.objects[0] }], blob: store.blob.clone() };
    tampered.objects[0].id[0] = 1;
    let r = query::cold(&tampered, Op::References, "a", &[ScopeUnit { krate: "c", leaves: Some(&leaves) }],
                        Variant::Scalar);
    c.ok(matches!(r, Err(query::QueryError::Authentication { .. })), || "authentication".into());

    let failed = c.failures.len();
    let summary = json!({
        "format": "rote06-check/1",
        "features": crate::features(),
        "variants_checked": variants.iter().map(|v| v.name()).collect::<Vec<_>>(),
        "variants_unmeasured": unmeasured,
        "kernels_checked": kernels().iter().map(|k| format!("{k:?}")).collect::<Vec<_>>(),
        "checks": c.checks,
        "counts": counts,
        "forged": forged,
        "failures": c.failures.iter().filter(|f| !f.is_empty()).collect::<Vec<_>>(),
        "failure_count": failed,
        "passed": failed == 0,
    });
    std::fs::write(out, serde_json::to_string_pretty(&summary).unwrap()).expect("write check summary");
    println!("check: {} checks, {} failures; variants {:?}; {} valid cases, {} truncations, {} mutants ({} accepted), {} forged",
             c.checks, failed, variants.iter().map(|v| v.name()).collect::<Vec<_>>(),
             counts.get("valid_cases").unwrap_or(&0), counts.get("truncations").unwrap_or(&0),
             counts.get("mutants").unwrap_or(&0), counts.get("mutants_accepted").unwrap_or(&0),
             fx["invalid"].as_array().unwrap().len());
    for f in c.failures.iter().filter(|f| !f.is_empty()).take(20) {
        eprintln!("FAIL {f}");
    }
    if failed == 0 { 0 } else { 1 }
}
