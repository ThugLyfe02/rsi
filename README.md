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
progress and retries. The consumer reconnects on transport failures. readiness(db,generation)
requires 10,000 unique decisions and at least 99.99% observed route agreement.
It never activates a policy. Agreement measures routing parity only. A useful
change may intentionally disagree and needs separate outcome review.

## Native signed shadow lane

Keep this lane in a different database from the demo. Only the trusted importer
should write policy history. Use dedicated service accounts, off-host key storage
and a separate verifier system. Deployment, key provisioning and access controls
are external. The CLI alone cannot enforce physical isolation. Never give a
proposal generator write access to the verifier checkout, ledger or signing key.
Run the native binary in a worker without access to holdout or production state.

    python3 -m pip install -r requirements.txt
    cargo test --offline --locked --manifest-path engine/Cargo.toml
    cargo build --release --offline --locked --manifest-path engine/Cargo.toml
    python3 telemetry.py < observations.jsonl > train.json
    python3 native.py propose policies.db train.json > request.json

Each line is an observation such as
`{"id":"q","bucket":3,"route":"primary","success":1,"tokens":120,"ms":42}`.
Supply both primary and secondary per ID. Conflicts and incomplete pairs fail
the entire batch. Keep a stable ordinal bucket mapping. Adjacent buckets incur
100 loss units per route change. One extra success saves 10,000 units, token
and latency differences are clipped separately to ±500. Changing a bucket
costs 500 units or one million below 30 observations. The Rust chain solver
optimizes this objective exactly using two prefix states. This objective differs
from the Python annealing experiment. Neither objective decides acceptance.

On the verifier, provision a **raw 32-byte Ed25519 private key** outside Git
and preserve the ledger across runs. Transfer only request and train files.
Collect independent holdout observations locally. Run from trusted sources.

    python3 referee.py ledger.db request.json train.json hidden.json /secure/policy.key > decision.json

Return the signed packet only. On the importer, pin the matching raw 32-byte
public key through an independent configuration channel.

    python3 native.py apply policies.db decision.json /trusted/policy.pub

Both accept and reject advance the chain. Reapplying the tip is idempotent.
Archive packets in order, one per line. Preserve the current packet fingerprint
from native.tip in a separately protected store. To restore policy state only:

    python3 recover.py archive.jsonl /trusted/policy.pub "$CHECKPOINT" restored.db

Recovery requires a new destination. It does not restore verifier replay
history, stream offsets, or counters. Back those up separately. Never reset
the verifier ledger to retry failed evaluations. The bridge reads local SQLite
history and assumes its integrity after import. The breaker returns the legacy
route after three consecutive disagreements and continues measuring the raw
candidate until 100 consecutive matches. Results remain shadow-only.

## Checks and package staging

Run python3 proofs.py with libz3 installed. The SMT lemmas check the recurrence,
arithmetic bounds and rejection model. They do not establish implementation
equivalence. python3 audit.py checks a narrow set of Python AST patterns.
The independent runner, pinned keys and release review remain necessary.

CI uses the committed host workspace lock and uploads it for review.
Both workspaces use locked dependencies. Review lock changes before
local staging with python3 package.py. The noarch package contains the demo
controller, monitor, bridge and guest. The native host, worker, verifier and
Redis client remain external. Use separate offline release keys. Review build
provenance and tests first. Signing attests only file identity and revision.

    python3 release.py sign "$ARTIFACT" "$REVISION" /secure/release.key artifact.json
    python3 release.py verify "$ARTIFACT" "$REVISION" /trusted/release.pub artifact.json

Pin the expected revision externally and protect verified bytes until use.
CI exercises ephemeral signatures and Pixi resolution in a local test channel.
Production publication, Sigstore integration and automatic rollout are disabled.

## Live training stream and verifier isolation

Use a fresh per-epoch stream namespace (dedicated Redis database) and SQLite
file. Set REDIS_URL for a scoped read-only consumer. Publish one JSONL-format
observation per Redis entry in the json field on rsi:training. Run
`python live.py listen epoch.db`. Export via
`python live.py snapshot epoch.db > train.json`. Export once per epoch.
Only complete pairs are included. Duplicate events are idempotent and the
first valid value is retained on conflict. Inspect the quarantine table
before evaluation. A snapshot above 100,000 pairs fails. Neither Redis
credentials nor a real production data source are provisioned by CI.

The Linux referee CLI requires libseccomp.so.2. It applies process resource
limits, closes extra descriptors and denies networking and process creation
before reading evaluation inputs. Use a dedicated single-threaded account
with restricted filesystem access. The Python library entry point alone
does not install a sandbox. This filter does not isolate filesystem paths.

## Sigstore evidence

Main-branch verification runs a separate, checkout-free signing job after
both build jobs pass. Its short-lived GitHub identity signs the package and
checksum list with Cosign. No package is deployed. Download the
verified-sigstore-package artifact into a clean directory. Supply the expected
commit independently in EXPECTED_SHA and run the following from that directory.

```bash
set -euo pipefail
for f in *.conda SHA256SUMS; do
  cosign verify-blob --bundle "$f.sigstore.json" \
    --certificate-identity 'https://github.com/ThugLyfe02/rsi/.github/workflows/check.yml@refs/heads/main' \
    --certificate-oidc-issuer https://token.actions.githubusercontent.com "$f"
done
sha256sum --check SHA256SUMS
test "$(cat REVISION)" = "${EXPECTED_SHA:?}"
```
