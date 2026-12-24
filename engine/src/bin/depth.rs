#![forbid(unsafe_code)]
// Input is a bounded collection of independent two-sided execution windows.
// Prices and fees use millionths of USD. Quantities are shares or contracts.
use std::io::{self, Read};
use std::thread;

type Outcome<T> = Result<T, &'static str>;

#[derive(Clone, Debug)]
struct Ladder {
    levels: Vec<(i128, i128)>,
}

#[derive(Clone, Debug)]
struct Trial {
    wanted: i128,
    multiplier: i128,
    fee: i128,
    bps: i128,
    entry: Ladder,
    exit: Ladder,
}

#[derive(Debug, PartialEq)]
struct Fill {
    size: i128,
    amount: i128,
    touched: usize,
}

impl Ladder {
    fn parse(tokens: &mut std::str::SplitWhitespace<'_>, buys: bool) -> Outcome<Self> {
        let count = field(tokens, 1, 4096)?;
        let mut levels = Vec::with_capacity(count as usize);
        let mut last = None;
        for _ in 0..count {
            let price = field(tokens, 1, 1_000_000_000_000_000)?;
            let qty = field(tokens, 1, 1_000_000_000)?;
            if let Some(previous) = last {
                if (buys && price <= previous) || (!buys && price >= previous) {
                    return Err("non-monotonic book");
                }
            }
            levels.push((price, qty));
            last = Some(price);
        }
        Ok(Self { levels })
    }

    fn sweep(&self, wanted: i128) -> Fill {
        let mut fill = Fill {
            size: 0,
            amount: 0,
            touched: 0,
        };
        for &(price, available) in &self.levels {
            let take = available.min(wanted - fill.size);
            fill.size += take;
            fill.amount += price * take;
            fill.touched += 1;
            if fill.size == wanted {
                break;
            }
        }
        fill
    }
}

fn field(tokens: &mut std::str::SplitWhitespace<'_>, min: i128, max: i128) -> Outcome<i128> {
    let value = tokens
        .next()
        .ok_or("truncated trial")?
        .parse::<i128>()
        .map_err(|_| "invalid integer")?;
    if value < min || value > max {
        return Err("outside limits");
    }
    Ok(value)
}

impl Trial {
    fn parse(line: &str) -> Outcome<Self> {
        let mut tokens = line.split_whitespace();
        let wanted = field(&mut tokens, 1, 1_000_000)?;
        let multiplier = field(&mut tokens, 1, 100)?;
        if multiplier != 1 && multiplier != 100 {
            return Err("invalid multiplier");
        }
        let fee = field(&mut tokens, 0, 1_000_000_000)?;
        let bps = field(&mut tokens, 0, 1000)?;
        let entry = Ladder::parse(&mut tokens, true)?;
        let exit = Ladder::parse(&mut tokens, false)?;
        if tokens.next().is_some() {
            return Err("trailing input");
        }
        Ok(Self {
            wanted,
            multiplier,
            fee,
            bps,
            entry,
            exit,
        })
    }

    fn settle(&self) -> String {
        let buy = self.entry.sweep(self.wanted);
        let sell = self.exit.sweep(buy.size);
        if sell.size != buy.size {
            return format!("open {} {}", buy.size, buy.size - sell.size);
        }
        // Max intermediate <= 2 * 10^15 * 10^6 * 100 * 1000, well within i128.
        let gross = (sell.amount - buy.amount) * self.multiplier;
        let turnover = (sell.amount + buy.amount) * self.multiplier;
        let cost = (turnover * self.bps + 9999) / 10000 + 2 * buy.size * self.fee;
        let impact = ((buy.amount - self.entry.levels[0].0 * buy.size)
            + (self.exit.levels[0].0 * buy.size - sell.amount))
            * self.multiplier;
        format!(
            "closed {} {} {} {} {} {} {}",
            buy.size,
            buy.touched,
            sell.touched,
            gross,
            cost,
            gross - cost,
            impact
        )
    }
}

fn run(text: &str, workers: usize) -> Outcome<Vec<String>> {
    let lines: Vec<_> = text.lines().take(100_001).collect();
    if lines.is_empty() || lines.len() > 100_000 || !(1..=32).contains(&workers) {
        return Err("batch bounds");
    }
    thread::scope(|scope| {
        let mut handles = Vec::new();
        for chunk in lines.chunks(lines.len().div_ceil(workers)) {
            handles.push(scope.spawn(move || {
                chunk
                    .iter()
                    .map(|line| Trial::parse(line).map(|trial| trial.settle()))
                    .collect::<Outcome<Vec<_>>>()
            }));
        }
        let mut out = Vec::with_capacity(lines.len());
        for handle in handles {
            out.extend(handle.join().map_err(|_| "worker failure")??);
        }
        Ok(out)
    })
}

fn main() -> Outcome<()> {
    let mut text = String::new();
    let max = 64 * 1024 * 1024;
    io::stdin()
        .take(max + 1)
        .read_to_string(&mut text)
        .map_err(|_| "read failure")?;
    if text.len() as u64 > max {
        return Err("batch too large");
    }
    let n = thread::available_parallelism().map_or(1, |x| x.get().min(16));
    let rows = run(&text, n)?;
    println!("{}", rows.join("\n"));
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sweep_prices_and_cost_rounding() -> Outcome<()> {
        let t = Trial::parse("3 100 2 1 2 100 1 102 3 2 105 2 104 1")?;
        assert_eq!(t.settle(), "closed 3 2 2 1000 19 981 500");
        Ok(())
    }

    #[test]
    fn no_credit_for_unsupported_liquidation() -> Outcome<()> {
        let t = Trial::parse("9 1 0 0 1 10 6 1 11 2")?;
        assert_eq!(t.settle(), "open 6 4");
        Ok(())
    }

    #[test]
    fn malformed_books() {
        for line in [
            "1 1 0 0 2 10 1 9 1 1 20 1",
            "1 1 0 0 1 10 1 2 20 1 20 1",
            "1 1 0 0 1 10 0 1 20 1",
            "1 1 0 0 1 10 1 1 20 1 1",
            "1 1 0 0 1 10 1 1",
            "1 5 0 0 1 10 1 1 20 1",
        ] {
            assert!(Trial::parse(line).is_err());
        }
    }

    #[test]
    fn schedules_are_identical() -> Outcome<()> {
        let text = "5 1 1 2 1 9 7 1 10 2\n1 1 1 2 1 10 1 1 9 1\n".repeat(500);
        assert_eq!(run(&text, 1)?, run(&text, 8)?);
        assert!(run(&text, 0).is_err());
        assert!(run(&text, 33).is_err());
        Ok(())
    }
}
