//! Column kernels. Every kernel has the same contract as the scalar one:
//! positions are ascending row indexes in [0, len), loads never leave the
//! input slice (QUERY-3), and aligned buffers' padding lanes never produce a
//! position (they are masked by the row count).
//!
//! * Scalar: one element at a time, plain loops with early exit or a branch per
//!   element (not shaped for the auto-vectorizer).
//! * Autovec: portable fixed 16-element chunks of branch-free code that the
//!   compiler may vectorize; no intrinsics.
//! * Neon: hand-written AArch64 NEON on canonical (unaligned) bytes, 16 lanes
//!   per step and a scalar tail.
//! * Aligned: NEON over 64-byte-aligned, 16-lane-padded native u32 buffers.

use crate::wire::Col;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Kernel {
    Scalar,
    Autovec,
    Neon,
}

pub fn neon_available() -> bool {
    #[cfg(all(target_arch = "aarch64", target_endian = "little"))]
    {
        std::arch::is_aarch64_feature_detected!("neon")
    }
    #[cfg(not(all(target_arch = "aarch64", target_endian = "little")))]
    {
        false
    }
}

// ------------------------------------------------------------------ validation

/// Every element < bound (bound <= 2^20, so u64 avoids overflow at 2^32).
pub fn all_below(c: Col, bound: u64, k: Kernel) -> bool {
    match k {
        Kernel::Scalar => {
            for i in 0..c.len() {
                if c.get(i) as u64 >= bound {
                    return false;
                }
            }
            true
        }
        Kernel::Autovec => {
            let mut chunks = c.bytes.chunks_exact(64);
            let mut m = 0u32;
            for ch in &mut chunks {
                let mut lm = 0u32;
                for j in 0..16 {
                    let v = u32::from_le_bytes([ch[4 * j], ch[4 * j + 1], ch[4 * j + 2],
                                                ch[4 * j + 3]]);
                    lm = lm.max(v);
                }
                m = m.max(lm);
            }
            for t in chunks.remainder().chunks_exact(4) {
                m = m.max(u32::from_le_bytes([t[0], t[1], t[2], t[3]]));
            }
            c.len() == 0 || (m as u64) < bound
        }
        Kernel::Neon => {
            #[cfg(all(target_arch = "aarch64", target_endian = "little"))]
            {
                let m = unsafe { neon::max(c.bytes) };
                c.len() == 0 || (m as u64) < bound
            }
            #[cfg(not(all(target_arch = "aarch64", target_endian = "little")))]
            unreachable!("neon kernel not compiled")
        }
    }
}

// ------------------------------------------------------------------ predicates

/// Rows whose value equals `id`.
pub fn eq_positions(c: Col, id: u32, k: Kernel, out: &mut Vec<u32>) {
    match k {
        Kernel::Scalar => {
            for i in 0..c.len() {
                if c.get(i) == id {
                    out.push(i as u32);
                }
            }
        }
        Kernel::Autovec => {
            let mut chunks = c.bytes.chunks_exact(64);
            let mut base = 0u32;
            for ch in &mut chunks {
                let mut any = 0u32;
                let mut lanes = [0u32; 16];
                for j in 0..16 {
                    lanes[j] = u32::from_le_bytes([ch[4 * j], ch[4 * j + 1], ch[4 * j + 2],
                                                   ch[4 * j + 3]]);
                    any |= (lanes[j] == id) as u32;
                }
                if any != 0 {
                    for (j, v) in lanes.iter().enumerate() {
                        if *v == id {
                            out.push(base + j as u32);
                        }
                    }
                }
                base += 16;
            }
            for (j, t) in chunks.remainder().chunks_exact(4).enumerate() {
                if u32::from_le_bytes([t[0], t[1], t[2], t[3]]) == id {
                    out.push(base + j as u32);
                }
            }
        }
        Kernel::Neon => {
            #[cfg(all(target_arch = "aarch64", target_endian = "little"))]
            unsafe {
                neon::eq(c.bytes, id, out)
            }
            #[cfg(not(all(target_arch = "aarch64", target_endian = "little")))]
            unreachable!("neon kernel not compiled")
        }
    }
}

