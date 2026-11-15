//! The Rote-to-Cap'n Proto mapping (README §Mapping; mirrors rote01/capnp_gen.py), applied
//! through Cap'n Proto reflection with field handles resolved once per schema.
//!
//! Encoding: host normalization (canonical NaN, sorted distinct sets, sorted maps with collision
//! refusal, domain checks), build into an arena, then Cap'n Proto canonicalization.
//! Strict decoding: word alignment, Cap'n Proto `is_canonical`, then a schema walk that checks
//! the Rote semantics the canonical form does not: required pointers, union and enum ordinals,
//! canonical NaNs, UTF-8, temporal ranges, set and map order. `validate_strict` adds the literal
//! ENC-13 check: re-encode the decoded value and compare bytes.

use crate::schema::{fail, DefKind, Fail, Host, Schema, Ty};
use capnp::dynamic_value::{self, Enum};
use capnp::introspect::TypeVariant;
use capnp::schema::{EnumSchema, Field, StructSchema};
use capnp::{dynamic_list, dynamic_struct, message};
use std::collections::HashMap;

pub const MAX_COUNT: u32 = 1 << 20;
pub const NAN16: u64 = 0x7E00;
pub const NANB16: u64 = 0x7FC0;
pub const NAN32: u64 = 0x7FC0_0000;
pub const NAN64: u64 = 0x7FF8_0000_0000_0000;
const NANOS: i64 = 1_000_000_000;
const DAY_MS: i32 = 86_400_000;

enum FieldPlan {
    Direct(Field),
    Group { group: Field, value: Field },
}

enum DefPlan {
    Struct(Vec<FieldPlan>),
    Enum(EnumSchema),
}

pub struct Mapper<'s> {
    pub schema: &'s Schema,
    plans: Vec<Option<DefPlan>>,
    builtins: HashMap<String, Vec<Field>>,
    pub limits: message::ReaderOptions,
}

fn short_name(s: StructSchema) -> String {
    let full = s.get_proto().get_display_name().unwrap().to_str().unwrap().to_string();
    full.rsplit(':').next().unwrap().to_string()
}

fn is_nan(ty: &Ty, bits: u64) -> bool {
    match ty {
        Ty::F16 => bits & 0x7C00 == 0x7C00 && bits & 0x03FF != 0,
        Ty::BF16 => bits & 0x7F80 == 0x7F80 && bits & 0x007F != 0,
        Ty::F32 => bits & 0x7F80_0000 == 0x7F80_0000 && bits & 0x007F_FFFF != 0,
        _ => bits & 0x7FF0_0000_0000_0000 == 0x7FF0_0000_0000_0000 && bits & 0x000F_FFFF_FFFF_FFFF != 0,
    }
}

fn canonical_nan(ty: &Ty) -> u64 {
    match ty {
        Ty::F16 => NAN16,
        Ty::BF16 => NANB16,
        Ty::F32 => NAN32,
        _ => NAN64,
    }
}

fn canonical_duration(s: i64, n: i32) -> bool {
    (n as i64).abs() < NANOS && !(s > 0 && n < 0) && !(s < 0 && n > 0)
}

