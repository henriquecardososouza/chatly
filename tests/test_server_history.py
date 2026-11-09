"""The history the server keeps: /enviar-historico, and giving a returning name back what it received."""

from __future__ import annotations

import threading

from conftest import FakeChannel, Peer, wait_for

from common import protocol
from common.protocol import Message, MsgType
from server.core import ClientSession


def contents(peer: Peer, *types: MsgType) -> list[str]:
    wanted = types or (MsgType.MSG,)
    return [m.content for m in list(peer.channel.sent) if m.type in wanted]


def badge(sender: str, target: str) -> str:
    """The line the chat shows for everybody when history is sent, like a system line in WhatsApp."""
    return f"{sender} enviou o histórico da conversa para {target}"


def welcome_back(peer: Peer, name: str) -> Message:
    """The notice that closes what a returning name gets back (the recovered messages come before it)."""
    prefix = f"Bem-vindo(a) de volta, {name}! Conversa recuperada ("
    wait_for(lambda: any(c.startswith(prefix) for c in contents(peer)), timeout=5)
    return next(m for m in peer.channel.sent if m.type is MsgType.MSG and m.content.startswith(prefix))


def recovered_before(peer: Peer, notice: Message) -> list[Message]:
    """What a peer was sent ahead of a closing notice (without the roster updates)."""
    sent = [m for m in list(peer.channel.sent) if m.type is not MsgType.USERS]
    return sent[: sent.index(notice)]


def join_again(server, name: str, since: float | None = None) -> Peer:
    """A new connection with a name the server has seen before, as a window opened again (or a reconnection)."""
    peer = Peer.__new__(Peer)
    peer.name, peer.channel = name, FakeChannel()
    server.attach(peer.channel)
    peer.send(protocol.make(MsgType.HELLO, name, protocol.hello_content(name, "human", since)))
    wait_for(lambda: peer.got(MsgType.WELCOME) or peer.got(MsgType.ERROR))
    return peer


# ---- /enviar-historico -------------------------------------------------------------------------


def test_the_command_sends_the_earlier_public_messages_to_the_new_member_only(connect):
    alice, carol = connect("alice"), connect("carol")
    alice.say("primeira")
    carol.say("segunda")
    alice.dm("carol", "só entre nós")
    alice.barrier(carol)
    bob = connect("bob")
    alice.say("depois que o bob entrou")
    alice.say("/enviar-historico @bob")

    line = badge("alice", "bob")
    bob.wait(MsgType.MSG, line)
    got = contents(bob)
    for text in ("alice entrou no chat", "carol entrou no chat", "primeira", "segunda"):
        assert text in got, text
    assert "só entre nós" not in got and not bob.got(MsgType.DM)  # private messages are not history
    assert got.index("segunda") < got.index(line)  # the badge comes after the history it announces
    assert got.count("depois que o bob entrou") == 1  # live messages are not duplicated
    assert got.count("bob entrou no chat") == 1

    # original author and time are kept, so a client can put each message where it belongs
    assert bob.got(MsgType.MSG, "segunda")[0].sender == "carol"
    assert bob.got(MsgType.MSG, "segunda")[0].ts == carol.wait(MsgType.MSG, "segunda").ts

    # everyone sees who sent the history to whom, once; the command itself is not chat
    for peer in (alice, carol):
        peer.wait(MsgType.MSG, line)
    for peer in (alice, carol, bob):
        assert contents(peer).count(line) == 1
        assert "/enviar-historico @bob" not in contents(peer)
    assert bob.got(MsgType.MSG, line)[0].sender == "server" and bob.got(MsgType.MSG, line)[0].id


def test_the_badge_is_part_of_the_history_later_members_receive(connect):
    alice, bob = connect("alice"), connect("bob")
    alice.say("/enviar-historico @bob")
    bob.wait(MsgType.MSG, badge("alice", "bob"))
    dave = connect("dave")
    bob.say("/enviar-historico @dave")
    dave.wait(MsgType.MSG, badge("bob", "dave"))
    assert badge("alice", "bob") in contents(dave)  # an earlier send is just another line of the chat's past


def test_the_history_is_recorded_as_one_event(observer, connect):
    alice, bob = connect("alice"), connect("bob")
    alice.say("/enviar-historico @bob")
    bob.wait(MsgType.MSG, badge("alice", "bob"))
    assert any("alice enviou o histórico do chat a bob" in text for _, text in observer.events)
    assert [m for m in observer.routed if m.content.startswith("/enviar-historico")] == []


