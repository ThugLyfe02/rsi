"""Portable offline Scorpion learning receiver (also runnable in RSI).

No order, inference, routing-policy or code execution adapter exists here.
"""

import argparse
import hashlib
import json
import re
import sqlite3
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

SCOPE = "scorpion.learning.v1"
MAX_BYTES = 2**20
MAX_TTL_NS = 24 * 3600 * 10**9
AUDIENCES = ("rsi", "scorpion-hive")
CHECKS = {
    "completion_regression": "replay_completion",
    "cost_deterioration": "replay_cost_drift",
    "markout_deterioration": "replay_adverse_selection",
    "sparse_context": "collect_context_coverage",
    "drawdown_limit": "replay_settlement_drawdown",
    "cost_limit": "replay_execution_cost",
    "completion_limit": "replay_completion",
    "missed_session": "audit_capture_completeness",
    "invalid_evidence": "audit_signed_inputs",
    "support_breach": "audit_statistical_support",
    "synthetic_only": "rehearse_fixture_only",
    "insufficient_observations": "collect_forward_observations",
    "stress_cost_limit": "replay_cost_stress",
    "cash_margin_unmodeled": "audit_account_constraints",
    "external_cash_flow": "audit_external_flows",
    "study_rejected": "review_rejection",
    "operator_abandoned": "audit_campaign_abandonment",
}
DENY = {"orders_allowed": False, "promotion_allowed": False}
SHA = re.compile(r"[0-9a-f]{64}")
ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,159}")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(obj):
    return hashlib.sha256(canonical(obj).encode()).hexdigest()


def load(path):
    path = Path(path)
    require(path.is_file() and not path.is_symlink(), "invalid input")
    with path.open("rb") as f:
        raw = f.read(MAX_BYTES + 1)
    require(len(raw) <= MAX_BYTES, "oversize input")

    def unique(fields):
        obj = dict(fields)
        require(len(obj) == len(fields), "duplicate JSON key")
        return obj

    def nonfinite(_):
        raise ValueError("nonfinite JSON")

    return json.loads(raw, object_pairs_hook=unique, parse_constant=nonfinite)


def shape(obj, fields):
    require(type(obj) is dict and set(obj) == set(fields.split()), "unexpected fields")


def integer(x, lo, hi):
    require(type(x) is int and lo <= x <= hi, "invalid integer")


def hexstr(x, pattern=SHA):
    require(type(x) is str and pattern.fullmatch(x), "invalid identifier")


def message(packet):
    return canonical([SCOPE, digest(packet)]).encode()


def validate(packet):
    shape(
        packet,
        "version registry_id registry_config registry_tip revision issued_ns expires_ns audience synthetic alpha_cap_ppm alpha_spent_ppm campaigns purpose orders_allowed promotion_allowed",
    )
    require(packet["version"] == 1 and type(packet["version"]) is int, "unknown version")
    hexstr(packet["registry_id"], ID)
    hexstr(packet["registry_config"])
    hexstr(packet["registry_tip"])
    integer(packet["revision"], 1, 3072)
    integer(packet["issued_ns"], 0, 2**63 - 1)
    integer(
        packet["expires_ns"],
        packet["issued_ns"] + 1,
        min(2**63 - 1, packet["issued_ns"] + MAX_TTL_NS),
    )
    require(
        packet["audience"] in AUDIENCES
        and type(packet["synthetic"]) is bool
        and packet["purpose"] == "research_replay_only"
        and packet["orders_allowed"] is False
        and packet["promotion_allowed"] is False,
        "wrong scope",
    )
    integer(packet["alpha_cap_ppm"], 1, 50000)
    integer(packet["alpha_spent_ppm"], 1, packet["alpha_cap_ppm"])
    rows = packet["campaigns"]
    require(type(rows) is list and 1 <= len(rows) <= 1024, "invalid roster")
    previous = ""
    spent = 0
    for row in rows:
        shape(row, "plan_sha256 state alpha_ppm archive_tip report_sha256 source_status lessons")
        hexstr(row["plan_sha256"])
        require(previous < row["plan_sha256"], "duplicate or unordered plan")
        previous = row["plan_sha256"]
        integer(row["alpha_ppm"], 1, 50000)
        spent += row["alpha_ppm"]
        require(row["state"] in ("reserved", "closed", "abandoned", "withdrawn"), "invalid state")
        lessons = row["lessons"]
        require(
            type(lessons) is list
            and len(lessons) <= len(CHECKS)
            and all(type(x) is str and x in CHECKS for x in lessons)
            and lessons == sorted(set(lessons)),
            "invalid research lessons",
        )
        if row["state"] in ("closed", "withdrawn"):
            hexstr(row["archive_tip"])
            hexstr(row["report_sha256"])
            require(
                row["source_status"] == ("reject" if lessons else "review_only"),
                "incompatible source decision",
            )
            require(not packet["synthetic"] or "synthetic_only" in lessons, "synthetic laundering")
        else:
            require(
                row["archive_tip"] is None
                and row["report_sha256"] is None
                and row["source_status"] is None,
                "unclosed study has outcomes",
            )
            require(
                lessons == (["operator_abandoned"] if row["state"] == "abandoned" else []),
                "unclosed lessons",
            )
    require(spent == packet["alpha_spent_ppm"], "alpha census mismatch")
    require(len(canonical(packet).encode()) <= MAX_BYTES, "oversize packet")
    return packet


