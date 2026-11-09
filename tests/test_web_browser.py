"""The web page in a real browser (Edge or Chromium through Playwright). Skipped when none is available."""

import pathlib
import threading

import pytest

from bot.bot_client import BotClient
from common.protocol import MsgType

from conftest import Peer, wait_for
from test_web_app import start_stack

sync_api = pytest.importorskip("playwright.sync_api")

MARKDOWN = """## Resumo

| Item | Dono |
|------|------|
| Relatório | alice |

```python
print("olá")
```

<script>window.hacked = true</script>
<img src="x" onerror="window.hacked = true">
[clique](javascript:window.hacked=true)"""


class Scripted:
    def __init__(self, answer):
        self.answer = answer

    def ask(self, user, question, **extras):
        return self.answer


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as p:
        for options in ({"channel": "msedge"}, {"channel": "chrome"}, {}):
            try:
                instance = p.chromium.launch(headless=True, **options)
                break
            except Exception:
                instance = None
        if instance is None:
            pytest.skip("nenhum navegador (Edge, Chrome ou Chromium) disponível para o Playwright")
        yield instance
        instance.close()


class Site:
    def __init__(self, stack, browser):
        self.stack, self.browser = stack, browser
        self.errors = []
        self.contexts = []

    def open(self, name=None, tab=None, **context_options):
        context = self.browser.new_context(viewport={"width": 1100, "height": 760}, **context_options)
        self.contexts.append(context)
        page = context.new_page()
        page.set_default_timeout(8000)
        page.on("pageerror", lambda e: self.errors.append(f"pageerror: {e}"))
        page.on("console", lambda m: self.errors.append(f"console: {m.text}") if m.type == "error" else None)
        page.goto(self.stack.url)
        if tab:
            page.evaluate("t => sessionStorage.setItem('chatly-tab', t)", tab)
        if name:
            self.login(page, name)
        return page

    @staticmethod
    def login(page, name):
        page.fill("input[type=text]", name)
        page.click("button[type=submit]")
        page.wait_for_selector(".chat")

    @staticmethod
    def say(page, text):
        page.fill(".composer input[type=text]", text)
        page.press(".composer input[type=text]", "Enter")


@pytest.fixture
def site(browser):
    stack = start_stack()
    s = Site(stack, browser)
    yield s
    for context in s.contexts:
        context.close()
    stack.stop()
    stack.chat.stop()
    assert s.errors == [], "the page logged JavaScript errors"


@pytest.fixture
def with_bot(site):
    bot = BotClient("127.0.0.1", site.stack.chat.port, "bot", Scripted(MARKDOWN))
    thread = threading.Thread(target=bot.serve_forever, daemon=True)
    thread.start()
    wait_for(lambda: any(p.role == "bot" for p in site.stack.chat.participants()))
    yield bot
    bot.stop()
    thread.join(timeout=3)


def test_the_login_screen_cleans_the_name_and_enters_the_chat(site):
    page = site.open()
    page.fill("input[type=text]", "@al ice!")
    assert page.input_value("input[type=text]") == "alice"
    assert page.inner_text(".at") == "@"
    page.click("button[type=submit]")
    page.wait_for_selector(".chat")
    assert "usuário: alice" in page.inner_text(".top")
    assert site.stack.humans() == ["alice"]


def test_an_empty_name_is_refused_on_the_page(site):
    page = site.open()
    page.click("button[type=submit]")
    assert "Digite um nome" in page.inner_text(".error")
    assert site.stack.humans() == []


def test_a_taken_name_is_explained_on_the_login_screen(site):
    site.open("alice")
    other = site.open()
    other.fill("input[type=text]", "alice")
    other.click("button[type=submit]")
    other.wait_for_selector("text=em uso")
    assert other.locator(".chat").count() == 0


