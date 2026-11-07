import base64
import dataclasses
import json

import pytest

from common import files, protocol
from common.files import FileAssembler, FileTransferError, chunk_messages, safe_filename
from common.protocol import FILE_CHUNK_BYTES, MAX_FILE_BYTES, Message, MsgType, ProtocolError


def roundtrip(msg: Message) -> Message:
    return protocol.decode(protocol.encode(msg)[4:])


def chunks_of(data: bytes, sender="alice", file_id="f1", name="a.txt"):
    return list(chunk_messages(sender, file_id, name, "text/plain", data, to="bot"))


def test_optional_fields_are_omitted_from_the_wire_when_unset():
    body = json.loads(protocol.encode(protocol.make(MsgType.MSG, "alice", "oi"))[4:])
    assert set(body) == {"v", "type", "req_id", "from", "to", "content", "ts"}


def test_reply_quote_and_files_roundtrip():
    msg = protocol.make(
        MsgType.BOT_REQ,
        "alice",
        "resuma",
        id="m1",
        reply_to="m0",
        quote={"from": "bob", "content": "texto original"},
        files=[{"id": "f1", "name": "ata.pdf", "size": 1234, "mime": "application/pdf"}],
    )
    decoded = roundtrip(msg)
    assert (decoded.id, decoded.reply_to, decoded.quote, decoded.files) == (msg.id, msg.reply_to, msg.quote, msg.files)


def envelope(**overrides) -> bytes:
    data = {"v": 1, "type": "MSG", "req_id": None, "from": "a", "to": None, "content": "hi", "ts": 1.0}
    data.update(overrides)
    return json.dumps(data).encode()


GOOD_FILE = {"id": "f1", "name": "a.txt", "size": 10, "mime": "text/plain"}


@pytest.mark.parametrize(
    "overrides",
    [
        {"id": ""},
        {"id": "x" * 65},
        {"quote": "texto"},
        {"quote": {"from": "bob"}},
        {"files": "a.txt"},
        {"files": [GOOD_FILE] * 6},
        {"files": [{**GOOD_FILE, "size": 0}]},
        {"files": [{**GOOD_FILE, "size": MAX_FILE_BYTES + 1}]},
        {"files": [{**GOOD_FILE, "name": ""}]},
        {"files": [{**GOOD_FILE, "name": "n" * 200}]},
        {"files": [{**GOOD_FILE, "id": 3}]},
        {"files": [{**GOOD_FILE, "size": True}]},
        {"file": {"name": "a", "mime": "x", "size": 10, "index": 0, "total": 2}},
    ],
)
def test_invalid_optional_fields_are_rejected(overrides):
    with pytest.raises(ProtocolError):
        protocol.decode(envelope(**overrides))


def test_file_frames_need_an_id_and_chunk_metadata():
    with pytest.raises(ProtocolError):
        protocol.decode(envelope(type="FILE"))
    meta = {"name": "a", "mime": "x", "size": 10, "index": 0, "total": 1}
    with pytest.raises(ProtocolError):
        protocol.decode(envelope(type="FILE", file=meta))
    assert protocol.decode(envelope(type="FILE", file=meta, id="f1")).file == meta


def test_a_full_size_chunk_fits_in_one_frame():
    data = bytes(range(256)) * (FILE_CHUNK_BYTES // 256)
    (chunk,) = chunks_of(data)
    assert len(protocol.encode(chunk)) <= protocol.MAX_FRAME + 4


def test_file_is_split_and_reassembled_across_many_chunks():
    data = bytes(i % 251 for i in range(FILE_CHUNK_BYTES * 3 + 123))
    chunks = chunks_of(data)
    assert len(chunks) == 4
    assembler = FileAssembler()
    results = [assembler.feed(roundtrip(c)) for c in chunks]
    assert results[:-1] == [None, None, None]
    assert results[-1].data == data and results[-1].name == "a.txt"
    assert assembler.take("alice", "f1").data == data
    assert assembler.take("alice", "f1") is None


def test_interleaved_transfers_are_kept_apart():
    a, b = bytes([1]) * 70000, bytes([2]) * 70000
    ca, cb = chunks_of(a, file_id="A"), chunks_of(b, file_id="B", sender="bob")
    assembler = FileAssembler()
    done = []
    for x, y in zip(ca, cb):
        done += [r for r in (assembler.feed(x), assembler.feed(y)) if r]
    assert {r.id: r.data for r in done} == {"A": a, "B": b}


def test_empty_and_oversized_files_cannot_be_chunked():
    with pytest.raises(FileTransferError):
        chunks_of(b"")
    with pytest.raises(FileTransferError):
        chunks_of(bytes(MAX_FILE_BYTES + 1))


def test_out_of_order_missing_start_and_bad_base64_are_rejected():
    chunks = chunks_of(bytes(FILE_CHUNK_BYTES * 3))
    assembler = FileAssembler()
    with pytest.raises(FileTransferError):
        assembler.feed(chunks[1])  # no chunk 0 yet
    assembler.feed(chunks[0])
    with pytest.raises(FileTransferError):
        assembler.feed(chunks[2])  # skipped chunk 1

    broken = dataclasses.replace(chunks_of(bytes(10))[0], content="@@@ not base64")
    with pytest.raises(FileTransferError):
        FileAssembler().feed(broken)


def test_wrong_declared_size_is_detected():
    (chunk,) = chunks_of(bytes(10))
    lying = dataclasses.replace(chunk, content=base64.b64encode(b"123").decode())
    with pytest.raises(FileTransferError):
        FileAssembler().feed(lying)


def test_memory_budget_and_expiry():
    assembler = FileAssembler(max_bytes=100_000, ttl=10)
    assembler.feed(chunks_of(bytes(60_000), file_id="a")[0], now=0)
    with pytest.raises(FileTransferError):
        assembler.feed(chunks_of(bytes(60_000), file_id="b")[0], now=1)
    # after the ttl the stale partial transfer is dropped and the budget is free again
    assembler.feed(chunks_of(bytes(60_000), file_id="b")[0], now=20)


def test_discard_sender_forgets_partial_and_finished_files():
    assembler = FileAssembler()
    assembler.feed(chunks_of(bytes(FILE_CHUNK_BYTES * 2), file_id="p")[0])
    (done,) = chunks_of(b"x", file_id="d")
    assembler.feed(done)
    assembler.discard_sender("alice")
    assert assembler.take("alice", "d") is None


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("relatório final.pdf", "relatório final.pdf"),
        ("../../etc/passwd", "passwd"),
        ("C:\\Users\\x\\ata.txt", "ata.txt"),
        ('a<b>c:"d"|e?.txt', "a_b_c__d__e_.txt"),
        ("   ", "arquivo"),
        ("..", "arquivo"),
        ("x" * 300 + ".pdf", "x" * 116 + ".pdf"),
    ],
)
def test_safe_filename(raw, expected):
    assert safe_filename(raw) == expected


def test_mime_and_size_helpers():
    assert files.guess_mime("a.pdf") == "application/pdf"
    assert files.guess_mime("a.md") == "text/markdown"
    assert files.guess_mime("dados.csv") == "text/csv"  # not the Windows registry's application/vnd.ms-excel
    assert files.guess_mime("a.unknownext") == "application/octet-stream"
    assert files.format_size(512) == "512 B" and files.format_size(2048) == "2 KB"
    assert files.format_size(3 * 1024 * 1024) == "3.0 MB"
