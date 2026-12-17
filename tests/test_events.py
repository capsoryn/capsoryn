import hashlib
import json

from capsoryn.events import GENESIS, EventLog, merkle_root


def make_log(tmp_path, n=5):
    log = EventLog(tmp_path / "events.jsonl")
    for i in range(n):
        log.append("x-test", {"i": i, "text": "héllo"})
    return log


def test_chain_links(tmp_path):
    evs = make_log(tmp_path).read()
    assert [e["seq"] for e in evs] == list(range(5))
    assert evs[0]["prev_hash"] == GENESIS
    for a, b in zip(evs, evs[1:], strict=False):
        assert b["prev_hash"] == a["hash"]


def test_verify_ok_and_reopen_continues_chain(tmp_path):
    make_log(tmp_path)
    log = EventLog(tmp_path / "events.jsonl")  # fresh instance must find the tail
    log.append("x-test", {"i": 5})
    v = log.verify()
    assert v.ok and v.count == 6


def _rewrite(path, fn):
    lines = path.read_text().splitlines()
    path.write_text("\n".join(fn(lines)) + "\n")


def test_tamper_edit(tmp_path):
    log = make_log(tmp_path)
    def edit(lines):
        ev = json.loads(lines[2])
        ev["data"]["i"] = 99
        lines[2] = json.dumps(ev)
        return lines
    _rewrite(log.path, edit)
    v = EventLog(log.path).verify()
    assert not v.ok and v.bad_seq == 2


def test_tamper_delete(tmp_path):
    log = make_log(tmp_path)
    _rewrite(log.path, lambda ls: ls[:2] + ls[3:])
    v = EventLog(log.path).verify()
    assert not v.ok and v.bad_seq == 3


def test_tamper_reorder(tmp_path):
    log = make_log(tmp_path)
    _rewrite(log.path, lambda ls: [ls[0], ls[2], ls[1], *ls[3:]])
    assert not EventLog(log.path).verify().ok


def test_merkle_rfc6962_vectors():
    h = lambda b: hashlib.sha256(b).digest()  # noqa: E731
    a, b, c = (hashlib.sha256(x).hexdigest() for x in (b"a", b"b", b"c"))
    la, lb, lc = (h(b"\x00" + bytes.fromhex(x)) for x in (a, b, c))
    assert merkle_root([]) is None
    assert merkle_root([a]) == la.hex()
    assert merkle_root([a, b]) == h(b"\x01" + la + lb).hex()
    # n=3 splits at k=2: node(node(a,b), c)
    assert merkle_root([a, b, c]) == h(b"\x01" + h(b"\x01" + la + lb) + lc).hex()
