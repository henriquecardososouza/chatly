/* Chatly web client. One WebSocket per tab: when the page closes or reloads, the chat session ends with it.
 * Everything from the server is inserted as text. Only the bot's answer is rendered as Markdown, with raw HTML
 * disabled in markdown-it, and the page's CSP only allows scripts and images from this origin. */
(() => {
  "use strict";

  const NAME_RE = /^[A-Za-z0-9_.-]{1,32}$/;
  // Same rules as common/commands.py (a test keeps the two in step): the command and the name after it.
  const COMMAND = "/enviar-historico";
  const COMMAND_RE = /^\s*\/enviar-historico(?=\s|$)/;
  const COMMAND_TARGET_RE = /^(\s+)(@[A-Za-z0-9_.-]{1,32})(?=\s|$)/;
  // The menu that opens when typing "/" or "@": the same rules as common/commands.py (a test compares them).
  const COMMANDS = [{ name: COMMAND, hint: "Envia o histórico do chat a quem entrou depois" }];
  const COMMAND_TOKEN_RE = /^\s*(\/[A-Za-z-]*)$/;
  const MENTION_TOKEN_RE = /(?:^|\s)(@[A-Za-z0-9_.-]*)$/;
  const app = document.getElementById("app");
  const md = window.markdownit({ html: false, linkify: true });

  const ICONS = {
    human: '<svg viewBox="0 0 24 24" fill="none" stroke="#aab2c5" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="8" r="4"/><path d="M4 21c0-4.4 3.6-7 8-7s8 2.6 8 7"/></svg>',
    bot: '<svg viewBox="0 0 24 24" fill="none" stroke="#5b7cfa" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="8" width="16" height="12" rx="3"/><path d="M12 8V4"/><circle cx="12" cy="3.5" r="1"/><circle cx="9" cy="14" r="1.2" fill="#5b7cfa"/><circle cx="15" cy="14" r="1.2" fill="#5b7cfa"/></svg>',
    attach: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21.4 11.1l-9.2 9.2a6 6 0 0 1-8.5-8.5l9.2-9.2a4 4 0 0 1 5.7 5.7l-9.2 9.2a2 2 0 0 1-2.8-2.8l8.5-8.5"/></svg>',
    reply: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 14L4 9l5-5"/><path d="M20 20v-7a4 4 0 0 0-4-4H4"/></svg>',
  };
  const STATE_LABELS = {
    connecting: ["Conectando…", "warn"],
    connected: ["Conectado", "ok"],
    reconnecting: ["Reconectando…", "warn"],
    disconnected: ["Desconectado", "error"],
  };

  const state = {
    ws: null, name: "", info: null, connection: "connecting", failure: null,
    users: [], dm: null, reply: null, attachments: [], uploading: 0, dropDepth: 0, lastPlaced: null, menu: null,
  };
  let ui = {}; // the chat screen's elements, filled by showChat()

  // ---- small helpers -------------------------------------------------------------------

  function h(tag, props = {}, ...children) {
    const el = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
      if (key === "class") el.className = value;
      else if (key === "text") el.textContent = value;
      else if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
      else if (value === true) el.setAttribute(key, "");
      else if (value !== false && value != null) el.setAttribute(key, value);
    }
    for (const child of children.flat()) if (child != null) el.append(child);
    return el;
  }

  function icon(name) {
    const template = document.createElement("template");
    template.innerHTML = ICONS[name];
    return template.content.firstChild;
  }

  function formatSize(bytes) {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  }

  function clock(ts) {
    return new Date(ts * 1000).toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit" });
  }

  function plainFromMarkdown(text) {
    // An inert document: nothing in it loads or runs.
    return new DOMParser().parseFromString(md.render(text), "text/html").body.textContent || "";
  }

  function tabId() {
    // sessionStorage is per tab and survives a reload, so a reloaded tab replaces its own old session.
    try {
      let id = sessionStorage.getItem("chatly-tab");
      if (!id) {
        id = randomId();
        sessionStorage.setItem("chatly-tab", id);
      }
      return id;
    } catch (_) {
      return randomId();
    }
  }

  function randomId() {
    const bytes = new Uint8Array(16);
    crypto.getRandomValues(bytes); // also available on plain http, unlike crypto.randomUUID
    return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  }

  function remember(name) {
    try { localStorage.setItem("chatly-name", name); } catch (_) { /* a convenience only */ }
  }

  function remembered() {
    try { return localStorage.getItem("chatly-name") || ""; } catch (_) { return ""; }
  }

  function escapeRegExp(text) {
    return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  }

  function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).catch(() => {});
      return;
    }
    // Plain http (a LAN address) has no async clipboard: fall back to the old way.
    const area = h("textarea", { class: "offscreen" });
    area.value = text;
    document.body.append(area);
    area.select();
    document.execCommand("copy");
    area.remove();
  }

  // ---- login ---------------------------------------------------------------------------

  function showLogin(error) {
    closeSocket();
    ui = {}; // the previous chat screen (if any) is gone: late events must not touch it
    state.info = null;
    document.querySelector(".banner")?.remove();
    closeMenu();
    const input = h("input", {
      type: "text", maxlength: "32", placeholder: "seunome", autocomplete: "username", autocapitalize: "none",
      spellcheck: "false", "aria-label": "Nome de usuário", value: state.name || remembered(),
    });
    const problem = h("p", { class: "error small", role: "alert", hidden: !error, text: error || "" });
    const submit = h("button", { class: "btn", type: "submit", text: "Entrar" });
    const form = h(
      "form",
      { class: "card", autocomplete: "off" },
      h("h1", { text: "Entrar no chat" }),
      h("p", { class: "muted", text: "Escolha o nome que as outras pessoas vão ver." }),
      h("div", { class: "at-field" }, h("span", { class: "at", text: "@" }), input),
      h("p", { class: "muted small", text: "Letras, dígitos, _ . - (até 32 caracteres)." }),
      problem,
      h("div", { class: "actions" }, submit),
      h("p", { class: "muted small", text: "Cada aba é um usuário. Recarregar a página sai do chat." }),
    );
    input.addEventListener("input", () => {
      input.value = input.value.replace(/^@+/, "").replace(/[^A-Za-z0-9_.-]/g, "").slice(0, 32);
    });
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const name = input.value.trim();
      if (!NAME_RE.test(name) || name === "server") {
        problem.textContent = "Digite um nome de 1 a 32 letras, dígitos, '_', '.' ou '-'.";
        problem.hidden = false;
        return;
      }
      problem.hidden = true;
      submit.disabled = true;
      submit.textContent = "Entrando…";
      connect(name); // a failure redraws this screen with the reason
    });
    app.replaceChildren(h("div", { class: "login" }, form));
    input.focus();
    input.select();
  }

  function closeSocket() {
    const ws = state.ws;
    state.ws = null;
    if (ws) ws.close();
  }

  function connect(name) {
    state.name = name;
    state.failure = null;
    state.info = null;
    const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
    state.ws = ws;
    ws.addEventListener("open", () => ws.send(JSON.stringify({ t: "login", name, tab: tabId() })));
    ws.addEventListener("message", (event) => {
      if (state.ws === ws) handle(JSON.parse(event.data));
    });
    ws.addEventListener("close", () => {
      if (state.ws !== ws) return; // an old socket we already replaced
      if (state.info) showBanner("A conexão com o servidor web foi perdida.");
      else if (!state.failure) showLogin("Não foi possível falar com o servidor web. Tente de novo.");
    });
  }

  // ---- events from the server ----------------------------------------------------------

  function handle(event) {
    switch (event.t) {
      case "ready":
        state.info = event;
        remember(event.name);
        showChat();
        break;
      case "login_failed":
        state.failure = event.reason;
        showLogin(event.reason);
        break;
      case "full":
        state.failure = "full";
        showLogin(`O servidor web está cheio (limite de ${event.limit} usuários). Tente de novo mais tarde.`);
        break;
      case "closed":
        showBanner(event.reason);
        break;
      case "state":
        setConnection(event.state);
        break;
      case "users":
        setUsers(event.users);
        break;
      case "msg":
        if (ui.messages) appendMessage(event.m);
        break;
      case "resolve":
        if (ui.messages) resolveThinking(event.req_id, event.m);
        break;
    }
  }

  function showBanner(text) {
    closeSocket();
    document.querySelector(".banner")?.remove();
    const again = h("button", { class: "btn", type: "button", text: "Entrar de novo", onclick: () => showLogin() });
    document.body.append(h("div", { class: "banner" }, h("div", { class: "card" }, h("h1", { text: "Sessão encerrada" }), h("p", { text }), h("div", { class: "actions" }, again))));
    again.focus();
  }

  // ---- chat screen ---------------------------------------------------------------------

  function showChat() {
    const { name, bot, tls } = state.info;
    state.users = [];
    state.dm = null;
    state.reply = null;
    state.attachments = [];
    state.menu = null;

    const secure = tls && location.protocol === "https:";
    ui = {
      dot: h("span", { class: "dot warn" }),
      status: h("span", { class: "muted status-text", text: "Conectando…" }),
      conn: h("span", { class: "conn", title: "Conectando…" }),
      chat: h("div", { class: "chat" }),
      count: h("span", { text: "Online" }),
      mirrorText: h("span"),
      menu: h("ul", { class: "suggest", role: "listbox", hidden: true }),
      messages: h("div", { class: "messages", role: "log", "aria-live": "polite", tabindex: "0" }),
      users: h("ul"),
      online: h("div", { class: "muted", text: "Online" }),
      sideHead: h("div", { class: "side-head" }),
      side: h("aside", { class: "side" }),
      targetLabel: h("span", { class: "label" }),
      targetBar: h("div", { class: "bar target", hidden: true }),
      replyLabel: h("span", { class: "label" }),
      replyBar: h("div", { class: "bar reply", hidden: true }),
      hint: h("p", { class: "muted small" }),
      chips: h("div", { class: "chips" }),
      attachBar: h("div", { class: "attach", hidden: true }),
      input: h("input", { type: "text", autocomplete: "off", "aria-label": "Mensagem", maxlength: "20000" }),
      attach: h("button", { class: "icon-btn", type: "button", title: `Anexar arquivos: são compartilhados com todos (ou só com a pessoa da conversa privada). Comece a mensagem com @${bot} para o bot analisá-los. Você também pode arrastá-los para cá.` }, icon("attach")),
      send: h("button", { class: "btn", type: "submit", text: "Enviar" }),
      files: h("input", { type: "file", multiple: true, hidden: true }),
      drop: h("div", { class: "drop", hidden: true, text: "Solte os arquivos para anexar" }),
      bot,
    };
    ui.targetBar.append(ui.targetLabel, h("button", { class: "btn secondary", type: "button", text: "Voltar ao chat público", onclick: () => setTarget(null) }));
    ui.replyBar.append(ui.replyLabel, h("button", { class: "btn secondary", type: "button", text: "Cancelar resposta", onclick: cancelReply }));
    ui.attachBar.append(ui.hint, ui.chips);
    ui.sideHead.append(ui.online, h("button", { class: "side-close", type: "button", title: "Fechar", "aria-label": "Fechar a lista", text: "✕", onclick: () => setDrawer(false) }));
    ui.side.append(ui.sideHead, ui.users);
    ui.conn.append(ui.dot, ui.status);

    const security = h("span", {
      class: `sec ${secure ? "ok" : "warn"}`,
      text: secure ? "Criptografado (TLS)" : tls ? "Chat com TLS · navegador sem HTTPS" : "Sem criptografia",
    });
    const toggle = h("button", { class: "btn secondary users-toggle", type: "button", "aria-expanded": "false", onclick: () => setDrawer(!ui.chat.classList.contains("users-open")) }, icon("human"), ui.count);
    ui.toggle = toggle;
    // The field draws a copy of the text behind the input, which is where the yellow @bot mark lives.
    const field = h("div", { class: "field" }, h("div", { class: "mirror", "aria-hidden": "true" }, ui.mirrorText), ui.input);
    const composer = h("form", { class: "composer" }, ui.menu, ui.attach, field, ui.send);
    const main = h("section", { class: "main" }, ui.messages, ui.targetBar, ui.replyBar, ui.attachBar, composer, ui.drop);

    composer.addEventListener("submit", (event) => { event.preventDefault(); submitMessage(); });
    ui.input.addEventListener("input", () => { refreshComposer(); updateSuggestions(); });
    ui.input.addEventListener("keydown", onInputKey);
    ui.input.addEventListener("blur", closeSuggestions);
    ui.input.addEventListener("click", updateSuggestions);
    for (const type of ["scroll", "keyup", "select", "focus"]) ui.input.addEventListener(type, followInputScroll);
    ui.attach.addEventListener("click", () => ui.files.click());
    ui.files.addEventListener("change", () => { addFiles(ui.files.files); ui.files.value = ""; });
    ui.messages.addEventListener("contextmenu", onContextMenu);
    ui.messages.addEventListener("click", () => closeMenu());
    wireDrop(main);

    ui.chat.append(
      h("header", { class: "top" },
        h("div", { class: "who" },
          h("span", { class: "title", text: "Chatly" }),
          h("span", { class: "user muted" }, h("span", { class: "user-label", text: "usuário: " }), h("span", { class: "user-name", text: name }))),
        h("span", { class: "spacer" }), security, ui.conn, toggle),
      h("div", { class: "body" }, main, ui.side),
      h("div", { class: "scrim", onclick: () => setDrawer(false) }),
      ui.files,
    );
    app.replaceChildren(ui.chat);
    setConnection(state.connection);
    refreshComposer();
  }

  function setConnection(value) {
    state.connection = value;
    if (!ui.dot) return;
    const [label, tone] = STATE_LABELS[value] || STATE_LABELS.connecting;
    ui.status.textContent = label;
    ui.conn.title = label; // on phones only the dot is shown
    ui.dot.className = `dot ${tone}`;
    refreshComposer();
  }

  function refreshComposer() {
    const online = state.connection === "connected";
    ui.input.disabled = !online;
    ui.attach.disabled = !online;
    ui.send.disabled = !online || state.uploading > 0;
    const { bot } = ui;
    let placeholder;
    if (!online) placeholder = "Aguardando conexão…";
    else if (state.attachments.length) placeholder = `Mensagem junto dos anexos (opcional) — ou “@${bot} …” para o bot analisá-los`;
    else if (state.dm) placeholder = `Mensagem privada para ${state.dm}…`;
    else placeholder = `Mensagem para todos — ou pergunte ao bot com “@${bot} …”`;
    ui.input.placeholder = placeholder;
    if (state.dm) ui.hint.textContent = `serão enviados só para ${state.dm}`;
    else if (callsBot()) ui.hint.textContent = "serão enviados ao bot, que vai analisá-los";
    else ui.hint.textContent = `serão compartilhados com todos (comece com @${bot} para o bot analisá-los)`;
    paintMirror();
  }

  // The text starts with @bot: this message will be a question to the bot (in a private conversation it never is).
  function botMention() {
    if (state.dm) return null;
    return new RegExp(`^(\\s*)(@${escapeRegExp(ui.bot)})(?=\\s|$)`).exec(ui.input.value);
  }

  function callsBot() {
    return botMention() !== null;
  }

  // What to mark in the text: the /command and the @name after it, or a leading @bot. [start, end, kind] triples.
  function inputSpans(text) {
    const command = COMMAND_RE.exec(text);
    if (command) {
      const end = command[0].length;
      const spans = [[end - COMMAND.length, end, "command"]];
      const target = COMMAND_TARGET_RE.exec(text.slice(end));
      if (target) spans.push([end + target[1].length, end + target[1].length + target[2].length, "mention"]);
      return spans;
    }
    const bot = botMention();
    return bot ? [[bot[1].length, bot[1].length + bot[2].length, "mention"]] : [];
  }

  function paintMirror() {
    const text = ui.input.value;
    const spans = inputSpans(text);
    const nodes = [];
    let at = 0;
    for (const [start, end, kind] of spans) {
      nodes.push(text.slice(at, start), h("mark", { class: kind, text: text.slice(start, end) }));
      at = end;
    }
    if (spans.length) nodes.push(text.slice(at));
    ui.mirrorText.replaceChildren(...nodes);
    followInputScroll();
  }

  function followInputScroll() {
    ui.mirrorText.style.transform = `translateX(${-ui.input.scrollLeft}px)`;
  }

  function setDrawer(open) {
    if (!ui.chat) return;
    ui.chat.classList.toggle("users-open", open);
    ui.toggle.setAttribute("aria-expanded", String(open));
  }

  // ---- users, private target, replies --------------------------------------------------

  function setUsers(users) {
    if (!ui.users) return;
    state.users = users;
    ui.online.textContent = `Online · ${users.length}`;
    if (state.menu) updateSuggestions();
    ui.count.textContent = `Online · ${users.length}`;
    ui.users.replaceChildren(
      ...users.map((user) => {
        const me = user.name === state.info.name;
        const item = h("li", { title: user.role === "bot" ? "Clique duas vezes para perguntar ao bot" : me ? "" : "Clique duas vezes para uma mensagem privada" }, icon(user.role === "bot" ? "bot" : "human"), h("span", { text: me ? `${user.name} (você)` : user.name }));
        item.addEventListener("dblclick", () => {
          if (user.role === "bot") {
            ui.input.value = `@${ui.bot} `;
            refreshComposer();
            ui.input.focus();
          } else if (!me) {
            setTarget(user.name);
            ui.input.focus();
          }
          setDrawer(false);
        });
        return item;
      }),
    );
    if (state.dm && !users.some((u) => u.name === state.dm)) {
      addLocal("system", `${state.dm} ficou offline; voltando ao chat público`);
      setTarget(null);
    }
  }

  // ---- the "/" and "@" menu --------------------------------------------------------------

  function completionAt(text, cursor) {
    const before = text.slice(0, cursor);
    const command = COMMAND_TOKEN_RE.exec(before);
    if (command) return { kind: "command", start: before.length - command[1].length, end: cursor, query: command[1].slice(1) };
    const mention = MENTION_TOKEN_RE.exec(before);
    if (mention) return { kind: "mention", start: before.length - mention[1].length, end: cursor, query: mention[1].slice(1) };
    return null;
  }

  function menuOptions(completion) {
    const query = completion.query.toLowerCase();
    if (completion.kind === "command") {
      return COMMANDS.filter((c) => c.name.slice(1).startsWith(query)).map((c) => ({ insert: c.name, label: c.name, hint: c.hint, role: "" }));
    }
    const starts = [];
    const contains = [];
    for (const user of state.users) {
      const low = user.name.toLowerCase();
      if (low.startsWith(query)) starts.push(user);
      else if (low.includes(query)) contains.push(user);
    }
    const order = (a, b) => (a.role === "bot" ? 0 : 1) - (b.role === "bot" ? 0 : 1) || (a.name.toLowerCase() < b.name.toLowerCase() ? -1 : a.name.toLowerCase() > b.name.toLowerCase() ? 1 : 0);
    return [...starts.sort(order), ...contains.sort(order)].map((u) => ({
      insert: u.name, label: `@${u.name}`, hint: u.name === state.info.name ? "você" : u.role === "bot" ? "bot" : "", role: u.role,
    }));
  }

  function updateSuggestions() {
    if (!ui.menu || ui.input.disabled) return;
    const completion = completionAt(ui.input.value, ui.input.selectionStart ?? ui.input.value.length);
    const options = completion ? menuOptions(completion) : [];
    if (!options.length) { closeSuggestions(); return; }
    const previous = state.menu ? state.menu.options[state.menu.index]?.insert : null;
    const index = Math.max(0, options.findIndex((o) => o.insert === previous));
    state.menu = { completion, options, index };
    ui.menu.replaceChildren(...options.map((option, i) => {
      const item = h("li", { role: "option", "aria-selected": String(i === index) },
        h("span", { class: "label", text: option.label }), option.hint ? h("span", { class: "hint", text: option.hint }) : null);
      // mousedown, not click: the input must not lose focus (and the keyboard) when a suggestion is tapped
      item.addEventListener("mousedown", (event) => { event.preventDefault(); chooseSuggestion(i); });
      return item;
    }));
    ui.menu.hidden = false;
    markSuggestion();
  }

  function markSuggestion() {
    const { index } = state.menu;
    [...ui.menu.children].forEach((item, i) => {
      item.classList.toggle("active", i === index);
      item.setAttribute("aria-selected", String(i === index));
      if (i === index) item.scrollIntoView({ block: "nearest" });
    });
  }

  function closeSuggestions() {
    state.menu = null;
    if (ui.menu) ui.menu.hidden = true;
  }

  function chooseSuggestion(index) {
    const { completion, options } = state.menu;
    const rest = ui.input.value.slice(completion.end);
    let inserted;
    if (completion.kind === "command") inserted = `${options[index].insert} @`;
    else inserted = `@${options[index].insert}${rest.startsWith(" ") ? "" : " "}`;
    const cursor = completion.start + inserted.length + (completion.kind === "mention" && rest.startsWith(" ") ? 1 : 0);
    ui.input.value = ui.input.value.slice(0, completion.start) + inserted + rest;
    ui.input.setSelectionRange(cursor, cursor);
    closeSuggestions();
    refreshComposer();
    updateSuggestions(); // after a command, the people
    ui.input.focus();
  }

  function onInputKey(event) {
    if (!state.menu || ui.menu.hidden) return;
    const count = state.menu.options.length;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      state.menu.index = (state.menu.index + (event.key === "ArrowDown" ? 1 : -1) + count) % count;
      markSuggestion();
    } else if (event.key === "Enter" || event.key === "Tab") {
      event.preventDefault(); // picks the suggestion instead of sending the message
      chooseSuggestion(state.menu.index);
    } else if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation(); // closes the menu only (Escape also cancels a reply)
      closeSuggestions();
    }
  }

  function setTarget(name) {
    state.dm = name;
    ui.targetBar.hidden = !name;
    if (name) ui.targetLabel.textContent = `Mensagem privada para ${name}`;
    refreshComposer();
  }

  function startReply(m) {
    if (!m.reply) return;
    state.reply = m;
    setTarget(m.reply.dm); // a private message continues privately; the bot's answer continues with the bot
    const who = m.sender === state.info.name ? "você" : m.sender;
    const preview = (m.kind === "bot" ? plainFromMarkdown(m.text) : m.text).replace(/\s+/g, " ").trim();
    ui.replyLabel.textContent = `Respondendo a ${who}: «${preview.length > 90 ? `${preview.slice(0, 90)}…` : preview}»`;
    ui.replyBar.hidden = false;
    ui.input.focus();
  }

  function cancelReply() {
    state.reply = null;
    if (ui.replyBar) ui.replyBar.hidden = true;
  }

  function onKeyDown(event) {
    if (event.key === "Escape") {
      closeMenu();
      setDrawer(false);
      if (state.reply) cancelReply();
    }
  }

  // ---- messages ------------------------------------------------------------------------

  function nearBottom() {
    const box = ui.messages;
    return box.scrollHeight - box.scrollTop - box.clientHeight < 60;
  }

  function appendMessage(m) {
    const stick = nearBottom() || m.kind === "own";
    const el = renderMessage(m);
    if (m.placed) {
      placeByTime(el, m.ts);
      state.lastPlaced = el;
    } else if (m.kind === "thinking" && state.lastPlaced && state.lastPlaced.isConnected) {
      state.lastPlaced.after(el); // right under its question, which for a replayed conversation is not at the end
    } else {
      ui.messages.append(el);
    }
    if (stick) ui.messages.scrollTop = ui.messages.scrollHeight;
  }

  // Messages stamped by the server go where their time says: what arrives live is the newest and goes last, what the
  // server replays (the history someone sent us, or what we had before) lands among the older ones, as if we were there.
  // Local lines (errors, "Reconectado") carry our own clock and never take part.
  function placeByTime(el, ts) {
    const kids = ui.messages.children;
    let newest = null;
    for (let i = kids.length - 1; i >= 0; i--) {
      if (kids[i].dataset.placed) { newest = kids[i]; break; }
    }
    if (!newest || Number(newest.dataset.ts) <= ts) {
      ui.messages.append(el);
      return;
    }
    let oldest = newest;
    for (let i = kids.length - 1; i >= 0; i--) {
      const kid = kids[i];
      if (!kid.dataset.placed) continue;
      if (Number(kid.dataset.ts) <= ts) { kid.after(el); return; }
      oldest = kid;
    }
    oldest.before(el);
  }

  function addLocal(kind, text) {
    appendMessage({ id: null, kind, text, sender: "", ts: Date.now() / 1000, private_to: null, question: null, quote: null, req_id: null, files: [], reply: null });
  }

  function resolveThinking(reqId, m) {
    const stick = nearBottom();
    const placeholder = [...ui.messages.querySelectorAll(".msg.thinking")].find((el) => el.dataset.req === reqId);
    const node = renderMessage(m);
    if (placeholder) placeholder.replaceWith(node);
    else ui.messages.append(node);
    if (stick) ui.messages.scrollTop = ui.messages.scrollHeight;
  }

  function renderMessage(m) {
    const quoteText = m.question || (m.quote ? `${m.quote.from}: ${m.quote.text}` : null);
    const el = h("article", { class: `msg ${m.kind}${m.kind === "error" && m.question ? " has-quote" : ""}` });
    el._m = m;
    if (m.req_id && m.kind === "thinking") el.dataset.req = m.req_id;
    if (m.placed) {
      el.dataset.placed = "1";
      el.dataset.ts = String(m.ts);
    }

    let head = "";
    if (["other", "bot", "thinking"].includes(m.kind)) head = m.sender || "bot";
    else if (m.kind === "error" && m.question) head = "Erro ao consultar o bot";
    if (m.private_to) {
      const tag = m.kind === "own" ? `privada para ${m.private_to}` : "privada";
      head = head ? `${head} · ${tag}` : tag;
    }
    if (head) el.append(h("div", { class: "head", text: head }));
    if (quoteText) el.append(h("div", { class: "quote", text: `↳ ${quoteText.length > 140 ? `${quoteText.slice(0, 137)}…` : quoteText}` }));

    if (m.kind === "thinking") {
      el.append(h("div", { class: "text" }, "Pensando", h("span", { class: "dots" })));
    } else if (m.text || !m.files.length) {
      const body = h("div", { class: m.kind === "bot" ? "text markdown" : "text" });
      if (m.kind === "bot") {
        body.innerHTML = md.render(m.text);
        for (const link of body.querySelectorAll("a")) {
          link.target = "_blank";
          link.rel = "noopener noreferrer";
        }
      } else {
        body.textContent = m.text;
      }
      el.append(body);
    }
    if (m.files.length) el.append(h("div", { class: "files" }, m.files.map(renderChip)));
    el.append(h("time", { class: "stamp", text: clock(m.ts) }));
    if (m.reply) {
      el.append(h("button", { class: "reply-btn", type: "button", title: "Responder", "aria-label": "Responder", onclick: () => startReply(m) }, icon("reply")));
    }
    return el;
  }

  function renderChip(file) {
    const label = h("span", { text: `${file.name} · ${formatSize(file.size)}${file.state === "missing" ? " (indisponível)" : ""}` });
    if (file.state === "ready" && file.url) {
      return h("a", { class: "chip", href: file.url, download: file.name, title: "Baixar" }, icon("attach"), label);
    }
    return h("span", { class: `chip ${file.state === "own" ? "own" : "off"}` }, icon("attach"), label);
  }

  // ---- right-click menu ----------------------------------------------------------------

  function closeMenu() {
    document.querySelector(".menu")?.remove();
  }

  function onContextMenu(event) {
    const el = event.target.closest(".msg");
    if (!el || el.classList.contains("thinking")) return;
    event.preventDefault();
    closeMenu();
    const m = el._m;
    const selected = String(window.getSelection() || "").trim();
    const items = [
      h("button", { type: "button", text: "Responder", disabled: !m.reply, onclick: () => { closeMenu(); startReply(m); } }),
      h("button", { type: "button", text: "Copiar seleção", disabled: !selected, onclick: () => { closeMenu(); copyText(selected); } }),
      h("button", { type: "button", text: "Copiar mensagem inteira", disabled: !m.text, onclick: () => { closeMenu(); copyText(m.kind === "bot" ? plainFromMarkdown(m.text) : m.text); } }),
    ];
    const menu = h("div", { class: "menu", role: "menu" }, items);
    document.body.append(menu);
    const x = Math.min(event.clientX, window.innerWidth - menu.offsetWidth - 8);
    const y = Math.min(event.clientY, window.innerHeight - menu.offsetHeight - 8);
    menu.style.left = `${Math.max(x, 8)}px`;
    menu.style.top = `${Math.max(y, 8)}px`;
    setTimeout(() => document.addEventListener("click", closeMenu, { once: true }), 0);
  }

  // ---- sending and attachments ---------------------------------------------------------

  function submitMessage() {
    if (state.connection !== "connected" || state.uploading) return;
    const text = ui.input.value.trim();
    if (!text && !state.attachments.length) return;
    state.ws.send(JSON.stringify({
      t: "send", text, dm: state.dm, reply_to: state.reply ? state.reply.id : null,
      uploads: state.attachments.map((a) => a.id),
    }));
    ui.input.value = "";
    state.attachments = [];
    renderAttachments();
    cancelReply();
    refreshComposer();
  }

  async function addFiles(fileList) {
    const { limits } = state.info;
    for (const file of Array.from(fileList)) {
      if (file.size === 0) { addLocal("error", `'${file.name}' está vazio.`); continue; }
      if (file.size > limits.max_file) { addLocal("error", `'${file.name}' passa do limite de ${limits.max_file / (1024 * 1024)} MB.`); continue; }
      if (state.attachments.length >= limits.max_files) {
        addLocal("error", `Você pode anexar no máximo ${limits.max_files} arquivos por mensagem.`);
        break;
      }
      await upload(file);
    }
  }

  async function upload(file) {
    state.uploading += 1;
    const pending = { id: null, name: file.name, size: file.size, pending: true };
    state.attachments.push(pending);
    renderAttachments();
    refreshComposer();
    try {
      const response = await fetch(`/upload/${state.info.session}?name=${encodeURIComponent(file.name)}`, { method: "POST", body: file });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || "Falha no envio do arquivo.");
      Object.assign(pending, { id: data.id, name: data.name, size: data.size, pending: false });
    } catch (error) {
      state.attachments = state.attachments.filter((a) => a !== pending);
      addLocal("error", `Não consegui anexar '${file.name}': ${error.message}`);
    } finally {
      state.uploading -= 1;
      renderAttachments();
      refreshComposer();
    }
  }

  function renderAttachments() {
    ui.chips.replaceChildren(
      ...state.attachments.map((a) => {
        const chip = h("button", { class: `chip-btn${a.pending ? " uploading" : ""}`, type: "button", disabled: a.pending, title: a.pending ? "Enviando…" : `${a.name}\nClique para remover` },
          h("span", { text: `${a.name} · ${formatSize(a.size)}${a.pending ? " …" : "  ✕"}` }));
        chip.addEventListener("click", () => {
          state.attachments = state.attachments.filter((x) => x !== a);
          state.ws.send(JSON.stringify({ t: "unattach", id: a.id }));
          renderAttachments();
          refreshComposer();
        });
        return chip;
      }),
    );
    ui.attachBar.hidden = state.attachments.length === 0;
  }

  function wireDrop(target) {
    const hasFiles = (event) => Array.from(event.dataTransfer?.types || []).includes("Files");
    target.addEventListener("dragenter", (event) => {
      if (!hasFiles(event)) return;
      event.preventDefault();
      state.dropDepth += 1;
      ui.drop.hidden = false;
    });
    target.addEventListener("dragover", (event) => { if (hasFiles(event)) event.preventDefault(); });
    target.addEventListener("dragleave", () => {
      state.dropDepth = Math.max(0, state.dropDepth - 1);
      if (!state.dropDepth) ui.drop.hidden = true;
    });
    target.addEventListener("drop", (event) => {
      if (!hasFiles(event)) return;
      event.preventDefault();
      state.dropDepth = 0;
      ui.drop.hidden = true;
      if (state.connection === "connected") addFiles(event.dataTransfer.files);
    });
  }

  // Keep the app exactly as tall as what the person can see. A phone keyboard shrinks the visual viewport (and some
  // browsers also pan it); following it means the layout is never taller than the screen, so nothing is left scrolled
  // when the keyboard goes away. Pinch-zoom is left alone.
  function trackViewport() {
    const vv = window.visualViewport;
    const root = document.documentElement.style;
    const apply = () => {
      const stick = ui.messages && nearBottom();
      const scale = vv ? vv.scale || 1 : 1;
      const height = vv ? vv.height * scale : window.innerHeight;
      root.setProperty("--app-h", `${Math.round(height)}px`);
      root.setProperty("--app-top", `${scale === 1 && vv ? Math.round(vv.offsetTop) : 0}px`);
      if (scale === 1 && (window.scrollX || window.scrollY)) window.scrollTo(0, 0);
      if (stick) ui.messages.scrollTop = ui.messages.scrollHeight;
    };
    apply();
    (vv || window).addEventListener("resize", apply);
    if (vv) vv.addEventListener("scroll", apply);
    window.addEventListener("orientationchange", apply);
  }

  document.addEventListener("keydown", onKeyDown);
  trackViewport();
  showLogin();
})();