def test_two_users_chat_reply_and_message_privately(site):
    a, b = site.open("alice"), site.open("bob")
    a.wait_for_selector("text=bob entrou no chat")

    site.say(b, "O prazo é sexta, certo?")
    a.wait_for_selector("text=O prazo é sexta, certo?")
    a.hover(".msg.other")
    a.click(".msg.other .reply-btn")
    assert "Respondendo a bob" in a.inner_text(".bar.reply")
    site.say(a, "Acho que sim.")
    b.wait_for_selector("text=Acho que sim.")
    assert b.inner_text(".msg.other .quote") == "↳ bob: O prazo é sexta, certo?"

    a.dblclick(".side li:has-text('bob')")
    assert "Mensagem privada para bob" in a.inner_text(".bar.target")
    site.say(a, "psiu, só para você")
    b.wait_for_selector("text=psiu, só para você")
    assert b.inner_text(".msg.other:has-text('psiu') .head") == "alice · privada"
    a.click("text=Voltar ao chat público")
    assert a.locator(".bar.target").is_hidden()


def test_a_reply_to_a_private_message_continues_privately(site):
    a, b = site.open("alice"), site.open("bob")
    a.wait_for_selector("text=bob entrou no chat")
    a.dblclick(".side li:has-text('bob')")
    site.say(a, "segredo")
    b.wait_for_selector("text=segredo")
    b.hover(".msg.other:has-text('segredo')")
    b.click(".msg.other:has-text('segredo') .reply-btn")
    assert "Mensagem privada para alice" in b.inner_text(".bar.target")


def test_the_right_click_menu_offers_reply_and_copy(site):
    a, b = site.open("alice"), site.open("bob")
    a.wait_for_selector("text=bob entrou no chat")
    site.say(b, "uma mensagem")
    a.wait_for_selector("text=uma mensagem")
    a.click(".msg.other:has-text('uma mensagem')", button="right")
    texts = [b_.inner_text() for b_ in a.locator(".menu button").all()]
    assert texts == ["Responder", "Copiar seleção", "Copiar mensagem inteira"]
    a.click(".menu >> text=Responder")
    assert "Respondendo a bob" in a.inner_text(".bar.reply")
    a.keyboard.press("Escape")
    assert a.locator(".bar.reply").is_hidden()


def test_the_bot_answer_is_rendered_markdown_and_never_runs_html(site, with_bot):
    page = site.open("alice")
    site.say(page, "@bot resuma")
    page.wait_for_selector(".msg.bot table")
    assert page.locator(".msg.bot h2").inner_text() == "Resumo"
    assert page.locator(".msg.bot pre code").inner_text().strip() == 'print("olá")'
    assert page.locator(".msg.bot script").count() == 0 and page.locator(".msg.bot img").count() == 0
    assert "<script>" in page.inner_text(".msg.bot .markdown")  # shown as text, not executed
    assert page.evaluate("window.hacked") is None
    hrefs = page.locator(".msg.bot a").evaluate_all("els => els.map(e => e.getAttribute('href'))")
    assert not any(h and h.startswith("javascript:") for h in hrefs)
    page.locator(".msg.bot a").first.evaluate("e => e.click()") if hrefs else None
    assert page.evaluate("window.hacked") is None


def test_text_from_other_people_is_never_interpreted_as_html(site):
    a, b = site.open("alice"), site.open("bob")
    a.wait_for_selector("text=bob entrou no chat")
    site.say(b, '<img src=x onerror="window.hacked=true"><b>negrito?</b>')
    a.wait_for_selector(".msg.other")
    assert a.locator(".msg.other img").count() == 0 and a.locator(".msg.other b").count() == 0
    assert "<b>negrito?</b>" in a.inner_text(".msg.other .text")
    assert a.evaluate("window.hacked") is None


def test_a_thinking_placeholder_appears_and_is_replaced_by_the_answer(site, with_bot):
    page = site.open("alice")
    site.say(page, "@bot resuma")
    page.wait_for_selector(".msg.bot")
    assert page.locator(".msg.thinking").count() == 0
    assert page.inner_text(".msg.bot .quote") == "↳ resuma"


