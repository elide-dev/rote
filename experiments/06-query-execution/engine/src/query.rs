//! Cold and warm complete-query pipelines with phase timing and allocation.

use crate::alloc;
use crate::exec::{self, Decoded, Hit, Mat, Op, PredStats, Root, Variant, View};
use crate::wire::Reject;
use std::time::Instant;

pub struct Obj {
    pub id: [u8; 32],
    pub root: Root,
    pub offset: usize,
    pub zlen: usize,
    pub len: usize,
}

pub struct Store {
    pub blob: Vec<u8>,
    pub objects: Vec<Obj>,
}

impl Store {
    pub fn compressed(&self, i: usize) -> &[u8] {
        let o = &self.objects[i];
        &self.blob[o.offset..o.offset + o.zlen]
    }
}

/// One in-scope unit: its crate name and the leaves holding its facet
/// (None: the facet was not recorded for this unit, which answers no rows,
/// as in experiment 00; it is not an empty leaf).
pub struct ScopeUnit<'a> {
    pub krate: &'a str,
    pub leaves: Option<&'a [usize]>,
}

#[derive(Default, Clone)]
pub struct Sample {
    pub phases_ns: [u64; 6], // decompress, authenticate, validate, convert, predicate, retrieve
    pub total_ns: u64,
    pub alloc_bytes: usize,
    pub alloc_calls: usize,
    pub peak_bytes: usize,
    pub leaves: usize,
    pub leaf_bytes: usize,
    pub max_leaf_bytes: usize,
    pub rows_in_scope: u64,
    pub pred: PredStats,
    pub hits: usize,
    pub convert_bytes: usize,
}

pub const PHASES: [&str; 6] =
    ["decompress", "authenticate", "validate", "convert", "predicate", "retrieve"];

#[derive(Debug)]
#[allow(dead_code)] // fields are reported through Debug
pub enum QueryError {
    /// A local resource refusal or invalid object: never a complete negative.
    Refused { object: usize, reject: Reject },
    Authentication { object: usize },
    Decompress { object: usize },
}

pub struct Answer {
    pub count: usize,
    pub digest: String,
}

fn ns(a: Instant, b: Instant) -> u64 {
    (b - a).as_nanos() as u64
}

/// Cold: nothing decoded, validated or converted; compressed objects are in memory.
pub fn cold(store: &Store, op: Op, q: &str, scope: &[ScopeUnit], var: Variant)
            -> Result<(Sample, Answer), QueryError> {
    let mut s = Sample::default();
    let mark = alloc::mark();
    let t0 = Instant::now();
    let mut owners: Vec<(&str, usize)> = Vec::new();
    for u in scope {
        for &o in u.leaves.unwrap_or(&[]) {
            owners.push((u.krate, o));
        }
    }
    let mut bufs = Vec::with_capacity(owners.len());
    for &(_, o) in &owners {
        let ob = &store.objects[o];
        let b = zstd::bulk::decompress(store.compressed(o), ob.len)
            .map_err(|_| QueryError::Decompress { object: o })?;
        if b.len() != ob.len {
            return Err(QueryError::Decompress { object: o });
        }
        bufs.push(b);
    }
    let t1 = Instant::now();
    for (i, &(_, o)) in owners.iter().enumerate() {
        if exec::sha256(&bufs[i]) != store.objects[o].id {
            return Err(QueryError::Authentication { object: o });
        }
    }
    let t2 = Instant::now();
    let mut views = Vec::with_capacity(owners.len());
    for (i, &(_, o)) in owners.iter().enumerate() {
        let root = store.objects[o].root;
        if root != op.root() {
            panic!("scope leaf root does not match operation");
        }
        views.push(exec::validate(root, &bufs[i], var.kernel())
            .map_err(|reject| QueryError::Refused { object: o, reject })?);
    }
    let t3 = Instant::now();
    let mut mats: Vec<Mat> = Vec::new();
    let mut decs: Vec<Decoded> = Vec::new();
    match var {
        Variant::MatNeon => mats = views.iter().map(exec::materialize).collect(),
        Variant::Decode => decs = views.iter().map(exec::decode).collect(),
        _ => {}
    }
    let t4 = Instant::now();
    let mut selected = Vec::with_capacity(views.len());
    for (i, v) in views.iter().enumerate() {
        selected.push(exec::predicate(op, q, v, mats.get(i), decs.get(i), var, &mut s.pred));
    }
    let t5 = Instant::now();
    let mut hits: Vec<Hit> = Vec::new();
    for (i, v) in views.iter().enumerate() {
        exec::retrieve(owners[i].0, v, mats.get(i), decs.get(i), &selected[i], &mut hits);
    }
    exec::sort_hits(&mut hits);
    let t6 = Instant::now();
    s.phases_ns = [ns(t0, t1), ns(t1, t2), ns(t2, t3), ns(t3, t4), ns(t4, t5), ns(t5, t6)];
    s.total_ns = ns(t0, t6);
    let (a, c, p) = alloc::since(mark);
    s.alloc_bytes = a;
    s.alloc_calls = c;
    s.peak_bytes = p;
    s.leaves = owners.len();
    s.leaf_bytes = bufs.iter().map(|b| b.len()).sum();
    s.max_leaf_bytes = bufs.iter().map(|b| b.len()).max().unwrap_or(0);
    s.rows_in_scope = views.iter().map(|v| v.rows() as u64).sum();
    s.convert_bytes = mats.iter().map(|m| m.bytes()).sum();
    s.hits = hits.len();
    let ans = Answer { count: hits.len(), digest: exec::digest(&hits) };
    Ok((s, ans))
}

