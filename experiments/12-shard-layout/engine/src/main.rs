//! Experiment 12 engine.
//!
//!   rote12-engine info
//!   rote12-engine check  <store-dir> <eco> <workload.json> <out.jsonl>
//!   rote12-engine tamper <store-dir> <eco> <out.json>
//!   rote12-engine bench  <store-dir> <eco> <workload.json> <select.json> <backend> <layouts> <reps> <out.jsonl>
//!   rote12-engine hashes <out.json>
//!
//! <store-dir> holds <eco>/{paged-plain,paged-dict,whole,dict.zdict}.

mod query;
mod store;

use query::{Client, Fail, Phases, WholeClient};
use serde_json::{json, Value};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::Instant;
use store::{Backend, Paged, Whole};

struct Q {
    id: u64,
    run: String,
    op: String,
    arg: Value,
    scope: Vec<(String, Option<String>)>,
}

fn load_workload(path: &Path) -> Vec<Q> {
    let v: Value = serde_json::from_slice(&std::fs::read(path).expect("workload")).expect("json");
    v["queries"].as_array().unwrap().iter().map(|q| Q {
        id: q["id"].as_u64().unwrap(),
        run: q["run"].as_str().unwrap_or("").to_string(),
        op: q["op"].as_str().unwrap().to_string(),
        arg: q["arg"].clone(),
        scope: q["scope"].as_array().unwrap().iter()
            .map(|s| (s[0].as_str().unwrap().to_string(), s[1].as_str().map(|x| x.to_string())))
            .collect(),
    }).collect()
}

/// Map 00 object paths to shard ids of a store.
fn resolve(q: &Q, objects: &std::collections::HashMap<String, String>) -> Vec<(String, Option<String>)> {
    q.scope.iter().map(|(c, p)| (c.clone(), p.as_ref().map(|p| objects.get(p)
        .unwrap_or_else(|| panic!("object {p} not in store")).clone()))).collect()
}

fn open_paged(root: &Path, eco: &str, variant: &str) -> Paged {
    let dict = root.join(eco).join("dict.zdict");
    Paged::open(&root.join(eco).join(format!("paged-{variant}")),
                if variant == "dict" { Some(dict.as_path()) } else { None })
}

fn fail_str(f: &Fail) -> String {
    format!("ERROR: {f:?}")
}

fn digest(v: &Value) -> String {
    let s = serde_json::to_string(v).unwrap();
    store::hash(Backend::Sha256, &[s.as_bytes()]).iter().map(|b| format!("{b:02x}")).collect()
}

// ------------------------------------------------------------------ check

fn check(root: &Path, eco: &str, wl: &Path, out: &Path) {
    let qs = load_workload(wl);
    let mut plain = open_paged(root, eco, "plain");
    let mut dict = open_paged(root, eco, "dict");
    let whole = Whole::open(&root.join(eco).join("whole"));
    let mut f = std::io::BufWriter::new(std::fs::File::create(out).unwrap());
    let mut run = String::new();
    // Shards are prepared on both stores before clients borrow them.
    for q in &qs {
        for (_, s) in resolve(q, &plain.objects) {
            if let Some(s) = s { plain.prepare(&s, Backend::Sha256); }
        }
        for (_, s) in resolve(q, &dict.objects) {
            if let Some(s) = s { dict.prepare(&s, Backend::Sha256); }
        }
    }
    let mut cp = Client::new(&plain, Backend::Sha256);
    let mut cd = Client::new(&dict, Backend::Sha256);
    let mut cw = WholeClient::new(&whole, Backend::Sha256);
    cw.cache_limit = 400 << 20;
    for q in &qs {
        if q.run != run {
            cp.reset();
            cd.reset();
            cw.cache.clear();
            cw.cache_raw = 0;
            run = q.run.clone();
        }
        let mut ph = Phases::default();
        let a = cp.answer(&q.op, &q.arg, &resolve(q, &plain.objects), &mut ph, false)
            .unwrap_or_else(|e| json!(fail_str(&e)));
        let b = cd.answer(&q.op, &q.arg, &resolve(q, &dict.objects), &mut ph, false)
            .unwrap_or_else(|e| json!(fail_str(&e)));
        let ws = resolve(q, &whole.objects);
        for (_, s) in &ws {
            if let Some(s) = s { cw.prepare(s); }
        }
        let c = cw.answer(&q.op, &q.arg, &ws, &mut ph).unwrap_or_else(|e| json!(fail_str(&e)));
        writeln!(f, "{}", json!({"id": q.id, "paged-plain": a, "paged-dict": b, "whole": c})).unwrap();
    }
}

