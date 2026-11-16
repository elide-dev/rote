//! The client: answering 00's three operations over either layout.
//!
//! Timing boundary (per query, `Phases`): everything a client does after it
//! knows the query and its scope (object ids and trusted roots): disk reads of
//! the needed bytes (`read`), hashing and Merkle-path checks (`hash`), zstd
//! (`decompress`), and decoding/lookup/answer assembly including sorting
//! (`lookup`; for the whole layout this includes the JSON parse, reported
//! separately as `parse`). Outside it: building the server-side proofs, the
//! process-wide dictionary preparation, and (in `cached-manifest` mode) the
//! manifests the client is assumed to already hold.

use crate::store::{hash, read_at, verify_page, Backend, Paged, Whole};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::rc::Rc;
use std::time::Instant;

#[derive(Default, Clone, Debug)]
pub struct Phases {
    pub read: u128,
    pub hash: u128,
    pub decompress: u128,
    pub parse: u128,
    pub lookup: u128,
    pub pages: u64,
    pub manifests: u64,
    pub bytes: u64,
    pub proof_bytes: u64,
    pub round_trips: u64,
    pub raw_bytes: u64,
}

#[derive(Debug)]
#[allow(dead_code)] // fields are read through Debug in reports
pub enum Fail {
    Manifest(String),
    Page(String, usize),
    Malformed(String),
}

// ------------------------------------------------------------------ entries

/// A decoded entry list: offsets into the decompressed page.
pub struct Entries {
    pub data: Vec<u8>,
    pub idx: Vec<(u32, u32, u32, u32)>,
}

fn u32le(d: &[u8], p: usize) -> Option<u32> {
    d.get(p..p + 4).map(|b| u32::from_le_bytes([b[0], b[1], b[2], b[3]]))
}

impl Entries {
    pub fn parse(data: Vec<u8>) -> Result<Entries, String> {
        let n = u32le(&data, 0).ok_or("short page")? as usize;
        if n > data.len() / 8 {
            return Err("entry count exceeds page".into());
        }
        let mut idx = Vec::with_capacity(n);
        let mut p = 4usize;
        for _ in 0..n {
            let kl = u32le(&data, p).ok_or("truncated key length")? as usize;
            let ko = p + 4;
            let vlp = ko.checked_add(kl).ok_or("overflow")?;
            let vl = u32le(&data, vlp).ok_or("truncated value length")? as usize;
            let vo = vlp + 4;
            p = vo.checked_add(vl).ok_or("overflow")?;
            if p > data.len() {
                return Err("entry past end".into());
            }
            idx.push((ko as u32, kl as u32, vo as u32, vl as u32));
        }
        if p != data.len() {
            return Err("trailing bytes".into());
        }
        for w in idx.windows(2) {
            let a = &data[w[0].0 as usize..(w[0].0 + w[0].1) as usize];
            let b = &data[w[1].0 as usize..(w[1].0 + w[1].1) as usize];
            if a > b {
                return Err("entries out of order".into());
            }
        }
        Ok(Entries { data, idx })
    }
    pub fn key(&self, i: usize) -> &[u8] {
        let e = self.idx[i];
        &self.data[e.0 as usize..(e.0 + e.1) as usize]
    }
    pub fn val(&self, i: usize) -> &[u8] {
        let e = self.idx[i];
        &self.data[e.2 as usize..(e.2 + e.3) as usize]
    }
    pub fn len(&self) -> usize {
        self.idx.len()
    }
    /// First index with key >= k.
    pub fn lower(&self, k: &[u8]) -> usize {
        let (mut lo, mut hi) = (0, self.len());
        while lo < hi {
            let mid = (lo + hi) / 2;
            if self.key(mid) < k {
                lo = mid + 1;
            } else {
                hi = mid;
            }
        }
        lo
    }
}

/// Indexes (into `firsts`, sorted first keys) of the pages that may hold `k`
/// exactly (prefix = false) or any key starting with `k` (prefix = true).
pub fn route(firsts: &[&[u8]], k: &[u8], prefix: bool) -> Vec<usize> {
    let n_le = firsts.partition_point(|f| *f <= k);
    let mut out = Vec::new();
    if !prefix {
        if n_le > 0 {
            out.push(n_le - 1);
        }
        return out;
    }
    let mut j = if n_le > 0 { out.push(n_le - 1); n_le } else { 0 };
    while j < firsts.len() && firsts[j].starts_with(k) {
        out.push(j);
        j += 1;
    }
    out
}

