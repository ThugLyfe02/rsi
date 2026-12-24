# RSI 0.5 private research

The observer is still GET-only. Keep the worker and canary on one private
host, and the custodian on a second host with no broker credentials.
The offline discovery process receives a separate historical copy. Never
give it access to the held-out journal, the verdict key, or the custody ledger.
The example dates and fee assumptions below are placeholders for offline tests.

## Replay an authorized depth feed

The collector accepts one JSON event per line from a licensed adapter.
It expects a contiguous per-venue, per-symbol sequence within a session.
Normalize global sequence feeds before ingestion, preserving source evidence
outside this store. Prices are millionths of USD. Sizes are individual
shares or contracts. Each change replaces the absolute quantity at a price.
Zero deletes an existing level. Start each session with a two-sided snapshot.
Use a new session identifier after resets. Do not synthesize depth from SIP
or OPRA top-of-book polls.

```json
{"venue":"X","symbol":"XYZ","session":"day1","sequence":1,"exchange_us":999900,"received_us":1000000,"snapshot":true,"bids":[[990000,4]],"asks":[[1000000,4],[1010000,6]]}
{"venue":"X","symbol":"XYZ","session":"day1","sequence":2,"exchange_us":1999900,"received_us":2000000,"snapshot":false,"bids":[[990000,10]],"asks":[]}
```

Build with `cargo build --manifest-path engine/Cargo.toml --release --locked`.
In a private directory use `umask 077` and run
`python depth.py import depth.db < history.jsonl`. For a continuous normalized
stream use `capture` instead. It stamps local receipt time and ignores supplied
receipt time. Monitor stdout for quarantined updates and request a new
snapshot from the source. Failed framing stops the reader. No live adapter
or provider credentials are bundled. Each frame persists both reconstructed
ladders. Measure disk growth and rotate by session before sizing a host.

Pass requests to `python depth.py replay depth.db --verify` as JSON lines.

```json
{"venue":"X","symbol":"XYZ","session":"day1","start_us":1000000,"delay_us":0,"duration_us":1000000,"max_age_us":500000,"size":6,"multiplier":1,"fee_micros":10,"slippage_bps":2}
```

Closed settlements contain quantity, entry and exit levels touched, gross,
costs, net and incremental depth impact in USD micros. Impact is already
included in gross. Open results contain entered and unclosed quantity only.
Each request is an independent hypothetical sweep. There is no shared liquidity
depletion across requests, hidden liquidity model or queue priority simulation.
The depth experiment is separate from the top-of-book policy tournament.
Pin a trusted head outside the database before running `depth.py audit depth.db`
with a JSON object containing key (venue, symbol, session array) and expected
(final frame digest). Frame auditing covers accepted frames, not incidents.

## Run the signed policy experiment

Use Python 3.11+ with cryptography installed. Generate independent Ed25519
keys using your deployment key manager. Files contain raw 32-byte values.
Store the private signing-key in a protected credentials directory for
each signer. Pin public keys independently. Do not store key material in Git.
Use absolute paths for all config values. Example discovery config follows.

```json
{
 "journal":"/private/train.db","ledger":"/private/lab.db","output":"/private/result.json",
 "strategy":"A","start":1767225600,"split":1769904000,"end":1772323200,
 "model":{"sip_size_unit":1,"opra_size_unit":1,"latency_ms":100,"slippage_bps":10,"fee_micros":10000}
}
```

1. Run `campaign.py discover lab.json` with CREDENTIALS_DIRECTORY set.
   Optional donors use arena.py's signed donor format. A null packet is an
   abstention. Transfer only the packet field, never lab diagnostics.
2. On the verifier host use the same model and strategy, a later disjoint
   start/end, and distinct journal, ledger and output paths. Pin the partition
   with `campaign.py pin judge.json` before accepting a family. Put the digest
   in partition_pin. Set inbox to the packet file and research_public to
   the trusted lab public key. The signed roster is tested as one family,
   including the three spread strata. Use one immutable evidence partition
   per family. Avoid overlapping partitions or repeated peeking. Weekly
   sign tests assume independent block signs under the null. Holm correction
   does not remove serial dependence or adaptive selection between runs.
3. From a pinned clean checkout on a dedicated Ubuntu host, run
   `sudo bash deploy/stage-research.sh COMMIT custody`. Install the judge
   config and key under /etc/rsi-custody as config.json and signing-key.
   Keep writable state under /var/lib/rsi-custody and allow the service
   read access only to its input files. Start rsi-custody.service once.
   Use `campaign.py recover judge.json` with verifier_public to recover a
   committed envelope after output failure. Back up the ledger independently.
4. On the worker host run `sudo bash deploy/stage-research.sh COMMIT canary`.
   Put config.json in /etc/rsi-canary. Set inbox to the signed verdict file,
   verifier_public to the judge public key, journal to the worker ledger.db,
   status to its status.json, symbols to the observed symbol array and
   loss_limit_usd to a positive integer. Use separate ledger and output paths
   under /var/lib/rsi-canary. Create that directory mode 0700 owned by
   scorpion-shadow before activation. Run `campaign.py activate CONFIG`
   as scorpion-shadow then enable and start rsi-canary.timer.
5. Stage percentages are deterministic samples of completed shadow cases.
   Expansion requires a day, 100 paired cases and positive improvement after
   removing the best observation. Rollback ends evaluation, never changes a
   broker order. Disable the timer to stop sampling. Pin returned lineage
   heads externally and verify with `campaign.py verify CONFIG` using head.
   Compare weekly rate estimates only with stable case mix. The estimate is
   descriptive, excludes unpriced observations and is not realized profit.

Run `python -m unittest test_depth test_campaign test_research` for offline
qualification. The native differential tests require the release binary.
