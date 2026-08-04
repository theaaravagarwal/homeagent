(() => {
  "use strict";

  let token = null;
  let accessMode = "Browser token required";
  const $ = (id) => document.getElementById(id);
  const accessPanel = $("access-panel");
  const consolePanel = $("console");
  const status = $("connection-status");
  const messageTemplate = $("message-template");
  const routes = {
    overview: { title: "Your home, at a glance.", kicker: "HomeAgent" },
    ask: { title: "Ask HomeAgent.", kicker: "Your local assistant" },
    home: { title: "Your home right now.", kicker: "Home" },
    approvals: { title: "Review what needs you.", kicker: "Approvals" },
    connections: { title: "Your local connections.", kicker: "Connections" },
    settings: { title: "Simple by default.", kicker: "Settings" },
  };

  function setStatus(text, kind = "") {
    status.className = `connection ${kind}`;
    status.lastElementChild.textContent = text;
  }

  async function request(path, options = {}) {
    const headers = new Headers(options.headers || {});
    if (token) headers.set("Authorization", `Bearer ${token}`);
    if (options.body) headers.set("Content-Type", "application/json");
    const response = await fetch(path, { ...options, headers, cache: "no-store" });
    if (response.status === 204) return null;
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(payload.message || payload.detail || `Request failed (${response.status})`);
    return payload;
  }

  function currentRoute() {
    const route = location.hash.slice(1);
    return routes[route] ? route : "overview";
  }

  function showRoute(route = currentRoute()) {
    const config = routes[route] || routes.overview;
    document.querySelectorAll("[data-page]").forEach((page) => { page.hidden = page.dataset.page !== route; });
    document.querySelectorAll("[data-route]").forEach((link) => { link.classList.toggle("active", link.dataset.route === route); });
    $("page-title").textContent = config.title;
    $("page-kicker").textContent = config.kicker;
    if (location.hash.slice(1) !== route) location.hash = route;
  }

  function addMessage(text, kind = "agent", detail = "") {
    const node = messageTemplate.content.firstElementChild.cloneNode(true);
    node.classList.add(kind);
    node.querySelector("p").textContent = text;
    const small = node.querySelector("small");
    if (detail) small.textContent = detail;
    else small.remove();
    $("chat-log").append(node);
    node.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  function stateText(values) {
    return Object.entries(values || {}).map(([key, value]) => `${key}: ${String(value)}`).join(" · ") || "No reported state";
  }

  function deviceRows(rooms, devices) {
    const roomById = new Map(rooms.map((room) => [room.id, room]));
    const fragment = document.createDocumentFragment();
    devices.forEach((device) => {
      const row = document.createElement("article"); row.className = "device-row";
      const info = document.createElement("div");
      const name = document.createElement("div"); name.className = "device-name"; name.textContent = device.name;
      const meta = document.createElement("div"); meta.className = "device-meta"; meta.textContent = `${roomById.get(device.room_id)?.name || "Unassigned"} · ${device.kind}`;
      const state = document.createElement("div"); state.className = "device-state"; state.textContent = stateText(device.state?.values);
      info.append(name, meta); row.append(info, state); fragment.append(row);
    });
    return fragment;
  }

  function renderHome(rooms, devices) {
    const available = devices.filter((device) => device.state?.available !== false).length;
    const summary = $("home-summary"); const overview = $("overview-status");
    [summary, overview].forEach((target) => {
      target.replaceChildren();
      [["Devices", devices.length], ["Available", available], ["Rooms", rooms.length]].forEach(([name, value]) => {
        const pill = document.createElement("span"); pill.className = "summary-pill";
        const strong = document.createElement("strong"); strong.textContent = `${value} `;
        pill.append(strong, document.createTextNode(name)); target.append(pill);
      });
    });
    const list = $("device-list"); const preview = $("overview-devices");
    list.replaceChildren(deviceRows(rooms, devices)); preview.replaceChildren(deviceRows(rooms, devices));
    if (!devices.length) list.textContent = "No devices are available to this household account.";
  }

  function renderOverviewApprovals(items) {
    const target = $("overview-approvals");
    target.replaceChildren();
    const strong = document.createElement("strong");
    const span = document.createElement("span");
    if (!items.length) {
      strong.textContent = "Nothing is waiting.";
      span.textContent = "Requests that need a person will show up here.";
      target.append(strong, span);
      return;
    }
    strong.textContent = `${items.length} request${items.length === 1 ? "" : "s"} needs your attention.`;
    span.textContent = items[0].explanation;
    target.append(strong, span);
  }

  function confirmationAction(item, decision) {
    return async (event) => {
      const button = event.currentTarget; button.disabled = true;
      try {
        await request(`/api/v1/confirmations/${item.id}/${decision}`, { method: "POST", body: JSON.stringify({ action_hash: item.action_hash }) });
        addMessage(decision === "approve" ? "Approved. HomeAgent carried out that exact request." : "That request was rejected.", "agent", "Approval");
        await refreshAll();
      } catch (error) { addMessage(error.message, "error", "Nothing was changed"); }
      finally { button.disabled = false; }
    };
  }

  function renderConfirmations(items) {
    const list = $("approval-list"); const empty = $("confirmation-empty"); const count = $("pending-count");
    list.replaceChildren(); empty.hidden = Boolean(items.length); count.hidden = !items.length; count.textContent = String(items.length);
    items.forEach((item) => {
      const card = document.createElement("article"); card.className = "approval";
      const info = document.createElement("div"); const title = document.createElement("div"); title.className = "approval-title"; title.textContent = item.explanation;
      const meta = document.createElement("div"); meta.className = "approval-meta"; meta.textContent = `Risk level ${item.risk_level} · expires ${new Date(item.expires_at).toLocaleString()}`;
      info.append(title, meta);
      const actions = document.createElement("div"); actions.className = "approval-actions";
      const approve = document.createElement("button"); approve.className = "approve"; approve.type = "button"; approve.textContent = "Approve"; approve.addEventListener("click", confirmationAction(item, "approve"));
      const reject = document.createElement("button"); reject.className = "reject"; reject.type = "button"; reject.textContent = "Reject"; reject.addEventListener("click", confirmationAction(item, "reject"));
      actions.append(approve, reject);
      const details = document.createElement("details"); const summary = document.createElement("summary"); summary.textContent = "Review exact request";
      const pre = document.createElement("pre"); pre.textContent = JSON.stringify(item.proposed_action || item, null, 2); details.append(summary, pre);
      card.append(info, actions, details); list.append(card);
    });
  }

  function integrationItem(name, detail, state = "ready") {
    const item = document.createElement("article"); item.className = "connection-item";
    const title = document.createElement("strong"); title.textContent = name;
    const description = document.createElement("span"); description.className = `status-${state}`; description.textContent = detail;
    item.append(title, description); return item;
  }

  async function refreshConnections() {
    const [integrations, model] = await Promise.all([request("/api/v1/integrations/health"), request("/api/v1/models")]);
    const list = $("connection-list"); list.replaceChildren();
    const modelReady = model.status === "ready" || model.available === true;
    list.append(integrationItem("Local AI", modelReady ? "Available on your network" : "Unavailable — local controls still work", modelReady ? "ready" : "unavailable"));
    integrations.forEach((integration) => list.append(integrationItem(integration.name, integration.enabled ? integration.status : "Disabled", integration.status === "ready" ? "ready" : "unavailable")));
  }

  async function refreshAll() {
    try {
      const [households, users, rooms, devices, confirmations] = await Promise.all([
        request("/api/v1/households"), request("/api/v1/users"), request("/api/v1/rooms"), request("/api/v1/devices"), request("/api/v1/confirmations"),
      ]);
      $("household-name").textContent = households[0]?.name || "Your home";
      $("access-mode").textContent = `${accessMode}. ${users.length} household member${users.length === 1 ? "" : "s"} configured.`;
      renderHome(rooms, devices); renderConfirmations(confirmations); renderOverviewApprovals(confirmations);
      await refreshConnections();
    } catch (error) { addMessage(error.message, "error", "HomeAgent could not refresh this page"); }
  }

  async function connect(value, mode) {
    token = value.trim() || null;
    await request("/api/v1/sessions");
    accessMode = mode;
    $("access-token").value = "";
    accessPanel.hidden = true; consolePanel.hidden = false; $("disconnect").hidden = !token;
    setStatus("Connected to your home", "ready"); showRoute(); await refreshAll();
  }

  $("access-form").addEventListener("submit", async (event) => {
    event.preventDefault(); const input = $("access-token"); const message = $("access-message"); const button = event.submitter;
    message.textContent = ""; button.disabled = true;
    try { await connect(input.value, "Browser token access"); } catch (error) { token = null; message.textContent = error.message || "This browser could not connect."; }
    finally { button.disabled = false; }
  });
  $("disconnect").addEventListener("click", () => { token = null; consolePanel.hidden = true; accessPanel.hidden = false; $("disconnect").hidden = true; setStatus("Checking your HomeAgent"); });
  $("chat-form").addEventListener("submit", async (event) => {
    event.preventDefault(); const text = $("chat-text").value.trim(); if (!text) return; const button = $("send-button");
    addMessage(text, "user"); $("chat-text").value = ""; button.disabled = true;
    try { const response = await request("/api/v1/agent/requests", { method: "POST", body: JSON.stringify({ text }) }); addMessage(response.message, "agent", `${response.status.replaceAll("_", " ")} · ${response.processed_by}`); await refreshAll(); }
    catch (error) { addMessage(error.message, "error", "HomeAgent did not execute anything"); }
    finally { button.disabled = false; }
  });
  document.querySelectorAll("[data-prompt]").forEach((button) => button.addEventListener("click", () => { $("chat-text").value = button.dataset.prompt; $("chat-text").focus(); }));
  document.querySelectorAll("[data-go]").forEach((button) => button.addEventListener("click", () => { location.hash = button.dataset.go; }));
  $("refresh-page").addEventListener("click", () => refreshAll());
  window.addEventListener("hashchange", () => showRoute());

  request("/health").then(() => { setStatus("HomeAgent is ready", "ready"); return connect("", "Trusted home-network access"); }).catch(() => { setStatus("HomeAgent is ready", "ready"); });
})();
