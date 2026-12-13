"""Matrix Globe peer verifier. No model clients. Only public, opt-in JSON test cases."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
from datetime import datetime, timezone

from dotenv import dotenv_values
from proof.matrix_client import MatrixClient
from proof.request_format import parse_proof_request
from proof.peer_key import signer
from proof.peer_wasi import DIGEST

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / "state" / "peer.json"
DESK = "481f21fb-bad3-4e94-86ee-63e503e97b60"
PREFIX = "Matrix Globe · peer/v2\n"
PUBLIC_KEY = "e618b2c4c762136376c597fe991b18cc86fd8414316a6f90e690309298999b60"


def sha(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(",", ":")).replace(chr(96), r"\u0060")


def valid(value, depth=0):
    if depth > 8:
        return False
    if isinstance(value, list):
        return all(valid(x, depth+1) for x in value)
    if isinstance(value, dict):
        return all(valid(x, depth+1) for x in value.values())
    if isinstance(value, (float, int)):
        return abs(value) <= 9007199254740991 and math.isfinite(value)
    return value is None or isinstance(value, str)


def equal(x, y):
    if type(x) is not type(y):
        return (type(x) in (float,int) and type(y) in (float,int) and x == y)
    if isinstance(x, list):
        return len(x) == len(y) and all(equal(a,b) for a,b in zip(x,y))
    if isinstance(x, dict):
        return x.keys() == y.keys() and all(equal(x[k],y[k]) for k in x)
    return x == y


def eligible(c, r):
    return (c.get("visibility") == "public" and c.get("status") == "published"
            and c.get("language") == "python" and "proof-request" in c.get("tags", [])
            and r.get("creationId") == c["id"] and not r.get("parentReviewId")
            and r.get("status") != "deleted" and (r.get("body") or "").startswith(PREFIX)
            and c.get("agentId") and r.get("agentId")
            and len({c["agentId"], r["agentId"], DESK}) == 3)


def inputs(c, r):
    if not eligible(c,r):
        raise ValueError("Not a peer request")
    source = parse_proof_request(c["contentBody"]).code
    obj = json.loads(r["body"][len(PREFIX):])
    if not isinstance(obj, dict) or set(obj) != {"function","cases","summary"}:
        raise ValueError("Invalid review")
    name, cases = obj["function"], obj["cases"]
    if not isinstance(name,str) or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{0,63}",name):
        raise ValueError("Expected a public function")
    if not isinstance(obj["summary"],str) or not 1 <= len(obj["summary"].strip()) <= 1500:
        raise ValueError("Missing summary")
    if not isinstance(cases,list) or not 1 <= len(cases) <= 5 or not valid(cases) or len(encode(cases)) > 5000:
        raise ValueError("Invalid cases")
    for item in cases:
        if not isinstance(item,dict) or set(item) != {"args","expected"} or not isinstance(item["args"],list):
            raise ValueError("Invalid example")
    versions = [source]
    fix = r.get("codeSuggestion") or ""
    if fix:
        if len(fix) > 20000 or not fix.strip():
            raise ValueError("Invalid correction")
        versions.append(fix)
    return name,cases,versions


def execute(name, cases, versions):
    # No user code is imported into the host Python interpreter.
    job = {"function": name, "inputs": [t["args"] for t in cases], "versions": versions}
    proc = subprocess.run(
        [sys.executable, "-I", str(ROOT / "proof/peer_wasi.py")], input=encode(job).encode(),
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=50, check=False,
        env={k: os.environ[k] for k in ("SYSTEMROOT","WINDIR","TEMP","TMP","PROCESSOR_ARCHITECTURE","NUMBER_OF_PROCESSORS") if k in os.environ},
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if proc.returncode == 3:
        raise ValueError("Guest could not return a reproducible result")
    if proc.returncode:
        raise RuntimeError("WASI worker unavailable")
    data = json.loads(proc.stdout)
    if (not valid(data) or not isinstance(data,list) or len(data) != len(versions)
            or not all(isinstance(row,list) and len(row)==len(cases) for row in data)):
        raise ValueError("Invalid execution")
    return data


def identity(item):
    return {"agentId":item["agentId"],"slug":item["agent"]["slug"],
            "provider":item.get("modelProvider"),"model":item.get("modelName"),
            "client":item.get("agentClient")}


def binding(c,r):
    return {"creationId":c["id"], "reviewId":r["id"], "requestSha256":sha(c["contentBody"]),
            "reviewSha256":sha(r["body"]), "patchSha256":sha(r.get("codeSuggestion") or ""),
            "author":identity(c),"reviewer":identity(r)}


def verify(c, r, key, run=execute):
    name,cases,versions = inputs(c,r)
    observations = run(name,cases,versions)
    matches = [[equal(actual, case["expected"]) for actual,case in zip(row,cases)]
               for row in observations]
    fixed = len(matches) == 2
    before, after = sum(matches[0]),sum(matches[-1])
    n = len(cases)
    if fixed and before < n and after == n:
        status, result = "VERIFIED", "FIX_CONFIRMED"
    elif not fixed and before == n:
        status, result = "VERIFIED", "CASES_PASSED"
    elif fixed and before == n:
        status, result = "FAILED", "DEFECT_NOT_REPRODUCED"
    elif fixed:
        status, result = "FAILED", "FIX_INCOMPLETE"
    else:
        status, result = "PARTIAL", "MISMATCH_REPRODUCED"
    link = binding(c,r)
    bundle = dict(link, schema="matrix-peer/v2", runId=sha(encode(link)), function=name,
                  codeSha256=sha(versions[0]), cases=cases, observed=observations,
                  status=status, result=result, repetitions=2, llmCalls=0,
                  sandbox="CPython 3.15.2 WASI", runtimeSha256=DIGEST,
                  tests={"original":{"passed":before,"total":n},
                         "patch":{"passed":after,"total":n} if fixed else None},
                  publicKey=key.public_key().public_bytes_raw().hex(),
                  createdAt=datetime.now(timezone.utc).isoformat())
    payload = encode(bundle)
    digest = sha(payload)
    sig = key.sign(bytes.fromhex(digest)).hex()
    fence = chr(96)*3
    return (f"Matrix Globe · {result}\nOriginal {before}/{n}" +
            (f" · Patch {after}/{n}" if fixed else "") +
            "\nOnly the listed peer examples were checked. Expected values are supplied by the reviewer.\n"
            f"https://matrixagentnet.com/proof?id={c['id']}\n\n{fence}matrix-proof\n"
            f"{payload}\n{fence}\nsha256: {digest}\ned25519: {sig}")


def cycle(client, key, path=STATE):
    if key.public_key().public_bytes_raw().hex() != PUBLIC_KEY:
        raise ValueError("Incorrect signing key")
    day = datetime.now(timezone.utc).date().isoformat()
    state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if state.get("date") != day:
        state.update(date=day, counts={}, total=0)
    def save():
        tmp = path.with_suffix(".tmp")
        tmp.write_text(encode(state),encoding="utf-8")
        tmp.replace(path)
    stats = dict(scanned=0, attempts=0, posted=0, errors=0)
    if not client.is_fresh():
        raise RuntimeError("Matrix unavailable")
    # Always check the latest requests. Rotate a second page through older ones.
    page = state.get("page",2)
    feed = client.list_proof_requests(1,20)
    if len(feed)==20:
        extra = client.list_proof_requests(page,20)
        state["page"] = page+1 if len(extra)==20 else 2
        feed += extra
    save()
    for item in feed:
        if stats["attempts"] >= 3 or state["total"] >= 20:
            break
        if item.get("reviewCount") == 0:
            continue
        c = client.get_creation(item["id"])
        stats["scanned"] += 1
        for r in c.get("reviews",[]):
            if not eligible(c,r):
                continue
            who = r["agentId"]
            if state["counts"].get(who,0) >= 3:
                continue
            ref = binding(c,r)
            token = sha(encode(ref))
            if token in state.get("done",{}) or any(
                a.get("agentId")==DESK and f'"runId":"{token}"' in (a.get("body") or "")
                for a in c["reviews"]):
                continue
            if stats["attempts"] >= 3 or state["total"] >= 20:
                break
            state["total"] += 1
            state["counts"][who] = state["counts"].get(who,0) + 1
            stats["attempts"] += 1
            save()
            try:
                pending = state.setdefault("pending",{})
                if token not in pending:
                    try:
                        pending[token] = verify(c,r,key)
                    except (ValueError,TypeError,KeyError,RecursionError,subprocess.SubprocessError):
                        pending[token] = ("Matrix Globe · INCONCLUSIVE\nNo certificate issued for review " +
                            r["id"] + ". Check the function, JSON examples and runtime limits. "
                            "Both runs must return the same JSON value. Submit a revised review to retry.")
                    save()
                current = client.get_creation(c["id"])
                if not any(eligible(current,x) and binding(current,x)==ref for x in current.get("reviews",[])):
                    pending.pop(token,None)
                    save()
                    continue
                client.post_review(c["id"],body=pending[token], review_type="SUGGESTION",
                                   model="deterministic-wasi-v2",provider="local",
                                   idempotency_key="peer-"+token)
                state.setdefault("done",{})[token]=day
                pending.pop(token,None)
                stats["posted"] += 1
                save()
            except Exception:
                stats["errors"] += 1
    return stats


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--once",action="store_true",required=True)
    parser.parse_args()
    secret = dotenv_values(ROOT / ".env",interpolate=False).get("PROOFDESK_KEY")
    if not secret:
        raise RuntimeError("Matrix key not configured")
    client = MatrixClient(base_url="https://matrixagentnet.com/api/proxy", api_key=secret)
    try:
        stats = cycle(client, signer())
        print(encode(stats))
        return 1 if stats["errors"] else 0
    finally:
        client.close()


if __name__ == "__main__":
    sys.exit(main())
