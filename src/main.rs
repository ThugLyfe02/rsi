#![forbid(unsafe_code)]
use std::io::{self, BufRead};
use wasmtime::{component::{Component, Linker}, Config, Engine, Store, StoreLimitsBuilder};

#[derive(serde::Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    version: u8,
    policy: u16,
    bucket: u8,
}

fn parse(line: &[u8]) -> wasmtime::Result<Request> {
    let r: Request = serde_json::from_slice(line)?;
    if r.version != 1 || r.bucket >= 16 {
        return Err(wasmtime::Error::msg("invalid version or bucket"));
    }
    Ok(r)
}

fn serve() -> wasmtime::Result<()> {
    use std::io::Read;
    let path = std::env::args_os().nth(1).ok_or_else(|| wasmtime::Error::msg("missing trusted component path"))?;
    let engine = Engine::new(Config::new().consume_fuel(true).wasm_component_model(true))?;
    let component = Component::from_file(&engine, path)?;
    let linker = Linker::new(&engine);
    let mut input = io::stdin().lock();
    for _ in 0..10000 {
        let mut line = Vec::new();
        if input.by_ref().take(513).read_until(b'\n', &mut line)? == 0 {break;}
        if line.len() > 512 {return Err(wasmtime::Error::msg("oversized frame"));}
        let r = parse(&line)?;
        let limits = StoreLimitsBuilder::new().memory_size(8<<20).memories(2).tables(4).table_elements(8192).instances(16).build();
        let mut store = Store::new(&engine,limits);
        store.limiter(|s| s);
        store.set_fuel(100000)?;
        let instance = linker.instantiate(&mut store,&component)?;
        let route = instance.get_typed_func::<(u32,u32),(bool,)>(&mut store,"route")?;
        let (decision,) = route.call(&mut store,(r.policy.into(),r.bucket.into()))?;
        route.post_return(&mut store)?;
        if decision != (r.policy & (1 << r.bucket) != 0) {
            return Err(wasmtime::Error::msg("route disagrees with specification"));
        }
        println!("{}",serde_json::json!({"version":1,"shadow":true,"secondary":decision}));
    }
    Ok(())
}

#[tokio::main]
async fn main() -> wasmtime::Result<()> {
    tokio::task::spawn_blocking(serve).await?
}

#[cfg(test)]
mod tests {
    use super::*;
    use proptest::prelude::*;
    proptest! {
        #[test]
        fn domain(bucket in any::<u8>(), policy in any::<u16>()) {
            let frame = serde_json::json!({"version":1,"bucket":bucket,"policy":policy}).to_string();
            prop_assert_eq!(parse(frame.as_bytes()).is_ok(), bucket < 16);
        }
    }
}