def test_each_person_can_receive_the_history_once(connect):
    alice, bob = connect("alice"), connect("bob")
    alice.say("/enviar-historico @bob")
    bob.wait(MsgType.MSG, badge("alice", "bob"))
    alice.say("/enviar-historico @bob")
    assert "já recebeu o histórico" in alice.wait(MsgType.ERROR).content
    assert contents(bob).count(badge("alice", "bob")) == 1


def test_the_command_checks_its_target(connect):
    alice, bob = connect("alice"), connect("bob")
    bot = connect("bot", "bot")
    alice.say("/enviar-historico @ninguem")
    assert "'ninguem' não está online" in alice.wait(MsgType.ERROR).content
    alice.say("/enviar-historico @bot")
    assert "é o bot" in alice.wait(MsgType.ERROR, count=2).content
    alice.say("/enviar-historico")
    assert "Uso: /enviar-historico @usuário" in alice.wait(MsgType.ERROR, count=3).content
    alice.say("/enviar-historico @bob @alice")
    assert "Uso:" in alice.wait(MsgType.ERROR, count=4).content
    alice.say("/enviar-historico @nome-inválido!")
    assert "não é um nome de usuário válido" in alice.wait(MsgType.ERROR, count=5).content
    alice.barrier(bob)
    assert not any("enviou o histórico" in c for c in contents(bob) + contents(bot))  # none of that reached anyone


def test_the_name_after_the_command_is_found_without_regard_to_case_or_the_at_sign(connect):
    alice, bob = connect("alice"), connect("Bob")
    alice.say("/enviar-historico   bob  ")
    bob.wait(MsgType.MSG, badge("alice", "Bob"))


def test_a_person_can_ask_for_their_own_history(connect):
    alice = connect("alice")
    alice.say("um")
    bob = connect("bob")
    bob.say("/enviar-historico @bob")
    bob.wait(MsgType.MSG, badge("bob", "bob"))
    assert "um" in contents(bob)


def test_with_nothing_said_before_the_member_joined_there_is_nothing_to_send(connect):
    alice = connect("alice")
    alice.say("/enviar-historico @alice")
    alice.wait(MsgType.MSG, "Não há mensagens anteriores à entrada de @alice.")
    alice.barrier(alice)
    assert not any("enviou o histórico" in c for c in contents(alice))  # no badge for an empty history


def test_text_that_only_looks_like_the_command_is_a_normal_message(connect):
    alice, bob = connect("alice"), connect("bob")
    for text in ("/enviar-historicos @bob", "veja /enviar-historico @bob", "/outra-coisa", "/Enviar-Historico @bob"):
        alice.say(text)
        bob.wait(MsgType.MSG, text)
    assert not any("enviou o histórico" in c for c in contents(bob))


def test_the_command_with_files_is_not_a_command(connect):
    alice, bob = connect("alice"), connect("bob")
    alice.send(protocol.make(MsgType.MSG, "alice", "/enviar-historico @bob", files=[{"id": "x", "name": "a.txt", "size": 1, "mime": "text/plain"}]))
    alice.wait(MsgType.ERROR)  # the file was never uploaded: that is the only thing that happened
    assert not any("enviou o histórico" in c for c in contents(bob))


def test_a_private_message_with_the_command_text_is_not_a_command(connect):
    alice, bob = connect("alice"), connect("bob")
    alice.dm("bob", "/enviar-historico @bob")
    bob.wait(MsgType.DM, "/enviar-historico @bob")
    assert not any("enviou o histórico" in c for c in contents(bob))


def test_a_bot_cannot_run_commands(connect):
    bot, bob = connect("bot", "bot"), connect("bob")
    bot.say("/enviar-historico @bob")
    bob.wait(MsgType.MSG, "/enviar-historico @bob")  # sent like text, not carried out


# ---- the server's clock orders the chat -----------------------------------------------------------


