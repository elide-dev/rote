//! Experiment 06 query engine.
//!
//!   rote06-engine features
//!   rote06-engine check <fixtures.json> <out.json>
//!   rote06-engine bench <trace-dir> <run-config.json> <out.json>

mod alloc;
mod bench;
mod check;
mod exec;
mod kernels;
mod query;
mod wire;

#[global_allocator]
static GLOBAL: alloc::Counting = alloc::Counting;

use serde_json::{json, Value};

pub fn features() -> Value {
    let mut detected = serde_json::Map::new();
    #[cfg(target_arch = "aarch64")]
    {
        macro_rules! probe {
            ($($f:tt),*) => {$(
                detected.insert($f.to_string(), json!(std::arch::is_aarch64_feature_detected!($f)));
            )*};
        }
        probe!("neon", "fp16", "fhm", "dotprod", "i8mm", "bf16", "rdm", "crc", "lse", "lse2",
               "aes", "pmull", "sha2", "sha3", "sm4", "sve", "sve2", "f32mm", "f64mm", "frintts",
               "jsconv", "fcma", "rcpc", "rcpc2", "dit", "flagm", "ssbs", "sb", "dpb", "dpb2",
               "bti", "mte", "paca", "pacg", "rand", "tme");
    }
    #[cfg(target_arch = "x86_64")]
    {
        macro_rules! probe {
            ($($f:tt),*) => {$(
                detected.insert($f.to_string(), json!(std::arch::is_x86_feature_detected!($f)));
            )*};
        }
        probe!("sse2", "sse4.2", "avx", "avx2", "bmi2", "avx512f", "avx512bw", "avx512vl");
    }
    let mut compiled = Vec::new();
    for (name, on) in [("neon", cfg!(target_feature = "neon")),
                       ("sse2", cfg!(target_feature = "sse2")),
                       ("avx2", cfg!(target_feature = "avx2")),
                       ("simd128", cfg!(target_feature = "simd128"))] {
        if on {
            compiled.push(name);
        }
    }
    // Smallest nonzero step of the monotonic clock (quantizes sub-µs samples).
    let mut tick = u128::MAX;
    let mut prev = std::time::Instant::now();
    for _ in 0..100_000 {
        let now = std::time::Instant::now();
        let d = (now - prev).as_nanos();
        if d > 0 {
            tick = tick.min(d);
        }
        prev = now;
    }
    json!({
        "arch": std::env::consts::ARCH,
        "timer_resolution_ns": tick as u64,
        "authentication": "SHA-256 of the canonical bytes, sha2 0.10.9 with the asm backend (ARMv8 SHA2 instructions when detected at runtime)",
        "os": std::env::consts::OS,
        "endian": if cfg!(target_endian = "little") { "little" } else { "big" },
        "runtime_detected": detected,
        "compile_time_target_features": compiled,
        "kernels": {
            "neon": kernels::neon_available(),
            "x86_sse_avx": false,
            "wasm_simd128": false,
            "sve": false,
        },
        "kernel_notes": "Hand-written kernels exist only for AArch64 NEON. x86 SSE/AVX, SVE and WASM simd128 kernels are not implemented and are reported unmeasured.",
    })
}

pub fn max_rss_bytes() -> u64 {
    unsafe {
        let mut u: libc::rusage = std::mem::zeroed();
        libc::getrusage(libc::RUSAGE_SELF, &mut u);
        if cfg!(target_os = "macos") { u.ru_maxrss as u64 } else { u.ru_maxrss as u64 * 1024 }
    }
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let code = match args.get(1).map(|s| s.as_str()) {
        Some("features") => {
            println!("{}", serde_json::to_string_pretty(&features()).unwrap());
            0
        }
        Some("check") if args.len() == 4 => check::main(&args[2], &args[3]),
        Some("bench") if args.len() == 5 => bench::main(&args[2], &args[3], &args[4]),
        _ => {
            eprintln!("usage: rote06-engine features | check <fixtures.json> <out.json> | \
                       bench <trace-dir> <run-config.json> <out.json>");
            2
        }
    };
    std::process::exit(code);
}
