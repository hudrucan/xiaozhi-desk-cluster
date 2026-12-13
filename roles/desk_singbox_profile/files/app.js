"use strict";

const form = document.querySelector("#settings");
const devices = document.querySelector("#devices");
const notice = document.querySelector("#notice");
const saveState = document.querySelector("#save-state");
const save = document.querySelector("#save");
const template = document.querySelector("#device-template");
document.querySelector("#http-warning").hidden = window.location.protocol !== "http:";
const lists = ["home_domains", "home_ssids", "company_domains"];
const sshFields = ["server", "user", "password", "host_key"];
const unavailable = "The sing-box service is temporarily unavailable.";
const requiredMessages = {
  name: "Enter a device name.",
  peer_id: "Select a WireGuard peer.",
  server: "Enter the Mac SSH host.",
  user: "Enter the Mac SSH username.",
  host_key_algorithms: "Enter at least one host key algorithm.",
};
const api = window.singboxPreviewRequest ?? (async (path, body) => {
  const options = body === undefined ? {cache: "no-store"} : {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(body),
  };
  let response, result;
  try {
    response = await fetch(`/singbox/api/${path}`, options);
    result = await response.json();
  } catch {
    throw new Error(unavailable);
  }
  if (!response.ok) throw new Error(result?.error || unavailable);
  return result;
});

let revision;
let peers = [];

function field(name) {
  return form.elements.namedItem(name);
}

function lines(name) {
  return field(name).value.split("\n").map(value => value.trim()).filter(Boolean);
}

function showNotice(message, error = false) {
  notice.textContent = message;
  notice.classList.toggle("error", error);
  notice.hidden = !message;
}

function setStatus(state, detail) {
  const row = document.querySelector("#connection");
  if (!row) return;
  row.dataset.state = state;
  document.querySelector("#connection-state").textContent = state;
  document.querySelector("#connection-details").textContent = detail;
}

function countDevices() {
  const count = document.querySelector("#device-count");
  if (!count) return;
  const total = devices.children.length;
  const enabled = [...devices.children].filter(row => row.querySelector('[name="enabled"]').checked).length;
  count.textContent = `${enabled}/${total} enabled`;
}

function markChanged() {
  saveState.textContent = "Unsaved changes.";
}

function refreshDevices() {
  document.querySelector("#empty-devices").hidden = devices.children.length > 0;
  document.querySelector("#add-device").disabled = devices.children.length >= 32;
  countDevices();
}

async function copyURL(url) {
  if (navigator.clipboard) {
    await navigator.clipboard.writeText(url);
    return;
  }

  const input = document.createElement("textarea");
  input.value = url;
  input.readOnly = true;
  input.className = "sr-only";
  document.body.append(input);
  const previousFocus = document.activeElement;
  input.select();
  try {
    if (!document.execCommand("copy")) throw new Error();
  } finally {
    input.remove();
    previousFocus?.focus();
  }
}

function deviceRow(device = {}) {
  const row = template.content.firstElementChild.cloneNode(true);
  const control = name => row.querySelector(`[name="${name}"]`);
  const title = row.querySelector(".device-name");
  const legend = row.querySelector("legend");
  const note = row.querySelector(".device-note");
  const copy = row.querySelector(".copy-url");
  const rotate = row.querySelector(".rotate");
  const peer = control("peer_id");

  row.dataset.id = device.id ?? "";
  row.dataset.rotate = "false";
  control("name").value = device.name ?? "";
  control("platform").value = device.platform ?? "android";
  control("enabled").checked = device.enabled ?? true;
  peer.append(new Option("Select a WireGuard peer", ""));
  for (const item of peers) {
    peer.append(new Option(`${item.name} (${item.address})${item.enabled ? "" : " [disabled]"}`, item.id));
  }
  if (device.peer_id && !peers.some(item => item.id === device.peer_id)) {
    peer.append(new Option(`Peer #${device.peer_id} (missing from wg-easy)`, device.peer_id));
  }
  peer.value = device.peer_id ?? "";

  function setTitle() {
    title.textContent = control("name").value.trim() || "New device";
    legend.textContent = title.textContent;
  }

  setTitle();
  control("name").addEventListener("input", setTitle);
  copy.disabled = !device.url;
  rotate.disabled = !device.id;
  if (!device.id) note.textContent = "Save changes to create the URL.";
  copy.addEventListener("click", async () => {
    try {
      await copyURL(device.url);
      note.textContent = "URL copied.";
    } catch {
      const link = document.createElement("input");
      link.readOnly = true;
      link.setAttribute("aria-label", "Remote profile URL");
      link.value = device.url;
      note.replaceChildren(link);
      link.select();
    }
  });
  rotate.addEventListener("click", () => {
    const pending = row.dataset.rotate !== "true";
    row.dataset.rotate = String(pending);
    rotate.textContent = pending ? "Undo rotation" : "Rotate URL";
    note.textContent = pending ? "The current URL will stop working after you save." : "";
    markChanged();
  });
  row.querySelector(".remove").addEventListener("click", () => {
    row.remove();
    refreshDevices();
    markChanged();
  });
  return row;
}

