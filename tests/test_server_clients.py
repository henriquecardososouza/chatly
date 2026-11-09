"""The server window's "Conectar novo usuário": opens `client.main` in a new process, connected to this server."""

import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from common.config import Config, load_config
from server.core import ChatServer
from server.gui.main_window import ServerWindow
from server.main import client_command

from conftest import wait_for

SLEEPER = [sys.executable, "-c", "import time; time.sleep(60)"]


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def make_window(command=SLEEPER, **kwargs):
    window = ServerWindow(
        lambda bridge: ChatServer(host="127.0.0.1", port=0, observer=bridge),
        "127.0.0.1:0",
        tls_enabled=False,
        client_command=(lambda server: command) if command is not None else None,
        **kwargs,
    )
    window.show()
    return window


def pump(qapp, predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "condition not met in time"
        qapp.processEvents()
        time.sleep(0.01)


def events(window):
    return [window.events.row_at(i).text for i in range(window.events.rowCount())]


def test_the_button_exists_only_with_a_way_to_start_clients(qapp):
    with_button, without = make_window(), make_window(command=None)
    try:
        assert with_button.client_button.text() == "Conectar novo usuário"
        assert with_button.client_action.isVisible() and not without.client_action.isVisible()
    finally:
        with_button.close()
        without.close()


def test_the_button_works_only_while_the_server_is_running(qapp):
    window = make_window()
    try:
        assert not window.client_button.isEnabled()  # stopped
        window.start_server()
        assert window.client_button.isEnabled()
        window.stop_server()
        pump(qapp, lambda: not window.client_button.isEnabled())
        window.connect_new_user()  # a stray click while stopped does nothing
        assert window._clients == []
    finally:
        window.close()


def test_clicking_starts_a_new_process_and_closing_the_window_ends_it(qapp):
    window = make_window()
    try:
        window.start_server()
        window.client_button.click()
        window.client_button.click()
        assert len(window._clients) == 2 and all(p.poll() is None for p in window._clients)
        assert any("Novo cliente aberto" in text for text in events(window))
        clients = list(window._clients)
    finally:
        window.close()
    assert all(p.poll() is not None for p in clients)  # they do not outlive the server window


def test_a_client_that_was_closed_by_its_user_is_forgotten(qapp):
    window = make_window(command=[sys.executable, "-c", "pass"])
    try:
        window.start_server()
        window.connect_new_user()
        first = window._clients[0]
        wait_for(lambda: first.poll() is not None)
        window.connect_new_user()
        assert first not in window._clients and len(window._clients) == 1
    finally:
        window.close()


def test_a_client_that_cannot_start_is_reported(qapp, monkeypatch):
    shown = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *args: shown.append(args[2]))
    window = make_window(command=["/nao/existe/client"])
    try:
        window.start_server()
        window.connect_new_user()
        assert window._clients == []
        assert shown and "Não foi possível abrir o cliente" in shown[0]
        assert any("Não foi possível abrir o cliente" in text for text in events(window))
    finally:
        window.close()


def test_the_client_command_targets_the_running_server_and_asks_for_the_login():
    cfg = load_config()
    server = ChatServer("0.0.0.0", 0)
    server.port = 6123
    command = client_command(cfg, server)
    assert command[:3] == [sys.executable, "-m", "client.main"]
    assert command[command.index("--host") + 1] == "127.0.0.1"  # a server on every interface is reached by loopback
    assert command[command.index("--port") + 1] == "6123"
    assert command[command.index("--config") + 1] == cfg.source
    assert "--no-tls" not in command
    assert "--name" not in command and "--auto-connect" not in command  # so the login dialog appears

    cfg.tls.enabled = False
    server.host = "192.168.0.7"
    command = client_command(cfg, server)
    assert "--no-tls" in command and command[command.index("--host") + 1] == "192.168.0.7"

    assert "--config" not in client_command(Config(), server)  # defaults only: nothing to point at


def test_the_command_really_opens_the_client_with_its_login_screen(qapp):
    """The generated command line is accepted by client.main, which then waits at the login instead of exiting."""
    cfg = load_config()
    cfg.tls.enabled = False
    window = make_window(command=None)
    server = ChatServer("127.0.0.1", 0)
    server.port = 5999
    window._client_command = lambda s: client_command(cfg, s)
    window.server = server  # no need to listen: the client only has to start and show its login
    try:
        window.connect_new_user()
        process = window._clients[0]
        time.sleep(4)
        assert process.poll() is None, "the client exited instead of showing its login"
    finally:
        window.server = None
        window.close()