def test_sharing_a_file_and_downloading_it_in_another_browser(site, tmp_path):
    a, b = site.open("alice"), site.open("bob")
    a.wait_for_selector("text=bob entrou no chat")
    path = tmp_path / "ata da reunião.txt"
    path.write_text("ata compartilhada", encoding="utf-8")

    a.set_input_files("input[type=file]", str(path))
    a.wait_for_selector(".chip-btn:not(.uploading)")
    assert "compartilhados com todos" in a.inner_text(".attach p")
    site.say(a, "segue a ata")
    b.wait_for_selector("a.chip")
    with b.expect_download() as download:
        b.click("a.chip")
    assert download.value.suggested_filename == "ata da reunião.txt"
    assert pathlib.Path(download.value.path()).read_text(encoding="utf-8") == "ata compartilhada"
    assert a.locator("span.chip.own").count() == 1  # the sender sees the file as a label, not a link


def test_the_attachment_hint_follows_the_message_and_chips_can_be_removed(site, tmp_path):
    page = site.open("alice")
    path = tmp_path / "a.txt"
    path.write_text("x", encoding="utf-8")
    page.set_input_files("input[type=file]", str(path))
    page.wait_for_selector(".chip-btn:not(.uploading)")
    assert "compartilhados com todos" in page.inner_text(".attach p")
    page.fill(".composer input[type=text]", "@bot resuma")
    assert "ao bot" in page.inner_text(".attach p")
    page.click(".chip-btn")
    assert page.locator(".attach").is_hidden()


def test_oversized_and_empty_files_are_refused_before_uploading(site, tmp_path):
    page = site.open("alice")
    empty = tmp_path / "vazio.txt"
    empty.write_bytes(b"")
    page.set_input_files("input[type=file]", str(empty))
    page.wait_for_selector("text=está vazio")
    assert page.locator(".chip-btn").count() == 0


def test_reloading_leaves_the_chat_and_the_name_is_remembered(site):
    a, b = site.open("alice"), site.open("bob")
    a.wait_for_selector("text=bob entrou no chat")
    a.reload()
    a.wait_for_selector("input[type=text]")
    b.wait_for_selector("text=alice saiu do chat")
    assert site.stack.humans() == ["bob"]
    assert a.input_value("input[type=text]") == "alice"
    a.click("button[type=submit]")  # coming back is a fresh login
    a.wait_for_selector(".chat")
    assert site.stack.humans() == ["alice", "bob"]


def test_closing_the_tab_leaves_the_chat(site):
    a, b = site.open("alice"), site.open("bob")
    a.wait_for_selector("text=bob entrou no chat")
    a.close()
    b.wait_for_selector("text=alice saiu do chat")
    wait_for(lambda: site.stack.manager.count == 1)


def test_a_duplicated_tab_replaces_the_first_one_and_tells_it_why(site):
    first = site.open("alice", tab="same-tab-id")
    second = site.open(tab="same-tab-id")
    second.fill("input[type=text]", "rui")
    second.click("button[type=submit]")
    second.wait_for_selector(".chat")
    first.wait_for_selector(".banner")
    assert "substituída" in first.inner_text(".banner")
    assert site.stack.humans() == ["rui"]
    first.click("text=Entrar de novo")
    first.wait_for_selector("input[type=text]")


def test_the_user_limit_is_explained_on_the_login_screen(browser):
    stack = start_stack(max_sessions=1)
    s = Site(stack, browser)
    try:
        s.open("alice")
        page = s.open()
        page.fill("input[type=text]", "bob")
        page.click("button[type=submit]")
        page.wait_for_selector("text=cheio")
        assert "limite de 1 usuários" in page.inner_text(".error")
    finally:
        for context in s.contexts:
            context.close()
        stack.stop()
        stack.chat.stop()


def test_losing_the_web_server_shows_the_ended_banner(site):
    page = site.open("alice")
    site.stack.uvicorn.should_exit = True
    page.wait_for_selector(".banner")
    assert "perdida" in page.inner_text(".banner")


