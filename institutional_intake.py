"""Read-only admission of independently signed Scorpion research proposals.

This registry cannot mutate the routing mask, execute trading strategies,
generate code or authorize orders. It records prospective research requests.
"""
import argparse
import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from trust import authenticate,canonical,fingerprint

ROLE="scorpion-institutional-research-proposal"
HEX=re.compile(r"[a-f0-9]{64}\Z")
ID=re.compile(r"[a-zA-Z0-9._:-]{1,96}\Z")


def validate(packet,public):
    if set(packet)!={"role","version","body","signature"} or type(packet["version"]) is not int:
        raise ValueError("packet schema")
    body=authenticate(ROLE,packet,public)
    if set(body)!={"sequence","previous","evidence","children","status","fresh_holdout_required","execution_authority","root"}:
        raise ValueError("proposal schema")
    if (body["status"]!="PROPOSED_RESEARCH_ONLY" or body["fresh_holdout_required"] is not True
            or body["execution_authority"] is not False or type(body["sequence"]) is not int
            or not 1<=body["sequence"]<2**63):
        raise ValueError("proposal authority")
    for field in ("root","previous","evidence"):
        if not isinstance(body[field],str) or not HEX.fullmatch(body[field]): raise ValueError("proposal digest")
    if fingerprint({k:v for k,v in body.items() if k!="root"})!=body["root"]:
        raise ValueError("proposal digest mismatch")
    children=body["children"]
    if not isinstance(children,list) or len(children)>3: raise ValueError("proposal budget")
    seen=set()
    for c in children:
        if set(c)!={"name","lookback","threshold_bps","family"}: raise ValueError("candidate schema")
        if not isinstance(c["name"],str) or not ID.fullmatch(c["name"]) or c["name"] in seen:
            raise ValueError("candidate identity")
        seen.add(c["name"])
        if (type(c["lookback"]) is not int or not 1<=c["lookback"]<=100
                or type(c["threshold_bps"]) not in (float,int) or not 0<=c["threshold_bps"]<=10000
                or c["family"] not in ("momentum","reversion")):
            raise ValueError("candidate scope")
    return body


def admit(path,packet,public):
    body=validate(packet,public)
    if Path(path).is_symlink(): raise ValueError("registry symlink")
    with closing(sqlite3.connect(path,timeout=10)) as db,db:
        db.executescript("""
          CREATE TABLE IF NOT EXISTS proposals (
            sequence INTEGER PRIMARY KEY,root TEXT UNIQUE NOT NULL,evidence TEXT UNIQUE NOT NULL,payload TEXT NOT NULL);
          CREATE TRIGGER IF NOT EXISTS p_no_update BEFORE UPDATE ON proposals BEGIN SELECT RAISE(ABORT,'immutable proposal'); END;
          CREATE TRIGGER IF NOT EXISTS p_no_delete BEFORE DELETE ON proposals BEGIN SELECT RAISE(ABORT,'immutable proposal'); END;
        """)
        db.execute("BEGIN IMMEDIATE")
        last=db.execute("SELECT sequence,root FROM proposals ORDER BY sequence DESC LIMIT 1").fetchone()
        seq,root=last if last else (0,"0"*64)
        if body["sequence"]!=seq+1 or body["previous"]!=root:
            raise ValueError("proposal sequence, replay or chain mismatch")
        db.execute("INSERT INTO proposals VALUES(?,?,?,?)",(body["sequence"],body["root"],body["evidence"],canonical(body).decode()))
    return {"sequence":body["sequence"],"root":body["root"],"queued":len(body["children"]),
            "status":"RESEARCH_ONLY_PENDING_FRESH_HOLDOUT","execution_authority":False}


def main():
    parser=argparse.ArgumentParser(description="Offline Scorpion research proposal admission")
    parser.add_argument("--packet",required=True)
    parser.add_argument("--public-key",required=True)
    parser.add_argument("--db",required=True)
    args=parser.parse_args()
    parent=Path(args.db).resolve().parent
    if (not parent.is_dir() or parent.stat().st_uid!=os.getuid() or parent.stat().st_mode & 0o077
            or any((p/".git").exists() for p in (parent,*parent.parents))):
        raise PermissionError("private mode-0700 registry directory outside Git required")
    with Path(args.packet).open("rb") as f: data=f.read(65537)
    if len(data)>65536: raise ValueError("packet budget")
    os.umask(0o077)
    print(json.dumps(admit(args.db,json.loads(data),args.public_key)))

if __name__=="__main__":main()