def test_the_console_observer_survives_text_the_console_cannot_encode(capsys, monkeypatch):
    from server.main import ConsoleObserver

    class Narrow:  # a console in a legacy code page: no arrow
        def write(self, text):
            text.encode("cp1252")

        def flush(self):
            pass

    monkeypatch.setattr(sys, "stdout", Narrow())
    ConsoleObserver().on_event(time.time(), "info", "Resposta do bot abc → ana (BOT_RESP)")  # must not raise


# ---- the bot button ---------------------------------------------------------------------------------

from server.main import bot_command  # noqa: E402

BOT_THAT_TALKS = [sys.executable, "-u", "-c", "import time; print('conectado ao servidor', flush=True); print('segundo aviso', flush=True); time.sleep(60)"]


def make_bot_window(command=BOT_THAT_TALKS, **kwargs):
    window = ServerWindow(
        lambda bridge: ChatServer(host="127.0.0.1", port=0, observer=bridge),
        "127.0.0.1:0",
        tls_enabled=False,
        bot_command=(lambda server: command) if command is not None else None,
        **kwargs,
    )
    window.show()
    return window


def test_the_bot_button_exists_only_with_a_way_to_start_the_bot(qapp):
    with_button, without = make_bot_window(), make_bot_window(command=None)
    try:
        assert with_button.bot_button.text() == "Iniciar bot"
        assert with_button.bot_action.isVisible() and not without.bot_action.isVisible()
    finally:
        with_button.close()
        without.close()


def test_the_bot_can_only_be_started_while_the_server_runs(qapp):
    window = make_bot_window()
    try:
        assert not window.bot_button.isEnabled()
        window.start_bot()  # a stray call while stopped does nothing
        assert not window.bot_running
        window.start_server()
        assert window.bot_button.isEnabled()
    finally:
        window.close()


def test_the_button_starts_the_bot_and_shows_what_it_prints_in_the_events(qapp):
    window = make_bot_window()
    try:
        window.start_server()
        window.bot_button.click()
        assert window.bot_running and window.bot_button.text() == "Parar bot"
        pump(qapp, lambda: "bot: segundo aviso" in events(window))
        assert "bot: conectado ao servidor" in events(window)
        assert any("Bot iniciado" in text for text in events(window))
        window.bot_button.click()  # the same button stops it
        pump(qapp, lambda: not window.bot_running and window.bot_button.text() == "Iniciar bot")
        assert any(text == "Bot encerrado" for text in events(window))
    finally:
        window.close()


def test_a_second_start_while_the_bot_runs_does_nothing(qapp):
    window = make_bot_window()
    try:
        window.start_server()
        window.start_bot()
        first = window._bot
        window.start_bot()
        assert window._bot is first
    finally:
        window.close()


def test_a_bot_that_fails_is_explained_in_the_window_because_there_is_no_console(qapp, monkeypatch):
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: shown.append(args[2]))
    crash = [sys.executable, "-c", "import sys; print('LLM_API_KEY ausente: defina a chave no .env'); sys.exit(3)"]
    window = make_bot_window(command=crash)
    try:
        window.start_server()
        window.bot_button.click()
        pump(qapp, lambda: shown)
        assert "código 3" in shown[0] and "LLM_API_KEY ausente" in shown[0]
        assert any("O bot encerrou com erro (código 3)" in text for text in events(window))
        assert not window.bot_running and window.bot_button.text() == "Iniciar bot"  # and it can be tried again
    finally:
        window.close()


def test_a_bot_that_ends_cleanly_or_is_stopped_by_the_user_shows_no_alert(qapp, monkeypatch):
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: shown.append(args))
    window = make_bot_window(command=[sys.executable, "-c", "pass"])
    try:
        window.start_server()
        window.start_bot()
        pump(qapp, lambda: any(text == "Bot encerrado" for text in events(window)))
        assert shown == []
    finally:
        window.close()