// ------------------------------------------------------------------ tamper

fn tamper(root: &Path, eco: &str, out: &Path) {
    let mut store = open_paged(root, eco, "dict");
    let mut ids: Vec<String> = store.shards.keys().cloned().collect();
    ids.sort();
    let step = (ids.len() / 40).max(1);
    let chosen: Vec<String> = ids.iter().step_by(step).cloned().collect();
    for s in &chosen {
        store.prepare(s, Backend::Sha256);
    }
    let mut results: std::collections::BTreeMap<String, (u64, u64)> = Default::default();
    let mut control_ok = 0u64;
    for (si, s) in chosen.iter().enumerate() {
        let n = store.shards[s].pages.len();
        let other = &chosen[(si + 1) % chosen.len()];
        // Replacement material for swap attacks, read and proven server-side.
        let other_page = store::read_at(&store.file, store.shards[other].pages[0].0, store.shards[other].pages[0].1);
        let other_proof = store::proof(&store.tree(other, Backend::Sha256).levels, 0);
        let j = if n > 1 { 1 } else { 0 };
        let swap_page = store::read_at(&store.file, store.shards[s].pages[j].0, store.shards[s].pages[j].1);
        let swap_proof = store::proof(&store.tree(s, Backend::Sha256).levels, j);
        type Hook = Box<dyn Fn(&str, Option<usize>, &mut Vec<u8>, &mut Vec<[u8; 32]>)>;
        let target = 0usize;
        let mut attacks: Vec<(&str, Option<usize>, Hook)> = vec![
            ("flip page byte", Some(target), Box::new(|_, id, b, _| if id == Some(0) { let k = b.len() / 2; b[k] ^= 0x01; })),
            ("truncate page", Some(target), Box::new(|_, id, b, _| if id == Some(0) { b.pop(); })),
            ("append page byte", Some(target), Box::new(|_, id, b, _| if id == Some(0) { b.push(0); })),
            ("flip manifest byte", None, Box::new(|_, id, b, _| if id.is_none() { let k = b.len() / 2; b[k] ^= 0x80; })),
            ("other shard's page with its own valid proof", Some(target), Box::new(move |_, id, b, p| if id == Some(0) { *b = other_page.clone(); *p = other_proof.clone(); })),
        ];
        if n > 1 {
            attacks.push(("flip proof sibling", Some(target), Box::new(|_, id, _, p| if id == Some(0) && !p.is_empty() { p[0][0] ^= 0x01; })));
            attacks.push(("drop proof sibling", Some(target), Box::new(|_, id, _, p| if id == Some(0) { p.pop(); })));
            attacks.push(("extra proof sibling", Some(target), Box::new(|_, id, _, p| if id == Some(0) { p.push([0u8; 32]); })));
            attacks.push(("same shard's other page with its valid proof", Some(target), Box::new(move |_, id, b, p| if id == Some(0) { *b = swap_page.clone(); *p = swap_proof.clone(); })));
        }
        // Control: no tampering verifies.
        {
            let mut c = Client::new(&store, Backend::Sha256);
            let mut ph = Phases::default();
            let m = c.manifest(s, &mut ph).expect("control manifest");
            if (0..n).all(|i| c.page_pub(s, &m, i, &mut ph).is_ok()) {
                control_ok += 1;
            }
        }
        for (name, id, hook) in attacks {
            let mut c = Client::new(&store, Backend::Sha256);
            c.tamper = Some(hook);
            let mut ph = Phases::default();
            let rejected = match c.manifest(s, &mut ph) {
                Err(_) => true,
                Ok(m) => match id {
                    None => false,
                    Some(i) => c.page_pub(s, &m, i, &mut ph).is_err(),
                },
            };
            let e = results.entry(name.to_string()).or_insert((0, 0));
            e.0 += 1;
            if rejected {
                e.1 += 1;
            }
        }
        // Wrong trusted root: the client trusts another shard's release root.
        let mut c = Client::new(&store, Backend::Sha256);
        let mut ph = Phases::default();
        let root = store.tree(other, Backend::Sha256).release_root;
        let mine = store.tree(s, Backend::Sha256).release_root;
        let e = results.entry("manifest under another release's root".into()).or_insert((0, 0));
        e.0 += 1;
        let man = store::read_at(&store.file, store.shards[s].manifest.0, store.shards[s].manifest.1);
        if store::hash(Backend::Sha256, &[&man]) != root || root == mine {
            e.1 += 1;
        }
        let _ = c.manifest(s, &mut ph);
    }
    let v = json!({"shards": chosen.len(), "control_verified": control_ok,
                   "attacks": results.iter().map(|(k, (a, r))| (k.clone(), json!({"attempts": a, "rejected": r})))
                       .collect::<serde_json::Map<_, _>>()});
    std::fs::write(out, serde_json::to_string_pretty(&v).unwrap()).unwrap();
}

