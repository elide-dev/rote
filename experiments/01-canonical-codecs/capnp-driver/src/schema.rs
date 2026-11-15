//! The pilot schema (schema/pilot-v1.json, bebop-fixtures/1 definition syntax) and typed values.

use serde_json::{json, Value};
use std::collections::HashMap;

#[derive(Clone, Debug, PartialEq)]
pub enum Ty {
    Bool,
    I8,
    U8,
    I16,
    U16,
    I32,
    U32,
    I64,
    U64,
    I128,
    U128,
    F16,
    BF16,
    F32,
    F64,
    Str,
    Uuid,
    Ts,
    Utc,
    Dur,
    Bytes,
    Seq(Box<Ty>),
    Set(Box<Ty>),
    Fixed(Box<Ty>, usize),
    Map(Box<Ty>, Box<Ty>),
    Ref(usize),
}

pub enum DefKind {
    Enum { base: Ty, members: Vec<(String, i128)> },
    Struct { fields: Vec<(String, Ty)> },
    Message { fields: Vec<(u32, String, Ty)> },
    Union { branches: Vec<(u32, String, Ty)> },
}

pub struct Def {
    pub name: String,
    pub kind: DefKind,
}

pub struct Schema {
    pub defs: Vec<Def>,
    pub index: HashMap<String, usize>,
}

/// Errors carry one of the TYPE-9 outcome kinds.
#[derive(Debug, Clone)]
pub struct Fail {
    pub kind: &'static str, // "malformed" | "value" | "unsupported" | "limit"
    pub why: String,
}

pub fn fail<T>(kind: &'static str, why: impl Into<String>) -> Result<T, Fail> {
    Err(Fail { kind, why: why.into() })
}

impl From<capnp::Error> for Fail {
    fn from(e: capnp::Error) -> Fail {
        Fail { kind: "malformed", why: e.to_string() }
    }
}