def test_a_bot_that_cannot_start_is_reported(qapp, monkeypatch):
    shown = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *args: shown.append(args[2]))
    window = make_bot_window(command=["/nao/existe/bot"])
    try:
        window.start_server()
        window.start_bot()
        assert not window.bot_running and shown and "Não foi possível iniciar o bot" in shown[0]
    finally:
        window.close()


def test_stopping_the_server_stops_the_bot_and_closing_the_window_ends_it(qapp):
    window = make_bot_window()
    window.start_server()
    window.start_bot()
    bot = window._bot
    window.stop_server()
    pump(qapp, lambda: bot.poll() is not None)  # a bot with no server has nothing to do
    assert not window.bot_button.isEnabled()
    window.start_server()
    window.start_bot()
    second = window._bot
    window.close()
    assert second.poll() is not None  # it does not outlive the window


def test_a_bot_connected_by_other_means_disables_the_button(qapp):
    window = make_bot_window()
    try:
        window.start_server()
        from conftest import Peer

        bot = Peer(window.server, "bot", "bot")
        wait_for(lambda: bot.got(__import__("common.protocol", fromlist=["MsgType"]).MsgType.WELCOME))
        pump(qapp, lambda: not window.bot_button.isEnabled())
        assert "Já há um bot" in window.bot_button.toolTip()
        bot.leave()
        pump(qapp, lambda: window.bot_button.isEnabled())
    finally:
        window.close()


def test_the_bot_command_targets_this_server_and_follows_its_tls_and_config():
    cfg = load_config()
    server = ChatServer("0.0.0.0", 0)
    server.port = 6123
    command = bot_command(cfg, server)
    assert command[:3] == [sys.executable, "-m", "bot.main"]
    assert command[command.index("--host") + 1] == "127.0.0.1" and command[command.index("--port") + 1] == "6123"
    assert command[command.index("--config") + 1] == cfg.source
    assert "--stub" not in command and "--no-tls" not in command

    cfg.tls.enabled = False
    command = bot_command(cfg, server, stub=True, llm_delay=2.5)
    assert "--no-tls" in command and "--stub" in command and command[command.index("--llm-delay") + 1] == "2.5"


# ---- the web interface button, and clients without a console window ----------------------------------

from server import gui as _gui  # noqa: E402,F401
from server.gui import main_window as main_window_module  # noqa: E402
from server.main import web_command  # noqa: E402

WEB_THAT_TALKS = [sys.executable, "-u", "-c", "import time; print('Interface web em http://192.168.0.5:9000', flush=True); time.sleep(60)"]


def make_full_window(web=WEB_THAT_TALKS, bot=BOT_THAT_TALKS, **kwargs):
    window = ServerWindow(
        lambda bridge: ChatServer(host="127.0.0.1", port=0, observer=bridge),
        "127.0.0.1:0",
        tls_enabled=False,
        bot_command=(lambda server: bot) if bot is not None else None,
        web_command=(lambda server: web) if web is not None else None,
        **kwargs,
    )
    window.show()
    return window


def test_the_web_button_exists_only_with_a_way_to_start_the_web_interface(qapp):
    with_button, without = make_full_window(), make_full_window(web=None)
    try:
        assert with_button.web_button.text() == "Iniciar web"
        assert with_button.web_action.isVisible() and not without.web_action.isVisible()
        assert without.bot_action.isVisible()  # the others are not affected
    finally:
        with_button.close()
        without.close()


def test_the_web_interface_can_only_be_started_while_the_server_runs(qapp):
    window = make_full_window()
    try:
        assert not window.web_button.isEnabled()
        window.start_web()
        assert not window.web_running
        window.start_server()
        assert window.web_button.isEnabled()
    finally:
        window.close()


def test_the_web_button_starts_it_shows_its_address_in_the_events_and_stops_it(qapp):
    window = make_full_window()
    try:
        window.start_server()
        window.web_button.click()
        assert window.web_running and window.web_button.text() == "Parar web"
        pump(qapp, lambda: "web: Interface web em http://192.168.0.5:9000" in events(window))
        assert any("Interface web iniciada" in text for text in events(window))
        window.web_button.click()
        pump(qapp, lambda: not window.web_running and window.web_button.text() == "Iniciar web")
        assert "Interface web encerrada" in events(window)
    finally:
        window.close()