// ------------------------------------------------------------------ bench

fn sample(f: &mut impl Write, q: &Q, layout: &str, mode: &str, total: u128, ph: &Phases, ans: Option<&Value>) {
    let mut v = json!({"id": q.id, "layout": layout, "mode": mode, "total_ns": total as u64,
        "read_ns": ph.read as u64, "hash_ns": ph.hash as u64, "decompress_ns": ph.decompress as u64,
        "parse_ns": ph.parse as u64, "lookup_ns": ph.lookup as u64, "pages": ph.pages,
        "manifests": ph.manifests, "bytes": ph.bytes, "proof_bytes": ph.proof_bytes,
        "raw_bytes": ph.raw_bytes, "round_trips": ph.round_trips});
    if let Some(a) = ans {
        v["answer"] = json!(digest(a));
    }
    writeln!(f, "{v}").unwrap();
}

fn bench(root: &Path, eco: &str, wl: &Path, select: &Path, backend: Backend, layouts: &[String],
         reps: usize, out: &Path) {
    let qs = load_workload(wl);
    let sel: Vec<u64> = serde_json::from_slice::<Vec<u64>>(&std::fs::read(select).unwrap()).unwrap();
    let sel: std::collections::HashSet<u64> = sel.into_iter().collect();
    let qs: Vec<&Q> = qs.iter().filter(|q| sel.contains(&q.id)).collect();
    let mut f = std::io::BufWriter::new(std::fs::File::create(out).unwrap());
    let mut header = json!({"engine": store::sha2_backend(), "backend": format!("{backend:?}"),
                            "queries": qs.len(), "layouts": layouts});
    let mut paged: Vec<(String, Paged)> = Vec::new();
    for l in layouts.iter().filter(|l| l.starts_with("paged-")) {
        let mut p = open_paged(root, eco, &l["paged-".len()..]);
        for q in &qs {
            for (_, s) in resolve(q, &p.objects) {
                if let Some(s) = s { p.prepare(&s, backend); }
            }
        }
        paged.push((l.clone(), p));
    }
    let whole = if layouts.iter().any(|l| l == "whole") { Some(Whole::open(&root.join(eco).join("whole"))) } else { None };
    let mut clients: Vec<(String, Client)> = Vec::new();
    for (l, p) in &paged {
        let t = Instant::now();
        let c = Client::new(p, backend);
        header[format!("{l}_client_init_ns")] = json!(t.elapsed().as_nanos() as u64);
        clients.push((l.clone(), c));
    }
    let mut wc = whole.as_ref().map(|w| WholeClient::new(w, backend));
    if let Some(w) = wc.as_mut() {
        for q in &qs {
            for (_, s) in resolve(q, &w.store.objects) {
                if let Some(s) = s { w.prepare(&s); }
            }
        }
    }
    writeln!(f, "{}", json!({"header": header})).unwrap();
    let n_layouts = clients.len() + wc.is_some() as usize;
    for q in &qs {
        for k in 0..n_layouts {
            let li = (k + q.id as usize) % n_layouts;
            if li < clients.len() {
                let (name, c) = &mut clients[li];
                let scope = resolve(q, &c.store.objects);
                // cold, no manifest
                c.reset();
                let mut ph = Phases::default();
                let t = Instant::now();
                let a = c.answer(&q.op, &q.arg, &scope, &mut ph, false);
                let total = t.elapsed().as_nanos();
                let a = a.unwrap_or_else(|e| json!(fail_str(&e)));
                sample(&mut f, q, name, "cold", total, &ph, Some(&a));
                // cold, cached manifest: manifests fetched and verified beforehand
                c.reset();
                let mut pre = Phases::default();
                for (_, s) in &scope {
                    if let Some(s) = s { let _ = c.manifest(s, &mut pre); }
                }
                let mut ph = Phases::default();
                let t = Instant::now();
                let a = c.answer(&q.op, &q.arg, &scope, &mut ph, true);
                let total = t.elapsed().as_nanos();
                let a = a.unwrap_or_else(|e| json!(fail_str(&e)));
                sample(&mut f, q, name, "cold-manifest", total, &ph, Some(&a));
                // warm: every page decoded in the client cache
                let mut ph = Phases::default();
                let _ = c.answer(&q.op, &q.arg, &scope, &mut ph, true);
                for _ in 0..reps {
                    let mut ph = Phases::default();
                    let t = Instant::now();
                    let _ = c.answer(&q.op, &q.arg, &scope, &mut ph, true);
                    sample(&mut f, q, name, "warm", t.elapsed().as_nanos(), &ph, None);
                }
                c.reset();
            } else {
                let w = wc.as_mut().unwrap();
                let scope = resolve(q, &w.store.objects);
                w.cache.clear();
                let mut ph = Phases::default();
                let t = Instant::now();
                let a = w.answer(&q.op, &q.arg, &scope, &mut ph);
                let total = t.elapsed().as_nanos();
                let a = a.unwrap_or_else(|e| json!(fail_str(&e)));
                sample(&mut f, q, "whole", "cold", total, &ph, Some(&a));
                let mut ph = Phases::default();
                let _ = w.answer(&q.op, &q.arg, &scope, &mut ph);
                for _ in 0..reps {
                    let mut ph = Phases::default();
                    let t = Instant::now();
                    let _ = w.answer(&q.op, &q.arg, &scope, &mut ph);
                    sample(&mut f, q, "whole", "warm", t.elapsed().as_nanos(), &ph, None);
                }
                w.cache.clear();
            }
        }
    }
}

