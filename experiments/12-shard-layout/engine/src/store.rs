//! Stores on disk, the server side (page addressing, proofs) and hashing.
//!
//! Nothing here is inside a timing boundary except `read_at` (the disk read of
//! one page or object) and the client-side `verify_page` / `hash`.

use serde_json::Value;
use std::collections::HashMap;
use std::fs::File;
use std::os::unix::fs::FileExt;
use std::path::Path;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Backend {
    Sha256,
    Blake3,
}

impl Backend {
    pub fn parse(s: &str) -> Backend {
        match s {
            "sha256" => Backend::Sha256,
            "blake3" => Backend::Blake3,
            _ => panic!("unknown hash backend {s}"),
        }
    }
}

pub fn hash(b: Backend, parts: &[&[u8]]) -> [u8; 32] {
    match b {
        Backend::Sha256 => {
            use sha2::Digest;
            let mut h = sha2::Sha256::new();
            for p in parts {
                h.update(p);
            }
            h.finalize().into()
        }
        Backend::Blake3 => {
            let mut h = blake3::Hasher::new();
            for p in parts {
                h.update(p);
            }
            *h.finalize().as_bytes()
        }
    }
}

pub fn sha2_backend() -> &'static str {
    if cfg!(feature = "soft-sha") {
        "sha256-soft (sha2 0.10.9 force-soft)"
    } else {
        "sha256-hw (sha2 0.10.9 asm: ARMv8 SHA2 instructions when detected)"
    }
}

pub fn hex32(s: &str) -> [u8; 32] {
    let mut out = [0u8; 32];
    assert_eq!(s.len(), 64, "bad digest {s}");
    for i in 0..32 {
        out[i] = u8::from_str_radix(&s[2 * i..2 * i + 2], 16).expect("hex");
    }
    out
}

pub fn open_nocache(path: &Path) -> File {
    let f = File::open(path).unwrap_or_else(|e| panic!("{}: {e}", path.display()));
    #[cfg(target_os = "macos")]
    unsafe {
        // Bypass the unified buffer cache for these reads where the OS allows it.
        use std::os::unix::io::AsRawFd;
        libc::fcntl(f.as_raw_fd(), libc::F_NOCACHE, 1);
    }
    f
}

pub fn read_at(f: &File, off: u64, len: usize) -> Vec<u8> {
    let mut buf = vec![0u8; len];
    f.read_exact_at(&mut buf, off).expect("read");
    buf
}

// ------------------------------------------------------------------ Merkle

pub fn leaf_hash(b: Backend, page: &[u8]) -> [u8; 32] {
    hash(b, &[&[0u8], page])
}

pub fn levels(b: Backend, leaves: Vec<[u8; 32]>) -> Vec<Vec<[u8; 32]>> {
    let mut lv = vec![leaves];
    while lv.last().unwrap().len() > 1 {
        let cur = lv.last().unwrap();
        let mut nxt = Vec::with_capacity((cur.len() + 1) / 2);
        let mut i = 0;
        while i < cur.len() {
            if i + 1 < cur.len() {
                nxt.push(hash(b, &[&[1u8], &cur[i], &cur[i + 1]]));
            } else {
                nxt.push(cur[i]);
            }
            i += 2;
        }
        lv.push(nxt);
    }
    lv
}

pub fn proof(lv: &[Vec<[u8; 32]>], mut i: usize) -> Vec<[u8; 32]> {
    let mut out = Vec::new();
    for l in &lv[..lv.len() - 1] {
        let sib = i ^ 1;
        if sib < l.len() {
            out.push(l[sib]);
        }
        i /= 2;
    }
    out
}

/// Client-side verification of one page against the release's Merkle root.
pub fn verify_page(b: Backend, page: &[u8], mut i: usize, n: usize, path: &[[u8; 32]],
                   root: &[u8; 32]) -> bool {
    if i >= n {
        return false;
    }
    let mut node = leaf_hash(b, page);
    let mut width = n;
    let mut k = 0;
    while width > 1 {
        if i % 2 == 1 {
            if k >= path.len() {
                return false;
            }
            node = hash(b, &[&[1u8], &path[k], &node]);
            k += 1;
        } else if i + 1 < width {
            if k >= path.len() {
                return false;
            }
            node = hash(b, &[&[1u8], &node, &path[k]]);
            k += 1;
        }
        i /= 2;
        width = (width + 1) / 2;
    }
    k == path.len() && &node == root
}

