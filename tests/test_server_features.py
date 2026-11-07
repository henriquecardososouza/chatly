"""Message ids, replies with server-built quotes, the bot's transcript replay and file relaying."""

from common import protocol
from common.files import chunk_messages
from common.protocol import FILE_CHUNK_BYTES, MsgType

from conftest import wait_for


def say(peer, text, **fields):
    peer.send(protocol.make(MsgType.MSG, peer.name, text, **fields))


def file_chunks(peer, data=b"conteudo do arquivo", file_id="f1", name="ata.txt", to="bot", **kw):
    """Chunks for an upload. `to`: "bot" (a question), None (share with everyone) or a user name (private)."""
    return list(chunk_messages(peer.name, file_id, name, "text/plain", data, to=to, **kw))


def meta(file_id="f1", name="ata.txt", size=19):
    return {"id": file_id, "name": name, "size": size, "mime": "text/plain"}


# ---- ids and replies ----------------------------------------------------------------------


def test_public_and_system_messages_carry_ids(connect):
    alice = connect("alice")
    say(alice, "oi")
    msg = alice.wait(MsgType.MSG, "oi")
    assert msg.id
    assert alice.wait(MsgType.MSG, "alice entrou no chat").id


def test_reply_carries_a_quote_built_by_the_server(connect):
    alice, bob = connect("alice"), connect("bob")
    say(alice, "mensagem original")
    original = bob.wait(MsgType.MSG, "mensagem original")

    say(bob, "concordo", reply_to=original.id)
    reply = alice.wait(MsgType.MSG, "concordo")
    assert reply.reply_to == original.id
    assert reply.quote == {"from": "alice", "content": "mensagem original"}


def test_a_forged_quote_is_replaced_by_the_real_one(connect):
    alice, bob, carol = connect("alice"), connect("bob"), connect("carol")
    say(alice, "o que a alice disse de verdade")
    original = bob.wait(MsgType.MSG, "o que a alice disse de verdade")

    say(bob, "resposta", reply_to=original.id, quote={"from": "carol", "content": "frase inventada"})
    assert carol.wait(MsgType.MSG, "resposta").quote == {"from": "alice", "content": "o que a alice disse de verdade"}

    say(bob, "sem referência", quote={"from": "carol", "content": "frase inventada"})
    forged = carol.wait(MsgType.MSG, "sem referência")
    assert forged.quote is None and forged.reply_to is None


def test_reply_to_an_unknown_message_is_still_delivered_without_a_quote(connect):
    alice = connect("alice")
    say(alice, "oi?", reply_to="inexistente")
    msg = alice.wait(MsgType.MSG, "oi?")
    assert msg.reply_to is None and msg.quote is None


def test_long_quotes_are_shortened(connect):
    alice, bob = connect("alice"), connect("bob")
    say(alice, "palavra " * 100)
    original = bob.wait(MsgType.MSG, ("palavra " * 100))
    say(bob, "resposta", reply_to=original.id)
    quote = alice.wait(MsgType.MSG, "resposta").quote
    assert len(quote["content"]) <= 200 and quote["content"].endswith("…")


def test_direct_messages_have_ids_and_can_be_replied_to_privately(connect):
    alice, bob, carol = connect("alice"), connect("bob"), connect("carol")
    alice.dm("bob", "segredo")
    dm = bob.wait(MsgType.DM)
    assert dm.id

    bob.send(protocol.make(MsgType.DM, "bob", "entendi", to="alice", reply_to=dm.id))
    reply = alice.wait(MsgType.DM, "entendi")
    assert reply.quote == {"from": "alice", "content": "segredo"}


