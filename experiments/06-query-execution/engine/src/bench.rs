//! `bench`: correctness over every trace query, then timed cold and warm
//! complete queries per leafing and variant. Writes raw samples as JSON.

use crate::exec::{self, Op, Root, Variant};
use crate::kernels::{self, Kernel};
use crate::query::{self, Obj, Sample, ScopeUnit, Store, Warm, PHASES};
use serde_json::{json, Value};
use std::time::Instant;

struct Unit {
    krate: String,
    refs: Vec<Option<Vec<usize>>>,    // per leafing
    exports: Vec<Option<Vec<usize>>>, // per leafing
}

struct Query {
    suite: String,
    run: String,
    op: Op,
    index: usize,
    q: String,
    scope: Vec<usize>,
    count: usize,
    digest: String,
    extra: Value,
}

fn unhex32(s: &str) -> [u8; 32] {
    let mut out = [0u8; 32];
    for i in 0..32 {
        out[i] = u8::from_str_radix(&s[2 * i..2 * i + 2], 16).unwrap();
    }
    out
}

fn sample_json(s: &Sample) -> Value {
    json!({
        "total_ns": s.total_ns,
        "phases_ns": PHASES.iter().zip(s.phases_ns).map(|(k, v)| (k.to_string(), json!(v)))
            .collect::<serde_json::Map<_, _>>(),
        "alloc_bytes": s.alloc_bytes, "alloc_calls": s.alloc_calls, "peak_bytes": s.peak_bytes,
        "leaves": s.leaves, "leaf_bytes": s.leaf_bytes, "max_leaf_bytes": s.max_leaf_bytes,
        "rows_in_scope": s.rows_in_scope, "rows_scanned": s.pred.rows_scanned,
        "dict_entries_tested": s.pred.dict_entries_tested, "leaves_skipped": s.pred.leaves_skipped,
        "fallbacks": s.pred.fallbacks, "hits": s.hits, "convert_bytes": s.convert_bytes,
    })
}

fn push(buf: &mut String, n: &mut usize, base: &Value, mode: &str, rep: usize, s: &Sample) {
    let mut v = base.clone();
    v["mode"] = json!(mode);
    v["rep"] = json!(rep);
    v["m"] = sample_json(s);
    if *n > 0 {
        buf.push(',');
    }
    buf.push_str(&serde_json::to_string(&v).unwrap());
    *n += 1;
}