/// Rows whose value is one of `ids` (1..=4 ids).
pub fn multi_eq_positions(c: Col, ids: &[u32], k: Kernel, out: &mut Vec<u32>) {
    debug_assert!(!ids.is_empty() && ids.len() <= 4);
    let mut four = [ids[0]; 4];
    four[..ids.len()].copy_from_slice(ids);
    match k {
        Kernel::Scalar => {
            for i in 0..c.len() {
                let v = c.get(i);
                if ids.contains(&v) {
                    out.push(i as u32);
                }
            }
        }
        Kernel::Autovec => {
            let mut chunks = c.bytes.chunks_exact(64);
            let mut base = 0u32;
            for ch in &mut chunks {
                let mut any = 0u32;
                let mut lanes = [0u32; 16];
                for j in 0..16 {
                    let v = u32::from_le_bytes([ch[4 * j], ch[4 * j + 1], ch[4 * j + 2],
                                                ch[4 * j + 3]]);
                    lanes[j] = v;
                    any |= ((v == four[0]) | (v == four[1]) | (v == four[2]) | (v == four[3]))
                        as u32;
                }
                if any != 0 {
                    for (j, v) in lanes.iter().enumerate() {
                        if four.contains(v) {
                            out.push(base + j as u32);
                        }
                    }
                }
                base += 16;
            }
            for (j, t) in chunks.remainder().chunks_exact(4).enumerate() {
                if four.contains(&u32::from_le_bytes([t[0], t[1], t[2], t[3]])) {
                    out.push(base + j as u32);
                }
            }
        }
        Kernel::Neon => {
            #[cfg(all(target_arch = "aarch64", target_endian = "little"))]
            unsafe {
                neon::multi_eq(c.bytes, four, out)
            }
            #[cfg(not(all(target_arch = "aarch64", target_endian = "little")))]
            unreachable!("neon kernel not compiled")
        }
    }
}

/// Rows whose value has its bit set in `bits` (a dictionary predicate mask).
/// Values are validated < dictionary size, so the lookup is in bounds.
pub fn in_set_positions(c: Col, bits: &[u64], out: &mut Vec<u32>) {
    for i in 0..c.len() {
        let v = c.get(i) as usize;
        if bits[v >> 6] & (1 << (v & 63)) != 0 {
            out.push(i as u32);
        }
    }
}

// ------------------------------------------------------------------ aligned buffers

#[repr(C, align(64))]
#[derive(Clone, Copy)]
pub struct Block(pub [u32; 16]);

/// A native-endian u32 column in 64-byte-aligned, 16-lane blocks. Lanes past
/// `len` are zero and are never reported (kernels mask by `len`).
pub struct Aligned {
    pub blocks: Vec<Block>,
    pub len: usize,
}

impl Aligned {
    pub fn from_col(c: Col) -> Aligned {
        let n = c.len();
        let mut blocks = vec![Block([0; 16]); n.div_ceil(16)];
        for (b, ch) in blocks.iter_mut().zip(c.bytes.chunks(64)) {
            for (j, t) in ch.chunks_exact(4).enumerate() {
                b.0[j] = u32::from_le_bytes([t[0], t[1], t[2], t[3]]);
            }
        }
        Aligned { blocks, len: n }
    }

    /// Remap through a table (dictionary id -> rank) while materializing.
    pub fn from_col_mapped(c: Col, map: &[u32]) -> Aligned {
        let n = c.len();
        let mut blocks = vec![Block([0; 16]); n.div_ceil(16)];
        for (b, ch) in blocks.iter_mut().zip(c.bytes.chunks(64)) {
            for (j, t) in ch.chunks_exact(4).enumerate() {
                b.0[j] = map[u32::from_le_bytes([t[0], t[1], t[2], t[3]]) as usize];
            }
        }
        Aligned { blocks, len: n }
    }

    #[inline]
    pub fn get(&self, i: usize) -> u32 {
        self.blocks[i >> 4].0[i & 15]
    }

    pub fn bytes(&self) -> usize {
        self.blocks.len() * 64
    }
}

pub fn aligned_eq_positions(a: &Aligned, id: u32, out: &mut Vec<u32>) {
    // hi wraps to 0 for id == u32::MAX; the width is still 1.
    aligned_range_positions(a, id, id.wrapping_add(1), out)
}

/// Rows with lo <= v < hi in wrapping arithmetic: one unsigned compare per
/// lane, (v - lo) < (hi - lo).
pub fn aligned_range_positions(a: &Aligned, lo: u32, hi: u32, out: &mut Vec<u32>) {
    #[cfg(all(target_arch = "aarch64", target_endian = "little"))]
    {
        if neon_available() {
            unsafe { neon::aligned_range(a, lo, hi.wrapping_sub(lo), out) };
            return;
        }
    }
    let width = hi.wrapping_sub(lo);
    for i in 0..a.len {
        if a.get(i).wrapping_sub(lo) < width {
            out.push(i as u32);
        }
    }
}

// ------------------------------------------------------------------ NEON

#[cfg(all(target_arch = "aarch64", target_endian = "little"))]
mod neon {
    use super::Aligned;
    use core::arch::aarch64::*;

    /// 16 x u32 equality masks -> 64-bit word with one nibble per lane.
    #[inline(always)]
    unsafe fn nibbles(a: uint32x4_t, b: uint32x4_t, c: uint32x4_t, d: uint32x4_t) -> u64 {
        let ab = vcombine_u16(vmovn_u32(a), vmovn_u32(b));
        let cd = vcombine_u16(vmovn_u32(c), vmovn_u32(d));
        let m = vcombine_u8(vmovn_u16(ab), vmovn_u16(cd));
        vget_lane_u64(vreinterpret_u64_u8(vshrn_n_u16(vreinterpretq_u16_u8(m), 4)), 0)
    }

