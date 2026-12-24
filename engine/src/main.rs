#![forbid(unsafe_code)]
use std::io::{self, Read};

// A binary chain with a switching penalty between adjacent workload classes.
// The DP retains the cheapest prefix for each terminal bit, then reconstructs
// the mask from the winning prefix. Pair ordering gives deterministic ties.
fn solve<const N: usize>(cost: &[i64; N], edge: i64) -> (i64, u16) {
    let mut prev = [(0_i64, 0_u16); 2];
    for (i, weight) in cost.iter().enumerate() {
        let mut next = prev;
        for (bit, slot) in next.iter_mut().enumerate() {
            let same = prev[bit];
            let other = prev[1 - bit];
            let (score, mask) = same.min((other.0 + edge, other.1));
            *slot = (score + if bit == 1 { *weight } else { 0 },
                     mask | ((bit as u16) << i));
        }
        prev = next;
    }
    prev[0].min(prev[1])
}

fn run(input: &str) -> Result<(i64, u16), &'static str> {
    let mut lines = input.lines();
    let parent = lines.next().ok_or("missing parent")?.parse::<u16>().map_err(|_| "parent")?;
    let mut cost = [0_i64; 16];
    let mut count = [0_i64; 16];
    let mut n = 0;
    for line in lines {
        n += 1;
        if n > 100000 { return Err("batch limit"); }
        let mut fields = line.split_ascii_whitespace();
        let mut values = [0_i64; 7];
        for x in &mut values {
            *x = fields.next().ok_or("short row")?.parse().map_err(|_| "number")?;
            if !(0..=1_000_000_000).contains(x) { return Err("range"); }
        }
        let [bucket, a, t, ms, b, u, ns] = values;
        if fields.next().is_some() || bucket >= 16 || a > 1 || b > 1 { return Err("domain"); }
        let i = bucket as usize;
        count[i] += 1;
        // Per-row cost terms saturate so extreme latency cannot dominate success.
        cost[i] += (a-b)*10000 + (u-t).clamp(-500,500) + (ns-ms).clamp(-500,500);
    }
    if n == 0 { return Err("empty"); }
    for i in 0..16 {
        let direction = if parent & (1 << i) == 0 { 1 } else { -1 };
        cost[i] += direction * if count[i] < 30 { 1_000_000 } else { 500 };
    }
    Ok(solve(&cost, 100))
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let mut input = String::new();
    io::stdin().take(10_000_001).read_to_string(&mut input)?;
    if input.len() > 10_000_000 { return Err("frame too large".into()); }
    let (score, candidate) = run(&input)?;
    println!("{{\"version\":1,\"candidate\":{candidate},\"energy\":{score}}}");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exhaustive_small_chains() {
        for mut code in 0..729 {
            let mut costs = [0; 6];
            for x in &mut costs { *x = code % 3 - 1; code /= 3; }
            for edge in 0..=2 {
                let mut best = (i64::MAX, 0);
                for mask in 0_u16..64 {
                    let mut score = 0;
                    for (i, weight) in costs.iter().enumerate() {
                        if mask & (1 << i) != 0 { score += weight; }
                        if i > 0 && matches!((mask >> (i-1)) & 3, 1 | 2) { score += edge; }
                    }
                    best = best.min((score, mask));
                }
                assert_eq!(solve(&costs, edge), best);
            }
        }
    }

    #[test]
    fn support_and_domain() {
        assert_eq!(run("3\n0 1 0 0 0 0 0").map(|pair| pair.1), Ok(3));
        assert!(run("0\n16 1 0 0 1 0 0").is_err());
        assert!(run("0\n0 2 0 0 1 0 0").is_err());
    }
}