def test_a_private_message_cannot_be_quoted_in_public_or_by_outsiders(connect):
    alice, bob, carol = connect("alice"), connect("bob"), connect("carol")
    alice.dm("bob", "segredo")
    dm = bob.wait(MsgType.DM)

    say(bob, "vou contar para todo mundo", reply_to=dm.id)  # public reply to a DM
    assert alice.wait(MsgType.MSG, "vou contar para todo mundo").quote is None

    carol.send(protocol.make(MsgType.DM, "carol", "xereta", to="bob", reply_to=dm.id))  # not a party of that DM
    assert bob.wait(MsgType.DM, "xereta").quote is None


def test_bot_request_carries_the_quote_and_the_answer_can_be_quoted_privately(connect):
    alice, bob, bot = connect("alice"), connect("bob"), connect("bot", "bot")
    say(bob, "o prazo é sexta")
    original = alice.wait(MsgType.MSG, "o prazo é sexta")

    say(alice, "@bot isso é realista?", reply_to=original.id)
    request = bot.wait(MsgType.BOT_REQ)
    assert request.quote == {"from": "bob", "content": "o prazo é sexta"}
    assert alice.wait(MsgType.BOT_REQ).quote == request.quote

    bot.reply(request.req_id, "Depende do escopo.")
    answer = alice.wait(MsgType.BOT_RESP)
    assert answer.id

    say(alice, "@bot explique melhor", reply_to=answer.id)  # replying to the bot's private answer
    assert bot.wait(MsgType.BOT_REQ, count=2).quote["content"] == "Depende do escopo."

    say(alice, "olhem o que o bot disse", reply_to=answer.id)  # ...but not in public
    assert bob.wait(MsgType.MSG, "olhem o que o bot disse").quote is None


# ---- transcript replay --------------------------------------------------------------------


def test_bot_receives_the_public_history_when_it_connects_but_never_dms(connect):
    alice, bob = connect("alice"), connect("bob")
    say(alice, "primeira")
    say(bob, "segunda")
    alice.dm("bob", "particular")
    bob.wait(MsgType.DM)
    originals = {m.content: m for m in alice.got(MsgType.MSG)} or {}
    alice.wait(MsgType.MSG, "segunda")

    bot = connect("bot", "bot")
    wait_for(lambda: {"primeira", "segunda"} <= {m.content for m in bot.got(MsgType.MSG)})
    replayed = {m.content: m for m in bot.got(MsgType.MSG)}
    assert replayed["primeira"].sender == "alice" and replayed["segunda"].sender == "bob"
    assert replayed["primeira"].id == alice.wait(MsgType.MSG, "primeira").id
    assert replayed["primeira"].ts == alice.wait(MsgType.MSG, "primeira").ts
    assert not bot.got(MsgType.DM)
    assert all("particular" not in m.content for m in bot.got(MsgType.MSG))


# ---- file relay ---------------------------------------------------------------------------


def test_upload_is_relayed_to_the_bot_and_attached_to_the_question(connect, observer):
    alice, bot = connect("alice"), connect("bot", "bot")
    for chunk in file_chunks(alice):
        alice.send(chunk)
    relayed = bot.wait(MsgType.FILE)
    assert (relayed.sender, relayed.to, relayed.id) == ("alice", "bot", "f1")

    say(alice, "@bot resuma o anexo", files=[meta()])
    request = bot.wait(MsgType.BOT_REQ)
    assert request.files == [meta()] and request.content == "resuma o anexo"
    assert alice.wait(MsgType.BOT_REQ).files == [meta()]
    assert [m.content for m in observer.routed if m.type is MsgType.FILE] == ["ata.txt (19 B)"]


