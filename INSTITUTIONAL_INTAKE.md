# Scorpion institutional research proposal intake

This is a research request inbox, not a live routing or trading policy. Only
detached Ed25519 packets from the independently provisioned Scorpion proposal
issuer are admitted. The packet role, schema, content digest, sequence, chain
parent, unique evidence and bounded candidate configuration are validated.
The local immutable SQLite registry consumes one signed proposal at a time.
No routing mask, order, agent tool or execution capability is changed.

Provision a private directory outside Git and transfer the signed packet and
pinned public key over approved private transport. Then:

    python institutional_intake.py --packet /private/proposal.json \
      --public-key /private/issuer.pub --db /private/requests.sqlite

A successful response is a pending research request, never a strategy
qualification. A separate independently reserved, fresh experiment is required.
No automatic transport or production deployment is provided.