/// JSON without serde_json's nesting limit (rustdoc types nest deeply).
pub fn parse_json(b: &[u8]) -> Result<Value, Fail> {
    use serde::Deserialize;
    let mut de = serde_json::Deserializer::from_slice(b);
    de.disable_recursion_limit();
    let v = Value::deserialize(&mut de).map_err(|e| Fail::Malformed(e.to_string()))?;
    de.end().map_err(|e| Fail::Malformed(e.to_string()))?;
    Ok(v)
}

pub fn decompress(dict: &mut Option<zstd::bulk::Decompressor<'static>>, plain: &mut zstd::bulk::Decompressor<'static>,
                  src: &[u8]) -> Result<Vec<u8>, String> {
    let size = zstd::zstd_safe::get_frame_content_size(src).map_err(|_| "no frame size")?
        .ok_or("frame size unknown")? as usize;
    if size > 1 << 30 {
        return Err("frame too large".into());
    }
    let d = match dict { Some(d) => d, None => plain };
    d.decompress(src, size).map_err(|e| format!("zstd: {e}"))
}

// ------------------------------------------------------------------ paged client

pub struct Manifest {
    pub entries: Entries,
    pub has_refs: bool,
    pub n_pages: usize,
    pub merkle_root: [u8; 32],
}

pub struct Client<'a> {
    pub store: &'a Paged,
    pub backend: Backend,
    pub manifests: HashMap<String, Rc<Manifest>>,
    pub pages: HashMap<(String, usize), Rc<Entries>>,
    pub dz: Option<zstd::bulk::Decompressor<'static>>,
    pub pz: zstd::bulk::Decompressor<'static>,
    /// Tamper hooks (check mode only): mutate fetched bytes or proofs.
    pub tamper: Option<Box<dyn Fn(&str, Option<usize>, &mut Vec<u8>, &mut Vec<[u8; 32]>)>>,
}

