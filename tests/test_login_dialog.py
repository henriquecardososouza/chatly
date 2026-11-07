"""The login dialog asks only for the user name; everything else comes from the configuration."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox, QLineEdit, QPushButton, QSpinBox

from client import main as client_main
from client.gui.login_dialog import LoginDialog, LoginSettings
from common.config import load_config
from gui_common.theme import apply_theme

SERVER = LoginSettings(host="10.0.0.7", port=6001, name="", tls=False, ca="/certs/ca.pem")


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    return app


@pytest.fixture
def dialog(qapp):
    dlg = LoginDialog(SERVER)
    dlg.show()
    qapp.processEvents()
    yield dlg
    dlg.close()


def type_name(dialog, text):
    dialog.name.clear()
    QTest.keyClicks(dialog.name, text)


def test_the_only_input_is_the_user_name(dialog):
    assert dialog.findChildren(QLineEdit) == [dialog.name]
    assert not dialog.findChildren(QCheckBox) and not dialog.findChildren(QSpinBox)
    assert sorted(b.text() for b in dialog.findChildren(QPushButton)) == ["Cancelar", "Entrar"]


def test_the_at_sign_is_a_visual_prefix_and_not_part_of_the_name(dialog):
    type_name(dialog, "ana")
    assert dialog.name.text() == "ana"
    assert dialog.settings().name == "ana"
    assert dialog.name.textMargins().left() > 0  # room reserved for the painted "@"


def test_the_prefix_is_painted(dialog, qapp):
    # The "@" lives in the field's left padding. An unprefixed line edit of the same size is blank there.
    plain = QLineEdit()
    plain.resize(dialog.name.size())
    plain.show()
    qapp.processEvents()
    height = dialog.name.height()
    ours = dialog.name.grab().toImage().copy(10, 0, 14, height)
    blank = plain.grab().toImage().copy(10, 0, 14, height)
    assert ours != blank


def test_typing_or_pasting_an_at_sign_does_not_double_it(dialog):
    type_name(dialog, "@ana")
    assert dialog.name.text() == "ana"
    dialog.name.clear()
    dialog.name.textEdited.emit("@@rui")  # what a paste looks like
    assert dialog.name.text() == "rui"


def test_only_valid_name_characters_can_be_typed(dialog):
    type_name(dialog, "an a/b?c-d.e_f")
    assert dialog.name.text() == "anabc-d.e_f"


def test_the_name_is_limited_to_32_characters(dialog):
    type_name(dialog, "x" * 50)
    assert len(dialog.name.text()) == 32


def test_server_and_tls_come_from_the_defaults_untouched(dialog):
    type_name(dialog, "ana")
    settings = dialog.settings()
    assert (settings.host, settings.port, settings.tls, settings.ca) == ("10.0.0.7", 6001, False, "/certs/ca.pem")
    assert "10.0.0.7:6001" in dialog.server_info.text() and "sem criptografia" in dialog.server_info.text()


def test_the_server_line_mentions_tls_when_it_is_on(qapp):
    dlg = LoginDialog(LoginSettings(host="127.0.0.1", port=5050, tls=True))
    assert "127.0.0.1:5050" in dlg.server_info.text() and "com TLS" in dlg.server_info.text()


def test_a_prefilled_name_is_shown(qapp):
    dlg = LoginDialog(LoginSettings(name="alice"))
    assert dlg.name.text() == "alice" and dlg.settings().name == "alice"


def test_an_empty_name_is_refused_with_a_message(dialog):
    QTest.mouseClick(dialog.connect_button, Qt.LeftButton)
    assert dialog.result() != LoginDialog.Accepted
    assert dialog.message.isVisible() and "nome" in dialog.message.text()


def test_the_reserved_server_name_is_refused(dialog):
    type_name(dialog, "server")
    QTest.mouseClick(dialog.connect_button, Qt.LeftButton)
    assert dialog.result() != LoginDialog.Accepted and dialog.message.isVisible()


def test_enter_and_the_button_both_accept_a_valid_name(qapp):
    for submit in ("enter", "button"):
        dlg = LoginDialog(SERVER)
        dlg.show()
        type_name(dlg, "ana")
        if submit == "enter":
            QTest.keyClick(dlg.name, Qt.Key_Return)
        else:
            QTest.mouseClick(dlg.connect_button, Qt.LeftButton)
        assert dlg.result() == LoginDialog.Accepted, submit


def test_a_connection_error_is_shown(qapp):
    dlg = LoginDialog(SERVER, error="Não foi possível conectar: Conexão recusada.")
    dlg.show()
    assert dlg.message.isVisible() and "Conexão recusada" in dlg.message.text()


def test_the_name_field_has_focus_and_the_labels_are_selectable(dialog):
    assert dialog.name.hasFocus() or dialog.focusWidget() is dialog.name
    assert dialog.server_info.textInteractionFlags() & Qt.TextSelectableByMouse


def test_the_client_gets_host_port_and_tls_from_the_config_and_the_command_line(qapp):
    cfg = load_config()
    app = client_main.ClientApp(qapp, cfg, name="")
    assert (app.settings.host, app.settings.port, app.settings.tls) == (
        cfg.server.host, cfg.server.port, cfg.tls.enabled,
    )
    cfg.server.host, cfg.server.port, cfg.tls.enabled = "192.168.0.9", 7000, False  # as --host/--port/--no-tls do
    overridden = client_main.ClientApp(qapp, cfg, name="ana")
    assert (overridden.settings.host, overridden.settings.port, overridden.settings.tls) == ("192.168.0.9", 7000, False)
    assert overridden.settings.name == "ana"
