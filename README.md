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
local staging with python3 package.py. The Linux x86-64 package contains the planner, native optimizer,
Wasmtime host, guest, benchmark, federation and stream clients. The isolated verifier
remains external. Use separate offline release keys. Review build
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

## Adaptive portfolio research

Use this optional training-only planner on an initialized signed database. It
reads the existing native proposer and returns a single proposal or null.
The verifier still owns every acceptance. Keep holdout data off this machine.

    python retention.py memory.db routing-v1 epoch01.json epoch02.json > memory.json
    python portfolio.py policies.db current.json previous.json /trusted/local.pub "$HEAD_DIGEST" \
      --memory memory.json --changes 4 --budget 512 > decision.json

HEAD_DIGEST is an independently trusted fingerprint of the latest signed packet.
Use a consistent domain and bucket definition. Use disjoint IDs for current and
historical observations. Use previous.json from a representative prior epoch.
Keep memory.db private. It stores up to 256 raw observations per bucket plus
growing ID hashes for deduplication. Archive each completed training epoch only
after planning. A new domain needs a new database.

For a donor system add the following optional arguments to the planner command.

    --donor accepted.json /trusted/donor.pub "$DONOR_DIGEST" mapping.json

A mapping such as [[0,8],[2,9]] translates source buckets 0 and 2 to local
buckets 8 and 9. Review route semantics and success definitions before mapping.
The donor packet is pinned and verified. Only its route choices are transferred.
A mapped choice needs independent local evidence. Never use donor outcomes as
local evidence. No live credentials or production actions are involved.

### Reading the decision

1. The chain check authenticates each policy receipt against an external tip.
2. Donor translation rejects non-bijective mappings and unaccepted decisions.
3. Paired replay counts wins and losses on matched observations.
4. Resource attribution totals token and millisecond savings against the parent.
5. Tail analysis measures p95 of paired latency differences by bucket.
6. Mixture monitoring abstains above 0.25 total variation distance.
7. Gain monitoring vetoes a bucket when observed gain falls by over 20 points.
8. Confidence screening applies a one-sided Hoeffding margin across 16 flips.
9. Historical replay rejects even one observed resource or success regression.
10. Persistent memory keeps bottom-hash samples and high-disagreement examples.
11. Composition combines supported changes from multiple candidate policies.
12. A change budget limits how many buckets may switch at once.
13. The Pareto frontier compares net wins, token savings, time savings and churn.
14. The next sampling plan allocates an exact integer budget using uncertainty
    and drift. These are suggested observation counts, not spending authority.
15. A deterministic report digest binds inputs, alternatives and measured effects.

The planner prioritizes observed net wins, then token and time savings, then
fewer changes. It assumes independent route outcomes without shared capacity
effects. The margin is a training heuristic for representative independent pairs,
not a release guarantee. The memory sample is deliberately biased and excluded
from drift estimates. The report digest detects changes only against a trusted
copy. It is not signed by the verifier. The optional planner is not a mandatory
gate for direct native proposals.

If request is null, gather fresh observations using next_samples. Otherwise
extract only request and submit it via the signed referee workflow above.
For example, jq -e '.request // empty' decision.json > request.json exits
unsuccessfully on abstention. Never submit a stale request after an abstention.

## Private longitudinal benchmark (0.2.0)

The code and fixtures in this repository are public. Keep every real input,
database, registry, key and report on private storage outside the checkout.
Run the installed commands from "$CONDA_PREFIX/share/rsi" on Linux x86-64
with glibc 2.39 or newer. The package includes the Rust engine and Wasmtime
host. CI runs Python in isolated mode outside the checkout and exercises both.
The signed verifier and its key stay on a separate system.

### Node lifecycle

Assign each installation a pseudonymous system ID, a frozen contract ID and
a separate benchmark key. A contract defines task success, time units,
timeouts, primary/secondary implementations and the bucket mapping. Rotate
the contract and start a new namespace if any of these change. Score both
routes on the same input without production side effects. Count timeouts as
failures and include their cost. Exclude secrets, personal identifiers and
raw task payloads. System examples include parser equivalence on replayed
paper signals, document field extraction on synthetic forms and routing on
mock service requests. Never pool incompatible outcomes into one score.

    umask 077
    python benchmark.py /private/node.db watch /private/epochs node_a routing_v1
    python federation.py publish /private/node.db /private/outbox /keys/node_a.raw --watch