impl<'a> Client<'a> {
    pub fn new(store: &'a Paged, backend: Backend) -> Client<'a> {
        let dz = store.dict.as_ref().map(|d| zstd::bulk::Decompressor::with_dictionary(d).expect("dict"));
        Client { store, backend, manifests: HashMap::new(), pages: HashMap::new(), dz,
                 pz: zstd::bulk::Decompressor::new().unwrap(), tamper: None }
    }

    pub fn reset(&mut self) {
        self.manifests.clear();
        self.pages.clear();
    }

    pub fn manifest(&mut self, shard: &str, ph: &mut Phases) -> Result<Rc<Manifest>, Fail> {
        if let Some(m) = self.manifests.get(shard) {
            return Ok(m.clone());
        }
        let s = &self.store.shards[shard];
        let tree = self.store.tree(shard, self.backend);
        let t = Instant::now();
        let mut bytes = read_at(&self.store.file, s.manifest.0, s.manifest.1);
        ph.read += t.elapsed().as_nanos();
        if let Some(f) = &self.tamper {
            f(shard, None, &mut bytes, &mut Vec::new());
        }
        ph.bytes += bytes.len() as u64;
        ph.manifests += 1;
        let t = Instant::now();
        let ok = hash(self.backend, &[&bytes]) == tree.release_root;
        ph.hash += t.elapsed().as_nanos();
        if !ok {
            return Err(Fail::Manifest(shard.to_string()));
        }
        let t = Instant::now();
        let raw = decompress(&mut self.dz, &mut self.pz, &bytes).map_err(Fail::Malformed)?;
        ph.decompress += t.elapsed().as_nanos();
        ph.raw_bytes += raw.len() as u64;
        let t = Instant::now();
        let entries = Entries::parse(raw).map_err(Fail::Malformed)?;
        if entries.len() == 0 || entries.key(0) != b"meta" {
            return Err(Fail::Malformed("manifest without meta".into()));
        }
        let meta: Value = parse_json(entries.val(0))?;
        let merkle_root = match self.backend {
            // The manifest carries the SHA-256 tree root. For BLAKE3 the same
            // tree shape is rooted out of band (see README); the work is equal.
            Backend::Sha256 => crate::store::hex32(meta["merkle_root"].as_str().unwrap_or("")),
            Backend::Blake3 => *tree.levels.last().unwrap().first().unwrap(),
        };
        let m = Rc::new(Manifest { has_refs: meta["has_refs"].as_bool().unwrap_or(false),
                                   n_pages: meta["n_pages"].as_u64().unwrap_or(0) as usize,
                                   merkle_root, entries });
        ph.lookup += t.elapsed().as_nanos();
        self.manifests.insert(shard.to_string(), m.clone());
        Ok(m)
    }

    fn page(&mut self, shard: &str, m: &Manifest, id: usize, ph: &mut Phases) -> Result<Rc<Entries>, Fail> {
        let key = (shard.to_string(), id);
        if let Some(p) = self.pages.get(&key) {
            return Ok(p.clone());
        }
        let s = &self.store.shards[shard];
        if id >= s.pages.len() || id >= m.n_pages {
            return Err(Fail::Page(shard.to_string(), id));
        }
        let tree = self.store.tree(shard, self.backend);
        let mut path = crate::store::proof(&tree.levels, id); // server side
        let (off, len) = s.pages[id];
        let t = Instant::now();
        let mut bytes = read_at(&self.store.file, off, len);
        ph.read += t.elapsed().as_nanos();
        if let Some(f) = &self.tamper {
            f(shard, Some(id), &mut bytes, &mut path);
        }
        ph.pages += 1;
        ph.bytes += bytes.len() as u64 + 32 * path.len() as u64;
        ph.proof_bytes += 32 * path.len() as u64;
        let t = Instant::now();
        let ok = verify_page(self.backend, &bytes, id, m.n_pages, &path, &m.merkle_root);
        ph.hash += t.elapsed().as_nanos();
        if !ok {
            return Err(Fail::Page(shard.to_string(), id));
        }
        let t = Instant::now();
        let raw = decompress(&mut self.dz, &mut self.pz, &bytes).map_err(Fail::Malformed)?;
        ph.decompress += t.elapsed().as_nanos();
        ph.raw_bytes += raw.len() as u64;
        let t = Instant::now();
        let e = Rc::new(Entries::parse(raw).map_err(Fail::Malformed)?);
        ph.lookup += t.elapsed().as_nanos();
        self.pages.insert(key, e.clone());
        Ok(e)
    }

    pub fn page_pub(&mut self, shard: &str, m: &Manifest, id: usize, ph: &mut Phases) -> Result<Rc<Entries>, Fail> {
        self.page(shard, m, id, ph)
    }

    /// Leaf pages of `section` that may hold `k` (exactly or as a prefix).
    /// Returns (leaf ids, round trips for the directory level: 0 or 1).
    fn leaves(&mut self, shard: &str, m: &Manifest, section: &str, k: &[u8], prefix: bool,
              ph: &mut Phases) -> Result<(Vec<usize>, u64), Fail> {
        let t = Instant::now();
        let sp = format!("s:{section}\0").into_bytes();
        let lo = m.entries.lower(&sp);
        let mut hi = lo;
        while hi < m.entries.len() && m.entries.key(hi).starts_with(&sp) {
            hi += 1;
        }
        let firsts: Vec<&[u8]> = (lo..hi).map(|i| &m.entries.key(i)[sp.len()..]).collect();
        let dirs: Vec<usize> = route(&firsts, k, prefix).into_iter()
            .map(|j| u32le(m.entries.val(lo + j), 0).unwrap_or(u32::MAX) as usize).collect();
        ph.lookup += t.elapsed().as_nanos();
        if dirs.is_empty() {
            return Ok((vec![], 0));
        }
        let mut out = Vec::new();
        for d in dirs {
            let dp = self.page(shard, m, d, ph)?;
            let t = Instant::now();
            let firsts: Vec<&[u8]> = (0..dp.len()).map(|i| dp.key(i)).collect();
            for j in route(&firsts, k, prefix) {
                out.push(u32le(dp.val(j), 0).unwrap_or(u32::MAX) as usize);
            }
            ph.lookup += t.elapsed().as_nanos();
        }
        // One round trip for the directory level; the caller adds the leaf level.
        Ok((out, 1))
    }

    /// Answer one query. `scope`: (crate label, shard or None = no facts).
    pub fn answer(&mut self, op: &str, arg: &Value, scope: &[(String, Option<String>)],
                  ph: &mut Phases, manifest_cached: bool) -> Result<Value, Fail> {
        let mut depth = 0u64;
        let man_rt = if manifest_cached { 0 } else { 1 };
        match op {
            "declaration" => {
                let name = arg.as_str().unwrap().as_bytes();
                let shard = scope[0].1.as_ref().unwrap();
                let m = self.manifest(shard, ph)?;
                let (ls, d) = self.leaves(shard, &m, "decl", name, false, ph)?;
                depth = depth.max(man_rt + d + if ls.is_empty() { 0 } else { 1 });
                let mut found = Value::Null;
                for l in ls {
                    let p = self.page(shard, &m, l, ph)?;
                    let t = Instant::now();
                    let i = p.lower(name);
                    if i < p.len() && p.key(i) == name {
                        found = parse_json(p.val(i))?;
                    }
                    ph.lookup += t.elapsed().as_nanos();
                }
                ph.round_trips += depth;
                Ok(found)
            }
            "prefix" => {
                let p = arg.as_str().unwrap().as_bytes();
                let mut hits: Vec<(String, String, String)> = Vec::new();
                for (crate_, shard) in scope {
                    let shard = shard.as_ref().unwrap();
                    let m = self.manifest(shard, ph)?;
                    let (ls, d) = self.leaves(shard, &m, "name", p, true, ph)?;
                    depth = depth.max(man_rt + d + if ls.is_empty() { 0 } else { 1 });
                    for l in ls {
                        let pg = self.page(shard, &m, l, ph)?;
                        let t = Instant::now();
                        let mut i = pg.lower(p);
                        while i < pg.len() && pg.key(i).starts_with(p) {
                            let k = std::str::from_utf8(pg.key(i)).map_err(|e| Fail::Malformed(e.to_string()))?;
                            let mut it = k.split('\0');
                            let (_, path, kind) = (it.next(), it.next().unwrap_or(""), it.next().unwrap_or(""));
                            hits.push((crate_.clone(), path.to_string(), kind.to_string()));
                            i += 1;
                        }
                        ph.lookup += t.elapsed().as_nanos();
                    }
                }
                let t = Instant::now();
                hits.sort();
                let v = json!(hits.into_iter().map(|(a, b, c)| json!([a, b, c])).collect::<Vec<_>>());
                ph.lookup += t.elapsed().as_nanos();
                ph.round_trips += depth;
                Ok(v)
            }
            _ => {
                let target = arg.as_str().unwrap();
                let key = ref_key(self.backend_for_keys(), target);
                let mut hits: Vec<(String, String, i64, i64, i64)> = Vec::new();
                let mut missing: Vec<String> = Vec::new();
                for (crate_, shard) in scope {
                    let Some(shard) = shard else { missing.push(crate_.clone()); continue; };
                    let m = self.manifest(shard, ph)?;
                    depth = depth.max(man_rt);
                    if !m.has_refs {
                        missing.push(crate_.clone());
                        continue;
                    }
                    let (ls, d) = self.leaves(shard, &m, "ref", &key, false, ph)?;
                    depth = depth.max(man_rt + d + if ls.is_empty() { 0 } else { 1 });
                    for l in ls {
                        let pg = self.page(shard, &m, l, ph)?;
                        let t = Instant::now();
                        let i = pg.lower(&key);
                        if i < pg.len() && pg.key(i) == key.as_slice() {
                            let occ: Value = parse_json(pg.val(i))?;
                            for o in occ.as_array().unwrap() {
                                hits.push((crate_.clone(), o[0].as_str().unwrap().to_string(),
                                           o[1].as_i64().unwrap(), o[2].as_i64().unwrap(), o[3].as_i64().unwrap()));
                            }
                        }
                        ph.lookup += t.elapsed().as_nanos();
                    }
                }
                ph.round_trips += depth;
                let t = Instant::now();
                let v = if !missing.is_empty() {
                    missing.sort();
                    json!({"refused": "facts not produced", "units": missing})
                } else {
                    hits.sort();
                    json!(hits.into_iter().map(|(a, b, c, d, e)| json!([a, b, c, d, e])).collect::<Vec<_>>())
                };
                ph.lookup += t.elapsed().as_nanos();
                Ok(v)
            }
        }
    }

    /// Reference partition keys use SHA-256 regardless of the verification
    /// backend: they are part of the layout, not of verification.
    fn backend_for_keys(&self) -> Backend {
        Backend::Sha256
    }
}

pub fn ref_key(b: Backend, target: &str) -> Vec<u8> {
    let head = target.split('|').next().unwrap_or("");
    let mut k = head.as_bytes().to_vec();
    k.push(0);
    k.extend_from_slice(&hash(b, &[target.as_bytes()])[..8]);
    k.extend_from_slice(target.as_bytes());
    k
}

// ------------------------------------------------------------------ whole client

pub struct WholeClient<'a> {
    pub store: &'a Whole,
    pub backend: Backend,
    pub trusted: HashMap<String, [u8; 32]>,
    pub cache: HashMap<String, Rc<Value>>,
    pub cache_raw: u64,
    pub cache_limit: u64,
    pub pz: zstd::bulk::Decompressor<'static>,
}