def test_every_routed_message_carries_the_servers_time_not_the_senders(server, connect):
    alice, bob = connect("alice"), connect("bob")
    skewed = protocol.make(MsgType.MSG, "alice", "relógio errado")
    object.__setattr__(skewed, "ts", 1.0)  # a client whose clock is decades behind
    alice.send(skewed)
    seen = bob.wait(MsgType.MSG, "relógio errado")
    assert seen.ts > 1_000_000_000  # restamped by the server

    alice.dm("bob", "e a privada")
    assert bob.wait(MsgType.DM, "e a privada").ts > 1_000_000_000


# ---- a returning name --------------------------------------------------------------------------


def test_a_returning_name_gets_back_what_it_received_and_nothing_else(server, connect):
    alice, bob, carol = connect("alice"), connect("bob"), connect("carol")
    alice.say("um")
    bob.say("dois")
    alice.dm("bob", "privada para o bob")
    alice.dm("carol", "privada para a carol")
    alice.barrier(bob, carol)
    bob.leave()
    alice.wait(MsgType.MSG, "bob saiu do chat")
    alice.say("enquanto o bob estava fora")
    alice.barrier(carol)

    back = join_again(server, "bob")
    notice = welcome_back(back, "bob")
    recovered = recovered_before(back, notice)
    said = [m.content for m in recovered]
    assert "um" in said and "dois" in said and "enquanto o bob estava fora" in said
    assert "bob saiu do chat" in said
    assert "privada para o bob" in said and "privada para a carol" not in said
    assert [m.type for m in recovered if m.content == "privada para o bob"] == [MsgType.DM]
    assert "alice entrou no chat" not in said  # before bob first joined
    assert said.index("dois") < said.index("bob saiu do chat") < said.index("enquanto o bob estava fora")
    assert f"({len([m for m in recovered if m.type in (MsgType.MSG, MsgType.DM)])} mensagens)" in notice.content


def test_a_returning_name_is_recognised_without_regard_to_case(server, connect):
    alice, bob = connect("alice"), connect("Bob")
    alice.say("segredo de sala")
    bob.leave()
    alice.wait(MsgType.MSG, "Bob saiu do chat")
    back = join_again(server, "bOB")
    welcome_back(back, "bOB")
    assert "segredo de sala" in contents(back)


def test_a_name_seen_for_the_first_time_gets_no_replay(connect):
    alice = connect("alice")
    alice.say("antes")
    bob = connect("bob")
    assert "antes" not in contents(bob) and not bob.got(MsgType.DM)
    assert not any("de volta" in c for c in contents(bob))


def test_the_questions_and_answers_with_the_bot_come_back_but_not_a_question_without_an_answer(server, connect):
    bob, bot = connect("bob"), connect("bot", "bot")
    bob.say("@bot primeira pergunta")
    first = bot.wait(MsgType.BOT_REQ)
    bot.reply(first.req_id, "primeira resposta")
    bob.wait(MsgType.BOT_RESP)
    bob.say("@bot segunda pergunta")
    bot.wait(MsgType.BOT_REQ, count=2)  # never answered
    bob.leave()
    wait_for(lambda: len(server.participants()) == 1)

    back = join_again(server, "bob")
    welcome_back(back, "bob")
    requests = back.got(MsgType.BOT_REQ)
    answers = back.got(MsgType.BOT_RESP)
    assert [r.content for r in requests] == ["primeira pergunta"] and requests[0].req_id == first.req_id
    assert [a.content for a in answers] == ["primeira resposta"] and answers[0].req_id == first.req_id
    sent = back.channel.sent
    assert sent.index(requests[0]) < sent.index(answers[0])  # the question first, so the answer finds its bubble


def test_someone_elses_bot_conversation_is_not_replayed(server, connect):
    ana, bob, bot = connect("ana"), connect("bob"), connect("bot", "bot")
    ana.say("@bot pergunta da ana")
    bot.reply(bot.wait(MsgType.BOT_REQ).req_id, "resposta para a ana")
    ana.wait(MsgType.BOT_RESP)
    bob.leave()
    wait_for(lambda: len(server.participants()) == 2)
    back = join_again(server, "bob")
    welcome_back(back, "bob")
    assert not back.got(MsgType.BOT_REQ) and not back.got(MsgType.BOT_RESP)