impl Schema {
    pub fn load(doc: &Value) -> Schema {
        let raw = doc["definitions"].as_array().expect("definitions");
        let mut index = HashMap::new();
        for (i, d) in raw.iter().enumerate() {
            for k in ["enum", "struct", "message", "union"] {
                if let Some(n) = d.get(k) {
                    index.insert(n.as_str().unwrap().to_string(), i);
                }
            }
        }
        let mut defs = Vec::new();
        for d in raw {
            let (name, kind) = if let Some(n) = d.get("enum") {
                let members = d["members"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .map(|m| (m[0].as_str().unwrap().to_string(), m[1].as_str().unwrap().parse().unwrap()))
                    .collect();
                (n, DefKind::Enum { base: parse_ty(&d["base"], &index), members })
            } else if let Some(n) = d.get("struct") {
                let fields = d["fields"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .map(|f| (f[0].as_str().unwrap().to_string(), parse_ty(&f[1], &index)))
                    .collect();
                (n, DefKind::Struct { fields })
            } else if let Some(n) = d.get("message") {
                let fields = d["fields"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .map(|f| (f[0].as_u64().unwrap() as u32, f[1].as_str().unwrap().to_string(), parse_ty(&f[2], &index)))
                    .collect();
                (n, DefKind::Message { fields })
            } else {
                let n = &d["union"];
                let branches = d["branches"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .map(|f| (f[0].as_u64().unwrap() as u32, f[1].as_str().unwrap().to_string(), parse_ty(&f[2], &index)))
                    .collect();
                (n, DefKind::Union { branches })
            };
            defs.push(Def { name: name.as_str().unwrap().to_string(), kind });
        }
        Schema { defs, index }
    }


    pub fn is_enum(&self, ty: &Ty) -> bool {
        matches!(ty, Ty::Ref(i) if matches!(self.defs[*i].kind, DefKind::Enum { .. }))
    }

    /// The presence rule of the mapping: pointer-typed fields use null for absence.
    pub fn is_pointer(&self, ty: &Ty) -> bool {
        match ty {
            Ty::Str | Ty::Uuid | Ty::Ts | Ty::Utc | Ty::Dur | Ty::I128 | Ty::U128 | Ty::Bytes => true,
            Ty::Seq(_) | Ty::Set(_) | Ty::Fixed(..) | Ty::Map(..) => true,
            Ty::Ref(_) => !self.is_enum(ty),
            _ => false,
        }
    }
}

fn parse_ty(v: &Value, index: &HashMap<String, usize>) -> Ty {
    if let Some(s) = v.as_str() {
        return match s {
            "bool" => Ty::Bool,
            "int8" => Ty::I8,
            "byte" => Ty::U8,
            "int16" => Ty::I16,
            "uint16" => Ty::U16,
            "int32" => Ty::I32,
            "uint32" => Ty::U32,
            "int64" => Ty::I64,
            "uint64" => Ty::U64,
            "int128" => Ty::I128,
            "uint128" => Ty::U128,
            "float16" => Ty::F16,
            "bfloat16" => Ty::BF16,
            "float32" => Ty::F32,
            "float64" => Ty::F64,
            "string" => Ty::Str,
            "uuid" => Ty::Uuid,
            "timestamp" => Ty::Ts,
            "utc-instant" => Ty::Utc,
            "duration" => Ty::Dur,
            other => panic!("unsupported type {other}"),
        };
    }
    let o = v.as_object().unwrap();
    if let Some(e) = o.get("array") {
        let t = parse_ty(e, index);
        return if t == Ty::U8 { Ty::Bytes } else { Ty::Seq(Box::new(t)) };
    }
    if let Some(e) = o.get("set") {
        return Ty::Set(Box::new(parse_ty(e, index)));
    }
    if let Some(e) = o.get("fixed") {
        return Ty::Fixed(Box::new(parse_ty(&e[0], index)), e[1].as_u64().unwrap() as usize);
    }
    if let Some(e) = o.get("map") {
        return Ty::Map(Box::new(parse_ty(&e[0], index)), Box::new(parse_ty(&e[1], index)));
    }
    let name = o["ref"].as_str().unwrap();
    Ty::Ref(*index.get(name).unwrap_or_else(|| panic!("unknown type {name}")))
}

/// A host value. Derived `Ord` is the mapping's logical order for set elements and map keys:
/// integers numerically, strings by UTF-8 bytes, UUIDs by bytes, floats by canonical bits,
/// temporal values by their fields, records field by field.
#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum Host {
    Bool(bool),
    Int(i128),
    UInt(u128),
    Bits(u64),
    Str(String),
    Uuid([u8; 16]),
    Ts(i64, i32, i32),
    Dur(i64, i32),
    Bytes(Vec<u8>),
    List(Vec<Host>),
    Map(Vec<(Host, Host)>),
    Record(Vec<Option<Host>>),
    Union(u32, Box<Host>),
}

fn int_range(ty: &Ty) -> (i128, i128) {
    match ty {
        Ty::I8 => (i8::MIN as i128, i8::MAX as i128),
        Ty::U8 => (0, u8::MAX as i128),
        Ty::I16 => (i16::MIN as i128, i16::MAX as i128),
        Ty::U16 => (0, u16::MAX as i128),
        Ty::I32 => (i32::MIN as i128, i32::MAX as i128),
        Ty::U32 => (0, u32::MAX as i128),
        Ty::I64 => (i64::MIN as i128, i64::MAX as i128),
        Ty::U64 => (0, u64::MAX as i128),
        Ty::I128 => (i128::MIN, i128::MAX),
        _ => unreachable!(),
    }
}

fn s<'a>(v: &'a Value, key: &str) -> Result<&'a Value, Fail> {
    v.get(key).ok_or_else(|| Fail { kind: "value", why: format!("expected {{\"{key}\": ...}}") })
}

fn dec_str(v: &Value) -> Result<String, Fail> {
    v.as_str().map(str::to_string).ok_or_else(|| Fail { kind: "value", why: "expected a string".into() })
}

fn parse_int<T: std::str::FromStr>(v: &Value) -> Result<T, Fail> {
    dec_str(v)?.parse().map_err(|_| Fail { kind: "value", why: "integer out of range".into() })
}

pub fn host_from_json(schema: &Schema, ty: &Ty, v: &Value) -> Result<Host, Fail> {
    Ok(match ty {
        Ty::Bool => Host::Bool(s(v, "bool")?.as_bool().ok_or(Fail { kind: "value", why: "bool".into() })?),
        Ty::U128 => Host::UInt(parse_int::<u128>(s(v, "int")?)?),
        Ty::I8 | Ty::U8 | Ty::I16 | Ty::U16 | Ty::I32 | Ty::U32 | Ty::I64 | Ty::U64 | Ty::I128 => {
            let n: i128 = parse_int(s(v, "int")?)?;
            let (lo, hi) = int_range(ty);
            if n < lo || n > hi {
                return fail("value", format!("{n} out of range"));
            }
            Host::Int(n)
        }
        Ty::F16 | Ty::BF16 | Ty::F32 | Ty::F64 => {
            if v.get("bits32").is_some() {
                return fail("unsupported", "bits32 host form is not mapped by this driver");
            }
            let text = dec_str(s(v, "bits")?)?;
            let width = match ty { Ty::F32 => 8, Ty::F64 => 16, _ => 4 };
            if text.len() != width {
                return fail("value", "float bit width");
            }
            Host::Bits(u64::from_str_radix(&text, 16).map_err(|_| Fail { kind: "value", why: "hex".into() })?)
        }
        Ty::Str => Host::Str(dec_str(s(v, "string")?)?),
        Ty::Uuid => {
            let text: String = dec_str(s(v, "uuid")?)?.chars().filter(|c| *c != '-').collect();
            let mut b = [0u8; 16];
            if text.len() != 32 {
                return fail("value", "uuid text");
            }
            for i in 0..16 {
                b[i] = u8::from_str_radix(&text[2 * i..2 * i + 2], 16).map_err(|_| Fail { kind: "value", why: "uuid".into() })?;
            }
            Host::Uuid(b)
        }
        Ty::Ts | Ty::Utc => {
            let a = s(v, "timestamp")?;
            Host::Ts(parse_int(&a[0])?, parse_int(&a[1])?, parse_int(&a[2])?)
        }
        Ty::Dur => {
            let a = s(v, "duration")?;
            Host::Dur(parse_int(&a[0])?, parse_int(&a[1])?)
        }
        Ty::Bytes => {
            if let Some(h) = v.get("bytes") {
                let t = dec_str(h)?;
                let mut out = Vec::with_capacity(t.len() / 2);
                for i in (0..t.len()).step_by(2) {
                    out.push(u8::from_str_radix(&t[i..i + 2], 16).map_err(|_| Fail { kind: "value", why: "hex".into() })?);
                }
                Host::Bytes(out)
            } else {
                let items = v.get("seq").and_then(Value::as_array).ok_or(Fail { kind: "value", why: "bytes".into() })?;
                let mut out = Vec::new();
                for x in items {
                    let n: i128 = parse_int(s(x, "int")?)?;
                    if !(0..=255).contains(&n) {
                        return fail("value", "byte out of range");
                    }
                    out.push(n as u8);
                }
                Host::Bytes(out)
            }
        }
        Ty::Seq(e) | Ty::Set(e) | Ty::Fixed(e, _) => {
            let items = v.get("seq").or_else(|| v.get("set")).and_then(Value::as_array);
            let items = items.ok_or(Fail { kind: "value", why: "expected seq or set".into() })?;
            let mut out = Vec::with_capacity(items.len());
            for x in items {
                out.push(host_from_json(schema, e, x)?);
            }
            Host::List(out)
        }
        Ty::Map(k, val) => {
            let items = s(v, "map")?.as_array().ok_or(Fail { kind: "value", why: "map".into() })?;
            let mut out = Vec::with_capacity(items.len());
            for pair in items {
                out.push((host_from_json(schema, k, &pair[0])?, host_from_json(schema, val, &pair[1])?));
            }
            Host::Map(out)
        }
        Ty::Ref(i) => match &schema.defs[*i].kind {
            DefKind::Enum { base, .. } => host_from_json(schema, base, v)?,
            DefKind::Struct { fields } => {
                let rec = s(v, "record")?.as_array().ok_or(Fail { kind: "value", why: "record".into() })?;
                if rec.len() != fields.len() {
                    return fail("value", "field count");
                }
                let mut out = Vec::with_capacity(rec.len());
                for ((_, t), x) in fields.iter().zip(rec) {
                    out.push(Some(host_from_json(schema, t, x)?));
                }
                Host::Record(out)
            }
            DefKind::Message { fields } => {
                let rec = s(v, "record")?.as_array().ok_or(Fail { kind: "value", why: "record".into() })?;
                if rec.len() != fields.len() {
                    return fail("value", "field count");
                }
                let mut out = Vec::with_capacity(rec.len());
                for ((_, _, t), x) in fields.iter().zip(rec) {
                    out.push(if x.is_null() { None } else { Some(host_from_json(schema, t, x)?) });
                }
                Host::Record(out)
            }
            DefKind::Union { branches } => {
                let u = s(v, "union")?;
                let d = u[0].as_u64().ok_or(Fail { kind: "value", why: "discriminator".into() })? as u32;
                let b = branches.iter().find(|b| b.0 == d).ok_or(Fail { kind: "value", why: "unknown discriminator".into() })?;
                Host::Union(d, Box::new(host_from_json(schema, &b.2, &u[1])?))
            }
        },
    })
}

fn hex(b: &[u8]) -> String {
    b.iter().map(|x| format!("{x:02x}")).collect()
}

pub fn host_to_json(schema: &Schema, ty: &Ty, h: &Host) -> Value {
    match (ty, h) {
        (_, Host::Bool(b)) => json!({"bool": b}),
        (_, Host::Int(n)) => json!({"int": n.to_string()}),
        (_, Host::UInt(n)) => json!({"int": n.to_string()}),
        (Ty::F32, Host::Bits(b)) => json!({"bits": format!("{b:08x}")}),
        (Ty::F64, Host::Bits(b)) => json!({"bits": format!("{b:016x}")}),
        (_, Host::Bits(b)) => json!({"bits": format!("{b:04x}")}),
        (_, Host::Str(s)) => json!({"string": s}),
        (_, Host::Uuid(b)) => {
            let x = hex(b);
            json!({"uuid": format!("{}-{}-{}-{}-{}", &x[0..8], &x[8..12], &x[12..16], &x[16..20], &x[20..32])})
        }
        (_, Host::Ts(a, b, c)) => json!({"timestamp": [a.to_string(), b.to_string(), c.to_string()]}),
        (_, Host::Dur(a, b)) => json!({"duration": [a.to_string(), b.to_string()]}),
        (_, Host::Bytes(b)) => json!({"bytes": hex(b)}),
        (Ty::Set(e), Host::List(items)) => json!({"set": items.iter().map(|x| host_to_json(schema, e, x)).collect::<Vec<_>>()}),
        (Ty::Seq(e) | Ty::Fixed(e, _), Host::List(items)) => {
            json!({"seq": items.iter().map(|x| host_to_json(schema, e, x)).collect::<Vec<_>>()})
        }
        (Ty::Map(k, v), Host::Map(items)) => json!({"map": items
            .iter()
            .map(|(a, b)| json!([host_to_json(schema, k, a), host_to_json(schema, v, b)]))
            .collect::<Vec<_>>()}),
        (Ty::Ref(i), Host::Record(fields)) => {
            let types: Vec<&Ty> = match &schema.defs[*i].kind {
                DefKind::Struct { fields } => fields.iter().map(|f| &f.1).collect(),
                DefKind::Message { fields } => fields.iter().map(|f| &f.2).collect(),
                _ => unreachable!(),
            };
            json!({"record": fields
                .iter()
                .zip(types)
                .map(|(f, t)| f.as_ref().map_or(Value::Null, |x| host_to_json(schema, t, x)))
                .collect::<Vec<_>>()})
        }
        (Ty::Ref(i), Host::Union(d, inner)) => {
            let DefKind::Union { branches } = &schema.defs[*i].kind else { unreachable!() };
            let b = branches.iter().find(|b| b.0 == *d).unwrap();
            json!({"union": [d, host_to_json(schema, &b.2, inner)]})
        }
        _ => panic!("host value does not match type {ty:?}"),
    }
}
