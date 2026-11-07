from common import protocol
from common.protocol import MsgType, ProtocolError

from conftest import FakeChannel, wait_for


def test_join_sends_welcome_and_broadcasts_users(connect):
    alice = connect("alice")
    bob = connect("bob")
    bob.wait(MsgType.WELCOME)
    wait_for(lambda: alice.users() == [("alice", "human"), ("bob", "human")])
    assert bob.users() == [("alice", "human"), ("bob", "human")]
    alice.wait(MsgType.MSG, "bob entrou no chat")


def test_duplicate_name_is_rejected_and_closed(connect):
    alice = connect("alice")
    clone = connect("alice")
    assert clone.got(MsgType.ERROR)
    wait_for(lambda: clone.channel.closed)
    assert not clone.got(MsgType.WELCOME)
    alice.say("still here")
    alice.wait(MsgType.MSG, "still here")


def test_names_clash_regardless_of_case(connect):
    connect("alice")
    clone = connect("ALICE")
    assert clone.got(MsgType.ERROR)


def test_human_cannot_take_the_bot_name(connect):
    impostor = connect("bot", "human")
    assert impostor.got(MsgType.ERROR)


def test_only_one_bot_and_it_must_use_the_configured_name(connect):
    first = connect("bot", "bot")
    assert first.got(MsgType.WELCOME)
    second = connect("bot", "bot")
    assert second.got(MsgType.ERROR)
    renamed = connect("helper", "bot")
    assert renamed.got(MsgType.ERROR)


def test_invalid_hello_is_rejected(server):
    channel = FakeChannel()
    server.attach(channel)
    channel.push(protocol.make(MsgType.HELLO, "x", '{"name": "bad name", "role": "human"}'))
    wait_for(lambda: channel.closed)
    assert channel.sent[0].type is MsgType.ERROR


def test_first_message_must_be_hello(server):
    channel = FakeChannel()
    server.attach(channel)
    channel.push(protocol.make(MsgType.MSG, "x", "hi"))
    wait_for(lambda: channel.closed)
    assert channel.sent[0].type is MsgType.ERROR


def test_public_message_reaches_everyone_including_sender(connect):
    alice, bob, carol = connect("alice"), connect("bob"), connect("carol")
    alice.say("hello all")
    for peer in (alice, bob, carol):
        assert peer.wait(MsgType.MSG, "hello all").sender == "alice"


def test_sender_name_cannot_be_spoofed(connect):
    alice, bob = connect("alice"), connect("bob")
    alice.send(protocol.make(MsgType.MSG, "bob", "forged", to="bob", req_id="x"))
    msg = bob.wait(MsgType.MSG, "forged")
    assert (msg.sender, msg.to, msg.req_id) == ("alice", None, None)


def test_direct_message_reaches_only_recipient_and_echoes_to_sender(connect):
    alice, bob, carol = connect("alice"), connect("bob"), connect("carol")
    alice.dm("bob", "psst")
    assert bob.wait(MsgType.DM).content == "psst"
    assert alice.wait(MsgType.DM).to == "bob"
    alice.barrier(carol)
    assert not carol.got(MsgType.DM)


def test_direct_message_to_unknown_user_returns_error(connect):
    alice = connect("alice")
    alice.dm("ghost", "hello?")
    assert "ghost" in alice.wait(MsgType.ERROR).content


def test_direct_message_to_the_bot_is_refused(connect):
    alice = connect("alice")
    connect("bot", "bot")
    alice.dm("bot", "hi")
    assert "@bot" in alice.wait(MsgType.ERROR).content


def test_bot_request_is_not_broadcast_and_reply_goes_only_to_requester(connect):
    alice, bob, bot = connect("alice"), connect("bob"), connect("bot", "bot")
    alice.say("@bot what is TCP?")

    request = bot.wait(MsgType.BOT_REQ)
    assert (request.sender, request.content) == ("alice", "what is TCP?")
    assert request.req_id
    echo = alice.wait(MsgType.BOT_REQ)
    assert echo.req_id == request.req_id

    bot.reply(request.req_id, "A transport protocol.")
    answer = alice.wait(MsgType.BOT_RESP)
    assert (answer.sender, answer.to, answer.req_id) == ("bot", "alice", request.req_id)

    bob.barrier(alice)
    assert not bob.got(MsgType.BOT_RESP) and not bob.got(MsgType.BOT_REQ)
    assert not any("@bot" in m.content for m in bob.got(MsgType.MSG))


def test_bot_replies_are_correlated_by_req_id_when_out_of_order(connect):
    alice, bob, bot = connect("alice"), connect("bob"), connect("bot", "bot")
    alice.say("@bot first")
    bob.say("@bot second")
    bot.wait(MsgType.BOT_REQ, count=2)
    by_user = {m.sender: m.req_id for m in bot.got(MsgType.BOT_REQ)}

    bot.reply(by_user["bob"], "answer for bob")
    bot.reply(by_user["alice"], "answer for alice")
    assert alice.wait(MsgType.BOT_RESP).content == "answer for alice"
    assert bob.wait(MsgType.BOT_RESP).content == "answer for bob"


def test_bot_error_is_forwarded_to_requester(connect):
    alice, bot = connect("alice"), connect("bot", "bot")
    alice.say("@bot hi")
    req_id = bot.wait(MsgType.BOT_REQ).req_id
    bot.reply(req_id, "LLM timed out", MsgType.BOT_ERR)
    err = alice.wait(MsgType.BOT_ERR)
    assert (err.content, err.req_id) == ("LLM timed out", req_id)