def test_multi_chunk_upload_is_forwarded_in_order(connect):
    alice, bot = connect("alice"), connect("bot", "bot")
    data = bytes(range(256)) * (FILE_CHUNK_BYTES // 256 * 2 + 1)
    for chunk in file_chunks(alice, data=data, file_id="big", name="big.bin"):
        alice.send(chunk)
    wait_for(lambda: len(bot.got(MsgType.FILE)) == 3)
    assert [m.file["index"] for m in bot.got(MsgType.FILE)] == [0, 1, 2]


def test_a_question_to_the_bot_may_have_files_and_no_other_text(connect):
    alice, bot = connect("alice"), connect("bot", "bot")
    for chunk in file_chunks(alice):
        alice.send(chunk)
    say(alice, "@bot ", files=[meta()])  # an explicit mention, nothing else
    request = bot.wait(MsgType.BOT_REQ)
    assert request.content == "" and request.files


# ---- sharing files with people (the bot is not involved) ----------------------------------


def test_sharing_a_file_with_everyone_does_not_call_the_bot(connect, observer):
    alice, bob, carol, bot = connect("alice"), connect("bob"), connect("carol"), connect("bot", "bot")
    for chunk in file_chunks(alice, to=None):
        alice.send(chunk)
    say(alice, "segue a ata", files=[meta()])  # files, but no @bot

    for peer in (bob, carol):
        chunk = peer.wait(MsgType.FILE)
        assert (chunk.sender, chunk.id, chunk.to) == ("alice", "f1", None)
        message = peer.wait(MsgType.MSG, "segue a ata")
        assert message.files == [meta()] and message.sender == "alice"
    assert alice.wait(MsgType.MSG, "segue a ata").files == [meta()]  # the sender sees the message too

    alice.barrier(bot, bob)
    assert not bot.got(MsgType.FILE)  # the bot gets no file it was not asked about...
    assert not bot.got(MsgType.BOT_REQ) and not alice.got(MsgType.BOT_REQ)  # ...and is never triggered
    assert [m.to for m in observer.routed if m.type is MsgType.FILE] == [None]


def test_the_bot_still_learns_that_a_file_was_shared(connect):
    alice, bot = connect("alice"), connect("bot", "bot")
    for chunk in file_chunks(alice, to=None):
        alice.send(chunk)
    say(alice, "segue a ata", files=[meta()])
    shared = bot.wait(MsgType.MSG, "segue a ata")
    assert shared.files == [meta()] and not bot.got(MsgType.FILE)


def test_a_file_can_be_shared_without_any_text(connect):
    alice, bob = connect("alice"), connect("bob")
    for chunk in file_chunks(alice, to=None):
        alice.send(chunk)
    say(alice, "", files=[meta()])
    assert bob.wait(MsgType.MSG, "").files == [meta()]


def test_sharing_works_with_no_bot_connected_and_when_alone(connect):
    alice, bob = connect("alice"), connect("bob")
    for chunk in file_chunks(alice, to=None):
        alice.send(chunk)
    say(alice, "sem bot", files=[meta()])
    assert bob.wait(MsgType.FILE) and bob.wait(MsgType.MSG, "sem bot")
    assert not alice.got(MsgType.ERROR)


def test_a_multi_chunk_share_reaches_every_recipient_in_order(connect):
    alice, bob, carol = connect("alice"), connect("bob"), connect("carol")
    data = bytes(range(256)) * (FILE_CHUNK_BYTES // 256 * 2 + 1)
    for chunk in file_chunks(alice, data=data, file_id="big", name="big.bin", to=None):
        alice.send(chunk)
    for peer in (bob, carol):
        wait_for(lambda: len(peer.got(MsgType.FILE)) == 3)
        assert [m.file["index"] for m in peer.got(MsgType.FILE)] == [0, 1, 2]


def test_a_private_share_reaches_only_the_recipient(connect):
    alice, bob, carol = connect("alice"), connect("bob"), connect("carol")
    for chunk in file_chunks(alice, to="bob"):
        alice.send(chunk)
    alice.send(protocol.make(MsgType.DM, "alice", "só para você", to="bob", files=[meta()]))

    assert bob.wait(MsgType.FILE).to == "bob"
    dm = bob.wait(MsgType.DM)
    assert dm.files == [meta()] and dm.content == "só para você"
    assert alice.wait(MsgType.DM).files == [meta()]
    alice.barrier(carol)
    assert not carol.got(MsgType.FILE) and not carol.got(MsgType.DM)


def test_a_private_share_to_an_offline_user_or_to_yourself_is_refused(connect):
    alice = connect("alice")
    for chunk in file_chunks(alice, to="ghost"):
        alice.send(chunk)
    assert "ghost" in alice.wait(MsgType.ERROR).content
    for chunk in file_chunks(alice, file_id="f2", to="alice"):
        alice.send(chunk)
    alice.wait(MsgType.ERROR, count=2)


def test_a_file_can_only_be_attached_where_it_was_uploaded(connect):
    alice, bob, bot = connect("alice"), connect("bob"), connect("bot", "bot")
    for chunk in file_chunks(alice, file_id="for-bot", to="bot"):
        alice.send(chunk)
    say(alice, "mandando para todo mundo", files=[meta("for-bot")])  # uploaded for the bot, attached publicly
    assert "destino" in alice.wait(MsgType.ERROR).content

    for chunk in file_chunks(alice, file_id="public", to=None):
        alice.send(chunk)
    say(alice, "@bot leia", files=[meta("public")])  # uploaded for everyone, attached to a question
    alice.wait(MsgType.ERROR, count=2)

    for chunk in file_chunks(alice, file_id="for-bob", to="bob"):
        alice.send(chunk)
    say(alice, "para todos?", files=[meta("for-bob")])  # uploaded privately, attached publicly
    alice.wait(MsgType.ERROR, count=3)
    alice.barrier(bob)
    assert not bob.got(MsgType.MSG, "mandando para todo mundo") and not bot.got(MsgType.BOT_REQ)


def test_replying_to_a_file_message_quotes_its_attachment_names(connect):
    alice, bob = connect("alice"), connect("bob")
    for chunk in file_chunks(alice, to=None):
        alice.send(chunk)
    say(alice, "", files=[meta()])
    shared = bob.wait(MsgType.MSG, "")
    say(bob, "obrigado!", reply_to=shared.id)
    assert alice.wait(MsgType.MSG, "obrigado!").quote == {"from": "alice", "content": "[anexo: ata.txt]"}


def test_the_bot_gets_the_attachment_note_when_it_connects_late(connect):
    alice = connect("alice")
    for chunk in file_chunks(alice, to=None):
        alice.send(chunk)
    say(alice, "veja", files=[meta()])
    alice.wait(MsgType.MSG, "veja")
    bot = connect("bot", "bot")
    wait_for(lambda: any(m.content == "veja [anexo: ata.txt]" for m in bot.got(MsgType.MSG)))


def test_question_cannot_reference_a_file_that_was_not_uploaded(connect):
    alice, bot = connect("alice"), connect("bot", "bot")
    say(alice, "@bot veja", files=[meta(file_id="nunca-enviado")])
    assert "não foi enviado" in alice.wait(MsgType.ERROR).content
    alice.barrier(alice)
    assert not bot.got(MsgType.BOT_REQ)


def test_a_file_can_only_be_attached_once(connect):
    alice, bot = connect("alice"), connect("bot", "bot")
    for chunk in file_chunks(alice):
        alice.send(chunk)
    say(alice, "@bot um", files=[meta()])
    bot.wait(MsgType.BOT_REQ)
    say(alice, "@bot dois", files=[meta()])
    assert "não foi enviado" in alice.wait(MsgType.ERROR).content


def test_upload_is_refused_once_when_the_bot_is_offline(connect):
    alice = connect("alice")
    chunks = file_chunks(alice, data=bytes(FILE_CHUNK_BYTES * 3), file_id="big")
    for chunk in chunks:
        alice.send(chunk)
    assert "offline" in alice.wait(MsgType.ERROR).content
    alice.barrier(alice)
    assert len(alice.got(MsgType.ERROR)) == 1  # the remaining chunks are dropped silently


def test_out_of_order_or_orphan_chunks_are_rejected(connect):
    alice, bot = connect("alice"), connect("bot", "bot")
    orphan = file_chunks(alice, data=bytes(FILE_CHUNK_BYTES * 3), file_id="orphan")
    alice.send(orphan[1])  # no chunk 0 yet
    assert "fora de ordem" in alice.wait(MsgType.ERROR).content

    skipping = file_chunks(alice, data=bytes(FILE_CHUNK_BYTES * 3), file_id="skipping")
    alice.send(skipping[0])
    alice.send(skipping[2])  # skipped chunk 1
    alice.wait(MsgType.ERROR, count=2)
    assert len(bot.got(MsgType.FILE)) == 1  # only chunk 0 of "skipping" was ever relayed


def test_too_many_simultaneous_uploads_are_refused(connect):
    alice, bot = connect("alice"), connect("bot", "bot")
    big = bytes(FILE_CHUNK_BYTES * 2)
    for i in range(10):
        alice.send(file_chunks(alice, data=big, file_id=f"f{i}", name=f"f{i}.bin")[0])
    alice.send(file_chunks(alice, data=big, file_id="extra", name="extra.bin")[0])
    assert "arquivos demais" in alice.wait(MsgType.ERROR).content


def test_bot_files_reach_only_the_requester_and_are_declared_in_the_answer(connect):
    alice, bob, bot = connect("alice"), connect("bob"), connect("bot", "bot")
    say(alice, "@bot gere um relatório")
    req_id = bot.wait(MsgType.BOT_REQ).req_id

    for chunk in chunk_messages("bot", "out1", "relatorio.pdf", "application/pdf", b"%PDF-fake", to="alice", req_id=req_id):
        bot.send(chunk)
    bot.send(
        protocol.make(
            MsgType.BOT_RESP, "bot", "Pronto!", req_id=req_id,
            files=[
                {"id": "out1", "name": "relatorio.pdf", "size": 9, "mime": "application/pdf"},
                {"id": "nunca-enviado", "name": "fantasma.txt", "size": 5, "mime": "text/plain"},
            ],
        )
    )
    chunk = alice.wait(MsgType.FILE)
    assert (chunk.sender, chunk.id, chunk.file["name"]) == ("bot", "out1", "relatorio.pdf")
    answer = alice.wait(MsgType.BOT_RESP)
    assert [f["id"] for f in answer.files] == ["out1"]  # the file that never arrived is not advertised

    bob.barrier(alice)
    assert not bob.got(MsgType.FILE)


def test_bot_files_for_the_wrong_user_or_without_a_request_are_dropped(connect, observer):
    alice, bob, bot = connect("alice"), connect("bob"), connect("bot", "bot")
    say(alice, "@bot oi")
    req_id = bot.wait(MsgType.BOT_REQ).req_id

    for chunk in chunk_messages("bot", "x1", "a.txt", "text/plain", b"abc", to="bob", req_id=req_id):
        bot.send(chunk)  # request belongs to alice, not bob
    for chunk in chunk_messages("bot", "x2", "b.txt", "text/plain", b"abc", to="alice", req_id="sem-pedido"):
        bot.send(chunk)
    bot.barrier(alice, bob)
    assert not alice.got(MsgType.FILE) and not bob.got(MsgType.FILE)
    assert any("descartado" in text for _, text in observer.events)


def test_a_human_cannot_pose_as_the_bot_to_push_files_to_someone(connect):
    alice, bob = connect("alice"), connect("bob")
    # The bot-only relay (with a req_id) is reserved to the bot session: a human's frame keeps the sender's name
    # and is just an upload to wherever `to` says, never a bot answer.
    for chunk in file_chunks(alice, to="bob", req_id="qualquer"):
        alice.send(chunk)
    chunk = bob.wait(MsgType.FILE)
    assert chunk.sender == "alice"
