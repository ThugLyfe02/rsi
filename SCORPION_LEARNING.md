# Scorpion research transfer (isolated, replay only)

This is the byte-identical portable receiver from Scorpion's Execution
Intelligence Genome. It accepts a signed, complete family snapshot of
preregistered paper experiments and closed-vocabulary diagnostic lessons.
It does not import profit as a model-routing label, alter an RSI native
policy, consume a production stream, run arbitrary prompts or deploy anything.
Use a dedicated SQLite path that is not policies.db, ledger.db, or an existing
worker database. This new module is intentionally not wired into deployment,
automated package publication, the live bridge, or the verifier.

After reviewing the Scorpion source and original independent capture, obtain
its family authority public key, configuration digest, latest chain tip and
trusted current receipt clock using independently controlled channels.

```sh
python -m pip install -r requirements.txt
python -m unittest test_scorpion_learning -v
python scorpion_learning.py transfer.json transfer.sig \
  --db private-scorpion-learning.db --authority "$SOURCE_PUB" \
  --config-pin "$FAMILY_PIN" --tip "$CURRENT_SOURCE_TIP" \
  --audience rsi --now-ns "$TRUSTED_RECEIPT_NS"
```

The signature is a lowercase hex Ed25519 signature over canonical JSON
`["scorpion.learning.v1", sha256(canonical_packet_bytes)]`, with no final
newline. The packet binds source configuration, source registry chain tip,
revision, audience, expiry, alpha charge census, campaign IDs as hashes,
closure and withdrawal status, evidence hashes and a closed set of lessons.
The issuer must preserve all prior trials, including rejected and abandoned
ones. The receiver checks ordering and revision, irreversible transitions,
terminal evidence identity, full alpha charge conservation, same-revision
equivocation, freshness, signature and exact independently supplied pins.
Synthetic packets are rejected unless an explicit isolated-fixture flag is
passed. Use real independent custody rather than marking fixture data real.

A new signed snapshot that withdraws a closed campaign removes its tasks from
the current replay-only agenda while preserving audit history. Revalidate the
latest independent source tip before using any old agenda; disconnected
recipients cannot observe later source withdrawals. A trusted signer could
still lie about what was captured, so the original evidence and external
anchors remain essential. No raw trades, account identifiers, weights, binary,
or strategy commands are transmitted. RSI must design its own independent
fresh evaluation for each replay suggestion, using its existing gates. This
interface intentionally contains no conversion to the factory's training or
success labels. The receiver is a research inbox, not a new actuator.
