"""The web page in a real browser: history goes where it belongs, and the menu that opens on "/" and "@"."""

from __future__ import annotations

from conftest import wait_for

# The fixtures and helpers of the other browser tests (a real browser, a real server, an optional bot).
from test_web_browser import browser, phone, site, with_bot  # noqa: F401

from common.commands import find_completion, mention_options

TEXTS = "els => els.map(e => e.textContent)"
FIELD = ".composer input[type=text]"


def shown(page):
    return page.eval_on_selector_all(".messages .msg .text", TEXTS)


def position(texts, needle):
    return next(i for i, t in enumerate(texts) if needle in t)


# ---- history goes where it belongs ------------------------------------------------------------------


def test_history_sent_to_a_page_goes_to_the_top_and_its_badge_to_the_bottom(site):
    alice = site.open("alice")
    site.say(alice, "mensagem antiga")
    alice.wait_for_selector(".msg.own:has-text('mensagem antiga')")
    bob = site.open("bob")
    bob.wait_for_selector(".msg.system:has-text('bob entrou no chat')")
    site.say(alice, "/enviar-historico @bob ")  # the space closes the menu, so Enter sends
    line = "alice enviou o histórico da conversa para bob"
    bob.wait_for_selector(f".msg.system:has-text('{line}')")
    texts = shown(bob)
    assert position(texts, "mensagem antiga") < position(texts, "bob entrou no chat") < position(texts, line)
    assert texts[-1] == line  # the badge is where it happened, at the bottom
    wait_for(lambda: shown(alice)[-1] == line)  # and everyone sees it
    assert bob.locator(f".msg.system:has-text('{line}')").count() == 1


def test_a_page_that_comes_back_shows_the_conversation_in_the_order_it_happened(site, with_bot):
    a, b = site.open("alice"), site.open("bob")
    a.wait_for_selector("text=bob entrou no chat")
    site.say(a, "um")
    b.wait_for_selector(".msg.other:has-text('um')")
    site.say(b, "@bot resuma")
    b.wait_for_selector(".msg.bot")
    site.say(a, "depois")
    b.wait_for_selector(".msg.other:has-text('depois')")

    b.reload()
    b.wait_for_selector("input[type=text]")
    b.click("button[type=submit]")
    b.wait_for_selector("text=Conversa recuperada")
    texts = shown(b)
    order = [position(texts, t) for t in ("um", "@bot resuma", "Resumo", "depois", "bob saiu do chat", "Conversa recuperada")]
    assert order == sorted(order) and len(set(order)) == len(order), texts
    assert order[2] == order[1] + 1  # the answer sits right under its question
    assert b.locator(".msg.thinking").count() == 0


# ---- the "/" and "@" menu ---------------------------------------------------------------------------


def menu_labels(page):
    return page.eval_on_selector_all(".suggest:not([hidden]) li .label", TEXTS)


def menu_open(page):
    return page.locator(".suggest:not([hidden])").count() > 0


def active(page):
    return page.eval_on_selector_all(".suggest li", "els => els.findIndex(e => e.classList.contains('active'))")


def test_typing_an_at_sign_opens_a_menu_driven_by_the_arrow_keys_and_enter(site, with_bot):
    page, _ = site.open("alice"), site.open("bob")
    page.wait_for_selector("text=bob entrou no chat")
    page.click(FIELD)
    page.keyboard.type("@")
    wait_for(lambda: menu_labels(page) == ["@bot", "@alice", "@bob"])  # the bot first, then by name
    assert page.locator(".suggest li .hint").all_inner_texts() == ["bot", "você"]
    assert active(page) == 0
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    assert active(page) == 2
    page.keyboard.press("ArrowDown")
    assert active(page) == 0  # wraps around
    page.keyboard.press("ArrowUp")
    assert active(page) == 2
    page.keyboard.press("Enter")
    assert page.input_value(FIELD) == "@bob "
    assert not menu_open(page)  # closed after the choice
    assert page.locator(".msg.own").count() == 0  # Enter picked the suggestion, it did not send


