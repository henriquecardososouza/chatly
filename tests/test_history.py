import threading

from bot.history import History


def test_empty_user_has_empty_history():
    assert History().snapshot("alice") == []


def test_turn_is_stored_as_user_then_assistant():
    history = History()
    history.add_turn("alice", "pergunta", "resposta")
    assert history.snapshot("alice") == [
        {"role": "user", "content": "pergunta"},
        {"role": "assistant", "content": "resposta"},
    ]


def test_only_the_last_three_pairs_are_kept():
    history = History()
    for i in range(5):
        history.add_turn("alice", f"q{i}", f"a{i}")
    contents = [m["content"] for m in history.snapshot("alice")]
    assert contents == ["q2", "a2", "q3", "a3", "q4", "a4"]


def test_users_never_share_context():
    history = History()
    history.add_turn("alice", "segredo da alice", "ok")
    history.add_turn("bob", "pergunta do bob", "ok")
    assert all("alice" not in m["content"] for m in history.snapshot("bob"))
    assert all("bob" not in m["content"] for m in history.snapshot("alice"))


def test_snapshot_is_a_copy():
    history = History()
    history.add_turn("alice", "q", "a")
    snap = history.snapshot("alice")
    snap[0]["content"] = "adulterado"
    snap.clear()
    assert history.snapshot("alice")[0]["content"] == "q"


def test_clear_forgets_only_that_user():
    history = History()
    history.add_turn("alice", "q", "a")
    history.add_turn("bob", "q", "a")
    history.clear("alice")
    assert history.snapshot("alice") == []
    assert history.snapshot("bob")


def test_concurrent_turns_never_split_a_pair():
    history = History()

    def worker(n: int) -> None:
        for i in range(200):
            history.add_turn("alice", f"q{n}-{i}", f"a{n}-{i}")

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    messages = history.snapshot("alice")
    assert len(messages) == 6
    for question, answer in zip(messages[0::2], messages[1::2]):
        assert question["role"] == "user" and answer["role"] == "assistant"
        assert question["content"][1:] == answer["content"][1:]
