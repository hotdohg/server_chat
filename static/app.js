"use strict";
(() => {
  const $ = (id) => document.getElementById(id);
  const isTouch = matchMedia("(hover: none)").matches;
  const GROUP_GAP_MS = 5 * 60 * 1000;
  const PAGE = 50;

  const store = {
    get(key, fallback) {
      try { const v = localStorage.getItem(key); return v === null ? fallback : JSON.parse(v); }
      catch { return fallback; }
    },
    set(key, value) { try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* 저장소 없음 */ } },
  };

  const state = {
    me: null,
    maxUploadMb: 25,
    maxChars: 4000,
    rooms: [],
    roomId: null,
    cache: new Map(),      // roomId -> { messages, hasMore }
    unread: new Map(),     // roomId -> 접속 중에 쌓인 개수
    lastRead: store.get("chat.lastRead", {}),
    online: [],
    ws: null,
    connected: false,
    everConnected: false,
    backoff: 1000,
    reconnectTimer: null,
    pingTimer: null,
    stick: true,
    loadingOlder: false,
    typing: new Map(),     // nick -> timeout
    lastTypingSent: 0,
    notify: store.get("chat.notify", false),
    uploads: [],
    uploading: false,
  };

  // ---------- 작은 도우미 ----------
  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  }
  function hue(str) {
    let h = 0;
    for (const ch of str) h = (h * 31 + ch.codePointAt(0)) >>> 0;
    return h % 360;
  }
  function avatar(nick, small) {
    const a = el("span", "avatar" + (small ? " sm" : ""), (Array.from(nick)[0] || "?").toUpperCase());
    a.style.setProperty("--h", hue(nick));
    a.setAttribute("aria-hidden", "true");
    return a;
  }
  const timeFmt = new Intl.DateTimeFormat("ko-KR", { hour: "numeric", minute: "2-digit" });
  const dayFmt = new Intl.DateTimeFormat("ko-KR", { year: "numeric", month: "long", day: "numeric", weekday: "long" });
  const dayKey = (ms) => { const d = new Date(ms); return `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`; };
  function fmtSize(n) {
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(n < 10240 ? 1 : 0)} KB`;
    return `${(n / 1024 / 1024).toFixed(1)} MB`;
  }
  const sameNick = (a, b) => a.toLowerCase() === b.toLowerCase();
  const roomById = (id) => state.rooms.find((r) => r.id === id);

  let toastTimer = null;
  function toast(text) {
    const t = $("toast");
    t.textContent = text;
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.hidden = true; }, 3200);
  }

  async function api(method, url, body) {
    const opt = { method, headers: {}, credentials: "same-origin" };
    if (body !== undefined) {
      opt.headers["Content-Type"] = "application/json";
      opt.body = JSON.stringify(body);
    }
    let res;
    try { res = await fetch(url, opt); }
    catch { const e = new Error("서버에 연결할 수 없습니다."); e.status = 0; throw e; }
    let data = null;
    try { data = await res.json(); } catch { /* 본문 없음 */ }
    if (!res.ok) {
      const detail = data && typeof data.detail === "string" ? data.detail : `오류가 났습니다 (${res.status})`;
      const e = new Error(detail);
      e.status = res.status;
      if (res.status === 401 && url !== "/api/login" && url !== "/api/me") showLogin("다시 로그인해 주세요.");
      throw e;
    }
    return data;
  }

  // ---------- 대화상자 ----------
  function modal({ title, text = "", input = false, value = "", maxLength = 30, ok = "확인", danger = false, onSubmit }) {
    return new Promise((resolve) => {
      const box = $("modal"), form = $("modal-form"), inp = $("modal-input"), err = $("modal-error");
      const okBtn = $("modal-ok");
      $("modal-title").textContent = title;
      $("modal-text").textContent = text;
      inp.hidden = !input;
      inp.value = value;
      inp.maxLength = maxLength;
      err.textContent = "";
      okBtn.textContent = ok;
      okBtn.classList.toggle("danger", danger);
      okBtn.disabled = false;
      box.hidden = false;
      setTimeout(() => (input ? inp : okBtn).focus(), 30);

      const close = (result) => {
        box.hidden = true;
        form.onsubmit = null;
        $("modal-cancel").onclick = null;
        box.onclick = null;
        document.removeEventListener("keydown", onKey);
        resolve(result);
      };
      const onKey = (e) => { if (e.key === "Escape") close(null); };
      document.addEventListener("keydown", onKey);
      $("modal-cancel").onclick = () => close(null);
      box.onclick = (e) => { if (e.target === box) close(null); };
      form.onsubmit = async (e) => {
        e.preventDefault();
        const v = input ? inp.value.trim() : true;
        if (input && !v) { err.textContent = "내용을 입력하세요."; return; }
        if (!onSubmit) { close(v); return; }
        okBtn.disabled = true;
        try { close(await onSubmit(v)); }
        catch (ex) { err.textContent = ex.message; okBtn.disabled = false; }
      };
    });
  }

  // ---------- 로그인 ----------
  function showLogin(message) {
    state.me = null;
    state.connected = false;
    clearTimeout(state.reconnectTimer);
    clearInterval(state.pingTimer);
    if (state.ws) { const ws = state.ws; state.ws = null; try { ws.close(); } catch { /* 무시 */ } }
    $("app-view").hidden = true;
    $("login-view").hidden = false;
    $("login-error").textContent = message || "";
    $("login-nick").value = store.get("chat.nick", "");
    $("login-password").value = "";
    ($("login-nick").value ? $("login-password") : $("login-nick")).focus();
    document.title = "채팅";
  }

  $("login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = $("login-submit");
    btn.disabled = true;
    $("login-error").textContent = "";
    try {
      const nick = $("login-nick").value.trim();
      await api("POST", "/api/login", { nick, password: $("login-password").value });
      store.set("chat.nick", nick);
      enterApp(await api("GET", "/api/me"));
    } catch (ex) {
      $("login-error").textContent = ex.message;
      $("login-password").select();
    } finally {
      btn.disabled = false;
    }
  });

  function enterApp(me) {
    state.me = me.nick;
    state.maxUploadMb = me.max_upload_mb || 25;
    state.maxChars = me.max_message_chars || 4000;
    state.cache.clear();
    state.unread.clear();
    state.roomId = null;
    $("login-view").hidden = true;
    $("app-view").hidden = false;
    $("input").maxLength = state.maxChars;
    renderMe();
    renderNotifyBtn();
    connect();
  }

  function renderMe() {
    $("me-nick").textContent = state.me;
    $("me-avatar").replaceWith(Object.assign(avatar(state.me, true), { id: "me-avatar" }));
  }

  // ---------- WebSocket ----------
  function setConn(kind) {
    const c = $("conn-state");
    c.classList.toggle("bad", kind === "bad");
    c.textContent = kind === "ok" ? "" : kind === "bad" ? "연결 끊김 · 다시 연결 중" : "연결 중…";
  }

  function connect() {
    clearTimeout(state.reconnectTimer);
    if (!state.me) return;
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${location.host}/ws`);
    state.ws = ws;
    setConn(state.everConnected ? "bad" : "connecting");

    ws.onmessage = (ev) => {
      let msg;
      try { msg = JSON.parse(ev.data); } catch { return; }
      handle(msg);
    };
    ws.onclose = (ev) => {
      if (state.ws !== ws) return;
      state.connected = false;
      clearInterval(state.pingTimer);
      if (ev.code === 4001) { showLogin("다시 로그인해 주세요."); return; }
      if (!state.me) return;
      setConn("bad");
      state.reconnectTimer = setTimeout(connect, state.backoff);
      state.backoff = Math.min(state.backoff * 2, 15000);
    };
  }

  function reconnectNow() {
    if (state.me && (!state.ws || state.ws.readyState > 1)) { state.backoff = 1000; connect(); }
  }
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") { reconnectNow(); markRead(); }
  });
  window.addEventListener("online", reconnectNow);
  window.addEventListener("focus", () => markRead());

  function wsSend(obj) {
    if (!state.ws || state.ws.readyState !== 1) return false;
    state.ws.send(JSON.stringify(obj));
    return true;
  }

  function handle(msg) {
    switch (msg.type) {
      case "hello": {
        const reconnect = state.everConnected;
        state.connected = true;
        state.everConnected = true;
        state.backoff = 1000;
        setConn("ok");
        state.me = msg.nick;
        renderMe();
        state.rooms = msg.rooms;
        state.online = msg.online;
        renderOnline();
        clearInterval(state.pingTimer);
        state.pingTimer = setInterval(() => wsSend({ type: "ping" }), 25000);
        if (reconnect) {
          // 끊겨 있던 동안의 변화(새 메시지, 삭제)를 반영하려고 다시 불러옵니다
          state.cache.clear();
          const id = roomById(state.roomId) ? state.roomId : null;
          state.roomId = null;
          selectRoom(id ?? pickRoom(), { keepDrawer: true });
        } else {
          selectRoom(pickRoom(), { keepDrawer: true });
        }
        break;
      }
      case "message": onMessage(msg.message); break;
      case "deleted": onDeleted(msg.id, msg.room_id); break;
      case "rooms": {
        state.rooms = msg.rooms;
        renderRooms();
        if (!roomById(state.roomId)) selectRoom(pickRoom());
        break;
      }
      case "room_deleted": {
        state.cache.delete(msg.room_id);
        state.unread.delete(msg.room_id);
        if (msg.room_id === state.roomId) {
          state.rooms = state.rooms.filter((r) => r.id !== msg.room_id);
          toast("이 방이 삭제되었습니다.");
          selectRoom(pickRoom());
        }
        break;
      }
      case "presence": state.online = msg.online; renderOnline(); break;
      case "typing": onTyping(msg.nick, msg.room_id); break;
      case "error": toast(msg.error); break;
    }
  }

  function pickRoom() {
    const fromHash = Number((location.hash.match(/^#r(\d+)$/) || [])[1]);
    const saved = store.get("chat.room", null);
    for (const id of [fromHash, saved]) if (id && roomById(id)) return id;
    return state.rooms.length ? state.rooms[0].id : null;
  }

  // ---------- 방 ----------
  function renderRooms() {
    const list = $("room-list");
    list.replaceChildren(...state.rooms.map((r) => {
      const b = el("button", "room" + (r.id === state.roomId ? " active" : ""));
      b.type = "button";
      b.append(el("span", "room-hash", "#"), el("span", "room-name", r.name));
      const n = state.unread.get(r.id) || 0;
      if (n > 0) b.append(el("span", "badge", n > 99 ? "99+" : String(n)));
      else if (r.id !== state.roomId && r.last_id && r.last_id > (state.lastRead[r.id] || 0)) {
        b.append(el("span", "badge dot"));
      }
      b.onclick = () => selectRoom(r.id);
      return b;
    }));
    updateTitle();
  }

  async function selectRoom(id, opts = {}) {
    if (!opts.keepDrawer) closeDrawer();
    if (id === null || id === undefined) return;
    const changed = id !== state.roomId;
    state.roomId = id;
    store.set("chat.room", id);
    if (location.hash !== `#r${id}`) history.replaceState(null, "", `#r${id}`);
    const room = roomById(id);
    $("room-name").textContent = room ? room.name : "";
    if (changed) { clearTyping(); renderTyping(); }
    renderRooms();
    $("new-msg-pill").hidden = true;

    if (!state.cache.has(id)) {
      $("message-list").replaceChildren();
      try {
        const msgs = await api("GET", `/api/rooms/${id}/messages?limit=${PAGE}`);
        state.cache.set(id, { messages: msgs, hasMore: msgs.length === PAGE });
      } catch (ex) {
        if (ex.status !== 401) toast(ex.message);
        return;
      }
      if (state.roomId !== id) return;
    }
    state.stick = true;
    renderAll();
    scrollBottom();
    markRead();
    if (!isTouch && changed) $("input").focus();
  }

  // ---------- 메시지 그리기 ----------
  function isFirst(m, prev) {
    return !prev || prev.nick !== m.nick || m.created_at - prev.created_at > GROUP_GAP_MS ||
      dayKey(prev.created_at) !== dayKey(m.created_at);
  }

  function linkify(parent, text) {
    const re = /\bhttps?:\/\/[^\s<>"'`]+/gi;
    let last = 0;
    for (const m of text.matchAll(re)) {
      let url = m[0];
      const trail = url.match(/[.,!?;:)\]}]+$/);
      if (trail) url = url.slice(0, -trail[0].length);
      parent.append(text.slice(last, m.index));
      const a = el("a", "", url);
      a.href = url;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      parent.append(a);
      last = m.index + url.length;
    }
    parent.append(text.slice(last));
  }

  function buildMsg(m, prev) {
    const mine = sameNick(m.nick, state.me);
    const first = isFirst(m, prev);
    const row = el("div", "msg" + (mine ? " mine" : "") + (first ? " first" : ""));
    row.dataset.id = m.id;

    if (!mine) {
      const slot = el("div", "avatar-slot");
      if (first) slot.append(avatar(m.nick));
      row.append(slot);
    }
    const col = el("div", "msg-col");
    if (!mine && first) {
      const n = el("div", "nick", m.nick);
      n.style.setProperty("--h", hue(m.nick));
      col.append(n);
    }

    const bubbleRow = el("div", "bubble-row");
    const b = el("div", "bubble");
    if (m.deleted) {
      b.classList.add("deleted");
      b.textContent = "삭제된 메시지입니다";
    } else if (m.kind === "image") {
      b.classList.add("media");
      const a = el("a");
      a.href = `/files/${m.file_key}`;
      a.target = "_blank";
      a.rel = "noopener";
      const img = el("img");
      img.src = `/files/${m.file_key}`;
      img.alt = m.file_name || "사진";
      img.loading = "lazy";
      img.onload = () => { if (state.stick) scrollBottom(); };
      a.append(img);
      b.append(a);
      if (m.body) { const c = el("div", "caption"); linkify(c, m.body); b.append(c); }
    } else if (m.kind === "file") {
      b.classList.add("media");
      const a = el("a", "file-card");
      a.href = `/files/${m.file_key}`;
      a.setAttribute("download", m.file_name || "file");
      const icon = el("span", "file-icon");
      icon.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5M12 11v6M9.5 14.5L12 17l2.5-2.5"/></svg>';
      const meta = el("span", "file-meta");
      meta.append(el("span", "file-name", m.file_name || "파일"), el("span", "file-size", fmtSize(m.file_size || 0)));
      a.append(icon, meta);
      b.append(a);
      if (m.body) { const c = el("div", "caption"); linkify(c, m.body); b.append(c); }
    } else {
      linkify(b, m.body);
    }
    const timeEl = el("span", "time", timeFmt.format(m.created_at));
    bubbleRow.append(b, timeEl);

    if (mine && !m.deleted) {
      const actions = el("div", "msg-actions");
      const del = el("button", "", "삭제");
      del.type = "button";
      del.onclick = (e) => { e.stopPropagation(); confirmDelete(m); };
      actions.append(del);
      bubbleRow.append(actions);
      if (isTouch) {
        // 폰: 말풍선(링크 제외)이나 시간을 탭, 또는 길게 누르면 삭제 버튼 표시
        const toggle = (e) => { if (!e.target.closest("a")) row.classList.toggle("actions-open"); };
        b.onclick = toggle;
        timeEl.onclick = toggle;
        row.addEventListener("contextmenu", (e) => { e.preventDefault(); row.classList.add("actions-open"); });
      }
    }
    col.append(bubbleRow);
    row.append(col);
    return row;
  }

  function daySep(ms) { return el("div", "day-sep", dayFmt.format(ms)); }

  function renderAll() {
    const list = $("message-list");
    const c = state.cache.get(state.roomId);
    const nodes = [];
    if (c && c.messages.length) {
      let prev = null;
      for (const m of c.messages) {
        if (!prev || dayKey(prev.created_at) !== dayKey(m.created_at)) nodes.push(daySep(m.created_at));
        nodes.push(buildMsg(m, prev));
        prev = m;
      }
    } else if (c) {
      nodes.push(el("div", "empty-room", "아직 메시지가 없어요. 첫 메시지를 보내보세요."));
    }
    list.replaceChildren(...nodes);
  }

  function appendOne(m, prev) {
    const list = $("message-list");
    const empty = list.querySelector(".empty-room");
    if (empty) empty.remove();
    if (!prev || dayKey(prev.created_at) !== dayKey(m.created_at)) list.append(daySep(m.created_at));
    list.append(buildMsg(m, prev));
  }

  function scrollBottom() {
    const box = $("messages");
    box.scrollTop = box.scrollHeight;
  }

  function atBottom() {
    const box = $("messages");
    return box.scrollHeight - box.scrollTop - box.clientHeight < 60;
  }

  // ---------- 들어오는 이벤트 ----------
  function onMessage(m) {
    const room = roomById(m.room_id);
    if (room) room.last_id = Math.max(room.last_id || 0, m.id);
    const mine = sameNick(m.nick, state.me);
    if (state.typing.has(m.nick)) { clearTimeout(state.typing.get(m.nick)); state.typing.delete(m.nick); renderTyping(); }

    const c = state.cache.get(m.room_id);
    if (c && !c.messages.some((x) => x.id === m.id)) {
      const prev = c.messages[c.messages.length - 1] || null;
      c.messages.push(m);
      if (m.room_id === state.roomId) {
        const stick = state.stick || mine;
        appendOne(m, prev);
        if (stick) { scrollBottom(); state.stick = true; }
        else if (!mine) $("new-msg-pill").hidden = false;
      }
    }

    const viewing = m.room_id === state.roomId && document.visibilityState === "visible" && state.stick;
    if (mine) {
      state.lastRead[m.room_id] = Math.max(state.lastRead[m.room_id] || 0, m.id);
      store.set("chat.lastRead", state.lastRead);
    } else if (viewing) {
      markRead();
    } else {
      state.unread.set(m.room_id, (state.unread.get(m.room_id) || 0) + 1);
      notify(m);
    }
    renderRooms();
  }

  function onDeleted(id, roomId) {
    const c = state.cache.get(roomId);
    if (!c) return;
    const i = c.messages.findIndex((x) => x.id === id);
    if (i < 0) return;
    const m = c.messages[i];
    Object.assign(m, { deleted: true, body: "", file_key: null, file_name: null, file_size: null });
    if (roomId !== state.roomId) return;
    const node = $("message-list").querySelector(`.msg[data-id="${id}"]`);
    if (node) node.replaceWith(buildMsg(m, c.messages[i - 1] || null));
  }

  function onTyping(nick, roomId) {
    if (roomId !== state.roomId || sameNick(nick, state.me)) return;
    clearTimeout(state.typing.get(nick));
    state.typing.set(nick, setTimeout(() => { state.typing.delete(nick); renderTyping(); }, 4000));
    renderTyping();
  }
  function clearTyping() {
    for (const t of state.typing.values()) clearTimeout(t);
    state.typing.clear();
  }
  function renderTyping() {
    const names = [...state.typing.keys()];
    $("typing").textContent = names.length === 0 ? "" :
      names.length <= 2 ? `${names.map((n) => n + "님").join(", ")}이 입력 중…` : `${names.length}명이 입력 중…`;
  }

  function renderOnline() {
    const list = $("online-list");
    list.replaceChildren(...state.online.map((o) => {
      const li = el("li");
      li.append(el("span", "", o.nick));
      if (o.devices > 1) li.append(el("span", "devices", `기기 ${o.devices}대`));
      return li;
    }));
    $("online-count").textContent = state.online.length ? String(state.online.length) : "";
  }

  function markRead() {
    const id = state.roomId;
    if (id === null || document.visibilityState !== "visible" || !atBottom()) return;
    const c = state.cache.get(id);
    const last = c && c.messages.length ? c.messages[c.messages.length - 1].id : 0;
    const room = roomById(id);
    const top = Math.max(last, (room && room.last_id) || 0);
    if (top) { state.lastRead[id] = top; store.set("chat.lastRead", state.lastRead); }
    if (state.unread.get(id)) state.unread.set(id, 0);
    $("new-msg-pill").hidden = true;
    renderRooms();
  }

  function updateTitle() {
    let total = 0;
    for (const n of state.unread.values()) total += n;
    document.title = total ? `(${total > 99 ? "99+" : total}) 채팅` : "채팅";
  }

  // ---------- 알림 ----------
  function renderNotifyBtn() {
    const on = state.notify && "Notification" in window && Notification.permission === "granted";
    const btn = $("notify-btn");
    btn.classList.toggle("on", on);
    btn.title = on ? "알림 끄기" : "알림 켜기";
    btn.setAttribute("aria-label", btn.title);
  }
  $("notify-btn").onclick = async () => {
    if (!window.isSecureContext || !("Notification" in window)) {
      toast("알림은 https 주소(Cloudflare 연결 후)나 localhost에서만 됩니다.");
      return;
    }
    if (state.notify && Notification.permission === "granted") {
      state.notify = false;
      toast("알림을 껐습니다.");
    } else {
      const p = Notification.permission === "default" ? await Notification.requestPermission() : Notification.permission;
      state.notify = p === "granted";
      toast(state.notify ? "다른 창을 보고 있을 때 새 메시지를 알려드려요." : "브라우저에서 알림이 차단되어 있습니다.");
    }
    store.set("chat.notify", state.notify);
    renderNotifyBtn();
  };
  function notify(m) {
    if (!state.notify || !("Notification" in window) || Notification.permission !== "granted") return;
    if (document.visibilityState === "visible" && document.hasFocus() && m.room_id === state.roomId) return;
    const room = roomById(m.room_id);
    const body = m.kind === "image" ? "사진" : m.kind === "file" ? `파일: ${m.file_name}` : m.body;
    try {
      const n = new Notification(`${m.nick} · #${room ? room.name : ""}`, {
        body: (body || "").slice(0, 140), tag: `chat-${m.room_id}`, icon: "/static/icon.svg",
      });
      n.onclick = () => { window.focus(); selectRoom(m.room_id); n.close(); };
    } catch { /* 모바일 브라우저는 페이지 알림을 지원하지 않을 수 있음 */ }
  }

  // ---------- 보내기 ----------
  const input = $("input");
  function autoGrow() {
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 160) + "px";
    $("send-btn").disabled = !input.value.trim();
  }
  input.addEventListener("input", () => {
    autoGrow();
    const now = Date.now();
    if (input.value.trim() && now - state.lastTypingSent > 2500 && state.roomId !== null) {
      state.lastTypingSent = now;
      wsSend({ type: "typing", room_id: state.roomId });
    }
  });
  input.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || e.shiftKey || isTouch) return;
    if (e.isComposing || e.keyCode === 229) return; // 한글 조합 중 Enter는 무시 (마지막 글자 중복 방지)
    e.preventDefault();
    sendText();
  });
  $("composer").addEventListener("submit", (e) => { e.preventDefault(); sendText(); });

  function sendText() {
    const body = input.value.trim();
    if (!body || state.roomId === null) return;
    if (body.length > state.maxChars) { toast(`메시지는 ${state.maxChars}자까지 보낼 수 있습니다.`); return; }
    if (!wsSend({ type: "send", room_id: state.roomId, body })) {
      toast("연결이 끊겨 있어요. 다시 연결되면 보내주세요.");
      return;
    }
    state.lastTypingSent = 0;
    input.value = "";
    autoGrow();
    if (!isTouch) input.focus();
  }

  // ---------- 파일 ----------
  $("attach-btn").onclick = () => $("file-input").click();
  $("file-input").onchange = (e) => { queueFiles(e.target.files); e.target.value = ""; };

  input.addEventListener("paste", (e) => {
    const files = e.clipboardData && e.clipboardData.files;
    if (files && files.length) { e.preventDefault(); queueFiles(files); }
  });

  const chat = document.querySelector(".chat");
  let dragDepth = 0;
  const hasFiles = (e) => e.dataTransfer && [...e.dataTransfer.types].includes("Files");
  chat.addEventListener("dragenter", (e) => { if (!hasFiles(e)) return; e.preventDefault(); dragDepth++; $("drop-zone").hidden = false; });
  chat.addEventListener("dragover", (e) => { if (hasFiles(e)) e.preventDefault(); });
  chat.addEventListener("dragleave", () => { if (--dragDepth <= 0) { dragDepth = 0; $("drop-zone").hidden = true; } });
  chat.addEventListener("drop", (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    dragDepth = 0;
    $("drop-zone").hidden = true;
    queueFiles(e.dataTransfer.files);
  });

  function queueFiles(fileList) {
    if (state.roomId === null) return;
    for (const f of fileList) {
      if (f.size > state.maxUploadMb * 1024 * 1024) { toast(`${f.name}: ${state.maxUploadMb}MB를 넘어서 보낼 수 없습니다.`); continue; }
      if (f.size === 0) continue;
      state.uploads.push({ file: f, roomId: state.roomId });
    }
    runUploads();
  }

  function uploadOne({ file, roomId }, index, total) {
    return new Promise((resolve) => {
      const fd = new FormData();
      fd.append("file", file, file.name || "image.png");
      const xhr = new XMLHttpRequest();
      xhr.open("POST", `/api/rooms/${roomId}/upload`);
      $("upload-status").hidden = false;
      $("upload-label").textContent = total > 1 ? `보내는 중 (${index}/${total})` : "보내는 중";
      $("upload-bar").style.width = "0%";
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable) $("upload-bar").style.width = `${Math.round((e.loaded / e.total) * 100)}%`;
      };
      xhr.onload = () => {
        if (xhr.status === 401) showLogin("다시 로그인해 주세요.");
        else if (xhr.status >= 400) {
          let msg = `업로드 실패 (${xhr.status})`;
          try { const d = JSON.parse(xhr.responseText); if (typeof d.detail === "string") msg = d.detail; } catch { /* 무시 */ }
          toast(msg);
        }
        resolve();
      };
      xhr.onerror = () => { toast("업로드 중 연결이 끊겼습니다."); resolve(); };
      xhr.send(fd);
    });
  }

  async function runUploads() {
    if (state.uploading) return;
    state.uploading = true;
    let i = 0;
    while (state.uploads.length) {
      const job = state.uploads.shift();
      i++;
      await uploadOne(job, i, i + state.uploads.length);
    }
    state.uploading = false;
    $("upload-status").hidden = true;
  }

  // ---------- 스크롤 / 이전 기록 ----------
  $("messages").addEventListener("scroll", () => {
    state.stick = atBottom();
    if (state.stick) markRead();
    if ($("messages").scrollTop < 80) loadOlder();
  }, { passive: true });
  $("new-msg-pill").onclick = () => { state.stick = true; scrollBottom(); markRead(); };

  async function loadOlder() {
    const id = state.roomId;
    const c = state.cache.get(id);
    if (!c || !c.hasMore || state.loadingOlder || !c.messages.length) return;
    state.loadingOlder = true;
    $("history-loader").hidden = false;
    try {
      const older = await api("GET", `/api/rooms/${id}/messages?before=${c.messages[0].id}&limit=${PAGE}`);
      c.hasMore = older.length === PAGE;
      c.messages = older.concat(c.messages);
      if (id === state.roomId && older.length) {
        const box = $("messages");
        const fromBottom = box.scrollHeight - box.scrollTop;
        renderAll();
        box.scrollTop = box.scrollHeight - fromBottom;
      }
    } catch (ex) {
      if (ex.status !== 401) toast(ex.message);
    } finally {
      state.loadingOlder = false;
      $("history-loader").hidden = true;
    }
  }

  // ---------- 방 만들기 / 지우기 / 닉네임 / 로그아웃 ----------
  $("new-room-btn").onclick = async () => {
    const res = await modal({
      title: "새 채팅방", input: true, maxLength: 30, ok: "만들기",
      onSubmit: (name) => api("POST", "/api/rooms", { name }),
    });
    if (res && res.id) {
      if (!roomById(res.id)) state.rooms.push({ id: res.id, name: res.name, last_id: null });
      selectRoom(res.id);
    }
  };

  $("room-menu-btn").onclick = async () => {
    const room = roomById(state.roomId);
    if (!room) return;
    await modal({
      title: `#${room.name} 방을 지울까요?`,
      text: "이 방의 메시지와 파일이 모두 사라지고 되돌릴 수 없습니다.",
      ok: "지우기", danger: true,
      onSubmit: () => api("DELETE", `/api/rooms/${room.id}`),
    });
  };

  async function confirmDelete(m) {
    await modal({
      title: "메시지를 지울까요?", text: "모든 사람에게서 사라집니다.", ok: "지우기", danger: true,
      onSubmit: () => api("DELETE", `/api/messages/${m.id}`),
    });
  }

  $("me-btn").onclick = async () => {
    const res = await modal({
      title: "닉네임 바꾸기", input: true, value: state.me, maxLength: 20, ok: "바꾸기",
      onSubmit: (nick) => api("POST", "/api/nick", { nick }),
    });
    if (res && res.nick) {
      state.me = res.nick;
      store.set("chat.nick", res.nick);
      renderMe();
      renderAll();
    }
  };

  $("logout-btn").onclick = async () => {
    try { await api("POST", "/api/logout"); } catch { /* 무시 */ }
    showLogin();
  };

  // ---------- 모바일 서랍 ----------
  function openDrawer() { $("sidebar").classList.add("open"); $("scrim").hidden = false; }
  function closeDrawer() { $("sidebar").classList.remove("open"); $("scrim").hidden = true; }
  $("menu-btn").onclick = openDrawer;
  $("scrim").onclick = closeDrawer;

  window.addEventListener("hashchange", () => {
    const id = Number((location.hash.match(/^#r(\d+)$/) || [])[1]);
    if (id && id !== state.roomId && roomById(id)) selectRoom(id);
  });

  // ---------- 시작 ----------
  autoGrow();
  api("GET", "/api/me")
    .then(enterApp)
    .catch((ex) => showLogin(ex.status === 401 ? "" : ex.message));
})();