    #[inline(always)]
    fn emit(mut bits: u64, base: u32, out: &mut Vec<u32>) {
        while bits != 0 {
            let tz = bits.trailing_zeros();
            out.push(base + tz / 4);
            bits &= !(0xFu64 << tz);
        }
    }

    #[inline(always)]
    unsafe fn load(p: *const u8) -> uint32x4_t {
        // Byte loads: no alignment requirement (canonical columns are unaligned).
        vreinterpretq_u32_u8(vld1q_u8(p))
    }

    #[target_feature(enable = "neon")]
    pub unsafe fn max(bytes: &[u8]) -> u32 {
        let n = bytes.len() / 4;
        let p = bytes.as_ptr();
        let mut acc = vdupq_n_u32(0);
        let mut i = 0;
        while i + 16 <= n {
            let a = vmaxq_u32(load(p.add(4 * i)), load(p.add(4 * i + 16)));
            let b = vmaxq_u32(load(p.add(4 * i + 32)), load(p.add(4 * i + 48)));
            acc = vmaxq_u32(acc, vmaxq_u32(a, b));
            i += 16;
        }
        let mut m = vmaxvq_u32(acc);
        while i < n {
            let s = &bytes[4 * i..4 * i + 4];
            m = m.max(u32::from_le_bytes([s[0], s[1], s[2], s[3]]));
            i += 1;
        }
        m
    }

    #[target_feature(enable = "neon")]
    pub unsafe fn eq(bytes: &[u8], id: u32, out: &mut Vec<u32>) {
        let n = bytes.len() / 4;
        let p = bytes.as_ptr();
        let needle = vdupq_n_u32(id);
        let mut i = 0;
        while i + 16 <= n {
            let a = vceqq_u32(load(p.add(4 * i)), needle);
            let b = vceqq_u32(load(p.add(4 * i + 16)), needle);
            let c = vceqq_u32(load(p.add(4 * i + 32)), needle);
            let d = vceqq_u32(load(p.add(4 * i + 48)), needle);
            if vmaxvq_u32(vorrq_u32(vorrq_u32(a, b), vorrq_u32(c, d))) != 0 {
                emit(nibbles(a, b, c, d), i as u32, out);
            }
            i += 16;
        }
        while i < n {
            let s = &bytes[4 * i..4 * i + 4];
            if u32::from_le_bytes([s[0], s[1], s[2], s[3]]) == id {
                out.push(i as u32);
            }
            i += 1;
        }
    }

    #[target_feature(enable = "neon")]
    pub unsafe fn multi_eq(bytes: &[u8], ids: [u32; 4], out: &mut Vec<u32>) {
        let n = bytes.len() / 4;
        let p = bytes.as_ptr();
        let k = [vdupq_n_u32(ids[0]), vdupq_n_u32(ids[1]), vdupq_n_u32(ids[2]),
                 vdupq_n_u32(ids[3])];
        let any = |v: uint32x4_t| {
            vorrq_u32(vorrq_u32(vceqq_u32(v, k[0]), vceqq_u32(v, k[1])),
                      vorrq_u32(vceqq_u32(v, k[2]), vceqq_u32(v, k[3])))
        };
        let mut i = 0;
        while i + 16 <= n {
            let a = any(load(p.add(4 * i)));
            let b = any(load(p.add(4 * i + 16)));
            let c = any(load(p.add(4 * i + 32)));
            let d = any(load(p.add(4 * i + 48)));
            if vmaxvq_u32(vorrq_u32(vorrq_u32(a, b), vorrq_u32(c, d))) != 0 {
                emit(nibbles(a, b, c, d), i as u32, out);
            }
            i += 16;
        }
        while i < n {
            let s = &bytes[4 * i..4 * i + 4];
            if ids.contains(&u32::from_le_bytes([s[0], s[1], s[2], s[3]])) {
                out.push(i as u32);
            }
            i += 1;
        }
    }

    #[target_feature(enable = "neon")]
    pub unsafe fn aligned_range(a: &Aligned, lo: u32, width: u32, out: &mut Vec<u32>) {
        let vlo = vdupq_n_u32(lo);
        let vw = vdupq_n_u32(width);
        let full = a.len / 16;
        for (bi, blk) in a.blocks.iter().enumerate() {
            let p = blk.0.as_ptr();
            let t = |o: usize| vcltq_u32(vsubq_u32(vld1q_u32(p.add(o)), vlo), vw);
            let (x, y, z, w) = (t(0), t(4), t(8), t(12));
            if vmaxvq_u32(vorrq_u32(vorrq_u32(x, y), vorrq_u32(z, w))) != 0 {
                let mut bits = nibbles(x, y, z, w);
                if bi == full {
                    // Final partial block: padding lanes never match.
                    let keep = (a.len - full * 16) * 4;
                    bits &= (1u64 << keep) - 1;
                }
                emit(bits, (bi * 16) as u32, out);
            }
        }
    }
}