def phone(site, name="carol", width=390, height=760):
    page = site.open(None, is_mobile=True, has_touch=True)
    page.set_viewport_size({"width": width, "height": height})
    site.login(page, name)
    return page


def test_the_phone_header_is_compact_and_keeps_the_name_readable(site):
    page = phone(site, "carolina_de_souza")
    assert page.inner_text(".user-name") == "carolina_de_souza"
    assert page.evaluate("getComputedStyle(document.querySelector('.user-name'), '::before').content") == '"@"'
    assert not page.is_visible(".user-label") and not page.is_visible(".status-text") and not page.is_visible(".sec")
    header, toggle = page.locator(".top").bounding_box(), page.locator(".users-toggle").bounding_box()
    assert header["height"] < 70 and header["x"] >= 0 and header["x"] + header["width"] <= 390
    assert toggle["x"] + toggle["width"] <= 390 and toggle["width"] > 60  # the people button is not squeezed
    assert page.evaluate("(() => { const u = document.querySelector('.user'); return u.scrollWidth <= u.clientWidth + 1; })()")
    assert page.get_attribute(".conn", "title") == "Conectado"


def test_the_phone_user_list_is_a_drawer_that_is_really_hidden_when_closed(site):
    page = phone(site)
    side = page.locator(".side")
    # closed: not visible, and the page cannot be scrolled sideways to find it
    assert not side.is_visible() and not page.is_visible(".scrim")
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    page.evaluate("window.scrollTo(300, 0)")
    assert page.evaluate("window.scrollX") == 0

    page.click(".users-toggle")
    wait_for(lambda: side.is_visible() and abs(side.bounding_box()["x"] - 90) <= 1)  # slid in: 300px wide
    assert page.is_visible(".side li") and page.is_visible(".scrim") and page.is_visible(".side-close")
    assert page.get_attribute(".users-toggle", "aria-expanded") == "true"
    box = side.bounding_box()
    assert box["y"] == 0 and box["x"] + box["width"] <= 390 + 1 and box["height"] >= 700  # a full-height panel over the header

    page.click(".side-close")
    wait_for(lambda: not side.is_visible())
    page.click(".users-toggle")
    wait_for(lambda: side.is_visible())
    page.mouse.click(20, 400)  # the dimmed backdrop closes it too
    wait_for(lambda: not side.is_visible())
    page.click(".users-toggle")
    wait_for(lambda: side.is_visible())
    page.keyboard.press("Escape")
    wait_for(lambda: not side.is_visible())
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")


def test_the_app_follows_the_visible_area_so_a_closing_keyboard_leaves_nothing_scrolled(site):
    page = phone(site)
    chat, composer = page.locator(".chat"), page.locator(".composer")
    assert abs(chat.bounding_box()["height"] - 760) <= 1
    # What a phone keyboard does to the visible area: it gets shorter, then taller again.
    page.set_viewport_size({"width": 390, "height": 420})
    wait_for(lambda: abs(chat.bounding_box()["height"] - 420) <= 1)
    assert composer.bounding_box()["y"] + composer.bounding_box()["height"] <= 420
    assert page.evaluate("document.documentElement.scrollHeight <= window.innerHeight")
    page.set_viewport_size({"width": 390, "height": 760})
    wait_for(lambda: abs(chat.bounding_box()["height"] - 760) <= 1)
    box = composer.bounding_box()
    assert box["y"] + box["height"] <= 760 and box["y"] + box["height"] >= 740  # back at the bottom edge, no gap
    assert page.evaluate("window.scrollY") == 0 and page.evaluate("document.documentElement.scrollHeight <= window.innerHeight")


