from __future__ import annotations

import pytest

from common.commands import HISTORY_USAGE, HistoryRequest, highlight_spans, is_history_command, parse_history_command


@pytest.mark.parametrize(
    "text, target",
    [
        ("/enviar-historico @ana", "ana"),
        ("/enviar-historico ana", "ana"),
        ("  /enviar-historico    @Ana_1.x-y  ", "Ana_1.x-y"),
        ("/enviar-historico\t@ana", "ana"),
        ("/enviar-historico\n@ana", "ana"),
    ],
)
def test_the_command_finds_its_target(text, target):
    assert parse_history_command(text) == HistoryRequest(target=target)


@pytest.mark.parametrize("text", ["/enviar-historico", "/enviar-historico   ", "/enviar-historico @a @b", "/enviar-historico a b"])
def test_a_missing_or_extra_argument_explains_the_usage(text):
    assert parse_history_command(text) == HistoryRequest(problem=HISTORY_USAGE)


@pytest.mark.parametrize("name", ["@", "@ana!", "@" + "a" * 33, "@a/b", "@ação"])
def test_an_invalid_name_is_explained(name):
    request = parse_history_command(f"/enviar-historico {name}")
    assert request.target is None and "não é um nome de usuário válido" in request.problem


@pytest.mark.parametrize(
    "text",
    ["", "oi", "/enviar-historicos @ana", "veja /enviar-historico @ana", "/Enviar-Historico @ana", "/outra-coisa", "enviar-historico"],
)
def test_other_text_is_not_the_command(text):
    assert parse_history_command(text) is None and not is_history_command(text)


def test_is_history_command_is_true_for_the_command_even_with_a_bad_argument():
    assert is_history_command("/enviar-historico") and is_history_command(" /enviar-historico @a @b")


@pytest.mark.parametrize(
    "text, expected",
    [
        ("/enviar-historico @ana", [("/enviar-historico", "command"), ("@ana", "mention")]),
        ("/enviar-historico", [("/enviar-historico", "command")]),
        ("/enviar-historico ana", [("/enviar-historico", "command")]),
        ("/enviar-historico @", [("/enviar-historico", "command")]),
        ("/enviar-historico @ana @rui", [("/enviar-historico", "command"), ("@ana", "mention")]),
        ("/enviar-historico @ana!", [("/enviar-historico", "command")]),
        ("  /enviar-historico   @ana  ", [("/enviar-historico", "command"), ("@ana", "mention")]),
        ("@bot oi", [("@bot", "mention")]),
        ("@bot", [("@bot", "mention")]),
        (" @bot", [("@bot", "mention")]),
        ("@boty", []),
        ("oi @bot", []),
        ("/enviar-historicos", []),
        ("", []),
    ],
)
def test_the_highlighted_spans(text, expected):
    assert [(text[a:b], kind) for a, b, kind in highlight_spans(text, "bot")] == expected


def test_the_bot_is_not_marked_in_a_private_conversation_but_the_command_is():
    assert highlight_spans("@bot oi", "bot", private=True) == []
    assert [kind for *_, kind in highlight_spans("/enviar-historico @ana", "bot", private=True)] == ["command", "mention"]


def test_the_bot_name_is_taken_literally():
    assert highlight_spans("@a.b oi", "a.b") == [(0, 4, "mention")]
    assert highlight_spans("@axb oi", "a.b") == []


# ---- the "/" and "@" menu -------------------------------------------------------------------------

from common.commands import COMMANDS, Completion, apply_completion, command_options, find_completion, mention_options  # noqa: E402

PEOPLE = [("ana", "human"), ("bob", "human"), ("bot", "bot"), ("beto", "human"), ("Abel", "human")]


@pytest.mark.parametrize(
    "text, cursor, expected",
    [
        ("/", None, Completion("command", 0, 1, "")),
        ("/env", None, Completion("command", 0, 4, "env")),
        ("  /env", None, Completion("command", 2, 6, "env")),
        ("/enviar-historico", None, Completion("command", 0, 17, "enviar-historico")),
        ("/enviar-historico ", None, None),  # the command is finished: nothing to complete
        ("oi /env", None, None),  # a command only counts at the very start
        ("@", None, Completion("mention", 0, 1, "")),
        ("@bo", None, Completion("mention", 0, 3, "bo")),
        ("oi @bo", None, Completion("mention", 3, 6, "bo")),
        ("/enviar-historico @a", None, Completion("mention", 18, 20, "a")),
        ("mail@bo", None, None),  # an @ glued to a word is not a mention
        ("oi @bo e mais", 6, Completion("mention", 3, 6, "bo")),  # the cursor, not the end of the text, decides
        ("oi @bo e mais", 13, None),
        ("@bo ", None, None),
        ("", None, None),
        ("@a!", None, None),
    ],
)
def test_what_is_being_typed(text, cursor, expected):
    assert find_completion(text, cursor) == expected


def test_commands_are_matched_by_prefix_ignoring_case():
    assert command_options("") == list(COMMANDS) and command_options("ENV") == list(COMMANDS)
    assert command_options("x") == [] and command_options("enviar-historicox") == []


def test_people_are_matched_starting_with_the_bot_then_the_rest_alphabetically():
    assert mention_options("", PEOPLE) == [("bot", "bot"), ("Abel", "human"), ("ana", "human"), ("beto", "human"), ("bob", "human")]
    assert mention_options("b", PEOPLE) == [("bot", "bot"), ("beto", "human"), ("bob", "human"), ("Abel", "human")]  # prefixes, then "contains"
    assert mention_options("BO", PEOPLE) == [("bot", "bot"), ("bob", "human")]
    assert mention_options("zz", PEOPLE) == []


def test_choosing_a_command_leaves_an_at_sign_to_open_the_people():
    text = "/env"
    assert apply_completion(text, find_completion(text), "/enviar-historico") == ("/enviar-historico @", 19)


def test_choosing_a_person_replaces_the_typed_part_and_adds_a_space():
    assert apply_completion("oi @b", find_completion("oi @b"), "bob") == ("oi @bob ", 8)
    assert apply_completion("/enviar-historico @", find_completion("/enviar-historico @"), "ana") == ("/enviar-historico @ana ", 23)


def test_choosing_in_the_middle_of_a_text_keeps_the_rest():
    text = "oi @b e mais"
    completion = find_completion(text, 5)
    assert completion == Completion("mention", 3, 5, "b")
    # no second space: the text already had one, and the cursor lands after it
    assert apply_completion(text, completion, "bob") == ("oi @bob e mais", 8)
