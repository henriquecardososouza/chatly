import argparse

import pytest

from chatly import launcher
from chatly.launcher import add_args, build_commands


def parse(*argv: str, demo: bool = False) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    add_args(parser, default_users=launcher.DEMO_USERS if demo else "")
    return parser.parse_args(argv)


def test_by_default_it_starts_the_server_and_the_bot_only():
    commands = build_commands(parse(), python="py")
    assert list(commands) == ["servidor", "bot"]
    assert commands["servidor"] == ["py", "-m", "server.main"]
    assert commands["bot"] == ["py", "-m", "bot.main"]


def test_no_bot_leaves_only_the_server():
    assert list(build_commands(parse("--no-bot"), python="py")) == ["servidor"]


def test_not_bot_is_accepted_as_an_alias():
    assert list(build_commands(parse("--not-bot"), python="py")) == ["servidor"]


def test_no_server_leaves_only_the_bot():
    commands = build_commands(parse("--no-server"), python="py")
    assert list(commands) == ["bot"]
    assert commands["bot"][:3] == ["py", "-m", "bot.main"]


def test_both_off_means_nothing_to_run():
    assert build_commands(parse("--no-server", "--no-bot"), python="py") == {}


def test_no_tls_host_port_and_config_reach_every_process():
    args = parse("--no-tls", "--host", "0.0.0.0", "--port", "6001", "--config", "outro.toml", "--users", "ana")
    for label, command in build_commands(args, python="py").items():
        assert "--no-tls" in command, label
        assert command[command.index("--host") + 1] == "0.0.0.0", label
        assert command[command.index("--port") + 1] == "6001", label
        assert command[command.index("--config") + 1] == "outro.toml", label


def test_bot_flags_only_apply_to_the_bot():
    commands = build_commands(parse("--stub", "--llm-delay", "60", "--users", "ana"), python="py")
    assert "--stub" in commands["bot"] and commands["bot"][commands["bot"].index("--llm-delay") + 1] == "60.0"
    assert "--stub" not in commands["servidor"] and "--llm-delay" not in commands["ana"]


def test_clients_are_opt_in_with_users_and_get_distinct_positions():
    assert list(build_commands(parse(), python="py")) == ["servidor", "bot"]
    commands = build_commands(parse("--users", "ana, rui"), python="py")
    assert list(commands) == ["servidor", "bot", "ana", "rui"]
    assert "--auto-connect" in commands["ana"] and commands["ana"][commands["ana"].index("--name") + 1] == "ana"
    positions = {commands[n][commands[n].index("--pos") + 1] for n in ("ana", "rui")}
    assert len(positions) == 2


def test_the_demo_defaults_to_three_clients():
    commands = build_commands(parse(demo=True), python="py")
    assert list(commands) == ["servidor", "bot", "alice", "bob", "carol"]
    assert list(build_commands(parse("--no-bot", demo=True), python="py"))[:2] == ["servidor", "alice"]


def test_the_web_interface_is_opt_in_and_starts_after_the_bot():
    assert "web" not in build_commands(parse(), python="py")
    commands = build_commands(parse("--web", "--users", "ana"), python="py")
    assert list(commands) == ["servidor", "bot", "web", "ana"]
    assert commands["web"] == ["py", "-m", "web"]


def test_the_web_process_gets_the_chat_flags_and_its_own_options():
    args = parse("--web", "--no-tls", "--host", "10.0.0.5", "--port", "6001", "--web-host", "127.0.0.1",
                 "--web-port", "9100", "--max-sessions", "3", "--config", "x.toml")
    web = build_commands(args, python="py")["web"]
    for flag, value in (("--host", "10.0.0.5"), ("--port", "6001"), ("--config", "x.toml"),
                        ("--web-host", "127.0.0.1"), ("--web-port", "9100"), ("--max-sessions", "3")):
        assert web[web.index(flag) + 1] == value, flag
    assert "--no-tls" in web


def test_web_options_do_not_leak_into_the_other_processes():
    commands = build_commands(parse("--web", "--web-port", "9100", "--max-sessions", "3", "--users", "ana"), python="py")
    for label in ("servidor", "bot", "ana"):
        assert not {"--web-port", "--web-host", "--max-sessions", "--web"} & set(commands[label]), label


def test_web_can_run_alone_against_an_existing_server():
    assert list(build_commands(parse("--no-server", "--no-bot", "--web"), python="py")) == ["web"]


def test_running_with_nothing_to_start_reports_it_and_fails(capsys):
    assert launcher.main(["--no-server", "--no-bot"]) == 2
    assert "Nada para executar" in capsys.readouterr().err


@pytest.mark.parametrize("flag", ["--no-server", "--no-bot", "--not-bot", "--no-tls"])
def test_flags_do_not_need_a_value(flag):
    assert parse(flag) is not None
