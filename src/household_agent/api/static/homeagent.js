(() => {
  "use strict";
  let token = null;
  const $ = (id) => document.getElementById(id);
  const accessPanel = $("access-panel");
  const consolePanel = $("console");
  const status = $("connection-status");
  const messageTemplate = $("message-template");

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

  function renderDevices(rooms, devices) {
    const roomById = new Map(rooms.map((room) => [room.id, room]));
    const list = $("device-list");
    const summary = $("home-summary");
    list.replaceChildren(); summary.replaceChildren();
    const available = devices.filter((device) => device.state?.available !== false).length;
    [["Devices", devices.length], ["Available", available], ["Rooms", rooms.length]].forEach(([name, value]) => {
      const pill = document.createElement("span"); pill.className = "summary-pill";
      const strong = document.createElement("strong"); strong.textContent = `${value} `; pill.append(strong, document.createTextNode(name)); summary.append(pill);
    });
    if (!devices.length) { list.textContent = "No HomeAgent devices are available to this account."; return; }
    devices.forEach((device) => {
      const row = document.createElement("article"); row.className = "device-row";
      const info = document.createElement("div");
      const name = document.createElement("div"); name.className = "device-name"; name.textContent = device.name;
      const meta = document.createElement("div"); meta.className = "device-meta"; meta.textContent = `${roomById.get(device.room_id)?.name || "Unassigned"} · ${device.kind}`;
      const state = document.createElement("div"); state.className = "device-state"; state.textContent = stateText(device.state?.values);
      info.append(name, meta); row.append(info, state); list.append(row);
    });
  }

  function confirmationAction(item, decision) {
    return async () => {
      const button = document.activeElement;
      if (button instanceof HTMLButtonElement) button.disabled = true;
      try {
        await request(`/api/v1/confirmations/${item.id}/${decision}`, { method: "POST", body: JSON.stringify({ action_hash: item.action_hash }) });
        addMessage(decision === "approve" ? "Approval recorded and the exact request was executed." : "Request rejected.", "agent", "Confirmation");
        await refreshConfirmations(); await refreshHome();
      } catch (error) { addMessage(error.message, "error", "Confirmation was not changed"); }
      finally { if (button instanceof HTMLButtonElement) button.disabled = false; }
    };
  }

  async function refreshConfirmations() {
    const items = await request("/api/v1/confirmations");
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

  async function refreshHome() { const [rooms, devices] = await Promise.all([request("/api/v1/rooms"), request("/api/v1/devices")]); renderDevices(rooms, devices); }

  function integrationItem(name, detail, state = "ready") {
    const item = document.createElement("article"); item.className = "connection-item";
    const title = document.createElement("strong"); title.textContent = name;
    const description = document.createElement("span"); description.className = `status-${state}`; description.textContent = detail;
    item.append(title, description); return item;
  }

  async function refreshConnections() {
    const [integrations, model] = await Promise.all([request("/api/v1/integrations/health"), request("/api/v1/models")]);
    const grid = $("connection-grid"); grid.replaceChildren();
    const modelReady = model.status === "ready" || model.available === true;
    grid.append(integrationItem("Local AI", modelReady ? "Available on your network" : "Unavailable — local deterministic controls still work", modelReady ? "ready" : "unavailable"));
    integrations.forEach((integration) => grid.append(integrationItem(integration.name, integration.enabled ? integration.status : "Disabled", integration.status === "ready" ? "ready" : "unavailable")));
  }

  async function refreshAll() {
    try {
      const households = await request("/api/v1/households");
      $("household-name").textContent = households[0]?.name || "Your household";
      await Promise.all([refreshHome(), refreshConfirmations(), refreshConnections()]);
    } catch (error) { addMessage(error.message, "error", "Could not refresh HomeAgent"); }
  }

  async function connect(value) {
    token = value.trim();
    await request("/api/v1/sessions");
    $("access-token").value = "";
    accessPanel.hidden = true; consolePanel.hidden = false; $("disconnect").hidden = false;
    setStatus("Connected locally", "ready"); await refreshAll();
  }

  $("access-form").addEventListener("submit", async (event) => {
    event.preventDefault(); const input = $("access-token"); const message = $("access-message"); const button = event.submitter;
    message.textContent = ""; button.disabled = true;
    try { await connect(input.value); } catch (error) { token = null; message.textContent = error.message || "That token could not open HomeAgent."; }
    finally { button.disabled = false; }
  });
  $("disconnect").addEventListener("click", () => { token = null; consolePanel.hidden = true; accessPanel.hidden = false; $("disconnect").hidden = true; setStatus("Local service is ready", "ready"); });
  $("chat-form").addEventListener("submit", async (event) => {
    event.preventDefault(); const text = $("chat-text").value.trim(); if (!text) return; const button = $("send-button");
    addMessage(text, "user"); $("chat-text").value = ""; button.disabled = true;
    try { const response = await request("/api/v1/agent/requests", { method: "POST", body: JSON.stringify({ text }) }); addMessage(response.message, "agent", `${response.status.replaceAll("_", " ")} · ${response.processed_by}`); if (response.confirmation_id) await refreshConfirmations(); await refreshHome(); }
    catch (error) { addMessage(error.message, "error", "HomeAgent did not execute anything"); }
    finally { button.disabled = false; }
  });
  document.querySelectorAll("[data-prompt]").forEach((button) => button.addEventListener("click", () => { $("chat-text").value = button.dataset.prompt; $("chat-text").focus(); }));
  document.querySelectorAll(".nav-link").forEach((link) => link.addEventListener("click", () => {
    document.querySelectorAll(".nav-link").forEach((item) => item.classList.remove("active"));
    link.classList.add("active");
  }));
  $("refresh-home").addEventListener("click", () => refreshHome().catch((error) => addMessage(error.message, "error")));
  $("refresh-confirmations").addEventListener("click", () => refreshConfirmations().catch((error) => addMessage(error.message, "error")));
  $("refresh-connections").addEventListener("click", () => refreshConnections().catch((error) => addMessage(error.message, "error")));
  request("/health").then(() => setStatus("Local service is ready", "ready")).catch(() => setStatus("Local service is unavailable", "error"));
})();
