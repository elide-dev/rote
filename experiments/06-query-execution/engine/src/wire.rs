//! Strict reader for the two leaf roots of schema/leaves-v1.json.
//!
//! Validation is single-pass and accepts exactly the canonical encodings
//! (ENC-13): exact object length (ENC-7), the canonical directory and minimal
//! boundary width for the present tags, every leaf column present, strictly
//! ascending distinct dictionary entries in encoded-byte order (ENC-6),
//! well-formed UTF-8 with NUL terminators (ENC-10), row-aligned columns
//! (ENC-18), every index inside the dictionary and every dictionary entry used
//! (ENC-11). Counts above the collection limit report `Limit`, never
//! `Malformed`, and are refused before any allocation sized by them.
//!
//! Only the index-domain check differs by kernel (scalar early-exit loop or a
//! NEON max reduction); `check` holds every kernel's verdict equal (QUERY-10).

use crate::kernels::{self, Kernel};

pub const MAX_COUNT: usize = 1 << 20;
pub const MAX_OBJECT: usize = 64 << 20;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Reject {
    Malformed(&'static str),
    Limit(&'static str),
}

impl Reject {
    pub fn class(&self) -> &'static str {
        match self {
            Reject::Malformed(_) => "malformed",
            Reject::Limit(_) => "limit",
        }
    }
    pub fn reason(&self) -> &'static str {
        match self {
            Reject::Malformed(r) | Reject::Limit(r) => r,
        }
    }
}

type R<T> = Result<T, Reject>;

#[inline]
fn rd32(b: &[u8], at: usize) -> R<u32> {
    match b.get(at..at.checked_add(4).ok_or(Reject::Malformed("offset overflow"))?) {
        Some(s) => Ok(u32::from_le_bytes([s[0], s[1], s[2], s[3]])),
        None => Err(Reject::Malformed("truncated integer")),
    }
}

/// Split an indexed message into field regions. `required` is the exact tag
/// mask of the leaf root (tags 1..=8): unknown and missing tags are rejected.
pub fn parse_message(b: &[u8], required: u8) -> R<[&[u8]; 8]> {
    if b.len() > MAX_OBJECT {
        return Err(Reject::Limit("object size"));
    }
    let len = rd32(b, 0)? as usize;
    if len != b.len() - 4 {
        return Err(Reject::Malformed("length prefix"));
    }
    let c = &b[4..];
    let Some(&trailer) = c.last() else {
        return Err(Reject::Malformed("empty message"));
    };
    let (kind, code) = (trailer >> 2, trailer & 3);
    if code == 3 {
        return Err(Reject::Malformed("boundary width code"));
    }
    // Tags <= 8: the canonical directory is the one-byte bitmask (kind 4) when
    // any field is present and none (kind 0) when no field is.
    let (mask, dir_len) = match kind {
        0 => (0u8, 0usize),
        4 if c.len() >= 2 => (c[c.len() - 2], 1usize),
        4 => return Err(Reject::Malformed("truncated directory")),
        _ => return Err(Reject::Malformed("noncanonical directory form")),
    };
    if kind == 4 && mask == 0 {
        return Err(Reject::Malformed("noncanonical empty directory"));
    }
    if mask & !required != 0 {
        return Err(Reject::Malformed("unknown field tag"));
    }
    if mask != required {
        return Err(Reject::Malformed("missing required column"));
    }
    let n = mask.count_ones() as usize;
    let width = [1usize, 2, 4][code as usize];
    let bnd_len = n.saturating_sub(1) * width;
    let body = c.len() - 1 - dir_len;
    if body < bnd_len {
        return Err(Reject::Malformed("truncated boundaries"));
    }
    let payload = &c[..body - bnd_len];
    let bnd = &c[body - bnd_len..body];
    let canon = if payload.len() <= 0xFF { 0 } else if payload.len() <= 0xFFFF { 1 } else { 2 };
    if code != canon {
        return Err(Reject::Malformed("non-minimal boundary width"));
    }
    let mut starts = [0usize; 9];
    for i in 1..n {
        let at = (i - 1) * width;
        starts[i] = match width {
            1 => bnd[at] as usize,
            2 => u16::from_le_bytes([bnd[at], bnd[at + 1]]) as usize,
            _ => u32::from_le_bytes([bnd[at], bnd[at + 1], bnd[at + 2], bnd[at + 3]]) as usize,
        };
        if starts[i] < starts[i - 1] || starts[i] > payload.len() {
            return Err(Reject::Malformed("boundary out of order or range"));
        }
    }
    starts[n] = payload.len();
    let mut out: [&[u8]; 8] = [&[]; 8];
    let mut k = 0;
    for tag in 1..=8u8 {
        if mask & (1 << (tag - 1)) != 0 {
            out[(tag - 1) as usize] = &payload[starts[k]..starts[k + 1]];
            k += 1;
        }
    }
    Ok(out)
}