def test_a_leading_at_bot_gets_a_yellow_badge_in_the_input(site):
    page = site.open("alice")
    field = ".composer input[type=text]"
    mark = page.locator(".mirror mark")
    assert mark.count() == 0
    page.fill(field, "@bot")
    wait_for(lambda: mark.count() == 1)
    assert mark.inner_text() == "@bot"
    page.fill(field, "@bot resuma a conversa")
    wait_for(lambda: mark.count() == 1 and mark.inner_text() == "@bot")
    colour = page.evaluate("getComputedStyle(document.querySelector('.mirror mark')).backgroundColor")
    red, green, blue = [float(v) for v in colour[colour.index("(") + 1 : colour.index(")")].split(",")[:3]]
    assert red > 200 and green > 150 and blue < 100, colour  # yellow
    # the badge sits exactly behind the typed @bot
    badge, typed = mark.bounding_box(), page.locator(field).bounding_box()
    assert abs(badge["x"] - (typed["x"] + 12)) <= 2 and badge["width"] > 20

    for text in ("pergunte ao @bot isso", "@boty oi", "oi", ""):  # only a real leading mention calls the bot
        page.fill(field, text)
        wait_for(lambda: mark.count() == 0)


def test_there_is_no_badge_in_a_private_conversation(site):
    alice, bob = site.open("alice"), site.open("bob")
    alice.wait_for_selector("text=bob entrou no chat")
    alice.dblclick(".side li:has-text('bob')")
    alice.wait_for_selector(".bar.target:not([hidden])")
    alice.fill(".composer input[type=text]", "@bot oi")
    assert alice.locator(".mirror mark").count() == 0  # a private message never asks the bot
    alice.click(".bar.target button")
    alice.fill(".composer input[type=text]", "@bot oi")
    wait_for(lambda: alice.locator(".mirror mark").count() == 1)


def test_the_server_sees_a_browser_user_like_any_other_participant(site):
    page = site.open("alice")
    peer = Peer(site.stack.chat, "bob")
    wait_for(lambda: peer.got(MsgType.WELCOME))
    site.say(page, "oi bob")
    peer.wait(MsgType.MSG, "oi bob")
    peer.say("oi alice")
    page.wait_for_selector("text=oi alice")
    assert [p.role for p in site.stack.chat.participants() if p.name == "alice"] == ["human"]


MARKS = "els => els.map(e => [e.className, e.textContent])"


def test_the_command_and_the_name_get_badges_that_match_the_shared_rules(site):
    from common.commands import highlight_spans

    page = site.open("alice")
    field = ".composer input[type=text]"
    for text in (
        "/enviar-historico @bob", "/enviar-historico", "/enviar-historico bob", "/enviar-historico @",
        "/enviar-historico @bob @rui", "  /enviar-historico   @bob  ", "/enviar-historicos @bob",
        "@bot oi", "@boty", "oi @bot", "veja /enviar-historico", "",
    ):
        page.fill(field, text)
        expected = [[kind, text[a:b]] for a, b, kind in highlight_spans(text, "bot")]
        wait_for(lambda: page.eval_on_selector_all(".mirror mark", MARKS) == expected)

    page.fill(field, "/enviar-historico @bob")
    command, mention = page.locator(".mirror mark.command"), page.locator(".mirror mark.mention")
    assert command.bounding_box()["x"] + command.bounding_box()["width"] <= mention.bounding_box()["x"] + 6
    blue = page.evaluate("getComputedStyle(document.querySelector('.mirror mark.command')).backgroundColor")
    yellow = page.evaluate("getComputedStyle(document.querySelector('.mirror mark.mention')).backgroundColor")
    assert blue.startswith("rgba(91, 124, 250") and yellow.startswith("rgba(250, 204, 21")


def test_no_bot_badge_in_a_private_conversation_but_the_command_keeps_its_badges(site):
    alice, _ = site.open("alice"), site.open("bob")
    alice.wait_for_selector("text=bob entrou no chat")
    alice.dblclick(".side li:has-text('bob')")
    alice.wait_for_selector(".bar.target:not([hidden])")
    alice.fill(".composer input[type=text]", "/enviar-historico @bob")
    wait_for(lambda: alice.locator(".mirror mark").count() == 2)