def test_a_member_sent_the_history_gets_it_again_when_returning(server, connect):
    alice = connect("alice")
    alice.say("antes do bob")
    bob = connect("bob")
    alice.say("/enviar-historico @bob")
    bob.wait(MsgType.MSG, badge("alice", "bob"))
    bob.leave()
    wait_for(lambda: len(server.participants()) == 1)
    back = join_again(server, "bob")
    welcome_back(back, "bob")
    assert "antes do bob" in contents(back)
    assert badge("alice", "bob") in contents(back)  # and the line that says who sent it


def test_a_reconnecting_client_only_gets_what_came_after_its_last_message(server, connect):
    alice, bob = connect("alice"), connect("bob")
    alice.say("a")
    seen = bob.wait(MsgType.MSG, "a")
    bob.leave()
    alice.wait(MsgType.MSG, "bob saiu do chat")
    alice.say("b")
    alice.say("c")
    alice.wait(MsgType.MSG, "c")
    back = join_again(server, "bob", since=seen.ts)
    wait_for(lambda: any(c.startswith("Conexão restabelecida") for c in contents(back)), timeout=5)
    said = contents(back)
    assert "b" in said and "c" in said and "a" not in said
    assert any(c.startswith("Conexão restabelecida: mensagens perdidas recuperadas (") for c in said)


def test_a_reconnecting_client_that_missed_nothing_gets_no_replay(server, connect):
    alice, bob = connect("alice"), connect("bob")
    alice.say("a")
    seen = bob.wait(MsgType.MSG, "a")
    bob.leave()
    wait_for(lambda: len(server.participants()) == 1)
    wait_for(lambda: alice.got(MsgType.MSG, "bob saiu do chat"))
    last = alice.got(MsgType.MSG, "bob saiu do chat")[0]
    back = join_again(server, "bob", since=last.ts)
    wait_for(lambda: back.got(MsgType.USERS))
    assert not any(c.startswith("Conexão restabelecida") for c in contents(back))
    assert seen.ts < last.ts


def test_live_messages_during_a_long_replay_never_interleave_or_repeat(server, connect):
    alice, bob = connect("alice"), connect("bob")
    for i in range(400):
        alice.say(f"antiga {i}")
    alice.barrier(bob)
    bob.leave()
    wait_for(lambda: len(server.participants()) == 1)

    stop = threading.Event()

    def chatter():
        i = 0
        while not stop.is_set():
            alice.say(f"ao vivo {i}")
            i += 1
            threading.Event().wait(0.001)

    thread = threading.Thread(target=chatter)
    thread.start()
    back = join_again(server, "bob")
    notice = welcome_back(back, "bob")
    stop.set()
    thread.join()
    alice.barrier(back)

    before = [m.content for m in recovered_before(back, notice)]
    assert sum(c.startswith("antiga") for c in before) == 400
    assert not any(c.startswith("ao vivo") for c in before[: before.index("antiga 399")])  # live ones never get in between
    ids = [m.id for m in back.channel.sent if m.type is MsgType.MSG and m.id]
    assert len(ids) == len(set(ids)), "a message reached the client twice"
    live = [c for c in contents(back) if c.startswith("ao vivo")]
    assert live == sorted(live, key=lambda c: int(c.split()[-1])) and len(live) == len(set(live))


# ---- the gate that keeps live messages out of a replay ------------------------------------------


def make_session():
    channel = FakeChannel()
    return ClientSession(channel), channel


def msg(id: str) -> Message:
    return protocol.make(MsgType.MSG, "alice", id, id=id)


def test_a_held_session_delivers_later_in_order_without_what_the_replay_already_sent():
    session, channel = make_session()
    session.hold()
    for id in "abc":
        session.send(msg(id))
    assert channel.sent == []
    session.release({"b"})
    assert [m.id for m in channel.sent] == ["a", "c"]
    session.send(msg("d"))
    assert [m.id for m in channel.sent] == ["a", "c", "d"]  # sending is direct again


def test_holds_nest_and_only_the_last_release_delivers():
    session, channel = make_session()
    session.hold()
    session.hold()
    session.send(msg("a"))
    session.release()
    assert channel.sent == []
    session.release()
    assert [m.id for m in channel.sent] == ["a"]


def test_a_direct_send_goes_out_even_while_held():
    session, channel = make_session()
    session.hold()
    session.send_now(msg("replayed"))
    session.send(msg("live"))
    assert [m.id for m in channel.sent] == ["replayed"]
    session.release()
    assert [m.id for m in channel.sent] == ["replayed", "live"]
