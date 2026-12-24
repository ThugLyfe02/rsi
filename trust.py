"""Detached Ed25519 envelopes. Supply pinned keys from outside the checkout."""
import hashlib
import json
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey


def canonical(body):
    return json.dumps(body, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def fingerprint(body):
    return hashlib.sha256(canonical(body)).hexdigest()


def seal(role, body, private):
    packet = {'role': role, 'version': 1, 'body': body}
    key = Ed25519PrivateKey.from_private_bytes(Path(private).read_bytes())
    return dict(packet, signature=key.sign(canonical(packet)).hex())


def authenticate(role, envelope, public):
    packet = dict(envelope)
    signature = bytes.fromhex(packet.pop('signature'))
    Ed25519PublicKey.from_public_bytes(Path(public).read_bytes()).verify(signature, canonical(packet))
    if packet['role'] != role or packet['version'] != 1:
        raise ValueError('wrong signature domain')
    return packet['body']