def test_the_bot_and_the_web_interface_run_independently(qapp):
    window = make_full_window()
    try:
        window.start_server()
        window.start_bot()
        window.start_web()
        assert window.bot_running and window.web_running
        window.web_button.click()  # stop only the web interface
        pump(qapp, lambda: not window.web_running)
        assert window.bot_running and window.bot_button.text() == "Parar bot"
        pump(qapp, lambda: "bot: conectado ao servidor" in events(window))
        assert not any(text.startswith("web: ") and "conectado" in text for text in events(window))  # lines keep their owner
    finally:
        window.close()


def test_a_web_interface_that_fails_is_explained_in_the_window(qapp, monkeypatch):
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: shown.append((args[1], args[2])))
    crash = [sys.executable, "-c", "import sys; print('Address already in use: porta 9000'); sys.exit(2)"]
    window = make_full_window(web=crash)
    try:
        window.start_server()
        window.web_button.click()
        pump(qapp, lambda: shown)
        title, text = shown[0]
        assert title == "A interface web encerrou" and "código 2" in text and "porta 9000" in text
        assert any("A interface web encerrou com erro (código 2)" in t for t in events(window))
        assert not window.web_running and window.web_button.text() == "Iniciar web"
    finally:
        window.close()


def test_a_web_interface_that_cannot_start_is_reported(qapp, monkeypatch):
    shown = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *args: shown.append(args[2]))
    window = make_full_window(web=["/nao/existe/web"])
    try:
        window.start_server()
        window.start_web()
        assert shown and "Não foi possível iniciar a interface web" in shown[0]
    finally:
        window.close()


def test_stopping_the_server_or_closing_the_window_ends_the_web_interface_too(qapp):
    window = make_full_window()
    window.start_server()
    window.start_web()
    web = window.web_helper.process.process
    window.stop_server()
    pump(qapp, lambda: web.poll() is not None)
    window.start_server()
    window.start_web()
    second = window.web_helper.process.process
    window.close()
    assert second.poll() is not None


def test_the_web_command_targets_this_server_and_keeps_the_web_address_from_the_config():
    cfg = load_config()
    server = ChatServer("0.0.0.0", 0)
    server.port = 6123
    command = web_command(cfg, server)
    assert command[:3] == [sys.executable, "-m", "web"]
    assert command[command.index("--host") + 1] == "127.0.0.1" and command[command.index("--port") + 1] == "6123"
    assert command[command.index("--config") + 1] == cfg.source  # the page's own address and limit come from [web] there
    assert "--web-port" not in command and "--no-tls" not in command
    cfg.tls.enabled = False
    assert "--no-tls" in web_command(cfg, server)


def test_a_new_client_is_started_without_a_console_window_of_its_own(qapp, monkeypatch):
    """The button used a plain Popen, which opens a console beside the client's window when the program is compiled."""
    started = []

    class Fake:
        pid = 1

        def poll(self):
            return None

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

    monkeypatch.setattr(main_window_module, "spawn", lambda command, cwd=None, capture=False: started.append((command, capture)) or Fake())
    monkeypatch.setattr(main_window_module, "terminate_tree", lambda process: None)
    window = make_window()
    try:
        window.start_server()
        window.connect_new_user()
        assert started == [(SLEEPER, False)]  # through spawn(): no console window, output not shared
    finally:
        window.close()


def test_the_bot_and_the_web_interface_that_were_up_come_back_when_the_server_is_started_again(qapp):
    window = make_full_window()
    try:
        window.start_server()
        window.start_bot()
        window.start_web()
        old_bot, old_web = window._bot, window.web_helper.process.process
        window.stop_server()
        pump(qapp, lambda: old_bot.poll() is not None and old_web.poll() is not None and window.toggle_button.isEnabled())
        assert not window.bot_running and not window.web_running
        window.start_server()
        assert window.bot_running and window.web_running  # resumed, without clicking them again
        assert window._bot is not old_bot and window.web_helper.process.process is not old_web
        assert any("Retomando: bot" in text for text in events(window)) and any("Retomando: web" in text for text in events(window))
    finally:
        window.close()


def test_what_was_not_running_is_not_started_when_the_server_comes_back(qapp):
    window = make_full_window()
    try:
        window.start_server()
        window.start_web()  # only the web interface
        window.stop_server()
        pump(qapp, lambda: not window.web_running and window.toggle_button.isEnabled())
        window.start_server()
        assert window.web_running and not window.bot_running
    finally:
        window.close()