def test_bot_request_while_bot_offline_fails_immediately(connect, observer):
    alice = connect("alice")
    alice.say("@bot anyone there?")
    assert "offline" in alice.wait(MsgType.BOT_ERR).content
    assert observer.stats[2] == 0


def test_empty_bot_question_is_refused(connect):
    alice, bot = connect("alice"), connect("bot", "bot")
    alice.say("@bot    ")
    alice.wait(MsgType.ERROR)
    assert not bot.got(MsgType.BOT_REQ)


def test_bot_mention_without_trailing_space_is_ordinary_chat(connect):
    alice = connect("alice")
    alice.say("@bot")
    alice.wait(MsgType.MSG, "@bot")


def test_non_bot_cannot_send_bot_replies(connect):
    alice, bob, bot = connect("alice"), connect("bob"), connect("bot", "bot")
    alice.say("@bot hi")
    req_id = bot.wait(MsgType.BOT_REQ).req_id
    bob.reply(req_id, "forged answer")
    bob.wait(MsgType.ERROR)
    assert not alice.got(MsgType.BOT_RESP)


def test_pending_request_times_out_and_late_reply_is_dropped(server, connect, observer):
    alice, bot = connect("alice"), connect("bot", "bot")
    alice.say("@bot slow question")
    req_id = bot.wait(MsgType.BOT_REQ).req_id
    wait_for(lambda: observer.stats[2] == 1)

    assert server.expire_pending(now=float("inf")) == 1
    err = alice.wait(MsgType.BOT_ERR)
    assert (err.req_id, err.sender) == (req_id, "server")
    assert observer.stats[2] == 0

    bot.reply(req_id, "too late")
    bot.barrier(alice)
    assert not alice.got(MsgType.BOT_RESP)


def test_unexpired_requests_are_left_alone(server, connect):
    alice, bot = connect("alice"), connect("bot", "bot")
    alice.say("@bot hi")
    bot.wait(MsgType.BOT_REQ)
    assert server.expire_pending(now=0.0) == 0


def test_requester_leaving_drops_its_pending_requests(connect, observer):
    alice, bob, bot = connect("alice"), connect("bob"), connect("bot", "bot")
    alice.say("@bot hi")
    req_id = bot.wait(MsgType.BOT_REQ).req_id
    alice.channel.push(ProtocolError("abrupt"))
    wait_for(lambda: observer.stats[2] == 0 and observer.stats[0] == 2)

    bot.reply(req_id, "nobody listening")
    bot.barrier(bob)
    assert not bob.got(MsgType.BOT_RESP)


def test_bot_disconnect_fails_all_pending_requests(connect, observer):
    alice, bob, bot = connect("alice"), connect("bob"), connect("bot", "bot")
    alice.say("@bot one")
    bob.say("@bot two")
    bot.wait(MsgType.BOT_REQ, count=2)

    bot.channel.close()
    assert "desconectou" in alice.wait(MsgType.BOT_ERR).content
    assert "desconectou" in bob.wait(MsgType.BOT_ERR).content
    assert observer.stats[2] == 0
    wait_for(lambda: ("bot", "bot") not in alice.users())


def test_abrupt_disconnect_updates_everyone(connect, observer):
    alice, bob = connect("alice"), connect("bob")
    bob.channel.close()
    wait_for(lambda: alice.users() == [("alice", "human")])
    alice.wait(MsgType.MSG, "bob saiu do chat")
    assert observer.stats[0] == 1


def test_graceful_leave_updates_everyone(connect):
    alice, bob = connect("alice"), connect("bob")
    bob.leave()
    wait_for(lambda: alice.users() == [("alice", "human")])
    wait_for(lambda: bob.channel.closed)


def test_malformed_frame_drops_only_that_connection(connect):
    alice, bob = connect("alice"), connect("bob")
    bob.channel.push(ProtocolError("frame too large"))
    wait_for(lambda: bob.channel.closed)
    alice.wait(MsgType.MSG, "bob saiu do chat")
    alice.say("unaffected")
    alice.wait(MsgType.MSG, "unaffected")


def test_departed_name_can_be_reused(connect):
    first = connect("alice")
    first.leave()
    wait_for(lambda: first.channel.closed)
    again = connect("alice")
    assert again.got(MsgType.WELCOME)


def test_kick_disconnects_the_participant(server, connect):
    alice, bob = connect("alice"), connect("bob")
    assert server.kick("bob")
    wait_for(lambda: bob.channel.closed)
    assert bob.got(MsgType.ERROR)
    wait_for(lambda: alice.users() == [("alice", "human")])
    assert not server.kick("bob")


def test_dead_recipient_does_not_break_a_broadcast(connect):
    alice, bob, carol = connect("alice"), connect("bob"), connect("carol")
    bob.channel.closed = True  # sends to bob now raise BrokenPipeError
    alice.say("anyone?")
    carol.wait(MsgType.MSG, "anyone?")


def test_observer_sees_routed_messages_and_counters(connect, observer):
    alice, bob = connect("alice"), connect("bob")
    alice.dm("bob", "x")
    bob.wait(MsgType.DM)
    wait_for(lambda: any(m.type is MsgType.DM for m in observer.routed))
    wait_for(lambda: {p.name: p.messages_sent for p in observer.participants}.get("alice") == 1)
    assert observer.stats[0] == 2
    assert ("info", "alice identificou-se como humano (fake:0)") in observer.events