def verify(
    packet, signature, *, authority, config_pin, tip, audience, now_ns, allow_synthetic=False
):
    validate(packet)
    hexstr(authority)
    hexstr(config_pin)
    hexstr(tip)
    hexstr(signature, re.compile(r"[0-9a-f]{128}"))
    integer(now_ns, 0, 2**63 - 1)
    require(
        packet["registry_config"] == config_pin
        and packet["registry_tip"] == tip
        and packet["audience"] == audience,
        "wrong external pins",
    )
    require(packet["issued_ns"] <= now_ns < packet["expires_ns"], "expired or future transfer")
    require(not packet["synthetic"] or allow_synthetic is True, "synthetic transfer blocked")
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(authority)).verify(
            bytes.fromhex(signature), message(packet)
        )
    except InvalidSignature as exc:
        raise ValueError("transfer signature mismatch") from exc


def agenda(packet):
    """Closed vocabulary research tasks, never successful-route labels."""
    tasks = []
    for row in packet["campaigns"]:
        if row["state"] not in ("closed", "abandoned"):
            continue
        checks = sorted({CHECKS[x] for x in row["lessons"]})
        if not checks:
            checks = ["independent_forward_replay"]
        tasks.append(
            {"evidence": row["plan_sha256"], "checks": checks, "synthetic": packet["synthetic"]}
        )
    return {
        "status": "quarantine_replay_only",
        "source_tip": packet["registry_tip"],
        "tasks": tasks,
        **DENY,
    }