def test_the_menu_filters_as_you_type_and_closes_when_nothing_matches(site, with_bot):
    page, _ = site.open("alice"), site.open("bob")
    page.wait_for_selector("text=bob entrou no chat")
    page.click(FIELD)
    page.keyboard.type("oi @b")
    wait_for(lambda: menu_labels(page) == ["@bot", "@bob"])
    page.keyboard.type("o")
    wait_for(lambda: menu_labels(page) == ["@bot", "@bob"])
    page.keyboard.type("x")
    wait_for(lambda: not menu_open(page))
    page.keyboard.press("Backspace")
    wait_for(lambda: menu_labels(page) == ["@bot", "@bob"])  # and it is back


def test_a_slash_offers_the_command_and_picking_it_goes_on_to_the_people(site):
    page, _ = site.open("alice"), site.open("bob")
    page.wait_for_selector("text=bob entrou no chat")
    page.click(FIELD)
    page.keyboard.type("/")
    wait_for(lambda: menu_labels(page) == ["/enviar-historico"])
    assert "histórico" in page.locator(".suggest li .hint").inner_text()
    page.keyboard.press("Enter")
    assert page.input_value(FIELD) == "/enviar-historico @"
    wait_for(lambda: menu_labels(page) == ["@alice", "@bob"])  # straight on to who gets it
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Tab")  # Tab picks too
    assert page.input_value(FIELD) == "/enviar-historico @bob "
    wait_for(lambda: page.locator(".mirror mark").count() == 2)  # and the badges are there


def test_a_slash_after_other_text_is_not_a_command_and_opens_nothing(site):
    page = site.open("alice")
    page.click(FIELD)
    page.keyboard.type("veja /env")
    page.wait_for_timeout(200)
    assert not menu_open(page)


def test_escape_closes_only_the_menu_and_enter_then_sends(site):
    page, _ = site.open("alice"), site.open("bob")
    page.wait_for_selector("text=bob entrou no chat")
    page.click(FIELD)
    page.keyboard.type("@b")
    wait_for(lambda: menu_labels(page) == ["@bob"])
    page.keyboard.press("Escape")
    assert not menu_open(page)
    assert page.input_value(FIELD) == "@b"
    page.keyboard.press("Enter")
    page.wait_for_selector(".msg.own:has-text('@b')")


def test_clicking_a_suggestion_picks_it_and_keeps_the_focus(site):
    page, _ = site.open("alice"), site.open("bob")
    page.wait_for_selector("text=bob entrou no chat")
    page.click(FIELD)
    page.keyboard.type("@")
    wait_for(lambda: menu_labels(page) == ["@alice", "@bob"])
    page.click(".suggest li:has-text('@bob')")
    assert page.input_value(FIELD) == "@bob "
    assert page.evaluate("document.activeElement === document.querySelector('.composer input[type=text]')")


def test_the_menu_lists_the_same_people_as_the_python_rules_and_follows_the_roster(site, with_bot):
    page, bob = site.open("alice"), site.open("bob")
    page.wait_for_selector("text=bob entrou no chat")
    roster = [("alice", "human"), ("bob", "human"), ("bot", "bot")]
    for text in ("@", "@b", "@bo", "@a", "oi @B", "/enviar-historico @", "/enviar-historico @al"):
        page.fill(FIELD, "")
        page.click(FIELD)
        page.keyboard.type(text)
        expected = [f"@{n}" for n, _ in mention_options(find_completion(text).query, roster)]
        wait_for(lambda: menu_labels(page) == expected)
    page.fill(FIELD, "")
    page.click(FIELD)
    page.keyboard.type("@")
    wait_for(lambda: menu_labels(page) == ["@bot", "@alice", "@bob"])
    bob.close()  # someone leaves while the menu is open
    wait_for(lambda: menu_labels(page) == ["@bot", "@alice"])


def test_the_menu_fits_a_phone_and_opens_above_the_box(site):
    page = phone(site)
    page.click(FIELD)
    page.keyboard.type("@")
    wait_for(lambda: menu_labels(page) == ["@carol"])
    menu, box = page.locator(".suggest").bounding_box(), page.locator(FIELD).bounding_box()
    assert menu["x"] >= 0 and menu["x"] + menu["width"] <= 390
    assert menu["y"] + menu["height"] <= box["y"]  # above the box, never covering it