Run these as separate supervised processes. Start publication after the first
epoch commits. Use a dedicated raw 32-byte Ed25519 private key, separate from
release and policy keys. Stage each disjoint training file in the same private
filesystem then atomically rename it to 1.json, 2.json and so on. Each file
contains 64–100000 standard paired rows. The telemetry.py and live.py snapshot
commands above can produce these files. Never reuse a snapshot or feed sealed
verifier data to a benchmark. Stop and investigate rejected input. The process
resumes at the last committed epoch after correction. Store a protected backup
of SQLite and an external copy of the signed head to detect whole-database rollback.

Epoch one initializes memory. Epoch two plans from a representative reference
and current data. Later epochs evaluate the *previous* proposal before learning.
The interval assumes independent representative observations and spends
0.05 across epochs within one node. Correlation or adaptive data selection can
invalidate it. The benchmark searches all single-bucket flips via the portfolio
planner. A qualifying challenger changes only a simulation. Regressing buckets
in the simulated champion revert to the fixed primary baseline. No results
write to native policy history or replace the independent holdout gate.
The local baseline field always scores the incoming champion before repair.
The latest raw epoch, bounded case memory, ID hashes and report history persist.
ID hashes and reports grow with usage. Budget storage accordingly.

Add --donor PACKET PUBLIC DIGEST MAP to watch using the signed policy format
above. The donor-only proposal is frozen in parallel for the following epoch.
Inspect transfer.versus_parent and transfer.versus_local separately. A donor
beating the incumbent may still lose to local search. It never auto-activates.

### Private exchange

Use an access-controlled replication channel to mirror only the outbox into
the hub's inbox. Give each producer write access only to its own directory.
Configure the collector with a trusted registry such as:

    {"node_a":{"public":"/keys/node_a.pub","contract":"routing_v1"}}

    python federation.py sync /private/hub.db /private/inbox /keys/registry.json --watch
    python benchmark.py /private/hub.db summary

The hub accepts consecutive signed packets and advances independent cursors.
A malformed stream is blocked at that epoch while other systems continue.
Repair the offending file from the source archive. The next poll resumes.
Each source exports aggregate paired outcomes, resource deltas, pseudonymous
labels and chain commitments only. These aggregates are sensitive and are
not differentially private. Signatures attest origin, not measurement truth.
Summary reports net successes per 1000 observations, latest and cumulative,
plus regression counts and measured compute deltas. Do not interpret saved
milliseconds as wall-clock speedup or token savings as booked revenue.
No cloud storage, external accounts or live producers are provisioned here.

## Scorpion read-only bridge

scorpion_shadow.py replays first-parent Git history. A full file manifest
is the reference for each incremental diff. The reference always reseeds
the next step. Mismatches suppress trends and fail the job. Median times
use three alternating trials. Each consecutive 64 revisions forms a local
benchmark epoch. The latest four complete epochs plus the unfinished tail
are rebuilt from source history each time. Counts across runs overlap.
A source revision is a sample, not each timing repeat. No path or source
text is included in the output. Only Git object metadata is examined.

Velocity is the difference between late and early median savings divided
by the number of revision intervals between the window centers. At least
16 transitions are required. Positive means incremental time savings grew
in this replay. Revision mix, runner noise and tree size confound this metric.
It does not establish policy improvement, financial returns or live latency.
No truncated epochs are promoted. The ledger is rebuilt, not a production
telemetry database. Each workflow also preserves per-run aggregate artifacts.

scorpion_alerts.py uses the MFF historical loader and its canonical message
renderer to check ticker, side, strike, bid and expiry round trips. This is
a parser consistency check, not a claim about parsing original messages.

The trend step reads the previous successful main run's evidence with a
read-only Actions token, checks its digest and carries up to 365 run records.
It never executes archived files. Derive per-day trends from the median
pairwise slope over at most 30 UTC dates. Latest run per day wins. At least
three distinct days are necessary. Count distinct source heads separately.
Repeated workloads are timing measurements, not additional independent
alerts or evidence of trading improvements. Retention depends on GitHub
Actions artifact availability. Restore missing history before resuming.

## Private Scorpion observation (0.2.1)

The package now includes paper_shadow.py and scorpion_paper.py. Run on an
operator-owned private Linux service with an approved MFF checkout. Keep the
database and configuration outside source control. No secret-bearing jobs
belong in public CI. The worker uses GET requests only. No trading or Discord
write interface exists. This version polls snapshots, not every exchange tick.

    python scorpion_paper.py observe /trusted/scorpion-mff-stack /private/config.json /private/ledger.db /private/book.json --watch