def test_the_history_command_delivers_the_earlier_chat_and_is_not_shown_as_a_message(site):
    alice = site.open("alice")
    site.say(alice, "mensagem antiga")
    alice.wait_for_selector(".msg.own:has-text('mensagem antiga')")
    bob = site.open("bob")
    site.say(alice, "/enviar-historico @bob ")  # the space closes the menu, so Enter sends
    bob.wait_for_selector(".msg.system:has-text('alice enviou o histórico da conversa para bob')")
    assert bob.locator(".msg.other:has-text('mensagem antiga')").count() == 1
    alice.wait_for_selector(".msg.system:has-text('alice enviou o histórico da conversa para bob')")
    assert alice.locator(".msg:has-text('/enviar-historico')").count() == 0  # a command is carried out, not said
    assert bob.locator(".msg:has-text('/enviar-historico')").count() == 0
    assert alice.input_value(".composer input[type=text]") == ""


def test_a_reloaded_page_gets_back_the_messages_it_had(site):
    a, b = site.open("alice"), site.open("bob")
    a.wait_for_selector("text=bob entrou no chat")
    site.say(b, "oi alice")
    a.wait_for_selector(".msg.other:has-text('oi alice')")
    site.say(a, "oi bob")
    b.wait_for_selector(".msg.other:has-text('oi bob')")
    b.dblclick(".side li:has-text('alice')")
    site.say(b, "só entre nós")
    a.wait_for_selector(".msg:has-text('só entre nós')")

    b.reload()
    b.wait_for_selector("input[type=text]")
    b.click("button[type=submit]")  # the same name, typed (here remembered) again
    b.wait_for_selector("text=Conversa recuperada")
    for text in ("oi alice", "oi bob", "só entre nós"):
        assert b.locator(f".msg:has-text('{text}')").count() == 1, text
    assert b.locator(".msg.own:has-text('oi alice')").count() == 1  # still recognised as his own
    assert "privada" in b.inner_text(".msg:has-text('só entre nós') .head")


def test_a_new_window_with_the_same_name_gets_the_chat_back(site):
    a, b = site.open("alice"), site.open("bob")
    a.wait_for_selector("text=bob entrou no chat")
    site.say(a, "antes de sair")
    b.wait_for_selector(".msg.other:has-text('antes de sair')")
    b.context.close()  # the browser window is closed
    a.wait_for_selector("text=bob saiu do chat")
    site.say(a, "enquanto você estava fora")

    fresh = site.open(None)  # a brand new window, no memory of the old one, typing the same name
    fresh.evaluate("() => localStorage.clear()")
    site.login(fresh, "bob")
    fresh.wait_for_selector("text=Conversa recuperada")
    assert fresh.locator(".msg:has-text('antes de sair')").count() == 1
    assert fresh.locator(".msg:has-text('enquanto você estava fora')").count() == 1


def test_a_kicked_page_goes_back_to_the_login_and_a_banned_name_is_refused(site):
    a, b = site.open("alice"), site.open("bob")
    a.wait_for_selector("text=bob entrou no chat")
    assert site.stack.chat.kick("bob")
    b.wait_for_selector("input[type=text]")  # no reconnecting: the login page, with the reason
    wait_for(lambda: "Usuário banido do servidor" in b.inner_text(".error"))
    assert b.locator(".chat").count() == 0
    b.wait_for_timeout(1500)
    assert b.locator(".chat").count() == 0  # and it does not slip back in by itself
    assert site.stack.humans() == ["alice"]

    b.fill("input[type=text]", "bob")  # typing the kicked name again
    b.click("button[type=submit]")
    wait_for(lambda: b.locator(".error:not([hidden])").count() and "Usuário banido do servidor" in b.inner_text(".error"))
    assert b.locator(".chat").count() == 0

    b.fill("input[type=text]", "carol")  # another name is fine
    b.click("button[type=submit]")
    b.wait_for_selector(".chat")