function loadSettings(result) {
  if (!result.settings) throw new Error("The initial Fold6 profile has not been set up.");
  const settings = result.settings;
  revision = result.revision;
  for (const name of lists) field(name).value = settings[name].join("\n");
  for (const name of sshFields) field(name).value = settings.mac_ssh[name] ?? "";
  field("port").value = settings.mac_ssh.port;
  field("host_key_algorithms").value = settings.mac_ssh.host_key_algorithms.join("\n");
  devices.replaceChildren(...settings.devices.map(deviceRow));
  refreshDevices();
  form.hidden = false;
}

function payload() {
  const mac = Object.fromEntries(sshFields.map(name => [name, field(name).value]));
  mac.port = field("port").valueAsNumber;
  mac.host_key_algorithms = lines("host_key_algorithms");
  const settings = Object.fromEntries(lists.map(name => [name, lines(name)]));
  settings.mac_ssh = mac;
  settings.devices = [...devices.children].map(row => {
    const control = name => row.querySelector(`[name="${name}"]`);
    return {
      id: row.dataset.id || null,
      name: control("name").value.trim(),
      platform: control("platform").value,
      peer_id: control("peer_id").value,
      enabled: control("enabled").checked,
      rotate: row.dataset.rotate === "true",
    };
  });
  return {revision, ...settings};
}

document.querySelector("#add-device").addEventListener("click", () => {
  const row = deviceRow();
  devices.append(row);
  refreshDevices();
  markChanged();
  row.querySelector('[name="name"]').focus();
});
form.addEventListener("invalid", ({target}) => {
  const tab = target.closest("section.tab");
  if (tab && !tab.classList.contains("active")) {
    history.replaceState(null, "", `#${tab.dataset.tab}`);
    showTab(tab.dataset.tab, false);
  }
  const message = target.name === "port" ? "Enter a port from 1 to 65535."
    : requiredMessages[target.name] ?? "Check this field.";
  target.setCustomValidity(message);
}, true);
form.addEventListener("input", ({target}) => {
  target.setCustomValidity("");
  if (target.name === "enabled") countDevices();
  markChanged();
});
form.addEventListener("submit", async event => {
  event.preventDefault();
  if (save.disabled) return;
  const submission = payload();
  const workspace = form.querySelector(".workspace");
  workspace.inert = true;
  save.disabled = true;
  showNotice("");
  saveState.textContent = "Validating profiles...";
  try {
    loadSettings(await api("settings", submission));
    saveState.textContent = "Settings saved. Select Update in the sing-box app.";
  } catch (error) {
    saveState.textContent = error.message;
  } finally {
    workspace.inert = false;
    save.disabled = false;
  }
});

async function start() {
  try {
    const [result, wireguard] = await Promise.all([api("settings"), api("peers")]);
    peers = wireguard.peers;
    loadSettings(result);
    showNotice("");
    setStatus("Ready", `${peers.length} WireGuard peers · revision ${revision}`);
  } catch (error) {
    showNotice(error.message, true);
    setStatus("Unavailable", error.message);
  }
}

const tabs = [...document.querySelectorAll("section.tab")];

function showTab(name, scroll = true) {
  const tab = tabs.find(section => section.dataset.tab === name) ?? tabs[0];
  if (!tab) return;
  for (const section of tabs) section.classList.toggle("active", section === tab);
  for (const link of document.querySelectorAll(".navigation a")) {
    const current = link.getAttribute("href") === `#${tab.dataset.tab}`;
    link.classList.toggle("active", current);
    if (current) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  const title = document.querySelector("#title");
  if (title) title.textContent = tab.querySelector("h2").textContent;
  if (scroll) window.scrollTo(0, 0);
}

window.addEventListener("hashchange", () => showTab(location.hash.slice(1)));
showTab(location.hash.slice(1), false);

start();