Provide APCA_API_KEY_ID and APCA_API_SECRET_KEY for a dedicated Alpaca paper
account and SCORPION_DISCORD_BOT_TOKEN for an authorized bot with channel read,
message history and content access. Use an operator-managed secret store.
SIP and OPRA subscriptions are required for their respective watchlists.
Use the verified Options King channel ID and authorized author ID as strings.
The starting message cursor must precede the first relevant entry. Only entry
metadata is retained. Exits are linked to the original signal via the book.
Edits, embeds, deletion tracking and other channels are outside this adapter.

    {"account":"PAPER_ACCOUNT_ID","channel":"CHANNEL_ID","author":"AUTHOR_ID","after_message":"PRIOR_MESSAGE_ID","start":"2026-12-01T00:00:00Z","stocks":["SPY"],"options":[]}

Supply an independent strategy order journal. For example, a stock fill uses:

    {"flat_at_start":false,"complete":false,"orders":{"BROKER_ORDER_ID":{"signal":"ENTRY_MESSAGE_ID","strategy":"variant_v1","side":"buy","symbol":"SPY","underlying":"SPY","multiplier":1}},"fees_by_activity":{"FILL_ACTIVITY_ID":"0.00"}}

Only set the two flags true after reconciling the full paper history, including
fees, corrections and starting inventory. Atomically replace book.json to
update mappings. Use different strategy IDs for different policy versions.
Options require standard 100-share contracts and the exact OCC symbol per
broker order. Check expiry and contract adjustments independently. The worker
checks underlying, strike and right. It cannot infer order ownership. Exclude
short selling, assignment, exercise, corporate actions, transfers and other
non-fill changes. Stop and reconcile before reporting if any occur.
A partial page, missing mapping or missing basis suppresses affected results.
Missing fees suppress the strategy's net P&L. Only realized USD results are
shown. Open positions are not marked to market. The per-day slope describes
realized P&L on exit dates only. It is not risk-adjusted or causal.
Midpoint cost uses only quotes timestamped at or before the fill within five
seconds. Check coverage separately. No interpolation or delayed substitution.
During closed markets stale quote warnings are expected. The process retries
with backoff and commits each page with its cursor. Protect private logs and
retain a backup. Repeated provider errors require operator review.

## Research and reconciliation in 0.3.0

Use a dedicated, long-only, flat-start paper account. The private worker
compares quantities reconstructed from all recorded fills with the independent
paper positions endpoint. Any discrepancy, missing feed or unfinished page
blocks the account report. This cannot detect offsetting missing fills or
replace reconciliation of fees and adjustments. The worker retries reads,
never creates remedial trades. After three consecutive provider failures,
three successful polls are required for recovery. Monitor status.json,
incidents and fault_edges. Only error classes and counts are stored there.

### Decision evidence

Add an optional decisions object to private book.json keyed by the original
entry message ID. The producer supplies one choice per signal. For example:

    {"decisions":{"123":{"strategy":"alpha_v1","symbol":"XYZ","action":"skip","reason":"spread","quantity":3,"horizon":300}}}

Retain the existing orders and fees_by_activity fields. A decision is
immutable after registration. Use take or skip and 60, 300 or 900 seconds.
Select the instrument in the watchlist. Option plans require ISO expiry,
matching strike, underlying and right. Coverage in status.json distinguishes
unregistered signals from registered plans and missing observations.
The clock starts at worker registration. This is a forward test of the
submitted plan. It cannot reconstruct the original signal price retrospectively.

The first ask within 15 seconds of registration and first bid within
15 seconds after the horizon define a hypothetical long trade. Wait another
15 seconds for delivery. Missing evidence is recorded and never zero-filled.
The model ignores depth, queue priority, fees, exercise and market impact.
Fixed-horizon marks on submitted quantities are separate from FIFO realized
paper returns. A skip has zero chosen exposure. A take has zero exposure
in its skip alternative. Positive alternative delta favors the other action.
For matched buys, target exposure plus sizing and entry price effects equals
the gross fill mark. A fresh ask at each fill splits price effects into timing
and residual. These are accounting identities, not causal estimates. A late
journal or fill can leave attribution incomplete. The frozen first evaluation
is retained for audit. Never treat these correlated windows as additive P&L.

