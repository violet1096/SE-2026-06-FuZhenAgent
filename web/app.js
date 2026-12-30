/* 前端交互：对话、计划、确认、事项卡片、语音输入 */
const $ = (s) => document.querySelector(s);
const el = (tag, cls, text) => {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined) n.textContent = text;
  return n;
};

const STATE_TEXT = {
  IDLE: "还没有开始",
  COLLECT: "正在了解您的情况",
  PLAN: "计划已排好，等您确认",
  CONFIRM: "等您点“确认办理”",
  DONE: "已经办好",
  PARTIAL: "部分没办成，需要补救",
  STOPPED: "已停下",
  BOUNDARY: "这个问题要问医生",
  EMERGENCY: "请先打 120",
};

let sessionId = localStorage.getItem("fz_session") || null;
let busy = false;

/* ---------------- 渲染 ---------------- */
function addMessage(m) {
  const wrap = el("div", "msg " + (m.role === "user" ? "user" : "agent"));
  const avatar = el("div", "avatar", m.role === "user" ? "我" : "助");
  const bubble = el("div", "bubble " + (m.kind || "text"));
  if (m.kind === "list") {
    m.text.split("\n").forEach((line) => bubble.appendChild(el("span", "row", line)));
  } else {
    bubble.textContent = m.text;
  }
  wrap.append(avatar, bubble);
  $("#messages").appendChild(wrap);
  $("#messages").scrollTop = $("#messages").scrollHeight;
}

function renderQuick(items) {
  const box = $("#quick");
  box.innerHTML = "";
  (items || []).forEach((t) => {
    const b = el("button", "chip", t);
    b.type = "button";
    b.onclick = () => {
      if (t === "重新办理") return resetChat();
      send(t);
    };
    box.appendChild(b);
  });
}

function renderPlan(plan) {
  const card = $("#planCard");
  if (!plan) { card.hidden = true; return; }
  card.hidden = false;
  $("#planMeta").textContent = `${plan.date_label} ${plan.slot}`;
  const ol = $("#planSteps");
  ol.innerHTML = "";
  plan.steps.forEach((s) => {
    const li = el("li", s.status);
    li.appendChild(el("span", "dot", s.status === "done" ? "●" : s.status === "wait" ? "○" : "－"));
    li.appendChild(document.createTextNode(s.name));
    li.appendChild(el("span", "detail", s.detail));
    ol.appendChild(li);
  });
}

function renderConfirm(c) {
  const box = $("#confirmArea");
  box.innerHTML = "";
  if (!c) return;
  const row = el("div", "confirm-actions");
  const yes = el("button", "btn-big btn-primary", "确认办理");
  const no = el("button", "btn-big btn-secondary", "先不办");
  yes.type = no.type = "button";
  yes.onclick = () => send("确认办理");
  no.onclick = () => send("先不办");
  row.append(yes, no);
  box.appendChild(row);
}

function renderCard(card) {
  const box = $("#resultCard");
  if (!card) { box.hidden = true; return; }
  $("#planCard").hidden = true;   // 办完了收起长计划，只放大事项卡片
  box.hidden = false;
  box.innerHTML = "";
  const h = el("h2", "", "✅ 办理结果");
  box.appendChild(h);
  Object.entries(card).forEach(([k, v]) => {
    const row = el("div", "result-row");
    row.appendChild(el("dt", "", k));
    if (Array.isArray(v)) {
      const dd = el("dd");
      const ul = el("ul");
      v.forEach((x) => ul.appendChild(el("li", "", x)));
      dd.appendChild(ul);
      row.appendChild(dd);
    } else {
      row.appendChild(el("dd", "", v));
    }
    box.appendChild(row);
  });
}

function renderProgress(p, state) {
  if (!p) return;
  $("#progressText").textContent = `${p.filled} / ${p.total}`;
  $("#progressBar").style.width = `${(p.filled / p.total) * 100}%`;
  $("#stateText").textContent = STATE_TEXT[state] || state;
}

/* ---------------- 请求 ---------------- */
async function send(text) {
  if (busy || !text) return;
  busy = true;
  addMessage({ role: "user", text });
  renderQuick([]);
  renderConfirm(null);
  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: sessionId, text }),
    });
    const data = await res.json();
    sessionId = data.session_id;
    localStorage.setItem("fz_session", sessionId);
    (data.messages || []).forEach((m) => addMessage(m));
    renderQuick(data.quick_replies);
    renderPlan(data.plan);
    renderConfirm(data.confirm);
    renderCard(data.card);
    renderProgress(data.progress, data.state);
    $("#messages").scrollTop = $("#messages").scrollHeight;  // 侧栏变化后重新贴底
  } catch (e) {
    addMessage({ role: "agent", kind: "warning", text: "网络好像断了，请再说一次。" });
  } finally {
    busy = false;
  }
}

async function resetChat() {
  const res = await fetch("/api/reset", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: sessionId }),
  });
  const data = await res.json();
  sessionId = data.session_id;
  localStorage.setItem("fz_session", sessionId);
  $("#messages").innerHTML = "";
  $("#confirmArea").innerHTML = "";
  $("#resultCard").hidden = true;
  $("#planCard").hidden = true;
  (data.messages || []).forEach((m) => addMessage(m));
  renderQuick(data.quick_replies);
  renderProgress(data.progress, data.state);
}

/* ---------------- 事件 ---------------- */
$("#composer").addEventListener("submit", (e) => {
  e.preventDefault();
  const v = $("#input").value.trim();
  if (!v) return;
  $("#input").value = "";
  send(v);
});

$("#resetBtn").onclick = resetChat;
$("#fontUp").onclick = () => {
  const root = document.documentElement;
  if (root.classList.contains("big")) root.classList.replace("big", "bigger");
  else if (root.classList.contains("bigger")) root.classList.remove("bigger");
  else root.classList.add("big");
};

/* 语音输入：调用浏览器语音识别；不支持时如实提示，不伪造 */
const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
let recog = null;
$("#mic").onclick = () => {
  if (!SR) {
    addMessage({ role: "agent", kind: "text", text: "这台设备的浏览器不支持语音输入，请用下面的输入框打字。" });
    return;
  }
  if (recog) { recog.stop(); return; }
  recog = new SR();
  recog.lang = "zh-CN";
  recog.interimResults = false;
  recog.onstart = () => { $("#mic").classList.add("recording"); $("#micText").textContent = "在听…"; };
  recog.onend = () => { $("#mic").classList.remove("recording"); $("#micText").textContent = "说话"; recog = null; };
  recog.onerror = () => {
    addMessage({ role: "agent", kind: "text", text: "没听清，麻烦再说一次，或者打字告诉我。" });
  };
  recog.onresult = (ev) => {
    const t = ev.results[0][0].transcript;
    if (t) send(t);
  };
  recog.start();
};

/* 首次进入 */
(async function boot() {
  if (!sessionId) {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: null, text: "" }),
    });
    const data = await res.json();
    sessionId = data.session_id;
    localStorage.setItem("fz_session", sessionId);
    (data.messages || []).forEach((m) => addMessage(m));
    renderQuick(data.quick_replies);
    renderProgress(data.progress, data.state);
  } else {
    await resetChat();
  }
})();