def receive(
    db_path,
    packet,
    signature,
    *,
    authority,
    config_pin,
    tip,
    audience,
    now_ns,
    allow_synthetic=False,
):
    """Transactionally retain each authenticated snapshot; never write RSI policy state."""
    verify(
        packet,
        signature,
        authority=authority,
        config_pin=config_pin,
        tip=tip,
        audience=audience,
        now_ns=now_ns,
        allow_synthetic=allow_synthetic,
    )
    path = Path(db_path)
    require(not path.is_symlink(), "unsafe receiver database")
    db = sqlite3.connect(path, isolation_level=None, timeout=30)
    try:
        db.executescript("""
        PRAGMA journal_mode=WAL;
        PRAGMA synchronous=FULL;
        CREATE TABLE IF NOT EXISTS inbox_config(singleton INTEGER PRIMARY KEY CHECK(singleton=1), pin TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS inbox(seq INTEGER PRIMARY KEY, payload TEXT NOT NULL, signature TEXT NOT NULL, hash TEXT UNIQUE NOT NULL);
        CREATE TRIGGER IF NOT EXISTS inbox_immutable BEFORE UPDATE ON inbox BEGIN SELECT RAISE(ABORT,'immutable inbox'); END;
        CREATE TRIGGER IF NOT EXISTS inbox_retain BEFORE DELETE ON inbox BEGIN SELECT RAISE(ABORT,'retain inbox'); END;
        CREATE TRIGGER IF NOT EXISTS inbox_config_immutable BEFORE UPDATE ON inbox_config BEGIN SELECT RAISE(ABORT,'immutable config'); END;
        CREATE TRIGGER IF NOT EXISTS inbox_config_retain BEFORE DELETE ON inbox_config BEGIN SELECT RAISE(ABORT,'retain config'); END;
        """)
        db.execute("BEGIN IMMEDIATE")
        pin = digest([authority, config_pin, audience, allow_synthetic])
        existing = db.execute("SELECT pin FROM inbox_config").fetchone()
        if existing:
            require(existing[0] == pin, "receiver identity changed")
        else:
            db.execute("INSERT INTO inbox_config VALUES(1,?)", (pin,))
        last = db.execute(
            "SELECT payload,signature,hash FROM inbox ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        h = digest([packet, signature])
        if last:
            prev = json.loads(last[0])
            # Authenticate the prior snapshot even when it has expired. Verify
            # at its issued time, not the current time; only new input must be fresh.
            verify(
                prev,
                last[1],
                authority=authority,
                config_pin=config_pin,
                tip=prev["registry_tip"],
                audience=audience,
                now_ns=prev["issued_ns"],
                allow_synthetic=allow_synthetic,
            )
            require(digest([prev, last[1]]) == last[2], "previous snapshot corrupted")
            if h == last[2]:
                db.commit()
                return agenda(packet)
            require(
                packet["revision"] >= prev["revision"] and packet["issued_ns"] > prev["issued_ns"],
                "rollback or stale snapshot",
            )
            old = {x["plan_sha256"]: x for x in prev["campaigns"]}
            new = {x["plan_sha256"]: x for x in packet["campaigns"]}
            require(old.keys() <= new.keys(), "trial history omitted")
            require(
                packet["alpha_cap_ppm"] == prev["alpha_cap_ppm"]
                and packet["alpha_spent_ppm"] >= prev["alpha_spent_ppm"]
                and packet["registry_id"] == prev["registry_id"]
                and packet["synthetic"] is prev["synthetic"],
                "family history changed",
            )
            for key, a in old.items():
                b = new[key]
                require(a["alpha_ppm"] == b["alpha_ppm"], "trial charge changed")
                transitions = {
                    "reserved": ("reserved", "closed", "abandoned", "withdrawn"),
                    "closed": ("closed", "withdrawn"),
                    "abandoned": ("abandoned",),
                    "withdrawn": ("withdrawn",),
                }
                require(b["state"] in transitions[a["state"]], "illegal trial transition")
                if a["state"] != "reserved":
                    require(
                        {k: v for k, v in a.items() if k != "state"}
                        == {k: v for k, v in b.items() if k != "state"},
                        "terminal evidence altered",
                    )
            if packet["revision"] == prev["revision"]:
                require(
                    {k: v for k, v in packet.items() if k not in ("issued_ns", "expires_ns")}
                    == {k: v for k, v in prev.items() if k not in ("issued_ns", "expires_ns")},
                    "same-revision equivocation",
                )
            else:
                require(packet["registry_tip"] != prev["registry_tip"], "revision without new tip")
        db.execute(
            "INSERT INTO inbox(payload,signature,hash) VALUES(?,?,?)",
            (canonical(packet), signature, h),
        )
        db.commit()
        return agenda(packet)
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("packet", type=Path)
    p.add_argument("signature", type=Path)
    p.add_argument("--db", type=Path, required=True)
    p.add_argument("--authority", required=True)
    p.add_argument("--config-pin", required=True)
    p.add_argument("--tip", required=True)
    p.add_argument("--audience", choices=AUDIENCES, required=True)
    p.add_argument("--now-ns", type=int, required=True, help="trusted receiver clock")
    p.add_argument("--allow-synthetic", action="store_true", help="isolated rehearsal only")
    args = p.parse_args()
    require(args.signature.is_file() and not args.signature.is_symlink(), "invalid signature input")
    with args.signature.open("rb") as f:
        signature = f.read(129).decode()
    result = receive(
        args.db,
        load(args.packet),
        signature,
        authority=args.authority,
        config_pin=args.config_pin,
        tip=args.tip,
        audience=args.audience,
        now_ns=args.now_ns,
        allow_synthetic=args.allow_synthetic,
    )
    print(canonical(result))


if __name__ == "__main__":
    main()