impl<'a> WholeClient<'a> {
    pub fn new(store: &'a Whole, backend: Backend) -> WholeClient<'a> {
        WholeClient { store, backend, trusted: HashMap::new(), cache: HashMap::new(), cache_raw: 0,
                      cache_limit: u64::MAX, pz: zstd::bulk::Decompressor::new().unwrap() }
    }

    /// Server/trust side: the object digest under the backend (outside timing).
    pub fn prepare(&mut self, shard: &str) {
        if self.trusted.contains_key(shard) {
            return;
        }
        let (off, len, sha) = self.store.shards[shard];
        let d = match self.backend {
            Backend::Sha256 => sha,
            Backend::Blake3 => hash(Backend::Blake3, &[&read_at(&self.store.file, off, len)]),
        };
        self.trusted.insert(shard.to_string(), d);
    }

    pub fn object(&mut self, shard: &str, ph: &mut Phases) -> Result<Rc<Value>, Fail> {
        if let Some(v) = self.cache.get(shard) {
            return Ok(v.clone());
        }
        let (off, len, _) = self.store.shards[shard];
        let t = Instant::now();
        let bytes = read_at(&self.store.file, off, len);
        ph.read += t.elapsed().as_nanos();
        ph.bytes += len as u64;
        ph.pages += 1;
        let t = Instant::now();
        let ok = hash(self.backend, &[&bytes]) == self.trusted[shard];
        ph.hash += t.elapsed().as_nanos();
        if !ok {
            return Err(Fail::Page(shard.to_string(), 0));
        }
        let t = Instant::now();
        let mut none = None;
        let raw = decompress(&mut none, &mut self.pz, &bytes).map_err(Fail::Malformed)?;
        ph.decompress += t.elapsed().as_nanos();
        ph.raw_bytes += raw.len() as u64;
        let t = Instant::now();
        let v: Value = parse_json(&raw)?;
        ph.parse += t.elapsed().as_nanos();
        let v = Rc::new(v);
        if self.cache_raw + raw.len() as u64 > self.cache_limit {
            self.cache.clear();
            self.cache_raw = 0;
        }
        self.cache_raw += raw.len() as u64;
        self.cache.insert(shard.to_string(), v.clone());
        Ok(v)
    }

    pub fn answer(&mut self, op: &str, arg: &Value, scope: &[(String, Option<String>)],
                  ph: &mut Phases) -> Result<Value, Fail> {
        ph.round_trips += 1;
        match op {
            "declaration" => {
                let v = self.object(scope[0].1.as_ref().unwrap(), ph)?;
                let t = Instant::now();
                let out = v["declarations"].get(arg.as_str().unwrap()).cloned().unwrap_or(Value::Null);
                ph.lookup += t.elapsed().as_nanos();
                Ok(out)
            }
            "prefix" => {
                let p = arg.as_str().unwrap();
                let mut hits: Vec<(String, String, String)> = Vec::new();
                for (crate_, shard) in scope {
                    let v = self.object(shard.as_ref().unwrap(), ph)?;
                    let t = Instant::now();
                    if let Some(ex) = v["exports"].as_object() {
                        for e in ex.values() {
                            let path = e["path"].as_str().unwrap_or("");
                            let name = path.rsplit("::").next().unwrap_or("");
                            if name.starts_with(p) {
                                hits.push((crate_.clone(), path.to_string(),
                                           e["kind"].as_str().unwrap_or("").to_string()));
                            }
                        }
                    }
                    ph.lookup += t.elapsed().as_nanos();
                }
                let t = Instant::now();
                hits.sort();
                let out = json!(hits.into_iter().map(|(a, b, c)| json!([a, b, c])).collect::<Vec<_>>());
                ph.lookup += t.elapsed().as_nanos();
                Ok(out)
            }
            _ => {
                let target = arg.as_str().unwrap();
                let mut hits: Vec<(String, String, i64, i64, i64)> = Vec::new();
                let mut missing = Vec::new();
                for (crate_, shard) in scope {
                    let Some(shard) = shard else { missing.push(crate_.clone()); continue; };
                    let v = self.object(shard, ph)?;
                    let t = Instant::now();
                    match v.get("references").and_then(|r| r.as_array()) {
                        None => missing.push(crate_.clone()),
                        Some(refs) => {
                            for o in refs {
                                if o["target"].as_str() == Some(target) {
                                    hits.push((crate_.clone(), o["file"].as_str().unwrap().to_string(),
                                               o["line"].as_i64().unwrap(), o["col"].as_i64().unwrap(),
                                               o["len"].as_i64().unwrap()));
                                }
                            }
                        }
                    }
                    ph.lookup += t.elapsed().as_nanos();
                }
                let t = Instant::now();
                let out = if !missing.is_empty() {
                    missing.sort();
                    json!({"refused": "facts not produced", "units": missing})
                } else {
                    hits.sort();
                    json!(hits.into_iter().map(|(a, b, c, d, e)| json!([a, b, c, d, e])).collect::<Vec<_>>())
                };
                ph.lookup += t.elapsed().as_nanos();
                Ok(out)
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::store::{levels, proof, Backend};

    #[test]
    fn route_point() {
        let f: Vec<&[u8]> = vec![b"b", b"d", b"f"];
        assert_eq!(route(&f, b"a", false), Vec::<usize>::new()); // before the first key
        assert_eq!(route(&f, b"b", false), vec![0]);
        assert_eq!(route(&f, b"c", false), vec![0]);
        assert_eq!(route(&f, b"d", false), vec![1]);
        assert_eq!(route(&f, b"z", false), vec![2]);
    }

    #[test]
    fn route_prefix() {
        // Leaves start at: "ab", "ac\0..", "ad", "b".
        let f: Vec<&[u8]> = vec![b"ab", b"ac\0x", b"ad", b"b"];
        assert_eq!(route(&f, b"a", true), vec![0, 1, 2]); // first leaf starts with "a"
        assert_eq!(route(&f, b"ac", true), vec![0, 1]);   // "ac..." may begin inside leaf 0
        assert_eq!(route(&f, b"aa", true), Vec::<usize>::new());
        assert_eq!(route(&f, b"ae", true), vec![2]);      // could only be in leaf 2
        assert_eq!(route(&f, b"c", true), vec![3]);
    }

    #[test]
    fn entries_parse_rejects() {
        // Hand-encoded: 1 entry, key "a", value "xy".
        let ok = vec![1, 0, 0, 0, 1, 0, 0, 0, b'a', 2, 0, 0, 0, b'x', b'y'];
        let e = Entries::parse(ok.clone()).unwrap();
        assert_eq!((e.key(0), e.val(0)), (&b"a"[..], &b"xy"[..]));
        let mut t = ok.clone();
        t.push(0);
        assert!(Entries::parse(t).is_err()); // trailing byte
        assert!(Entries::parse(ok[..ok.len() - 1].to_vec()).is_err()); // truncated
        // Out of order: "b" then "a".
        let bad = vec![2, 0, 0, 0, 1, 0, 0, 0, b'b', 0, 0, 0, 0, 1, 0, 0, 0, b'a', 0, 0, 0, 0];
        assert!(Entries::parse(bad).is_err());
    }

    #[test]
    fn merkle_three_pages() {
        let b = Backend::Sha256;
        let pages: [&[u8]; 3] = [b"p0", b"p1", b"p2"];
        let l: Vec<[u8; 32]> = pages.iter().map(|p| crate::store::leaf_hash(b, p)).collect();
        let n01 = crate::store::hash(b, &[&[1u8], &l[0], &l[1]]);
        let root = crate::store::hash(b, &[&[1u8], &n01, &l[2]]);
        let lv = levels(b, l.clone());
        assert_eq!(lv.last().unwrap()[0], root);
        assert_eq!(proof(&lv, 2), vec![n01]);
        for (i, p) in pages.iter().enumerate() {
            assert!(verify_page(b, p, i, 3, &proof(&lv, i), &root));
        }
        assert!(!verify_page(b, b"p0", 1, 3, &proof(&lv, 1), &root));
        assert!(!verify_page(b, b"p2", 2, 3, &[], &root));
        assert!(!verify_page(b, b"p2", 2, 3, &[n01, n01], &root));
        assert!(!verify_page(b, b"p2", 3, 3, &[n01], &root));
    }

    #[test]
    fn ref_key_matches_python_vector() {
        let mut want = b"abc\0".to_vec();
        want.extend_from_slice(&[0xba, 0x78, 0x16, 0xbf, 0x8f, 0x01, 0xcf, 0xea]);
        want.extend_from_slice(b"abc");
        assert_eq!(ref_key(Backend::Sha256, "abc"), want);
    }
}
