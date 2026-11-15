//! Complete queries over canonical leaves, per execution variant.
//!
//! Operation semantics (fixed before optimizing, QUERY-7):
//! * references(t): every row of every in-scope RefLeaf whose `target` entry
//!   equals t as a string (exact UTF-8 bytes), answered as
//!   (crate, file, line, col, len) sorted ascending (strings by UTF-8 bytes,
//!   integers as unsigned 32-bit values). Duplicates are kept.
//! * prefix(p): every row of every in-scope ExportLeaf whose `name` entry has
//!   p as a byte prefix, answered as (crate, path, kind) sorted ascending.
//! Dictionary predicates are evaluated by value per leaf, never by id across
//! leaves (QUERY-6). There are no float, signed or nullable columns in these
//! leaves; integers are only compared for equality or copied.

use crate::kernels::{self, Aligned, Kernel};
use crate::wire::{self, ExportLeaf, RefLeaf, Reject};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Variant {
    Decode,
    Scalar,
    Autovec,
    Neon,
    MatNeon,
}

pub const ALL_VARIANTS: [Variant; 5] =
    [Variant::Decode, Variant::Scalar, Variant::Autovec, Variant::Neon, Variant::MatNeon];

/// Conversion revision and layout of materialized buffers (QUERY-9 cache identity).
pub const MAT_REVISION: &str = "rote06-mat-v1:aligned64-block16-u32-native-le;exports-utf8-rank";