/// A validated leaf-local dictionary. Entry i's UTF-8 content is
/// `region[start[i] .. start[i] + len[i]]`; its encoded form (length prefix,
/// content, NUL) is `region[start[i]-4 .. start[i]+len[i]+1]`.
pub struct Dict<'a> {
    pub region: &'a [u8],
    pub start: Vec<u32>,
    pub len: Vec<u32>,
}

impl<'a> Dict<'a> {
    pub fn count(&self) -> usize {
        self.start.len()
    }

    #[inline]
    pub fn get(&self, i: usize) -> &'a str {
        let s = self.start[i] as usize;
        let bytes = &self.region[s..s + self.len[i] as usize];
        // SAFETY: validated as UTF-8 by parse_dict.
        unsafe { std::str::from_utf8_unchecked(bytes) }
    }

    #[inline]
    fn encoded(&self, i: usize) -> &'a [u8] {
        let s = self.start[i] as usize;
        &self.region[s - 4..s + self.len[i] as usize + 1]
    }

    /// Exact value lookup by binary search in canonical (encoded-byte) order.
    pub fn find(&self, value: &str) -> Option<u32> {
        let v = value.as_bytes();
        let mut key = Vec::with_capacity(v.len() + 5);
        key.extend_from_slice(&(v.len() as u32).to_le_bytes());
        key.extend_from_slice(v);
        key.push(0);
        let (mut lo, mut hi) = (0usize, self.count());
        while lo < hi {
            let mid = (lo + hi) / 2;
            match self.encoded(mid).cmp(&key[..]) {
                std::cmp::Ordering::Less => lo = mid + 1,
                std::cmp::Ordering::Greater => hi = mid,
                std::cmp::Ordering::Equal => return Some(mid as u32),
            }
        }
        None
    }
}

pub fn parse_dict(r: &[u8]) -> R<Dict<'_>> {
    let count = rd32(r, 0)? as usize;
    if count > MAX_COUNT {
        return Err(Reject::Limit("dictionary count"));
    }
    // Each entry needs at least 5 bytes: refuse before sizing allocations.
    if count.checked_mul(5).map_or(true, |m| m > r.len() - 4) {
        return Err(Reject::Malformed("dictionary count exceeds bytes"));
    }
    let mut start = Vec::with_capacity(count);
    let mut len = Vec::with_capacity(count);
    let mut at = 4usize;
    let mut prev: Option<&[u8]> = None;
    for _ in 0..count {
        let l = rd32(r, at)? as usize;
        let content = at + 4;
        let end = content
            .checked_add(l)
            .and_then(|e| e.checked_add(1))
            .ok_or(Reject::Malformed("string length overflow"))?;
        if end > r.len() {
            return Err(Reject::Malformed("string overruns dictionary"));
        }
        if r[end - 1] != 0 {
            return Err(Reject::Malformed("string terminator"));
        }
        if std::str::from_utf8(&r[content..end - 1]).is_err() {
            return Err(Reject::Malformed("string UTF-8"));
        }
        let enc = &r[at..end];
        if let Some(p) = prev {
            if p >= enc {
                return Err(Reject::Malformed("dictionary order or duplicate"));
            }
        }
        prev = Some(enc);
        start.push(content as u32);
        len.push(l as u32);
        at = end;
    }
    if at != r.len() {
        return Err(Reject::Malformed("dictionary trailing bytes"));
    }
    Ok(Dict { region: r, start, len })
}