/// Warm state for one leafing: every object decompressed, authenticated and
/// validated once (PERF-1: the verdict is reused for the same immutable bytes,
/// which this process holds and never mutates), plus aligned buffers.
pub struct Warm<'a> {
    pub views: Vec<Option<View<'a>>>,
    pub mats: Vec<Option<Mat>>,
}

pub fn warm(w: &Warm, store: &Store, op: Op, q: &str, scope: &[ScopeUnit], var: Variant)
            -> (Sample, Answer) {
    let mut s = Sample::default();
    let mark = alloc::mark();
    let t0 = Instant::now();
    let mut owners: Vec<(&str, usize)> = Vec::new();
    for u in scope {
        for &o in u.leaves.unwrap_or(&[]) {
            owners.push((u.krate, o));
        }
    }
    let decs: Vec<Decoded> = if var == Variant::Decode {
        owners.iter().map(|&(_, o)| exec::decode(w.views[o].as_ref().unwrap())).collect()
    } else {
        Vec::new()
    };
    let t1 = Instant::now();
    let mut selected = Vec::with_capacity(owners.len());
    for (i, &(_, o)) in owners.iter().enumerate() {
        let v = w.views[o].as_ref().expect("warm view");
        let m = if var == Variant::MatNeon { w.mats[o].as_ref() } else { None };
        selected.push(exec::predicate(op, q, v, m, decs.get(i), var, &mut s.pred));
    }
    let t2 = Instant::now();
    let mut hits: Vec<Hit> = Vec::new();
    for (i, &(k, o)) in owners.iter().enumerate() {
        let v = w.views[o].as_ref().unwrap();
        let m = if var == Variant::MatNeon { w.mats[o].as_ref() } else { None };
        exec::retrieve(k, v, m, decs.get(i), &selected[i], &mut hits);
    }
    exec::sort_hits(&mut hits);
    let t3 = Instant::now();
    s.phases_ns = [0, 0, 0, ns(t0, t1), ns(t1, t2), ns(t2, t3)];
    s.total_ns = ns(t0, t3);
    let (a, c, p) = alloc::since(mark);
    s.alloc_bytes = a;
    s.alloc_calls = c;
    s.peak_bytes = p;
    s.leaves = owners.len();
    s.leaf_bytes = owners.iter().map(|&(_, o)| store.objects[o].len).sum();
    s.max_leaf_bytes = owners.iter().map(|&(_, o)| store.objects[o].len).max().unwrap_or(0);
    s.rows_in_scope = owners.iter().map(|&(_, o)| w.views[o].as_ref().unwrap().rows() as u64).sum();
    s.hits = hits.len();
    let ans = Answer { count: hits.len(), digest: exec::digest(&hits) };
    (s, ans)
}