impl<'s> Mapper<'s> {
    /// `roots` pairs each root definition name with its generated struct schema.
    pub fn new(schema: &'s Schema, roots: &[StructSchema]) -> Mapper<'s> {
        let mut structs: HashMap<String, StructSchema> = HashMap::new();
        let mut enums: HashMap<String, EnumSchema> = HashMap::new();
        let mut stack: Vec<StructSchema> = roots.to_vec();
        while let Some(s) = stack.pop() {
            let name = short_name(s);
            if structs.contains_key(&name) {
                continue;
            }
            structs.insert(name, s);
            for f in s.get_fields().unwrap() {
                let mut t = f.get_type();
                loop {
                    match t.which() {
                        TypeVariant::List(inner) => t = inner,
                        TypeVariant::Struct(raw) => {
                            stack.push(StructSchema::new(raw));
                            break;
                        }
                        TypeVariant::Enum(raw) => {
                            let e = EnumSchema::new(raw);
                            let full = e.get_proto().get_display_name().unwrap().to_str().unwrap().to_string();
                            enums.insert(full.rsplit(':').next().unwrap().to_string(), e);
                            break;
                        }
                        _ => break,
                    }
                }
            }
        }
        let mut plans = Vec::new();
        for d in &schema.defs {
            let plan = match &d.kind {
                DefKind::Enum { .. } => enums.get(&d.name).map(|e| DefPlan::Enum(*e)),
                DefKind::Struct { fields } => structs.get(&d.name).map(|s| {
                    DefPlan::Struct(fields.iter().map(|f| FieldPlan::Direct(s.get_field_by_name(&f.0).unwrap())).collect())
                }),
                DefKind::Union { branches } => structs.get(&d.name).map(|s| {
                    DefPlan::Struct(branches.iter().map(|b| FieldPlan::Direct(s.get_field_by_name(&b.1).unwrap())).collect())
                }),
                DefKind::Message { fields } => structs.get(&d.name).map(|s| {
                    DefPlan::Struct(
                        fields
                            .iter()
                            .map(|(_, name, ty)| {
                                let f = s.get_field_by_name(name).unwrap();
                                if schema.is_pointer(ty) {
                                    FieldPlan::Direct(f)
                                } else {
                                    let TypeVariant::Struct(raw) = f.get_type().which() else { panic!("group") };
                                    let g = StructSchema::new(raw);
                                    FieldPlan::Group { group: f, value: g.get_field_by_name("value").unwrap() }
                                }
                            })
                            .collect(),
                    )
                }),
            };
            plans.push(plan);
        }
        let mut builtins = HashMap::new();
        for name in ["RoteUuid", "RoteTimestamp", "RoteDuration", "RoteInt128", "RoteUInt128"] {
            if let Some(s) = structs.get(name) {
                builtins.insert(name.to_string(), s.get_fields().unwrap().iter().collect());
            }
        }
        // Resource limits matching truffledata's BebopLimits.DEFAULT: 2^24 units of work
        // (Cap'n Proto charges traversed words; zero-sized list elements count as one word
        // each), nesting 64, and at most 2^20 elements per collection (checked in get_value).
        let limits = *message::ReaderOptions::new().traversal_limit_in_words(Some(1 << 24)).nesting_limit(64);
        Mapper { schema, plans, builtins, limits }
    }

    fn fields(&self, def: usize) -> &Vec<FieldPlan> {
        match self.plans[def].as_ref().expect("definition not reachable from a root") {
            DefPlan::Struct(f) => f,
            DefPlan::Enum(_) => unreachable!(),
        }
    }

    fn builtin(&self, ty: &Ty) -> &Vec<Field> {
        let name = match ty {
            Ty::Uuid => "RoteUuid",
            Ty::Ts | Ty::Utc => "RoteTimestamp",
            Ty::Dur => "RoteDuration",
            Ty::I128 => "RoteInt128",
            Ty::U128 => "RoteUInt128",
            _ => unreachable!(),
        };
        &self.builtins[name]
    }

    // ------------------------------------------------------------ host normalization

    /// The strict encoder's host adapter: domain checks plus the normalizations ENC-6, ENC-2 and
    /// TYPE-3 permit (set duplicates/order, map order, NaN payloads). Everything else is refused.
    pub fn norm(&self, ty: &Ty, h: &Host) -> Result<Host, Fail> {
        Ok(match (ty, h) {
            (Ty::F16 | Ty::BF16 | Ty::F32 | Ty::F64, Host::Bits(b)) => {
                Host::Bits(if is_nan(ty, *b) { canonical_nan(ty) } else { *b })
            }
            (Ty::Ts | Ty::Utc, Host::Ts(s, n, o)) => {
                if !(0..NANOS as i32).contains(n) || *o < -DAY_MS || *o > DAY_MS {
                    return fail("value", "timestamp field out of range");
                }
                if *ty == Ty::Utc && *o != 0 {
                    return fail("value", "utc-instant with nonzero offset");
                }
                Host::Ts(*s, *n, *o)
            }
            (Ty::Dur, Host::Dur(s, n)) => {
                if !canonical_duration(*s, *n) {
                    return fail("value", "non-canonical duration");
                }
                h.clone()
            }
            (Ty::Seq(e), Host::List(items)) => Host::List(items.iter().map(|x| self.norm(e, x)).collect::<Result<_, _>>()?),
            (Ty::Fixed(e, n), Host::List(items)) => {
                if items.len() != *n {
                    return fail("value", "fixed array length");
                }
                Host::List(items.iter().map(|x| self.norm(e, x)).collect::<Result<_, _>>()?)
            }
            (Ty::Set(e), Host::List(items)) => {
                let mut v: Vec<Host> = items.iter().map(|x| self.norm(e, x)).collect::<Result<_, _>>()?;
                v.sort();
                v.dedup();
                Host::List(v)
            }
            (Ty::Map(k, val), Host::Map(items)) => {
                let mut v: Vec<(Host, Host)> = items
                    .iter()
                    .map(|(a, b)| Ok((self.norm(k, a)?, self.norm(val, b)?)))
                    .collect::<Result<_, Fail>>()?;
                v.sort_by(|a, b| a.0.cmp(&b.0));
                if v.windows(2).any(|w| w[0].0 == w[1].0) {
                    return fail("value", "map keys collapse to one canonical key");
                }
                Host::Map(v)
            }
            (Ty::Ref(i), _) => match (&self.schema.defs[*i].kind, h) {
                (DefKind::Enum { members, .. }, Host::Int(n)) => {
                    if !members.iter().any(|m| m.1 == *n) {
                        return fail("value", "undeclared enum value");
                    }
                    h.clone()
                }
                (DefKind::Struct { fields }, Host::Record(r)) => Host::Record(
                    fields.iter().zip(r).map(|(f, x)| Ok(Some(self.norm(&f.1, x.as_ref().unwrap())?))).collect::<Result<_, Fail>>()?,
                ),
                (DefKind::Message { fields }, Host::Record(r)) => Host::Record(
                    fields
                        .iter()
                        .zip(r)
                        .map(|(f, x)| x.as_ref().map(|x| self.norm(&f.2, x)).transpose())
                        .collect::<Result<_, Fail>>()?,
                ),
                (DefKind::Union { branches }, Host::Union(d, inner)) => {
                    let b = branches.iter().find(|b| b.0 == *d).ok_or(Fail { kind: "value", why: "discriminator".into() })?;
                    Host::Union(*d, Box::new(self.norm(&b.2, inner)?))
                }
                _ => return fail("value", "host value does not match its type"),
            },
            _ => h.clone(),
        })
    }

    // ------------------------------------------------------------ encoding

    fn scalar<'a>(&self, ty: &Ty, h: &'a Host) -> Result<dynamic_value::Reader<'a>, Fail> {
        use dynamic_value::Reader as R;
        Ok(match (ty, h) {
            (Ty::Bool, Host::Bool(b)) => R::Bool(*b),
            (Ty::I8, Host::Int(n)) => R::Int8(*n as i8),
            (Ty::U8, Host::Int(n)) => R::UInt8(*n as u8),
            (Ty::I16, Host::Int(n)) => R::Int16(*n as i16),
            (Ty::U16, Host::Int(n)) => R::UInt16(*n as u16),
            (Ty::I32, Host::Int(n)) => R::Int32(*n as i32),
            (Ty::U32, Host::Int(n)) => R::UInt32(*n as u32),
            (Ty::I64, Host::Int(n)) => R::Int64(*n as i64),
            (Ty::U64, Host::Int(n)) => R::UInt64(*n as u64),
            (Ty::F32, Host::Bits(b)) => R::Float32(f32::from_bits(*b as u32)),
            (Ty::F64, Host::Bits(b)) => R::Float64(f64::from_bits(*b)),
            (Ty::F16 | Ty::BF16, Host::Bits(b)) => R::UInt16(*b as u16),
            (Ty::Str, Host::Str(s)) => R::Text(s.as_str().into()),
            (Ty::Bytes, Host::Bytes(b)) => R::Data(&b[..]),
            (Ty::Ref(i), Host::Int(n)) => {
                let Some(DefPlan::Enum(es)) = &self.plans[*i] else { unreachable!() };
                let DefKind::Enum { members, .. } = &self.schema.defs[*i].kind else { unreachable!() };
                let ord = members.iter().position(|m| m.1 == *n).ok_or(Fail { kind: "value", why: "enum".into() })?;
                R::Enum(Enum::new(ord as u16, *es))
            }
            _ => return fail("value", format!("host value does not match {ty:?}")),
        })
    }

    fn is_scalar_like(&self, ty: &Ty) -> bool {
        !self.schema.is_pointer(ty) || matches!(ty, Ty::Str | Ty::Bytes)
    }

    fn put_builtin(&self, mut b: dynamic_struct::Builder, ty: &Ty, h: &Host) -> Result<(), Fail> {
        use dynamic_value::Reader as R;
        let f = self.builtin(ty);
        match h {
            Host::Uuid(u) => {
                b.set(f[0], R::UInt64(u64::from_be_bytes(u[0..8].try_into().unwrap())))?;
                b.set(f[1], R::UInt64(u64::from_be_bytes(u[8..16].try_into().unwrap())))?;
            }
            Host::Ts(s, n, o) => {
                b.set(f[0], R::Int64(*s))?;
                b.set(f[1], R::Int32(*n))?;
                b.set(f[2], R::Int32(*o))?;
            }
            Host::Dur(s, n) => {
                b.set(f[0], R::Int64(*s))?;
                b.set(f[1], R::Int32(*n))?;
            }
            Host::Int(n) => {
                b.set(f[0], R::UInt64(*n as u128 as u64))?;
                b.set(f[1], R::Int64((*n >> 64) as i64))?;
            }
            Host::UInt(n) => {
                b.set(f[0], R::UInt64(*n as u64))?;
                b.set(f[1], R::UInt64((*n >> 64) as u64))?;
            }
            _ => return fail("value", "builtin host value"),
        }
        Ok(())
    }

    fn put_field(&self, b: &mut dynamic_struct::Builder, f: Field, ty: &Ty, h: &Host) -> Result<(), Fail> {
        match ty {
            Ty::Uuid | Ty::Ts | Ty::Utc | Ty::Dur | Ty::I128 | Ty::U128 => {
                let sb = b.reborrow().init(f)?.downcast::<dynamic_struct::Builder>();
                self.put_builtin(sb, ty, h)
            }
            Ty::Seq(_) | Ty::Set(_) | Ty::Fixed(..) | Ty::Map(..) => {
                let n = match h {
                    Host::List(v) => v.len(),
                    Host::Map(v) => v.len(),
                    _ => return fail("value", "expected a collection"),
                };
                let lb = b.reborrow().initn(f, n as u32)?.downcast::<dynamic_list::Builder>();
                self.put_list(lb, ty, h)
            }
            Ty::Ref(i) if !self.schema.is_enum(ty) => {
                let sb = b.reborrow().init(f)?.downcast::<dynamic_struct::Builder>();
                self.put_struct(sb, *i, h)
            }
            _ => Ok(b.set(f, self.scalar(ty, h)?)?),
        }
    }

    fn put_list(&self, mut lb: dynamic_list::Builder, ty: &Ty, h: &Host) -> Result<(), Fail> {
        if let (Ty::Map(kt, vt), Host::Map(items)) = (ty, h) {
            for (i, (k, v)) in items.iter().enumerate() {
                let mut sb = lb.reborrow().get(i as u32)?.downcast::<dynamic_struct::Builder>();
                let fs = sb.get_schema().get_fields()?;
                let (kf, vf) = (fs.get(0), fs.get(1));
                self.put_field(&mut sb, kf, kt, k)?;
                self.put_field(&mut sb, vf, vt, v)?;
            }
            return Ok(());
        }
        let (Ty::Seq(e) | Ty::Set(e) | Ty::Fixed(e, _)) = ty else { unreachable!() };
        let Host::List(items) = h else { return fail("value", "expected a list") };
        for (i, item) in items.iter().enumerate() {
            let i = i as u32;
            match &**e {
                t if self.is_scalar_like(t) => lb.set(i, self.scalar(t, item)?)?,
                Ty::Uuid | Ty::Ts | Ty::Utc | Ty::Dur | Ty::I128 | Ty::U128 => {
                    self.put_builtin(lb.reborrow().get(i)?.downcast::<dynamic_struct::Builder>(), e, item)?
                }
                Ty::Ref(d) => self.put_struct(lb.reborrow().get(i)?.downcast::<dynamic_struct::Builder>(), *d, item)?,
                inner => {
                    let n = match item {
                        Host::List(v) => v.len(),
                        Host::Map(v) => v.len(),
                        _ => return fail("value", "expected a collection"),
                    };
                    let nested = lb.reborrow().init(i, n as u32)?.downcast::<dynamic_list::Builder>();
                    self.put_list(nested, inner, item)?
                }
            }
        }
        Ok(())
    }

    pub fn put_struct(&self, mut b: dynamic_struct::Builder, def: usize, h: &Host) -> Result<(), Fail> {
        let plans = self.fields(def);
        match (&self.schema.defs[def].kind, h) {
            (DefKind::Struct { fields }, Host::Record(r)) => {
                for ((p, (_, ty)), x) in plans.iter().zip(fields).zip(r) {
                    let FieldPlan::Direct(f) = p else { unreachable!() };
                    self.put_field(&mut b, *f, ty, x.as_ref().ok_or(Fail { kind: "value", why: "struct field missing".into() })?)?;
                }
            }
            (DefKind::Message { fields }, Host::Record(r)) => {
                for ((p, (_, _, ty)), x) in plans.iter().zip(fields).zip(r) {
                    let Some(x) = x else { continue };
                    match p {
                        FieldPlan::Direct(f) => self.put_field(&mut b, *f, ty, x)?,
                        FieldPlan::Group { group, value } => {
                            let mut g = b.reborrow().get(*group)?.downcast::<dynamic_struct::Builder>();
                            self.put_field(&mut g, *value, ty, x)?
                        }
                    }
                }
            }
            (DefKind::Union { branches }, Host::Union(d, inner)) => {
                let pos = branches.iter().position(|b| b.0 == *d).ok_or(Fail { kind: "value", why: "discriminator".into() })?;
                let FieldPlan::Direct(f) = plans[pos] else { unreachable!() };
                self.put_field(&mut b, f, &branches[pos].2, inner)?;
            }
            _ => return fail("value", "host value does not match its definition"),
        }
        Ok(())
    }

    // ------------------------------------------------------------ strict decoding

    fn get_builtin(&self, ty: &Ty, r: dynamic_struct::Reader) -> Result<Host, Fail> {
        let f = self.builtin(ty);
        let g = |i: usize| r.get(f[i]);
        use dynamic_value::Reader as R;
        Ok(match ty {
            Ty::Uuid => {
                let (R::UInt64(hi), R::UInt64(lo)) = (g(0)?, g(1)?) else { unreachable!() };
                let mut b = [0u8; 16];
                b[0..8].copy_from_slice(&hi.to_be_bytes());
                b[8..16].copy_from_slice(&lo.to_be_bytes());
                Host::Uuid(b)
            }
            Ty::Ts | Ty::Utc => {
                let (R::Int64(s), R::Int32(n), R::Int32(o)) = (g(0)?, g(1)?, g(2)?) else { unreachable!() };
                if !(0..NANOS as i32).contains(&n) || !(-DAY_MS..=DAY_MS).contains(&o) {
                    return fail("malformed", "timestamp field out of range");
                }
                if *ty == Ty::Utc && o != 0 {
                    return fail("malformed", "utc-instant with nonzero offset");
                }
                Host::Ts(s, n, o)
            }
            Ty::Dur => {
                let (R::Int64(s), R::Int32(n)) = (g(0)?, g(1)?) else { unreachable!() };
                if !canonical_duration(s, n) {
                    return fail("malformed", "non-canonical duration");
                }
                Host::Dur(s, n)
            }
            Ty::I128 => {
                let (R::UInt64(lo), R::Int64(hi)) = (g(0)?, g(1)?) else { unreachable!() };
                Host::Int(((hi as i128) << 64) | lo as i128)
            }
            Ty::U128 => {
                let (R::UInt64(lo), R::UInt64(hi)) = (g(0)?, g(1)?) else { unreachable!() };
                Host::UInt(((hi as u128) << 64) | lo as u128)
            }
            _ => unreachable!(),
        })
    }

    fn get_value(&self, v: dynamic_value::Reader, ty: &Ty) -> Result<Host, Fail> {
        use dynamic_value::Reader as R;
        let float = |bits: u64| {
            if is_nan(ty, bits) && bits != canonical_nan(ty) {
                fail("malformed", "non-canonical NaN")
            } else {
                Ok(Host::Bits(bits))
            }
        };
        Ok(match (ty, v) {
            (Ty::Bool, R::Bool(b)) => Host::Bool(b),
            (Ty::I8, R::Int8(x)) => Host::Int(x as i128),
            (Ty::U8, R::UInt8(x)) => Host::Int(x as i128),
            (Ty::I16, R::Int16(x)) => Host::Int(x as i128),
            (Ty::U16, R::UInt16(x)) => Host::Int(x as i128),
            (Ty::I32, R::Int32(x)) => Host::Int(x as i128),
            (Ty::U32, R::UInt32(x)) => Host::Int(x as i128),
            (Ty::I64, R::Int64(x)) => Host::Int(x as i128),
            (Ty::U64, R::UInt64(x)) => Host::Int(x as i128),
            (Ty::F32, R::Float32(f)) => float(f.to_bits() as u64)?,
            (Ty::F64, R::Float64(f)) => float(f.to_bits())?,
            (Ty::F16 | Ty::BF16, R::UInt16(b)) => float(b as u64)?,
            (Ty::Str, R::Text(t)) => Host::Str(t.to_str().map_err(|_| Fail { kind: "malformed", why: "invalid UTF-8".into() })?.to_string()),
            (Ty::Bytes, R::Data(d)) => Host::Bytes(d.to_vec()),
            (Ty::Uuid | Ty::Ts | Ty::Utc | Ty::Dur | Ty::I128 | Ty::U128, R::Struct(s)) => self.get_builtin(ty, s)?,
            (Ty::Ref(i), R::Enum(e)) => {
                let DefKind::Enum { members, .. } = &self.schema.defs[*i].kind else { unreachable!() };
                let ord = e.get_value() as usize;
                if ord >= members.len() {
                    return fail("malformed", "unknown enumerant");
                }
                Host::Int(members[ord].1)
            }
            (Ty::Ref(i), R::Struct(s)) => self.get_struct(*i, s)?,
            (Ty::Map(..) | Ty::Seq(_) | Ty::Set(_) | Ty::Fixed(..), R::List(l)) if l.len() > MAX_COUNT => {
                return fail("limit", "collection count over the local limit");
            }
            (Ty::Map(kt, vt), R::List(l)) => {
                let mut out: Vec<(Host, Host)> = Vec::with_capacity(l.len() as usize);
                for i in 0..l.len() {
                    let R::Struct(s) = l.get(i)? else { unreachable!() };
                    let fs = s.get_schema().get_fields()?;
                    let k = self.get_required(s, fs.get(0), kt)?;
                    let v = self.get_required(s, fs.get(1), vt)?;
                    if let Some(last) = out.last() {
                        if last.0 >= k {
                            return fail("malformed", "map keys not strictly ascending");
                        }
                    }
                    out.push((k, v));
                }
                Host::Map(out)
            }
            (Ty::Seq(e) | Ty::Set(e) | Ty::Fixed(e, _), R::List(l)) => {
                let mut out: Vec<Host> = Vec::with_capacity(l.len() as usize);
                for i in 0..l.len() {
                    out.push(self.get_value(l.get(i)?, e)?);
                }
                if let Ty::Fixed(_, n) = ty {
                    if out.len() != *n {
                        return fail("malformed", "fixed array length");
                    }
                }
                if let Ty::Set(_) = ty {
                    if out.windows(2).any(|w| w[0] >= w[1]) {
                        return fail("malformed", "set elements not strictly ascending");
                    }
                }
                Host::List(out)
            }
            _ => return fail("malformed", format!("wire value does not match {ty:?}")),
        })
    }

    fn get_required(&self, r: dynamic_struct::Reader, f: Field, ty: &Ty) -> Result<Host, Fail> {
        if self.schema.is_pointer(ty) && !r.has(f)? {
            return fail("malformed", "null pointer for a required value");
        }
        self.get_value(r.get(f)?, ty)
    }

    pub fn get_struct(&self, def: usize, r: dynamic_struct::Reader) -> Result<Host, Fail> {
        let plans = self.fields(def);
        Ok(match &self.schema.defs[def].kind {
            DefKind::Struct { fields } => {
                let mut out = Vec::with_capacity(fields.len());
                for (p, (_, ty)) in plans.iter().zip(fields) {
                    let FieldPlan::Direct(f) = p else { unreachable!() };
                    out.push(Some(self.get_required(r, *f, ty)?));
                }
                Host::Record(out)
            }
            DefKind::Message { fields } => {
                let mut out = Vec::with_capacity(fields.len());
                for (p, (_, _, ty)) in plans.iter().zip(fields) {
                    out.push(match p {
                        FieldPlan::Direct(f) => {
                            if r.has(*f)? {
                                Some(self.get_value(r.get(*f)?, ty)?)
                            } else {
                                None
                            }
                        }
                        FieldPlan::Group { group, value } => {
                            let dynamic_value::Reader::Struct(g) = r.get(*group)? else { unreachable!() };
                            match g.which()? {
                                None => return fail("malformed", "unknown presence discriminant"),
                                Some(w) if w.get_index() == value.get_index() => Some(self.get_value(g.get(*value)?, ty)?),
                                Some(_) => None,
                            }
                        }
                    });
                }
                Host::Record(out)
            }
            DefKind::Union { branches } => {
                let Some(w) = r.which()? else { return fail("malformed", "unknown union discriminant") };
                let pos = plans
                    .iter()
                    .position(|p| matches!(p, FieldPlan::Direct(f) if f.get_index() == w.get_index()))
                    .ok_or(Fail { kind: "malformed", why: "union branch".into() })?;
                Host::Union(branches[pos].0, Box::new(self.get_required(r, w, &branches[pos].2)?))
            }
            DefKind::Enum { .. } => unreachable!(),
        })
    }
}

pub fn classify(e: capnp::Error) -> Fail {
    let text = e.to_string();
    let kind = if text.contains("read limit") || text.contains("nesting limit") { "limit" } else { "malformed" };
    Fail { kind, why: text }
}