// ------------------------------------------------------------------ hashes

fn hashes(out: &Path) {
    let mut res = serde_json::Map::new();
    for size in [65536usize, 8 << 20] {
        let buf: Vec<u8> = (0..size).map(|i| (i * 2654435761usize >> 13) as u8).collect();
        for (name, b) in [("sha256", Backend::Sha256), ("blake3", Backend::Blake3)] {
            let iters = ((256usize << 20) / size).max(4);
            let _ = store::hash(b, &[&buf]);
            let t = Instant::now();
            for _ in 0..iters {
                std::hint::black_box(store::hash(b, &[std::hint::black_box(&buf)]));
            }
            let s = t.elapsed().as_secs_f64();
            res.insert(format!("{name}_{size}_mib_s"), json!((size * iters) as f64 / s / (1 << 20) as f64));
        }
    }
    res.insert("sha2_build".into(), json!(store::sha2_backend()));
    #[cfg(target_arch = "aarch64")]
    res.insert("cpu_sha2".into(), json!(std::arch::is_aarch64_feature_detected!("sha2")));
    std::fs::write(out, serde_json::to_string_pretty(&Value::Object(res)).unwrap()).unwrap();
}

fn main() {
    // Deeply nested JSON (parse and drop) recurses; give it room.
    let h = std::thread::Builder::new().stack_size(1 << 30).spawn(real_main).unwrap();
    if h.join().is_err() {
        std::process::exit(101);
    }
}

fn real_main() {
    let a: Vec<String> = std::env::args().collect();
    let p = |i: usize| PathBuf::from(&a[i]);
    match a.get(1).map(|s| s.as_str()) {
        Some("info") => println!("{}", json!({"sha2": store::sha2_backend()})),
        Some("check") => check(&p(2), &a[3], &p(4), &p(5)),
        Some("tamper") => tamper(&p(2), &a[3], &p(4)),
        Some("bench") => {
            let layouts: Vec<String> = a[7].split(',').map(|s| s.to_string()).collect();
            bench(&p(2), &a[3], &p(4), &p(5), Backend::parse(&a[6]), &layouts, a[8].parse().unwrap(), &p(9))
        }
        Some("hashes") => hashes(&p(2)),
        _ => {
            eprintln!("usage: see src/main.rs");
            std::process::exit(2);
        }
    }
}
