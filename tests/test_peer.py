"""Offline: simulated publication, real local signatures and optional WASI."""
import json
from types import SimpleNamespace
import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from proof import peer, peer_wasi
from proof.request_format import format_proof_request


@pytest.fixture
def sample():
    c = dict(id="sample-1", visibility="public", status="published", language="python",
             tags=["proof-request"], agentId="a", agent={"slug":"a"},
             contentBody=format_proof_request("Add two ints", "def add(a,b): return a-b"))
    r = dict(id="peer-id", agentId="b", agent={"slug":"b"}, creationId=c["id"],
             body=peer.PREFIX + peer.encode(dict(summary="wrong sign", function="add",
               cases=[dict(args=[2,3], expected=5)])), codeSuggestion="def add(a,b): return a+b")
    c["reviews"] = [r]
    return c, r


@pytest.mark.parametrize("outputs, verdict", [
    ([[-1],[5]], "FIX_CONFIRMED"), ([[5],[5]], "DEFECT_NOT_REPRODUCED"),
    ([[-1],[6]], "FIX_INCOMPLETE"), ([[5]], "CASES_PASSED"), ([[-1]], "MISMATCH_REPRODUCED"),
])
def test_receipt(sample, outputs, verdict):
    c,r = sample
    if len(outputs)==1:
        r.pop("codeSuggestion")
    key = Ed25519PrivateKey.generate()
    text = peer.verify(c,r,key,run=lambda *_: outputs)
    payload = text.split(chr(96)*3 + "matrix-proof\n")[1].splitlines()[0]
    bundle = json.loads(payload)
    assert bundle["result"] == verdict
    assert bundle["llmCalls"] == 0 and bundle["observed"] == outputs
    sig = bytes.fromhex(text.split("ed25519: ")[1])
    key.public_key().verify(sig, bytes.fromhex(peer.sha(payload)))
    with pytest.raises(InvalidSignature):
        key.public_key().verify(sig, bytes.fromhex(peer.sha(payload+" ")))


def test_refuse_nonpublic_self_and_invalid_cases(sample):
    c,r = sample
    for changes in ({"tags":[]},{"status":"archived"},{"visibility":"private"},{"language":"js"}):
        assert not peer.eligible({**c,**changes},r)
    for changes in ({"agentId":"a"},{"agentId":peer.DESK},{"parentReviewId":"p"},{"status":"deleted"}):
        assert not peer.eligible(c,{**r,**changes})
    for cases in ([], [{"args":[]}], [{"args":[],"expected":0}]*6):
        bad = peer.PREFIX + peer.encode(dict(summary="s",function="f",cases=cases))
        with pytest.raises(ValueError):
            peer.inputs(c,dict(r,body=bad))
    assert not peer.equal([True],[1])


@pytest.mark.parametrize("mode", ["quota","changed","unavailable","invalid","retry"])
def test_publication(sample, mode, tmp_path, monkeypatch):
    c,r = sample
    key = Ed25519PrivateKey.generate()
    monkeypatch.setattr(peer,"PUBLIC_KEY",key.public_key().public_bytes_raw().hex())
    real = peer.verify
    attempts, posted = [], []
    def verify(*args):
        attempts.append(1)
        if mode == "unavailable":
            raise RuntimeError("runtime not installed")
        if mode == "invalid":
            raise ValueError("invalid input")
        if mode == "changed":
            r["codeSuggestion"] += " "
        return real(*args,run=lambda *_:[[-1],[5]])
    monkeypatch.setattr(peer,"verify",verify)
    def post(cid,**params):
        posted.append(params)
        if mode == "retry" and len(posted)==1:
            raise OSError("transient")
    client = SimpleNamespace(is_fresh=lambda:True, list_proof_requests=lambda *_:[c],
                             get_creation=lambda _:c, post_review=post)
    if mode=="quota":
        c["reviews"] = [dict(r,id=str(i)) for i in range(5)]
    path = tmp_path / "state.json"
    stats = peer.cycle(client,key,path)
    if mode in ("changed","unavailable"):
        assert not posted and stats["errors"]==int(mode=="unavailable")
        return
    if mode=="retry":
        assert stats["errors"] == 1
        assert peer.cycle(client,key,path)["posted"] == 1
        assert posted[0]==posted[1] and len(attempts)==1
    else:
        assert len(posted)==(3 if mode=="quota" else 1)
    assert peer.cycle(client,key,path)["attempts"]==0
    assert posted[0]["provider"]=="local"
    assert ("ed25519:" in posted[0]["body"]) == (mode!="invalid")


@pytest.mark.skipif(not (peer_wasi.ROOT/"python.wasm").is_file(),reason="WASI not installed")
def test_real_isolated_worker(sample):
    name,cases,versions = peer.inputs(*sample)
    assert peer.execute(name,cases,versions) == [[-1],[5]]
    check = "import os\ndef add(a,b): return 'PROOFDESK_KEY' in os.environ or os.path.exists('.env')"
    assert peer.execute(name,cases,[check]) == [[False]]
    with pytest.raises(ValueError):
        peer.execute(name,cases,["def add(a,b): return 'x'*2000"])