/// A fixed-width little-endian uint32 column view over canonical bytes.
/// It may start at any address; it never reads outside `bytes`.
#[derive(Clone, Copy)]
pub struct Col<'a> {
    pub bytes: &'a [u8],
}

impl<'a> Col<'a> {
    #[inline]
    pub fn len(&self) -> usize {
        self.bytes.len() / 4
    }
    #[inline]
    pub fn get(&self, i: usize) -> u32 {
        let s = &self.bytes[4 * i..4 * i + 4];
        u32::from_le_bytes([s[0], s[1], s[2], s[3]])
    }
}

pub fn parse_col(r: &[u8]) -> R<Col<'_>> {
    let count = rd32(r, 0)? as usize;
    if count > MAX_COUNT {
        return Err(Reject::Limit("column count"));
    }
    if r.len() - 4 != count * 4 {
        return Err(Reject::Malformed("column length"));
    }
    Ok(Col { bytes: &r[4..] })
}

fn check_indexes(dict: &Dict, cols: &[Col], kernel: Kernel) -> R<()> {
    let n = dict.count();
    for c in cols {
        if !kernels::all_below(*c, n as u64, kernel) {
            return Err(Reject::Malformed("dictionary index out of range"));
        }
    }
    // ENC-11: every entry referenced by some index column.
    let mut used = vec![0u64; n.div_ceil(64)];
    for c in cols {
        for i in 0..c.len() {
            let v = c.get(i) as usize;
            used[v >> 6] |= 1 << (v & 63);
        }
    }
    let full = used.iter().map(|w| w.count_ones() as usize).sum::<usize>();
    if full != n {
        return Err(Reject::Malformed("unused dictionary entry"));
    }
    Ok(())
}

pub struct RefLeaf<'a> {
    pub dict: Dict<'a>,
    pub file: Col<'a>,
    pub line: Col<'a>,
    pub col: Col<'a>,
    pub len: Col<'a>,
    pub target: Col<'a>,
}

impl<'a> RefLeaf<'a> {
    pub fn rows(&self) -> usize {
        self.target.len()
    }
}

pub fn validate_ref_leaf(b: &[u8], kernel: Kernel) -> R<RefLeaf<'_>> {
    let f = parse_message(b, 0b11_1111)?;
    let dict = parse_dict(f[0])?;
    let cols = [parse_col(f[1])?, parse_col(f[2])?, parse_col(f[3])?, parse_col(f[4])?,
                parse_col(f[5])?];
    let rows = cols[0].len();
    if cols.iter().any(|c| c.len() != rows) {
        return Err(Reject::Malformed("columns not row-aligned"));
    }
    check_indexes(&dict, &[cols[0], cols[4]], kernel)?;
    Ok(RefLeaf { dict, file: cols[0], line: cols[1], col: cols[2], len: cols[3], target: cols[4] })
}

pub struct ExportLeaf<'a> {
    pub dict: Dict<'a>,
    pub name: Col<'a>,
    pub path: Col<'a>,
    pub kind: Col<'a>,
}

impl<'a> ExportLeaf<'a> {
    pub fn rows(&self) -> usize {
        self.name.len()
    }
}

pub fn validate_export_leaf(b: &[u8], kernel: Kernel) -> R<ExportLeaf<'_>> {
    let f = parse_message(b, 0b1111)?;
    let dict = parse_dict(f[0])?;
    let cols = [parse_col(f[1])?, parse_col(f[2])?, parse_col(f[3])?];
    let rows = cols[0].len();
    if cols.iter().any(|c| c.len() != rows) {
        return Err(Reject::Malformed("columns not row-aligned"));
    }
    check_indexes(&dict, &cols, kernel)?;
    Ok(ExportLeaf { dict, name: cols[0], path: cols[1], kind: cols[2] })
}