pub fn main(trace_dir: &str, config: &str, out: &str) -> i32 {
    let started = Instant::now();
    let cfg: Value = serde_json::from_str(&std::fs::read_to_string(config).expect("config")).unwrap();
    let manifest: Value = serde_json::from_str(
        &std::fs::read_to_string(format!("{trace_dir}/manifest.json")).expect("manifest")).unwrap();
    let blob = std::fs::read(format!("{trace_dir}/objects.bin")).expect("objects.bin");
    let blob_sha = exec::hex(&exec::sha256(&blob));
    if blob_sha != manifest["objects_sha256"].as_str().unwrap() {
        eprintln!("objects.bin does not match manifest");
        return 1;
    }
    let objects: Vec<Obj> = manifest["objects"].as_array().unwrap().iter().map(|o| Obj {
        id: unhex32(o["id"].as_str().unwrap()),
        root: if o["root"] == "RefLeaf" { Root::RefLeaf } else { Root::ExportLeaf },
        offset: o["offset"].as_u64().unwrap() as usize,
        zlen: o["zlen"].as_u64().unwrap() as usize,
        len: o["len"].as_u64().unwrap() as usize,
    }).collect();
    let store = Store { blob, objects };
    let leafings: Vec<String> = cfg["leafings"].as_array().unwrap().iter()
        .map(|x| x.as_str().unwrap().to_string()).collect();
    let man_leafings: Vec<&str> = manifest["leafings"].as_array().unwrap().iter()
        .map(|x| x.as_str().unwrap()).collect();
    let leaves_of = |v: &Value, l: &str| -> Option<Vec<usize>> {
        v.get(l).and_then(|x| x.as_array())
            .map(|a| a.iter().map(|i| i.as_u64().unwrap() as usize).collect())
    };
    let units: Vec<Unit> = manifest["units"].as_array().unwrap().iter().map(|u| Unit {
        krate: u["crate"].as_str().unwrap().to_string(),
        refs: leafings.iter().map(|l| leaves_of(&u["refs"], l)).collect(),
        exports: leafings.iter().map(|l| leaves_of(&u["exports"], l)).collect(),
    }).collect();
    for l in &leafings {
        assert!(man_leafings.contains(&l.as_str()), "trace lacks leafing {l}");
    }
    let queries: Vec<Query> = manifest["queries"].as_array().unwrap().iter().map(|q| Query {
        suite: q["suite"].as_str().unwrap().to_string(),
        run: q["run"].as_str().unwrap().to_string(),
        op: Op::parse(q["op"].as_str().unwrap()).unwrap(),
        index: q["index"].as_u64().unwrap() as usize,
        q: q["q"].as_str().unwrap().to_string(),
        scope: q["scope"].as_array().unwrap().iter().map(|i| i.as_u64().unwrap() as usize).collect(),
        count: q["expected_count"].as_u64().unwrap() as usize,
        digest: q["expected_digest"].as_str().unwrap().to_string(),
        extra: json!({"rows": q.get("rows"), "selectivity": q.get("selectivity")}),
    }).collect();

    let requested: Vec<Variant> = cfg["variants"].as_array().unwrap().iter()
        .map(|v| Variant::parse(v.as_str().unwrap()).expect("variant")).collect();
    let variants: Vec<Variant> = requested.iter().copied().filter(|v| v.unavailable().is_none()).collect();
    let unmeasured: Vec<Value> = requested.iter()
        .filter_map(|v| v.unavailable().map(|r| json!({"variant": v.name(), "reason": r}))).collect();
    let timed_n = cfg["timed_queries_per_op_per_run"].as_u64().unwrap() as usize;
    let warmup = cfg["warmup"].as_u64().unwrap() as usize;
    let warm_reps = cfg["warm_repetitions"].as_u64().unwrap() as usize;
    let cold_reps = cfg["cold_repetitions"].as_u64().unwrap() as usize;
    let syn_reps = cfg["synthetic_repetitions"].as_u64().unwrap() as usize;
    let rotate = cfg["rotate_variants"].as_bool().unwrap();

    // Raw samples are kept as compact JSON text: holding ~10^5 `Value`s would
    // dominate the process's peak RSS.
    let mut samples = String::from("[");
    let mut n_samples = 0usize;
    let mut correctness: Vec<Value> = Vec::new();
    let mut objects_report: Vec<Value> = Vec::new();
    let mut failures = 0usize;

    for (li, leafing) in leafings.iter().enumerate() {
        // Objects used by this leafing.
        let mut used = vec![false; store.objects.len()];
        for u in &units {
            for l in u.refs[li].iter().chain(u.exports[li].iter()) {
                for &o in l {
                    used[o] = true;
                }
            }
        }
        // Warm state: decompress, authenticate, validate (scalar) once; aligned
        // buffers once. Every kernel's validation verdict is compared (QUERY-10).
        let t = Instant::now();
        let mut bufs: Vec<Option<Vec<u8>>> = vec![None; store.objects.len()];
        for (o, u) in used.iter().enumerate() {
            if *u {
                let b = zstd::bulk::decompress(store.compressed(o), store.objects[o].len).unwrap();
                assert_eq!(exec::sha256(&b), store.objects[o].id, "object {o} fails authentication");
                bufs[o] = Some(b);
            }
        }
        let decompress_s = t.elapsed().as_secs_f64();
        let mut validator_disagreements = 0usize;
        let mut rejected = Vec::new();
        let mut views = Vec::with_capacity(bufs.len());
        let mut col_alignment = [0u64; 16];
        for (o, b) in bufs.iter().enumerate() {
            let Some(b) = b else { views.push(None); continue };
            let root = store.objects[o].root;
            let v0 = exec::validate(root, b, Kernel::Scalar);
            for k in [Kernel::Autovec, Kernel::Neon] {
                if k == Kernel::Neon && !kernels::neon_available() {
                    continue;
                }
                let vk = exec::validate(root, b, k);
                if vk.as_ref().err() != v0.as_ref().err() {
                    validator_disagreements += 1;
                }
            }
            match v0 {
                Ok(v) => {
                    let col = match &v {
                        exec::View::Ref(r) => r.target.bytes.as_ptr() as usize - b.as_ptr() as usize,
                        exec::View::Exp(e) => e.name.bytes.as_ptr() as usize - b.as_ptr() as usize,
                    };
                    col_alignment[col % 16] += 1;
                    views.push(Some(v));
                }
                Err(r) => {
                    rejected.push(json!({"object": o, "reject": format!("{r:?}")}));
                    views.push(None);
                }
            }
        }
        let t = Instant::now();
        let mats: Vec<Option<exec::Mat>> = if variants.contains(&Variant::MatNeon) {
            views.iter().map(|v| v.as_ref().map(exec::materialize)).collect()
        } else {
            views.iter().map(|_| None).collect()
        };
        let materialize_all_s = t.elapsed().as_secs_f64();
        let warm = Warm { views, mats };
        let leaf_sizes: Vec<usize> = used.iter().enumerate().filter(|(_, u)| **u)
            .map(|(o, _)| store.objects[o].len).collect();
        objects_report.push(json!({
            "leafing": leafing, "objects": leaf_sizes.len(),
            "bytes": leaf_sizes.iter().sum::<usize>(),
            "max_bytes": leaf_sizes.iter().max(),
            "compressed_bytes": used.iter().enumerate().filter(|(_, u)| **u)
                .map(|(o, _)| store.objects[o].zlen).sum::<usize>(),
            "decompress_authenticate_all_s": decompress_s,
            "materialize_all_s": materialize_all_s,
            "materialized_bytes": warm.mats.iter().flatten().map(|m| m.bytes()).sum::<usize>(),
            "rejected": rejected, "validator_disagreements": validator_disagreements,
            "target_or_name_column_offset_mod16": col_alignment.to_vec(),
        }));
        failures += validator_disagreements + objects_report.last().unwrap()["rejected"].as_array().unwrap().len();

        let scope_of = |q: &Query| -> Vec<ScopeUnit> {
            q.scope.iter().map(|&u| ScopeUnit {
                krate: &units[u].krate,
                leaves: match q.op {
                    Op::References => units[u].refs[li].as_deref(),
                    Op::Prefix => units[u].exports[li].as_deref(),
                },
            }).collect()
        };

        // Correctness: every query, every variant (decode: timed subset only).
        for &var in &variants {
            let (mut checked, mut mismatches) = (0usize, Vec::new());
            for q in &queries {
                let timed = q.suite == "synthetic" || q.index < timed_n;
                if var == Variant::Decode && !timed {
                    continue;
                }
                let (_, a) = query::warm(&warm, &store, q.op, &q.q, &scope_of(q), var);
                checked += 1;
                if a.count != q.count || a.digest != q.digest {
                    mismatches.push(json!({"run": q.run, "op": format!("{:?}", q.op), "q": q.q,
                                           "got": a.count, "expected": q.count}));
                }
            }
            failures += mismatches.len();
            eprintln!("  {leafing} {}: {checked} answers checked, {} mismatches", var.name(), mismatches.len());
            correctness.push(json!({"leafing": leafing, "variant": var.name(), "mode": "warm",
                                    "checked": checked, "mismatch_count": mismatches.len(),
                                    "mismatches": mismatches.into_iter().take(20).collect::<Vec<_>>()}));
        }

        // Timed: real subset and the synthetic suite.
        let timed: Vec<&Query> = queries.iter()
            .filter(|q| q.suite == "synthetic" || q.index < timed_n).collect();
        let mut cold_mismatch = 0usize;
        for (qi, q) in timed.iter().enumerate() {
            let scope = scope_of(q);
            let (creps, wreps) = if q.suite == "synthetic" { (syn_reps, syn_reps) } else { (cold_reps, warm_reps) };
            let mut order = variants.clone();
            if rotate {
                order.rotate_left(qi % variants.len());
            }
            for &var in &order {
                let base = json!({"suite": q.suite, "leafing": leafing, "variant": var.name(),
                                  "run": q.run, "op": format!("{:?}", q.op).to_lowercase(),
                                  "index": q.index, "extra": q.extra});
                for rep in 0..creps {
                    match query::cold(&store, q.op, &q.q, &scope, var) {
                        Ok((s, a)) => {
                            if a.count != q.count || a.digest != q.digest {
                                cold_mismatch += 1;
                            }
                            push(&mut samples, &mut n_samples, &base, "cold", rep, &s);
                        }
                        Err(e) => {
                            cold_mismatch += 1;
                            eprintln!("cold query failed: {e:?}");
                        }
                    }
                }
                for _ in 0..warmup {
                    let _ = query::warm(&warm, &store, q.op, &q.q, &scope, var);
                }
                for rep in 0..wreps {
                    let (s, a) = query::warm(&warm, &store, q.op, &q.q, &scope, var);
                    if a.count != q.count || a.digest != q.digest {
                        cold_mismatch += 1;
                    }
                    push(&mut samples, &mut n_samples, &base, "warm", rep, &s);
                }
            }
        }
        failures += cold_mismatch;
        correctness.push(json!({"leafing": leafing, "variant": "all", "mode": "timed",
                                "checked": timed.len() * variants.len(),
                                "mismatch_count": cold_mismatch}));
        eprintln!("  {leafing}: {} timed queries, {} timed-answer mismatches, {:.1} s elapsed",
                  timed.len(), cold_mismatch, started.elapsed().as_secs_f64());
        drop(warm);
        drop(bufs);
    }

    let result = json!({
        "format": "rote06-bench/1",
        "features": crate::features(),
        "variants": variants.iter().map(|v| v.name()).collect::<Vec<_>>(),
        "variants_unmeasured": unmeasured,
        "mat_revision": exec::MAT_REVISION,
        "objects": objects_report,
        "correctness": correctness,
        "failures": failures,
        "sample_count": n_samples,
        "max_rss_bytes": crate::max_rss_bytes(),
        "wall_s": started.elapsed().as_secs_f64(),
    });
    samples.push(']');
    // Splice the raw sample array in as text.
    let mut text = serde_json::to_string(&result).unwrap();
    text.pop();
    text.push_str(",\"samples\":");
    text.push_str(&samples);
    text.push('}');
    std::fs::write(out, text).expect("write bench output");
    if failures == 0 { 0 } else { 1 }
}