// ------------------------------------------------------------------ paged store

pub struct Shard {
    pub manifest: (u64, usize),
    pub pages: Vec<(u64, usize)>,
    pub root_sha256: [u8; 32],
}

/// Server-side state for one shard and backend: tree levels (to serve proofs)
/// and the trusted roots. Computed outside every timing boundary.
pub struct ServerTree {
    pub levels: Vec<Vec<[u8; 32]>>,
    pub release_root: [u8; 32],
}

pub struct Paged {
    pub file: File,
    pub shards: HashMap<String, Shard>,
    pub objects: HashMap<String, String>,
    pub dict: Option<Vec<u8>>,
    pub trees: HashMap<(String, u8), ServerTree>,
}

impl Paged {
    pub fn open(dir: &Path, dict_path: Option<&Path>) -> Paged {
        let idx: Value = serde_json::from_slice(&std::fs::read(dir.join("index.json")).expect("index"))
            .expect("index json");
        let mut shards = HashMap::new();
        for (k, s) in idx["shards"].as_object().unwrap() {
            let m = s["manifest"].as_array().unwrap();
            let pages = s["pages"].as_array().unwrap().iter()
                .map(|p| (p[0].as_u64().unwrap(), p[1].as_u64().unwrap() as usize)).collect();
            shards.insert(k.clone(), Shard {
                manifest: (m[0].as_u64().unwrap(), m[1].as_u64().unwrap() as usize),
                pages,
                root_sha256: hex32(s["root"].as_str().unwrap()),
            });
        }
        let objects = idx["objects"].as_object().unwrap().iter()
            .map(|(k, v)| (k.clone(), v.as_str().unwrap().to_string())).collect();
        let dict = match (idx["dictionary"].as_str(), dict_path) {
            (Some(_), Some(p)) => Some(std::fs::read(p).expect("dictionary")),
            (Some(_), None) => panic!("store needs its dictionary"),
            _ => None,
        };
        Paged { file: open_nocache(&dir.join("pages.bin")), shards, objects, dict,
                trees: HashMap::new() }
    }

    /// Server: tree for (shard, backend), built once. For SHA-256 the release
    /// root must equal the one the Python builder recorded (cross-check of two
    /// independent Merkle implementations).
    pub fn prepare(&mut self, shard: &str, b: Backend) {
        let key = (shard.to_string(), b as u8);
        if self.trees.contains_key(&key) {
            return;
        }
        let s = &self.shards[shard];
        let mut leaves = Vec::with_capacity(s.pages.len());
        for &(off, len) in &s.pages {
            leaves.push(leaf_hash(b, &read_at(&self.file, off, len)));
        }
        let man = read_at(&self.file, s.manifest.0, s.manifest.1);
        let release_root = hash(b, &[&man]);
        if b == Backend::Sha256 {
            assert_eq!(release_root, s.root_sha256, "shard {shard}: release root differs from index");
        }
        let lv = levels(b, leaves);
        self.trees.insert(key, ServerTree { levels: lv, release_root });
    }

    pub fn tree(&self, shard: &str, b: Backend) -> &ServerTree {
        &self.trees[&(shard.to_string(), b as u8)]
    }
}

// ------------------------------------------------------------------ whole store

pub struct Whole {
    pub file: File,
    pub shards: HashMap<String, (u64, usize, [u8; 32])>,
    pub objects: HashMap<String, String>,
}

impl Whole {
    pub fn open(dir: &Path) -> Whole {
        let idx: Value = serde_json::from_slice(&std::fs::read(dir.join("index.json")).expect("index"))
            .expect("index json");
        let shards = idx["shards"].as_object().unwrap().iter().map(|(k, s)| {
            (k.clone(), (s[0].as_u64().unwrap(), s[1].as_u64().unwrap() as usize,
                         hex32(s[2].as_str().unwrap())))
        }).collect();
        let objects = idx["objects"].as_object().unwrap().iter()
            .map(|(k, v)| (k.clone(), v.as_str().unwrap().to_string())).collect();
        Whole { file: open_nocache(&dir.join("blobs.bin")), shards, objects }
    }
}
