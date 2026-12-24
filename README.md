# RSI | Offline routing laboratory

This prototype learns a 16-bit routing policy from paired telemetry. Bit i selects
the secondary implementation for bucket i. The active policy is local shadow
state only. There is no production actuator, automatic merge or model API.
The three role templates in prompts.toml are optional configuration for an
external orchestrator. No LLM is needed for replay.

## Reproduce

Use Python 3.11+ from the checkout root.

    python3 -m unittest -v
    python3 factory.py :memory: demo
    python3 factory.py lab.db run train.json hold.json
    python3 factory.py lab.db status
    python3 factory.py lab.db rollback

Each input is a JSON array. Example row:

    ["opaque-event-id", 3, 0, 120, 42, 1, 88, 37]

Fields are unique event ID, fixed bucket 0–15, primary success (0/1), tokens,
milliseconds, then the same three measurements for the secondary. Measure both
on the same input without side effects. Use independent fresh splits each round.
Keep raw sensitive data out. The database stores a failing row on regression.
A failed gate consumes the batch. Malformed transactions roll back. Only the
most recent acceptance can be undone immediately. Keep the database private.
Receipt hashes link history but do not authenticate it.

## Search and verification

The training loss is mean failure plus 0.01 times each mean log(1+tokens)
and log(1+ms), plus 0.002 per enabled bit. Eight periodic replicas use
single-spin Metropolis moves with Suzuki–Trotter coupling
J = −log(tanh(βΓ/8))/2. The archive retains the lowest energy by policy
size and distance from the incumbent. The exact independent-bit solution
is also entered. It dominates on this additive problem. The sampled mask
is recorded for comparison. This is classical simulation. Neither physical
energy consumption nor a quantum speedup is measured.

Only one train-selected policy sees holdout per round. Every changed bucket
needs 30 observations. Any individual success loss or increase in either cost
vetoes acceptance. Mean paired success gain must exceed
sqrt(2 log(100 t(t+1))/n) at history index t. This spends at most 0.01
total one-sided error under independent representative fresh observations
and fixed proposals conditional on prior history. Repeated IDs are blocked.
Correlated rows, relabeling, selection bias or drift invalidate that assurance.
The demo uses designed synthetic data to exercise transitions only. The gate
runs in-process and assumes a trusted operator. It is not an air gap or proof
of future performance.

## Component and bridge

    rustup target add wasm32-wasip2
    cargo build -p router --target wasm32-wasip2 --release
    cargo build -p rsi-host
    python3 smoke.py

Use only trusted build outputs. An empty linker grants no host interfaces.
Each decision gets a fresh store, fuel limit and resource limits. Compilation
itself requires external process limits. For a single Redis Streams consumer,
install redis-py, set RSI_DB to the initialized database and REDIS_URL to
a scoped TLS endpoint, then run python3 bridge.py from the checkout root.
Grant access only to rsi:requests, rsi:results and rsi:cursor. Send a field
named json containing, for example:

    {"version":1,"type":"TaskRequest","id":"test-01","bucket":3,"legacy":false}

AnomalyEvent uses the same shape. Replayed IDs return the original decision.
Consume ActionResult by ID with downstream deduplication. Run one consumer
per cursor and retain the stream until processed. A component failure pauses
progress and retries. Restart on connection failures. readiness(db,generation)
requires 10,000 unique decisions and at least 99.99% observed route agreement.
It never activates a policy. Agreement measures routing parity only. A useful
change may intentionally disagree and needs separate outcome review.

## Release boundary

After generating and reviewing Cargo.lock, run python3 package.py on Linux
with rattler-build installed. This stages an unsigned local .conda containing
Python sources and the component. The native host and Redis client remain
external. Use an empty output path. No release is authorized by the checksum.
Dependency locking, independent verifier infrastructure, AST auditing,
formal proofs, native Rattler solve/install, Sigstore verification, and live
integration validation are outstanding. Keep automatic publication disabled.