Report spread regimes at entry using spread divided by ask, with 0.5% and
2% boundaries. Monitor the latest five daily average chosen basis-point
outcomes versus the preceding five within each strategy, regime and horizon.
A negative and deteriorating recent window triggers a research flag. Research
allocation is a suggested integer observation budget, never capital. The
economics table stores changed cumulative snapshots. Keep economic_head on an
independent trusted system to verify history with verify_economics. Local
hashes alone do not protect against a malicious writer.

### Cross-system directory

    python exchange.py local.db registry.json current.json prior.json 0 memory.json

Each registry entry is a locally chosen name mapped to enabled (boolean),
packet (signed donor policy path), public (pinned public key path), checkpoint
(trusted digest) and mapping (source/target bucket pairs). The final memory
argument is optional. The integer parent must match the local signed active
mask. Disabling an entry revokes its use in future searches. The directory
compares signed proposals against local paired training data and historical
cases, ranks supported candidates, and stores deduplicated assessments.
It never installs code or promotes a policy. Use the independent verifier
with fresh holdout data for any proposed change.

0.3.1 persists provider quarantine through worker restarts. It freezes new
plans after polling, excludes fills preceding the first usable offer, stores
private evidence for scored scenarios, and recomputes core proxy values on
startup. If replay validation fails, restore independently verified evidence
before restarting. This is a new dataset format. Keep earlier experimental
databases separate. Never delete a production ledger to reset a failed check.

## Private replay and challenger tournaments in 0.4.0

Run `python arena.py journal.sqlite config.json` on a private journal snapshot with
the worker's events and tape tables. The reader takes a single SQLite snapshot.
Keep the journal, reports and keys outside Git and CI. Use separate OS users,
private directories and a read-only mount for the journal. Collection adds a
size and receipt record per observed poll. Plan storage and rotate snapshots
before disk exhaustion. There is no retroactive reconstruction of missing depth.

Example research config with illustrative assumptions only. Verify size units
for the actual feeds before interpreting simulated amounts.

```json
{
  "strategy":"A", "start":1767225600, "split":1769904000, "end":1772323200,
  "model":{"sip_size_unit":1,"opra_size_unit":1,"latency_ms":100,
           "fee_micros":10000,"slippage_bps":10}
}
```

Intervals are half-open UTC epoch seconds. For each frozen decision we use the first
sample with exchange and receipt clocks after modeled arrival, within 15 seconds,
at most five seconds old. Long-only gross uses ask to bid. Fees are micros of USD
per unit per side. Partial entry is allowed. Insufficient exit depth, unknown size,
missing quotes and fold spillover are counted outside scored cases. No extrapolation
to full depth, portfolio returns, queue priority or actual fill probability.
Identical decision evidence fails closed. The sampled tape is not tick history.

The default run derives at most 32 spread-cap repairs from train losses and
compares them to the original take/skip choices on a later interval. Only
abstention is possible. The cap uses rounded-up spread basis points at entry.
Each fold requires 90% coverage, five UTC days, three changed decisions,
more winning than losing days and positive improvement excluding the strongest
day. These are screening rules, not statistical significance. Store the
proposal and its rollback with the immutable training snapshot. No auto-deploy.

* To sign, set key to a private Ed25519 key file (raw 32 bytes). For export,
  set export to an object containing the signed proposal, its pinned public
  key path as public, and source name. Share only the resulting policy envelope.
  On the recipient add donors keyed by source with enabled true, packet,
  pinned public key path as public, and pin equal to trust.fingerprint of the
  approved packet body. A donor needs local evidence and must beat eligible
  local repairs on validation net and best-day-excluded gain to displace them.
* To allocate research cents set budget and receipts keyed by experiment.
  Each receipt needs measured cents per trial, limit, and a validation score
  from the board. Only trusted operator receipts belong here. Allocation
  discounts repeated trials and returns unused cents. It cannot spend money.
* Custodian only, use a physically separate later journal inaccessible to
  researchers. With the same strategy/model and new start/end, use pin_only
  true once to commit the partition digest independently. For verification
  remove pin_only and set custody to an object containing pin, signed envelope
  as proposal, operator-pinned public key path as public, and persistent SQLite
  path as ledger. Keep that file writable only by the custodian. Reuse of the
  same pin fails. The verdict omits individual outcomes. Restrict configs and
  process access externally. Changing partitions or resetting the ledger defeats
  the one-use protocol. No hosted custody service is provisioned by this CLI.