impl Variant {
    pub fn name(self) -> &'static str {
        match self {
            Variant::Decode => "decode",
            Variant::Scalar => "scalar",
            Variant::Autovec => "autovec",
            Variant::Neon => "neon",
            Variant::MatNeon => "mat-neon",
        }
    }
    pub fn parse(s: &str) -> Option<Variant> {
        ALL_VARIANTS.iter().copied().find(|v| v.name() == s)
    }
    pub fn kernel(self) -> Kernel {
        match self {
            Variant::Decode | Variant::Scalar => Kernel::Scalar,
            Variant::Autovec => Kernel::Autovec,
            Variant::Neon | Variant::MatNeon => Kernel::Neon,
        }
    }
    /// None when available; otherwise why it cannot run on this host.
    pub fn unavailable(self) -> Option<&'static str> {
        match self {
            Variant::Neon | Variant::MatNeon if !kernels::neon_available() => {
                Some("NEON kernels are compiled only for little-endian aarch64 with NEON")
            }
            _ => None,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Root {
    RefLeaf,
    ExportLeaf,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Op {
    References,
    Prefix,
}

impl Op {
    pub fn parse(s: &str) -> Option<Op> {
        match s {
            "references" => Some(Op::References),
            "prefix" => Some(Op::Prefix),
            _ => None,
        }
    }
    pub fn root(self) -> Root {
        match self {
            Op::References => Root::RefLeaf,
            Op::Prefix => Root::ExportLeaf,
        }
    }
}

pub enum View<'a> {
    Ref(RefLeaf<'a>),
    Exp(ExportLeaf<'a>),
}

impl<'a> View<'a> {
    pub fn rows(&self) -> usize {
        match self {
            View::Ref(v) => v.rows(),
            View::Exp(v) => v.rows(),
        }
    }
}

pub fn validate(root: Root, bytes: &[u8], k: Kernel) -> Result<View<'_>, Reject> {
    Ok(match root {
        Root::RefLeaf => View::Ref(wire::validate_ref_leaf(bytes, k)?),
        Root::ExportLeaf => View::Exp(wire::validate_export_leaf(bytes, k)?),
    })
}

// ------------------------------------------------------------------ materialized buffers

pub struct MatRef {
    pub file: Aligned,
    pub line: Aligned,
    pub col: Aligned,
    pub len: Aligned,
    pub target: Aligned,
}

pub struct MatExp {
    /// Name column remapped to the rank of its entry in UTF-8 order, so a
    /// prefix selects one contiguous rank range.
    pub name_rank: Aligned,
    /// Dictionary ids sorted by UTF-8 content (rank -> id).
    pub by_rank: Vec<u32>,
    pub path: Aligned,
    pub kind: Aligned,
}

pub enum Mat {
    Ref(MatRef),
    Exp(MatExp),
}

impl Mat {
    pub fn bytes(&self) -> usize {
        match self {
            Mat::Ref(m) => m.file.bytes() + m.line.bytes() + m.col.bytes() + m.len.bytes()
                + m.target.bytes(),
            Mat::Exp(m) => m.name_rank.bytes() + m.by_rank.len() * 4 + m.path.bytes()
                + m.kind.bytes(),
        }
    }
}

pub fn materialize(v: &View) -> Mat {
    match v {
        View::Ref(r) => Mat::Ref(MatRef {
            file: Aligned::from_col(r.file),
            line: Aligned::from_col(r.line),
            col: Aligned::from_col(r.col),
            len: Aligned::from_col(r.len),
            target: Aligned::from_col(r.target),
        }),
        View::Exp(e) => {
            let n = e.dict.count();
            let mut by_rank: Vec<u32> = (0..n as u32).collect();
            by_rank.sort_unstable_by(|a, b| {
                e.dict.get(*a as usize).as_bytes().cmp(e.dict.get(*b as usize).as_bytes())
            });
            let mut rank = vec![0u32; n];
            for (r, id) in by_rank.iter().enumerate() {
                rank[*id as usize] = r as u32;
            }
            Mat::Exp(MatExp {
                name_rank: Aligned::from_col_mapped(e.name, &rank),
                by_rank,
                path: Aligned::from_col(e.path),
                kind: Aligned::from_col(e.kind),
            })
        }
    }
}

// ------------------------------------------------------------------ decode-then-project

pub enum Decoded {
    Ref(Vec<(String, u32, u32, u32, String)>),
    Exp(Vec<(String, String, String)>),
}

pub fn decode(v: &View) -> Decoded {
    match v {
        View::Ref(r) => Decoded::Ref(
            (0..r.rows())
                .map(|i| {
                    (r.dict.get(r.file.get(i) as usize).to_owned(), r.line.get(i), r.col.get(i),
                     r.len.get(i), r.dict.get(r.target.get(i) as usize).to_owned())
                })
                .collect(),
        ),
        View::Exp(e) => Decoded::Exp(
            (0..e.rows())
                .map(|i| {
                    (e.dict.get(e.name.get(i) as usize).to_owned(),
                     e.dict.get(e.path.get(i) as usize).to_owned(),
                     e.dict.get(e.kind.get(i) as usize).to_owned())
                })
                .collect(),
        ),
    }
}

// ------------------------------------------------------------------ predicates

#[derive(Default, Clone, Copy)]
pub struct PredStats {
    pub rows_scanned: u64,
    pub dict_entries_tested: u64,
    pub leaves_skipped: u64,
    pub fallbacks: u64,
}

/// A selection bound to the exact leaf (its ObjectId) it was computed on
/// (QUERY-5). Applying it to any other leaf is refused.
#[allow(dead_code)] // rows are carried, only the binding is checked here
pub struct Selection {
    pub leaf: [u8; 32],
    pub rows: Vec<u32>,
}

#[derive(Debug, PartialEq, Eq)]
pub struct SelectionMismatch;

pub fn check_selection(sel: &Selection, leaf: &[u8; 32]) -> Result<(), SelectionMismatch> {
    if &sel.leaf == leaf { Ok(()) } else { Err(SelectionMismatch) }
}

fn prefix_bits(dict: &wire::Dict, p: &str, st: &mut PredStats) -> (Vec<u64>, Vec<u32>) {
    let n = dict.count();
    let mut bits = vec![0u64; n.div_ceil(64)];
    let mut ids = Vec::new();
    for i in 0..n {
        if dict.get(i).as_bytes().starts_with(p.as_bytes()) {
            bits[i >> 6] |= 1 << (i & 63);
            ids.push(i as u32);
        }
    }
    st.dict_entries_tested += n as u64;
    (bits, ids)
}

/// Rows of one leaf selected by the operation, ascending.
pub fn predicate(op: Op, q: &str, v: &View, mat: Option<&Mat>, dec: Option<&Decoded>,
                 var: Variant, st: &mut PredStats) -> Vec<u32> {
    let mut out = Vec::new();
    match (op, v) {
        (Op::References, View::Ref(r)) => {
            if let Some(Decoded::Ref(rows)) = dec {
                st.rows_scanned += rows.len() as u64;
                for (i, row) in rows.iter().enumerate() {
                    if row.4 == q {
                        out.push(i as u32);
                    }
                }
                return out;
            }
            let Some(id) = r.dict.find(q) else {
                st.leaves_skipped += 1;
                return out;
            };
            st.rows_scanned += r.rows() as u64;
            match (var, mat) {
                (Variant::MatNeon, Some(Mat::Ref(m))) => kernels::aligned_eq_positions(&m.target, id, &mut out),
                (Variant::MatNeon, _) => panic!("mat-neon without buffers"),
                _ => kernels::eq_positions(r.target, id, var.kernel(), &mut out),
            }
        }
        (Op::Prefix, View::Exp(e)) => {
            if let Some(Decoded::Exp(rows)) = dec {
                st.rows_scanned += rows.len() as u64;
                for (i, row) in rows.iter().enumerate() {
                    if row.0.as_bytes().starts_with(q.as_bytes()) {
                        out.push(i as u32);
                    }
                }
                return out;
            }
            if let (Variant::MatNeon, Some(Mat::Exp(m))) = (var, mat) {
                let key = |id: &u32| e.dict.get(*id as usize).as_bytes();
                let lo = m.by_rank.partition_point(|id| key(id) < q.as_bytes());
                let hi = lo + m.by_rank[lo..].partition_point(|id| key(id).starts_with(q.as_bytes()));
                st.dict_entries_tested += ((m.by_rank.len() + 1).ilog2() * 2) as u64;
                if lo == hi {
                    st.leaves_skipped += 1;
                    return out;
                }
                st.rows_scanned += e.rows() as u64;
                kernels::aligned_range_positions(&m.name_rank, lo as u32, hi as u32, &mut out);
                return out;
            }
            assert!(var != Variant::MatNeon, "mat-neon without buffers");
            let (bits, ids) = prefix_bits(&e.dict, q, st);
            if ids.is_empty() {
                st.leaves_skipped += 1;
                return out;
            }
            st.rows_scanned += e.rows() as u64;
            match var {
                Variant::Autovec | Variant::Neon if ids.len() <= 4 => {
                    kernels::multi_eq_positions(e.name, &ids, var.kernel(), &mut out)
                }
                Variant::Autovec | Variant::Neon => {
                    st.fallbacks += 1;
                    kernels::in_set_positions(e.name, &bits, &mut out)
                }
                _ => kernels::in_set_positions(e.name, &bits, &mut out),
            }
        }
        _ => panic!("operation does not match leaf root"),
    }
    out
}

// ------------------------------------------------------------------ retrieval

#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord)]
pub enum Hit<'a> {
    Ref(&'a str, &'a str, u32, u32, u32),
    Exp(&'a str, &'a str, &'a str),
}

pub fn retrieve<'a>(krate: &'a str, v: &View<'a>, mat: Option<&Mat>, dec: Option<&'a Decoded>,
                    rows: &[u32], out: &mut Vec<Hit<'a>>) {
    match (v, dec, mat) {
        (_, Some(Decoded::Ref(d)), _) => {
            for &i in rows {
                let r = &d[i as usize];
                out.push(Hit::Ref(krate, &r.0, r.1, r.2, r.3));
            }
        }
        (_, Some(Decoded::Exp(d)), _) => {
            for &i in rows {
                let r = &d[i as usize];
                out.push(Hit::Exp(krate, &r.1, &r.2));
            }
        }
        (View::Ref(r), None, Some(Mat::Ref(m))) => {
            for &i in rows {
                let i = i as usize;
                out.push(Hit::Ref(krate, r.dict.get(m.file.get(i) as usize), m.line.get(i),
                                  m.col.get(i), m.len.get(i)));
            }
        }
        (View::Exp(e), None, Some(Mat::Exp(m))) => {
            for &i in rows {
                let i = i as usize;
                out.push(Hit::Exp(krate, e.dict.get(m.path.get(i) as usize),
                                  e.dict.get(m.kind.get(i) as usize)));
            }
        }
        (View::Ref(r), None, None) => {
            for &i in rows {
                let i = i as usize;
                out.push(Hit::Ref(krate, r.dict.get(r.file.get(i) as usize), r.line.get(i),
                                  r.col.get(i), r.len.get(i)));
            }
        }
        (View::Exp(e), None, None) => {
            for &i in rows {
                let i = i as usize;
                out.push(Hit::Exp(krate, e.dict.get(e.path.get(i) as usize),
                                  e.dict.get(e.kind.get(i) as usize)));
            }
        }
        _ => panic!("materialized buffers do not match leaf root"),
    }
}

pub fn sort_hits(h: &mut [Hit]) {
    h.sort_unstable();
}

/// Digest shared with the Python oracle: fields joined by 0x1f, records by 0x1e.
pub fn digest(hits: &[Hit]) -> String {
    use sha2::{Digest, Sha256};
    let mut h = Sha256::new();
    for (n, hit) in hits.iter().enumerate() {
        if n > 0 {
            h.update([0x1e]);
        }
        let text = match hit {
            Hit::Ref(c, f, l, co, ln) => format!("{c}\x1f{f}\x1f{l}\x1f{co}\x1f{ln}"),
            Hit::Exp(c, p, k) => format!("{c}\x1f{p}\x1f{k}"),
        };
        h.update(text.as_bytes());
    }
    hex(&h.finalize())
}

pub fn hex(b: &[u8]) -> String {
    b.iter().map(|x| format!("{x:02x}")).collect()
}

pub fn sha256(b: &[u8]) -> [u8; 32] {
    use sha2::{Digest, Sha256};
    Sha256::digest(b).into()
}
