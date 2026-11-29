"use strict";

const presenceNames = {
  online_ping: "Online · risponde al ping", offline_ping: "Offline al ping · nessuna risposta",
  confirmed: "Presenza confermata", observed: "Osservato", unknown: "Sconosciuto", offline: "Importato · mai visto",
};
const connectivityNames = {online: "Online", offline: "Offline", unseen: "Mai visto"};
const capabilityNames = {
  dhcp: "Configurazione DHCP", reservations: "Prenotazioni DHCP", leases: "Lease e client",
  wifi_config: "Configurazione Wi-Fi", internet: "Collegamento Internet",
  fdb: "Tabella MAC", bridge_ports: "Porte bridge", interface_names: "Nomi interfacce",
  port_status: "Stato porte", port_speed: "Velocità porte", interface_macs: "MAC interfacce",
};
const serverDrivers = new Set(["homeassistant", "server"]);
const selectedClients = new Set();
const clientSort = {key: "name", direction: 1};
const categorySort = new Map();
const clientCollator = new Intl.Collator("it", {numeric: true, sensitivity: "base"});
let iconClient = "", iconOffset = null, iconRequest = 0, iconSearchTimer;
let selectedNode = "", focusedClient = "", editorDevice = "", editorStage = 0, editorBusy = false;
let firstRunOpened = false, polling = false;
let inspectorSignature = "";
const profileForm = $("profile-form");
const editor = $("profile-editor");
const compactGraph = matchMedia("(max-width: 610px)");
const deviceSectionNames = {ip: "IP Settings", dhcp: "DHCP", wifi: "Wi-Fi"};
const dateLabel = (value) => value ? new Date(value).toLocaleString("it-IT", {dateStyle: "short", timeStyle: "short"}) : "—";
const profileById = (id) => state.profiles.find((p) => p.id === id);
const isServer = (p) => p.role === "server";
const apparatusChoices = () => state.profiles.map((p) => [p.id, p.label]);
const roleLabel = (p) => [
  state.roles[p.role],
  p.network_config?.dhcp_enabled === true && "DHCP",
  p.local_runtime && "Host locale",
].filter(Boolean).join(" · ");
const runtimeLabel = () => ({windows: "Windows", ha: "Home Assistant", local: "Host locale"})[state.local.mode];
const activeJob = (p) => ["queued", "running"].includes(p?.job?.phase);
const visibleChecks = (p) => p.checks.filter((c) => Object.hasOwn(capabilityNames, c.capability));

function clientPresence(client) {
  if (client.ping && !client.ping.stale && client.ping.outcome !== "error")
    return `${client.ping.outcome}_ping`;
  return client.presence;
}

function pingDetail(probe) {
  const outcome = probe.outcome === "error" ? "Ping non eseguibile" : presenceNames[`${probe.outcome}_ping`];
  return `${outcome} · ${probe.address} · ${dateLabel(probe.time)}${probe.stale ? " · verifica precedente" : ""}`;
}

function nodePresence(node) {
  if (node.role === "local" || node.local_runtime) return ["Attivo", "online", "Host locale"];
  const probe = node.ping;
  if (probe && !probe.stale && probe.outcome === "online") return ["Online", "online", pingDetail(probe)];
  const latestRead = Math.max(0, ...node.checks
    .filter((check) => check.outcome === "ok" && !check.stale)
    .map((check) => Date.parse(check.last_valid)));
  if (Date.now() - latestRead <= 10 * 60 * 1000 &&
      (!probe || probe.stale || probe.outcome === "error" || latestRead > Date.parse(probe.time))) {
    return ["Online · lettura riuscita", "online", `Online · lettura riuscita · ${dateLabel(latestRead)}`];
  }
  if (probe && !probe.stale) {
    return probe.outcome === "offline" ? ["Non risponde al ping", "offline", pingDetail(probe)] :
      ["Ping non disponibile", "unknown", pingDetail(probe)];
  }
  return ["Da verificare", "unknown", probe ? pingDetail(probe) : "Ping in attesa di verifica"];
}

function profileStatus(p) {
  if (isServer(p)) return p.local_runtime ? "Host locale" : state.vendors[p.vendor];
  if (p.job?.phase === "queued") return "In coda";
  if (activeJob(p)) return `Raccolta ${p.job.done}/${p.job.total}`;
  if (state.status[p.host]?.unreachable || (!state.status[p.host] && p.job?.phase === "error")) return "Lettura non riuscita";
  if (p.checks.some((c) => c.outcome === "error")) return "Raccolta parziale";
  if (p.checks.some((c) => c.last_valid && c.stale)) return "Dati obsoleti";
  return p.checks.length ? "Letto" : "Da raccogliere";
}

function tag(label, kind = "") {
  const item = el("span", label);
  item.className = `tag ${kind}`;
  return item;
}

function apparatusIcon(name) {
  const icon = el("span");
  icon.className = "apparatus-icon";
  const source = new URL(`mdi/${name}.svg?v=1`, document.baseURI);
  icon.style.setProperty("--mdi-icon", `url("${source.href}")`);
  icon.setAttribute("aria-hidden", "true");
  return icon;
}

function apparatusButton(label, icon, run) {
  const action = button(label, run);
  action.className = "apparatus-action";
  action.prepend(apparatusIcon(icon));
  return action;
}

function administrationLink(p) {
  const link = el("a", "Apri amministrazione");
  link.className = "apparatus-action admin-link";
  const currentHomeAssistant = p.vendor === "homeassistant" && p.local_runtime && state.local.mode === "ha";
  link.href = currentHomeAssistant && !p.admin_url_override
    ? new URL("/", window.location.href).href
    : p.admin_url;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  link.prepend(apparatusIcon("open-in-new"));
  link.title = link.href;
  return link;
}

function apparatusSignals(p) {
  const signals = el("span");
  signals.className = "apparatus-signals";

  function signal(icon, status, title, names = "") {
    const item = el("span");
    item.className = `apparatus-signal ${status}`;
    item.title = names ? `${title} · ${names}` : title;
    item.append(apparatusIcon(icon));
    if (names) item.append(el("span", names));
    signals.append(item);
  }

  if (p.role === "gateway") {
    const connected = p.internet_connected;
    if (connected === true) signal("web", "active", "Internet connesso");
    else if (connected === false) signal("web", "inactive", "Internet disconnesso");
    else signal("web", "unknown", "Stato Internet non disponibile");
  }
  const networks = p.wifi_networks || [];
  if (p.wifi || networks.length) {
    const fresh = networks.filter((network) => !network.stale);
    const enabled = fresh.some((network) => network.enabled === true || network.origin === "observed");
    const disabled = fresh.length && fresh.length === networks.length &&
      fresh.every((network) => network.enabled === false);
    const names = [...new Set(networks.map((network) => network.ssid).filter(Boolean))].join(", ");
    if (enabled) signal("wifi", "active", "Wi-Fi attivo", names);
    else if (disabled) signal("wifi-off", "inactive", "Wi-Fi disattivato", names);
    else signal("wifi", "unknown", "Stato Wi-Fi non disponibile", names);
  }
  return signals;
}

function selectNode(id) {
  selectedNode = id;
  focusedClient = "";
  $("filter-apparatus").value = id;
  drawGraph();
  drawClients();
  drawInspector();
}

function graphPositions(nodes, compact, nodeWidth, nodeHeight) {
  const ids = new Set(nodes.map((n) => n.id));
  const children = new Map();
  for (const node of nodes) {
    const parent = ids.has(node.parent) ? node.parent : "";
    if (!children.has(parent)) children.set(parent, []);
    children.get(parent).push(node);
  }
  let row = 0;
  const points = new Map();
  function place(node, depth) {
    const slots = (children.get(node.id) || []).map((child) => place(child, depth + 1));
    const y = slots.length ? (slots[0] + slots.at(-1)) / 2 : row++;
    points.set(node.id, compact ?
      {x: 16 + y * (nodeWidth + 14), y: 20 + depth * (nodeHeight + 32)} :
      {x: 24 + depth * (nodeWidth + 42), y: 26 + y * (nodeHeight + 20)});
    return y;
  }
  for (const node of children.get("") || []) place(node, 0);
  return points;
}

function drawGraph() {
  const box = $("map");
  const focused = document.activeElement?.dataset.node;
  const nodes = [...state.profiles].sort((a, b) => Number(b.role === "gateway") - Number(a.role === "gateway"));
  if (!state.local.profile_id) {
    nodes.push({...state.local, label: "Host locale", role: "local", host: state.local.address});
  }
  const compact = compactGraph.matches;
  const nodeWidth = compact ? 174 : 210;
  const nodeHeight = 164;
  const points = graphPositions(nodes, compact, nodeWidth, nodeHeight);
  const width = Math.max(...[...points.values()].map((p) => p.x + nodeWidth + 16));
  const height = Math.max(224, ...[...points.values()].map((p) => p.y + nodeHeight + 16));
  const stage = el("div");
  stage.className = compact ? "graph-stage compact" : "graph-stage";
  stage.style.width = width + "px";
  stage.style.height = height + "px";
  const canvas = el("canvas");
  const ratio = Math.min(devicePixelRatio || 1, 2);
  canvas.width = width * ratio;
  canvas.height = height * ratio;
  canvas.style.width = width + "px";
  canvas.style.height = height + "px";
  canvas.setAttribute("aria-hidden", "true");
  stage.append(canvas);
  const ctx = canvas.getContext("2d");
  ctx.scale(ratio, ratio);
  const client = state.devices.find((d) => d.key === focusedClient);
  for (const node of nodes) {
    const {x, y} = points.get(node.id);
    const upstream = points.get(node.parent);
    if (upstream) {
      const wifi = node.medium === "wifi";
      ctx.strokeStyle = wifi ? "#8b52c1" : "#237c80";
      ctx.lineWidth = 2.4;
      ctx.setLineDash(wifi ? [5, 5] : []);
      ctx.beginPath();
      if (compact) {
        const startX = upstream.x + nodeWidth / 2, endX = x + nodeWidth / 2;
        const from = upstream.y + nodeHeight;
        ctx.moveTo(startX, from);
        ctx.bezierCurveTo(startX, from + 19, endX, y - 19, endX, y);
      } else {
        const from = upstream.x + nodeWidth, startY = upstream.y + nodeHeight / 2, endY = y + nodeHeight / 2;
        ctx.moveTo(from, startY);
        ctx.bezierCurveTo(from + 24, startY, x - 24, endY, x, endY);
      }
      ctx.stroke();
    }
    const card = button("", () => selectNode(selectedNode === node.id ? "" : node.id));
    card.className = `graph-node ${node.role}${client?.attachment === node.id ? " related" : ""}`;
    card.dataset.node = node.id;
    card.style.left = x + "px";
    card.style.top = y + "px";
    card.style.width = nodeWidth + "px";
    card.style.height = nodeHeight + "px";
    card.setAttribute("aria-pressed", String(selectedNode === node.id));
    const title = el("strong", node.label);
    title.title = node.label;
    title.className = "graph-node-title";
    const role = el("span", node.role === "local" ? runtimeLabel() : roleLabel(node));
    role.className = "graph-role";
    const address = el("span", node.host || "");
    address.className = "graph-address";
    const subtitle = el("small");
    subtitle.className = "graph-subtitle";
    const [presence, outcome, presenceDetail] = nodePresence(node);
    const indicator = el("span", presence);
    indicator.className = `node-presence ${outcome}`;
    indicator.title = presenceDetail || presence;
    subtitle.append(indicator);
    const reading = node.role === "local" || isServer(node) ? "" : profileStatus(node);
    if (reading && reading !== "Letto") {
      const details = el("span", reading);
      details.title = reading;
      subtitle.append(details);
    }
    if (node.parent) {
      const link = el("span", upstreamLinkLabel(node));
      link.title = link.textContent;
      subtitle.append(link);
    }
    if (node.client_counts) {
      const {categorized, uncategorized} = node.client_counts;
      subtitle.append(el("span", `${categorized} con categoria · ${uncategorized} senza`));
    }
    const signals = apparatusSignals(node);
    card.append(title, role);
    if (signals.childElementCount) card.append(signals);
    if (node.host) card.append(address);
    card.append(subtitle);
    stage.append(card);
  }
  box.replaceChildren(stage);
  if (focused) [...stage.querySelectorAll("button")].find((b) => b.dataset.node === focused)?.focus({preventScroll: true});
}

function upstreamLinkLabel(node) {
  if (node.medium === "wifi") return "Wi-Fi";
  const ports = node.link_ports || node;
  if (ports.parent_port && ports.child_port) return `${ports.parent_port} ↔ ${ports.child_port}`;
  if (ports.parent_port) return `${ports.parent_port} a monte`;
  if (ports.child_port) return `${ports.child_port} locale`;
  return "Cablato";
}

function drawInspector() {
  const panel = $("inspector");
  const p = profileById(selectedNode);
  if (!p) inspectorSignature = "";
  if (selectedNode === "local") {
    panel.replaceChildren(el("h2", "Host locale"), tag(runtimeLabel(), "blue"), el("p", state.local.label));
    if (state.local.address) panel.append(el("p", state.local.address));
    panel.append(el("p", state.local.parent ? `A monte · ${profileById(state.local.parent)?.label} · ${upstreamLinkLabel(state.local)}` : "Collegamento da definire"),
                 button("Modifica collegamento", editHost));
    return;
  }
  if (!p) {
    const gateway = state.profiles.find((entry) => entry.role === "gateway");
    panel.replaceChildren(el("h2", "Rete"));
    const stats = el("dl");
    stats.className = "network-stats";
    for (const [value, label] of [[state.profiles.length, "Apparati"], [state.devices.length, "Client"],
        [state.devices.filter((d) => d.permanent).length, "Permanenti"]]) {
      const pair = el("div");
      pair.append(el("dt", label), el("dd", value));
      stats.append(pair);
    }
    panel.append(stats, el("p", gateway ? `Gateway · ${gateway.label}` : "Gateway da configurare"));
    const servers = state.dhcp_servers.map(profileById).filter(Boolean);
    if (servers.some((entry) => entry.role !== "gateway")) {
      panel.append(tag(`DHCP attivo su ${servers.map((entry) => entry.label).join(", ")}`,
        servers.length > 1 ? "warn" : "blue"));
    }
    return;
  }
  const status = profileStatus(p);
  const hasError = Boolean(state.status[p.host]?.error);
  const upstream = profileById(p.parent)?.label;
  const presenceDetail = nodePresence(p)[2];
  const signature = JSON.stringify([p, status, hasError, upstream, presenceDetail]);
  if (signature === inspectorSignature) return;
  inspectorSignature = signature;
  if (isServer(p)) {
    const actions = el("div");
    actions.className = "actions device-actions";
    actions.append(administrationLink(p), apparatusButton("Modifica profilo", "cog", () => openProfile(p)));
    if (p.local_runtime) actions.append(button("Modifica collegamento", editHost));
    panel.replaceChildren(el("h2", p.label), tag(status, "blue"), el("p", roleLabel(p)),
      el("p", p.host),
      el("p", upstream ? `A monte · ${upstream} · ${upstreamLinkLabel(p)}` : "Collegamento da definire"),
      el("p", presenceDetail), actions);
    return;
  }
  const previous = panel.querySelector(".device-sections");
  const sameDevice = previous?.dataset.device === p.id;
  const opened = sameDevice ? Array.from(previous.querySelectorAll("details[open]"), (item) => item.dataset.section) : ["ip"];
  const focus = sameDevice && previous.contains(document.activeElement) ? document.activeElement.dataset.sectionFocus : "";
  const scrollTop = sameDevice ? previous.scrollTop : 0;
  const previousWifi = sameDevice ? previous.querySelector('details[data-section="wifi"]') : null;
  const wifiSignature = JSON.stringify([p.host, p.wifi_networks, p.edit_sections, p.pending_ip]);
  panel.replaceChildren(el("h2", p.label), tag(status, hasError ? "warn" : "blue"), el("p", roleLabel(p)));
  if (p.role !== "gateway") panel.append(el("p", upstream ? `A monte · ${upstream} · ${upstreamLinkLabel(p)}` : "Collegamento da definire"));
  panel.append(el("p", presenceDetail));
  if (p.pending_ip) panel.append(tag(`IP ${p.pending_ip} in attesa di verifica`, "warn"));
  const actions = el("div");
  actions.className = "actions device-actions";
  const read = apparatusButton("Leggi configurazione", "refresh", () => queueRead(p));
  read.classList.add("primary");
  const reboot = apparatusButton("Riavvia", "restart", () => topologyDialog(
    `Riavvia ${p.label}`,
    [el("p", `Il riavvio di ${p.host} interromperà temporaneamente la connessione.`)],
    () => api("device-reboot", {id: p.id, host: p.host, confirm: true}),
    "Conferma riavvio",
  ));
  reboot.disabled = !p.can_reboot;
  if (reboot.disabled) reboot.title = "Riavvio non supportato dal driver";
  actions.append(read, reboot, apparatusButton("Modifica profilo", "cog", () => openProfile(p)),
    administrationLink(p));

  const sections = el("div");
  sections.className = "device-sections";
  sections.dataset.device = p.id;
  const config = p.network_config;
  const address = (value) => value === "0.0.0.0" ? "" : value;
  const dns = [...new Set(config.dns.map(address).filter(Boolean))].join(", ");
  const dhcpCheck = p.checks.find((c) => c.capability === "dhcp");
  const ip = settingsRows([
    ["IP", config.ip], ["Subnet", config.subnet], ["Gateway", address(config.gateway)], ["DNS", dns],
  ]);
  const dhcp = settingsRows([
    ["Stato", dhcpControl(p)],
    ["Inizio pool", address(config.pool_start)], ["Fine pool", address(config.pool_end)],
  ]);
  const previousRead = dhcpCheck?.stale && dhcpCheck.last_valid;
  for (const [key, content] of [
    ["ip", ip], ["dhcp", dhcp], ["wifi"],
  ]) {
    if (key === "wifi" && previousWifi?.dataset.reading === wifiSignature) {
      sections.append(previousWifi);
      continue;
    }
    const details = el("details"), summary = el("summary", deviceSectionNames[key]);
    if (key === "wifi") details.dataset.reading = wifiSignature;
    details.dataset.section = key;
    summary.dataset.sectionFocus = key;
    details.open = opened.includes(key);
    details.append(summary, content || wifiSettings(p, details));
    const editBar = el("div");
    editBar.className = "device-section-actions";
    const edit = button("Modifica", () => openDeviceSettings(p, key));
    edit.setAttribute("aria-label", `Modifica ${deviceSectionNames[key]}`);
    edit.disabled = Boolean(p.pending_ip) || !p.edit_sections?.includes(key) ||
      (key === "wifi" && !p.wifi_networks.some((n) => n.origin === "configured")) ||
      (key === "ip" && !config.subnet) || (key === "dhcp" && config.dhcp_enabled == null);
    if (edit.disabled) edit.title = p.pending_ip ? "Cambio IP in attesa di verifica" :
      "Configurazione da leggere o modifica non supportata dal driver";
    editBar.append(edit);
    details.append(editBar);
    if (key !== "wifi" && previousRead) {
      const source = el("small", "Ultima lettura valida");
      source.className = "device-section-note";
      details.append(source);
    }
    sections.append(details);
  }
  panel.append(actions, sections);
  sections.scrollTop = scrollTop;
  if (focus) sections.querySelector(`[data-section-focus="${focus}"]`)?.focus({preventScroll: true});
}

function settingStatus(value, on, off) {
  return typeof value === "boolean" ? tag(value ? on : off, value ? "green" : "neutral") : "";
}

function bandLabel(radio) {
  return {radio_2g: "2,4 GHz", radio_5g: "5 GHz"}[radio?.toLowerCase()] || radio;
}

function dhcpControl(p) {
  const enabled = p.network_config.dhcp_enabled;
  if (typeof enabled !== "boolean") return "";
  const label = el("label", enabled ? "Attivo" : "Disattivato");
  label.className = "profile-check dhcp-control";
  const toggle = el("input");
  toggle.type = "checkbox";
  toggle.checked = enabled;
  toggle.setAttribute("aria-label", "DHCP attivo");
  toggle.disabled = Boolean(p.pending_ip) || !p.edit_sections.includes("dhcp");
  toggle.onchange = () => {
    toggle.checked = enabled;
    openDeviceSettings(p, "dhcp", !enabled);
  };
  label.prepend(toggle);
  return label;
}

function openDeviceSettings(p, section, dhcpEnabled = p.network_config.dhcp_enabled) {
  const dialog = $("device-settings-editor");
  const form = $("device-settings-form");
  text($("device-settings-title"), `Modifica ${deviceSectionNames[section]}`);
  text($("device-settings-target"), `${p.label} · ${p.host}`);
  const grid = el("div");
  grid.className = "grid";
  const feedback = el("p");
  feedback.className = "error";
  feedback.setAttribute("role", "alert");
  feedback.hidden = true;
  const config = p.network_config;
  function field(name, label, value, type = "text", required = false) {
    const row = el("label", label);
    const input = el("input");
    input.name = name;
    input.type = type;
    input.required = required;
    if (type === "checkbox") {
      input.checked = Boolean(value);
      row.className = "profile-check";
      row.prepend(input);
    } else {
      input.autocomplete = type === "password" ? "new-password" : "off";
      input.value = value ?? "";
      row.append(input);
    }
    grid.append(row);
  }
  let radio;
  if (section === "ip") {
    field("ip", "IPv4 LAN", config.ip, "text", true);
    field("subnet", "Subnet mask", config.subnet, "text", true);
    field("dns", "DNS IPv4 (vuoto = gateway)", config.dns[0]);
  } else if (section === "dhcp") {
    field("enabled", "DHCP attivo", dhcpEnabled, "checkbox");
    field("start_ip", "Inizio pool", config.pool_start);
    field("end_ip", "Fine pool", config.pool_end);
  } else {
    const configured = p.wifi_networks.filter((network) => network.origin === "configured");
    const label = el("label", "Banda");
    radio = el("select");
    options(radio, configured.map((network) => [network.radio, bandLabel(network.radio) || network.ssid]));
    label.append(radio);
    function wifiFields() {
      const network = configured.find((entry) => entry.radio === radio.value);
      grid.replaceChildren(label);
      if (network.enabled != null) field("enabled", "Wi-Fi attivo", network.enabled, "checkbox");
      if (network.ssid) field("ssid", "SSID", network.ssid, "text", true);
      if (network.channel) field("channel", "Canale (numero o auto)", network.channel, "text", true);
      field("password", "Nuova password (facoltativa)", "", "password");
    }
    radio.onchange = wifiFields;
    wifiFields();
  }
  const submit = el("button", "Anteprima modifiche");
  submit.className = "primary";
  form.replaceChildren(grid, feedback, submit);
  form.onsubmit = (event) => {
    event.preventDefault();
    task(async () => {
      feedback.hidden = true;
      const values = fields(form);
      const enabled = form.elements.namedItem("enabled");
      if (enabled) values.enabled = enabled.checked;
      try {
        await preview("device-settings", {id: p.id, host: p.host, section, radio: radio?.value, values});
        dialog.close();
        form.reset();
      } catch (error) {
        text(feedback, error.message);
        feedback.hidden = false;
      }
    });
  };
  dialog.showModal();
}

$("device-settings-close").onclick = () => $("device-settings-editor").close();
$("device-settings-editor").addEventListener("close", () => $("device-settings-form").reset());

function settingsRows(fields) {
  const rows = el("dl");
  rows.className = "device-settings";
  for (const [label, value] of fields) {
    const entry = el("dd");
    entry.append(value || "Non disponibile");
    rows.append(el("dt", label), entry);
  }
  return rows;
}

function wifiSettings(p, details) {
  const networks = el("div");
  networks.className = "device-networks";
  for (const network of p.wifi_networks.length ? p.wifi_networks : [{}]) {
    const group = el("div");
    group.className = "device-network";
    const band = bandLabel(network.radio);
    if (band) group.append(el("h3", band));
    let ssid = network.ssid;
    if (ssid && network.origin === "observed") ssid += " · osservato sui client";
    group.append(settingsRows([
      ["Stato", settingStatus(network.enabled, "Attivo", "Disattivato")], ["SSID", ssid],
      ["Password", network.has_key ? wifiPassword(p, network, band, details) : ""],
      ["Canale", network.channel === "auto" ? "Automatico" : network.channel],
    ]));
    if (network.stale) {
      const source = el("small", network.origin === "observed" ? "Osservazione precedente" : "Ultima lettura valida");
      source.className = "device-section-note";
      group.append(source);
    }
    networks.append(group);
  }
  return networks;
}

function wifiPassword(p, network, band, details) {
  const key = el("span");
  key.className = "wifi-key";
  const password = el("span");
  const feedback = el("small");
  feedback.setAttribute("role", "status");
  feedback.hidden = true;
  let shown = false;
  const toggle = button("", async () => {
    if (shown) return show("");
    toggle.disabled = true;
    text(toggle, "Lettura…");
    toggle.setAttribute("aria-label", `Lettura password Wi-Fi ${band || network.ssid}`);
    feedback.hidden = false;
    text(feedback, "Lettura della password dal dispositivo…");
    try {
      const result = await api("wifi-key", {id: p.id, host: p.host, radio: network.radio, ssid: network.ssid});
      if (details.isConnected && details.open) show(result.password);
      feedback.hidden = true;
    } catch (error) {
      text(feedback, error.message);
      throw error;
    } finally {
      toggle.disabled = false;
      if (!shown) show("");
    }
  });
  function show(value) {
    shown = Boolean(value);
    text(password, value || "••••••••");
    text(toggle, shown ? "Nascondi" : "Mostra");
    toggle.setAttribute("aria-label", `${toggle.textContent} password Wi-Fi ${band || network.ssid}`);
  }
  show("");
  details.addEventListener("toggle", () => { if (!details.open) show(""); });
  key.append(password, toggle, feedback);
  return key;
}

function readingDetails(p) {
  const details = el("details");
  const checks = visibleChecks(p);
  const count = checks.filter((c) => c.outcome === "error" || (c.last_valid && c.stale)).length;
  details.append(el("summary", count ? `Letture · ${count} da verificare` : "Letture e capacità"));
  const list = el("ul");
  for (const c of checks) {
    const label = c.outcome === "ok" ? c.stale ? "Obsoleta" : "Riuscita" : c.outcome === "error" ? "Fallita" : "Indisponibile";
    const item = el("li");
    item.append(el("b", `${capabilityNames[c.capability]} · ${label}`),
      el("small", `${c.source} · ${dateLabel(c.observed_at)}${c.stale && c.last_valid ? ` · ultima valida ${dateLabel(c.last_valid)}` : ""}`));
    if (c.detail) item.append(el("small", c.detail));
    list.append(item);
  }
  details.append(checks.length ? list : el("p", "In attesa della prima raccolta."));
  return details;
}

function replaceScrollableTable(box, content) {
  const left = box.querySelector(".scroll")?.scrollLeft;
  box.replaceChildren(content);
  if (left) content.scrollLeft = left;
}

function drawProfiles() {
  const list = $("profile-list");
  const expanded = new Set([...list.querySelectorAll("details[open]")].map((item) => item.dataset.apparatus));
  $("desktop-import").hidden = !state.desktop;
  replaceScrollableTable(list, state.profiles.length ? table(
    ["Apparato", "Ruolo e driver", "Collegamento", "Raccolta", "Azioni"],
    state.profiles.map((p) => {
      const name = el("div");
      name.append(el("strong", p.label), el("small", p.host));
      const role = el("div");
      role.append(el("strong", roleLabel(p)), el("small", state.vendors[p.vendor]));
      if (p.wifi_networks.length) role.append(el("small", [...new Set(p.wifi_networks.map((n) => n.ssid))].join(", ")));
      const status = el("div");
      status.append(tag(profileStatus(p), state.status[p.host]?.error ? "warn" : "blue"));
      if (!isServer(p)) {
        const readings = readingDetails(p);
        readings.dataset.apparatus = p.id;
        readings.open = expanded.has(p.id);
        status.append(readings);
      }
      const actions = el("div");
      actions.className = "actions";
      actions.append(button("Modifica", () => openProfile(p)));
      if (!isServer(p)) actions.append(button("Riprova lettura", () => queueRead(p)));
      if (!p.local_runtime) actions.append(button("Rimuovi", () => removeProfile(p)));
      return [name, role, p.role === "gateway" ? "Nodo a monte" : p.parent ?
        `${profileById(p.parent)?.label} · ${p.medium === "wifi" ? "Wi-Fi" : "Cablato"}` : "Da definire", status, actions];
    }),
  ) : empty("Aggiungi il primo apparato per iniziare la raccolta."));
  drawCategoryClients();
}

function renderInventory() {
  if (selectedNode === "local" && state.local.profile_id) selectedNode = state.local.profile_id;
  if (!profileById(selectedNode) && !["local", "unassigned"].includes(selectedNode)) selectedNode = "";
  $("runtime").replaceChildren(el("span", "●"), el("span", runtimeLabel()));
  const localChoice = state.local.profile_id ? [] : [["local", "Host locale"]];
  options($("filter-apparatus"), [...apparatusChoices(), ...localChoice, ["unassigned", "Senza apparato"]], "Tutti gli apparati");
  $("filter-apparatus").value = selectedNode;
  options($("filter-presence"), Object.entries(presenceNames), "Tutti gli stati");
  const categories = Object.entries(state.categories).map(([value, label]) => [value || "unclassified", label]);
  options($("filter-category"), categories, "Tutte le categorie");
  options($("bulk-category"), categories, "Mantieni categoria");
  drawGraph();
  drawInspector();
  drawClients();
  drawProfiles();
  renderHistory();
  if (editor.open && editorStage === 3) renderCollectionProgress();
  if (!firstRunOpened && !state.profiles.length) {
    firstRunOpened = true;
    openProfile();
  }
}

async function queueRead(p) {
  await requestDeviceRead(p);
  await update(true);
}

function requestDeviceRead(p) {
  return api("device-refresh", {host: p.host});
}

function renderHistory() {
  const box = $("history");
  box.replaceChildren(state.history.length ? table(["Apparato", "Versione", "Acquisito", ""], state.history.map((h) => [
    state.history_devices[h.device], `v${h.version}`, dateLabel(h.created_at),
    button("Scarica JSON", async () => download(`snapshot-${h.device}-v${h.version}`, await api("snapshot-export", {id: h.device, version: h.version}))),
  ])) : empty("Gli snapshot compaiono dopo la prima lettura della configurazione."));
}

function drawClients() {
  const query = $("search").value.toLowerCase().trim();
  const presence = $("filter-presence").value, category = $("filter-category").value;
  const rows = state.devices.filter((d) =>
    (!selectedNode || (selectedNode === "unassigned" ? !d.attachment : d.attachment === selectedNode)) &&
    (!presence || clientPresence(d) === presence) && (!category || (d.category || "unclassified") === category) &&
    [d.label, d.name, d.ha_wifi?.ssid, ...d.observations.flatMap((o) => [o.name, o.ssid]), d.mac, d.mac.replaceAll(":", ""),
      d.mac.replaceAll(":", "-"), ...d.ips].join(" ").toLowerCase().includes(query));
  text($("client-count"), `${rows.length} di ${state.devices.length}`);
  const sync = state.ha_sync;
  text($("ha-status"), !sync ? "" : sync.outcome === "ok" ? `HA · ${dateLabel(sync.time)}` :
    sync.outcome === "partial" ? "HA · Registro parziale" : "HA · Sincronizzazione fallita");
  const box = $("clients-table");
  const focusedSort = box.querySelector(":focus")?.dataset.sort;
  replaceScrollableTable(box, rows.length ? clientTable(rows, true, clientSort, drawClients) :
    empty("Nessun client per questi filtri."));
  if (focusedSort) box.querySelector(`[data-sort="${focusedSort}"]`)?.focus({preventScroll: true});
  updateSelection();
}

function connectionLabel(connection) {
  if (connection?.medium === "wifi") return ["Wi-Fi", connection.ssid].filter(Boolean).join(" · ");
  if (connection?.medium === "wired") return ["Cablato", connection.port].filter(Boolean).join(" · ");
  return "Tipo di collegamento sconosciuto";
}

function clientNetworkLabel(d) {
  if (!d.connection) return d.ha_wifi?.ssid || "";
  return `${profileById(d.attachment)?.label || ""} ${connectionLabel(d.connection)}`;
}

function clientHaLabel(d) {
  return state.ha.find((h) => h.id === d.ha_id)?.name ||
    (d.ha_id ? "Associazione conservata" : d.ha_source === "user" ? "Escluso manualmente" :
      d.ha_candidates.length > 1 ? "Da verificare" : "");
}

function clientIcon(d) {
  const icon = el("img");
  icon.className = "mdi-icon";
  icon.alt = "";
  icon.width = 24;
  icon.height = 24;
  icon.src = `mdi/${encodeURIComponent(d.effective_icon.slice(4))}.svg?v=1`;
  return icon;
}

function clientIconButton(d) {
  const choose = button("", () => openIconPicker(d));
  choose.className = "client-icon-button";
  choose.dataset.connectivity = d.connectivity;
  choose.setAttribute("aria-label", `Scegli icona per ${d.label}`);
  choose.setAttribute("aria-description", connectivityNames[d.connectivity]);
  choose.title = `${connectivityNames[d.connectivity]} · ${d.effective_icon}`;
  choose.append(clientIcon(d));
  return choose;
}

function clientTable(clients, selectable, sorting, redraw) {
  const columns = [
    {key: "name", label: "Tag", value: (d) => d.label},
    {key: "category", label: "Categoria", value: (d) => state.categories[d.category]},
    {key: "ips", label: "IPv4 / IPv6", value: (d) => [...d.ips].sort(clientCollator.compare).join(", ")},
    {key: "mac", label: "MAC", value: (d) => d.mac},
    {key: "network", label: "Switch port / SSID", value: clientNetworkLabel},
    {key: "ha", label: "HomeAssistant", value: clientHaLabel},
  ];
  const column = columns.find((c) => c.key === sorting.key);
  const rows = [...clients].sort((a, b) => sorting.direction * clientCollator.compare(column.value(a), column.value(b)) ||
    clientCollator.compare(a.label, b.label) || a.key.localeCompare(b.key));
  const checkAll = el("input");
  checkAll.type = "checkbox";
  checkAll.setAttribute("aria-label", "Seleziona tutti i client visibili");
  checkAll.checked = rows.length > 0 && rows.every((d) => selectedClients.has(d.key));
  checkAll.indeterminate = !checkAll.checked && rows.some((d) => selectedClients.has(d.key));
  checkAll.onchange = () => {
    for (const d of rows) checkAll.checked ? selectedClients.add(d.key) : selectedClients.delete(d.key);
    redraw();
    $("clients-table").querySelector("thead input")?.focus({preventScroll: true});
  };
  const grid = table([...(selectable ? [""] : []), ...columns.map((c) => c.label)], rows.map((d) => {
    const check = el("input");
    check.type = "checkbox";
    check.checked = selectedClients.has(d.key);
    check.setAttribute("aria-label", `Seleziona ${d.label}`);
    check.onchange = () => {
      check.checked ? selectedClients.add(d.key) : selectedClients.delete(d.key);
      checkAll.checked = rows.every((item) => selectedClients.has(item.key));
      checkAll.indeterminate = !checkAll.checked && rows.some((item) => selectedClients.has(item.key));
      updateSelection();
    };
    const name = el("div");
    name.className = "client-identity";
    const textBlock = el("div");
    const select = button(d.label, () => inspectClient(d));
    select.className = "client-name";
    textBlock.append(select);
    if (d.dhcp_reserved) textBlock.append(el("small", "IP riservato DHCP"));
    else if (d.permanent) textBlock.append(el("small", "Permanente"));
    name.append(clientIconButton(d), textBlock);
    const network = el("div");
    if (d.connection) {
      network.append(el("span", profileById(d.attachment)?.label || "—"),
        el("small", connectionLabel(d.connection)));
    } else {
      const assign = button("Assegna apparato", () => inspectClient(d, "client-parent"));
      assign.className = "client-name";
      assign.setAttribute("aria-label", `Assegna apparato a ${d.label}`);
      network.append(assign);
      if (d.ha_wifi) network.append(el("small", `Wi-Fi · ${d.ha_wifi.ssid || d.ha_wifi.bssid}`));
    }
    let homeAssistant = clientHaLabel(d) || "—";
    if (!d.ha_id && d.mac && state.ha.length && d.ha_source !== "user") {
      homeAssistant = button("Associa", () => inspectClient(d, "client-ha-device"));
      homeAssistant.className = "client-name";
      homeAssistant.setAttribute("aria-label", `Associa ${d.label} a Home Assistant`);
    }
    return [...(selectable ? [check] : []), name, state.categories[d.category],
      [...d.ips].sort(clientCollator.compare).join(", ") || "—", d.mac || "—", network, homeAssistant];
  }));
  grid.classList.add("client-table");
  if (selectable) grid.querySelector("th").append(checkAll);
  sortHeaders(grid, columns, sorting, redraw, Number(selectable));
  grid.querySelectorAll("tbody tr").forEach((row, index) => {
    row.dataset.client = rows[index].key;
    row.classList.toggle("dhcp-reserved", rows[index].dhcp_reserved);
  });
  return grid;
}

function drawCategoryClients() {
  const box = $("category-client-lists");
  const focused = box.querySelector(":focus");
  const focusedCategory = focused?.closest("details")?.dataset.category;
  const focusedSort = focused?.dataset.sort;
  const existing = new Map([...box.querySelectorAll("details[data-category]")].map((item) => [
    item.dataset.category, {open: item.open, scrollLeft: item.querySelector(".scroll").scrollLeft},
  ]));
  const groups = [];
  for (const [category, label] of Object.entries(state.categories)) {
    const clients = state.devices.filter((d) => d.category === category);
    if (!clients.length) continue;
    if (!categorySort.has(category)) categorySort.set(category, {key: "name", direction: 1});
    const group = el("details");
    group.className = "panel category-client-group";
    group.dataset.category = category;
    group.open = !existing.size || existing.get(category)?.open === true;
    const summary = el("summary");
    const categoryIcon = clientIcon({effective_icon: state.category_icons[category]});
    summary.append(categoryIcon, el("span", `${label} · ${clients.length}`));
    group.append(summary, clientTable(clients, false, categorySort.get(category), drawCategoryClients));
    groups.push(group);
  }
  box.replaceChildren(...(groups.length ? groups : [empty("Nessun client disponibile.")]));
  for (const group of groups) {
    const left = existing.get(group.dataset.category)?.scrollLeft;
    if (left) group.querySelector(".scroll").scrollLeft = left;
  }
  if (focusedSort) [...box.querySelectorAll("details")].find((item) => item.dataset.category === focusedCategory)
    ?.querySelector(`[data-sort="${focusedSort}"]`)?.focus({preventScroll: true});
}

function updateSelection() {
  const count = selectedClients.size;
  $("selection-tools").hidden = !count;
  text($("selected-count"), `${count} selezionati`);
}

function inspectClient(d, field) {
  focusedClient = d.key;
  drawGraph();
  openClient(d);
  if (field) $(field)?.focus();
}

function openClient(d) {
  text($("client-editor-title"), d.label);
  const box = $("client-detail");
  const assignment = {ha: " · Home Assistant", manual: " · Assegnato manualmente"};
  const locality = d.connection ? `Collegato a ${profileById(d.attachment)?.label} · ${connectionLabel(d.connection)}${assignment[d.connection_source] || ""}` : "Apparato padre da individuare";
  box.replaceChildren(el("p", `${d.mac ? d.mac + " · " : ""}${connectivityNames[d.connectivity]}${d.source === "ha" ? " · Importato da Home Assistant" : ""}`),
    el("p", locality));
  if (d.label !== d.name) box.append(el("p", `Nome rilevato · ${d.name}`));
  if (d.ha_wifi) {
    box.append(el("p", ["Wi-Fi rilevato da Home Assistant", d.ha_wifi.ssid, d.ha_wifi.bssid].filter(Boolean).join(" · ")));
  }
  if (d.ping) box.append(el("p", pingDetail(d.ping)));
  if (d.dhcp_reserved) box.append(tag("IP riservato DHCP", "green"));
  if (d.mac) {
    const tagEditor = el("div");
    tagEditor.className = "client-metadata";
    const label = el("label", "Tag per questo MAC");
    const input = el("input");
    input.maxLength = 80;
    input.placeholder = "Vuoto per usare il nome automatico";
    input.value = d.custom_label || "";
    label.append(input);
    tagEditor.append(label, button("Salva tag", async () => {
      await api("client-label", {key: d.key, label: input.value});
      await update(true);
      openClient(state.devices.find((item) => item.key === d.key));
    }));
    box.append(tagEditor);
  }
  const metadata = el("div");
  metadata.className = "client-metadata";
  const category = el("select");
  category.id = "client-category";
  options(category, Object.entries(state.categories));
  category.value = d.category;
  const categoryLabel = el("label", "Categoria");
  categoryLabel.append(category);
  const saveCategory = button("Salva categoria", async () => {
    await api("clients", {keys: [d.key], category: category.value});
    await update(true);
    openClient(state.devices.find((item) => item.key === d.key));
  });
  metadata.append(clientIconButton(d), categoryLabel, saveCategory);
  box.append(metadata);
  const parent = el("select");
  parent.id = "client-parent";
  options(parent, apparatusChoices(), "Automatico");
  parent.value = d.manual_parent || "";
  const parentLabel = el("label", "Apparato padre");
  parentLabel.append(parent);
  const medium = el("select");
  options(medium, [["wired", "Cablato"], ["wifi", "Wi-Fi"]], "Automatico");
  medium.value = d.manual_medium || "";
  medium.disabled = !parent.value;
  parent.onchange = () => {
    medium.disabled = !parent.value;
    if (medium.disabled) medium.value = "";
  };
  const mediumLabel = el("label", "Tipo di collegamento");
  mediumLabel.append(medium);
  const connection = el("div");
  connection.className = "client-metadata";
  connection.append(parentLabel, mediumLabel, button("Salva collegamento", async () => {
    await api("client-parent", {key: d.key, parent: parent.value, medium: medium.value});
    await update(true);
    const updated = state.devices.find((item) => item.key === d.key);
    if (updated) openClient(updated);
    else $("client-editor").close();
  }));
  box.append(connection);
  if (d.observations.length) box.append(table(["Apparato", "Fonte", "IP", "Porta / SSID", "Quando"], d.observations.map((o) => [
    `${o.apparatus_label || o.host}${o.retired ? " (rimosso)" : ""}`,
    `${o.sources.join(", ")}${o.capability === "fdb" ? " · Raggiungibile attraverso la porta" : ""}${o.reported_mac ? ` · MAC riportato ${o.reported_mac}` : ""}`,
    o.ips?.join(", ") || "—",
    o.ssid || o.port || "—", `${dateLabel(o.time)}${o.stale ? " · storico" : ""}`,
  ])));
  const association = el("select");
  association.id = "client-ha-device";
  const ordered = [...state.ha].sort((a, b) =>
    Number(d.ha_candidates.includes(b.id)) - Number(d.ha_candidates.includes(a.id)) ||
    Number(Boolean(b.integrations?.includes("mobile_app"))) - Number(Boolean(a.integrations?.includes("mobile_app"))) ||
    clientCollator.compare(a.name, b.name));
  options(association, ordered.map((h) => [h.id,
    `${d.ha_candidates.includes(h.id) ? "• " : ""}${h.name}${h.owner ? ` · ${h.owner}` : h.area ? ` · ${h.area}` : ""}${h.macs?.length ? "" : " · senza MAC"}`]),
  "Nessuna associazione");
  if (d.ha_id && !state.ha.some((h) => h.id === d.ha_id)) association.add(new Option("Associazione conservata", d.ha_id));
  association.value = d.ha_id || "";
  const label = el("label", "Dispositivo Home Assistant");
  label.append(association);
  if (d.ha_candidates.length > 1) box.append(tag("Più dispositivi HA dichiarano questo MAC", "warn"));
  box.append(label, button("Conferma associazione", async () => {
    await api("link", {key: d.key, target: association.value});
    await update(true);
    openClient(state.devices.find((item) => item.key === d.key));
  }));
  const linked = state.ha.find((h) => h.id === d.ha_id);
  if (linked) {
    const details = el("details");
    details.append(el("summary", `${linked.entities?.length || 0} entità · ${linked.macs?.length || 0} MAC`),
      el("p", (linked.integrations || []).join(", ")), el("p", (linked.macs || []).join(", ")),
      el("p", (linked.entities || []).join(", ")));
    box.append(details);
    if (state.local.mode === "ha" || /^https?:\/\//.test(state.ha_url)) {
      const link = el("a", "Apri dispositivo in Home Assistant");
      link.href = `${state.ha_url}/config/devices/device/${encodeURIComponent(linked.id)}`;
      link.target = "_top";
      box.append(link);
    }
  }
  const reserve = button("Riserva IP", () => {
    $("client-editor").close();
    view("dhcp");
    const f = $("reserve-form");
    f.elements.mac.value = d.mac;
    f.elements.ip.value = d.ips.find((ip) => ip.includes(".")) || "";
    const servers = state.dhcp_servers.map(profileById).filter((p) => p?.can_reserve);
    const selected = servers.find((p) => p.host === $("dhcp-host").value);
    $("dhcp-host").value = selected?.host || (servers.length === 1 ? servers[0].host : "");
    drawDhcp();
  });
  if (d.mac) box.append(reserve);
  if (d.can_forget) {
    const actions = el("div");
    actions.className = "client-metadata";
    actions.append(button("Elimina dall’inventario", () => topologyDialog(
      "Elimina client",
      [el("p", `Eliminare ${d.label} da Network Manager? Verranno rimosse anche le letture storiche e le impostazioni locali del client.`)],
      async () => {
        const result = await api("client-forget", {key: d.key, confirm: true});
        selectedClients.delete(d.key);
        if (focusedClient === d.key) focusedClient = "";
        $("client-editor").close();
        return result;
      },
      "Conferma eliminazione",
    )));
    box.append(actions);
  }
  if (!$("client-editor").open) $("client-editor").showModal();
}

async function openIconPicker(d) {
  iconClient = d.key;
  text($("icon-picker-title"), `Icona di ${d.label}`);
  $("icon-search").value = "";
  $("icon-feedback").hidden = true;
  $("icon-results").replaceChildren();
  $("icon-picker").showModal();
  await loadClientIcons();
}

async function loadClientIcons(append = false) {
  const request = ++iconRequest;
  const query = $("icon-search").value.trim().replace(/^mdi:/i, "");
  $("icon-more").disabled = true;
  text($("icon-count"), "Caricamento icone…");
  try {
    const result = await api(`icons?search=${encodeURIComponent(query)}&offset=${append ? iconOffset : 0}`);
    if (request !== iconRequest || !$("icon-picker").open) return;
    const client = state.devices.find((item) => item.key === iconClient);
    const choices = result.icons.map((name) => {
      const iconName = `mdi:${name}`;
      const choice = button("", () => saveClientIcon(iconName));
      choice.className = "icon-choice";
      choice.setAttribute("aria-label", iconName);
      choice.setAttribute("aria-pressed", String(client?.effective_icon === iconName));
      choice.append(clientIcon({effective_icon: iconName}), el("span", name));
      return choice;
    });
    if (append) $("icon-results").append(...choices);
    else {
      $("icon-results").replaceChildren(...choices);
      $("icon-results").scrollTop = 0;
    }
    iconOffset = result.next_offset;
    $("icon-more").hidden = iconOffset == null;
    $("icon-more").disabled = false;
    text($("icon-count"), `${$("icon-results").children.length} di ${result.total} icone`);
    $("icon-feedback").hidden = true;
  } catch (error) {
    if (request !== iconRequest) return;
    text($("icon-count"), "");
    text($("icon-feedback"), error.message);
    $("icon-feedback").hidden = false;
    $("icon-more").disabled = false;
  }
}

async function saveClientIcon(icon) {
  try {
    await api("clients", {keys: [iconClient], icon});
    const clientKey = iconClient;
    $("icon-picker").close();
    await update(true);
    if ($("client-editor").open) openClient(state.devices.find((item) => item.key === clientKey));
  } catch (error) {
    text($("icon-feedback"), error.message);
    $("icon-feedback").hidden = false;
  }
}

$("icon-search").oninput = () => {
  iconRequest++;
  clearTimeout(iconSearchTimer);
  iconSearchTimer = setTimeout(() => loadClientIcons(), 200);
};
$("icon-more").onclick = () => loadClientIcons(true);
$("icon-default").onclick = () => task(() => saveClientIcon(null));
$("icon-picker-close").onclick = () => $("icon-picker").close();
$("icon-picker").addEventListener("close", () => {
  iconRequest++;
  clearTimeout(iconSearchTimer);
});

function syncProfileFields() {
  const f = profileForm.elements;
  const server = f.role.value === "server";
  const vendors = Object.entries(state.vendors).filter(([vendor]) => serverDrivers.has(vendor) === server);
  options(f.vendor, vendors);
  f.wifi.closest("label").hidden = server;
  const gateway = f.role.value === "gateway", snmp = f.vendor.value === "snmp";
  const netgear = f.vendor.value === "netgear_ex6120";
  text($("router-username-label"), netgear ? "E-mail Netgear" : "Utente router");
  f.username.inputMode = netgear ? "email" : "text";
  $("upstream-field").hidden = $("medium-field").hidden = gateway;
  f.parent.required = !server && !gateway && (!editorDevice || Boolean(profileById(editorDevice)?.parent));
  const showPorts = !gateway && f.medium.value === "wired" && Boolean(f.parent.value);
  const profile = profileById(editorDevice);
  const inferred = f.parent.value === profile?.parent ? profile.link_ports : {};
  configurePortField($("parent-port-field"), f.parent_port, $("parent-port-options"),
    showPorts, profileById(f.parent.value), inferred?.parent_port);
  configurePortField($("child-port-field"), f.child_port, $("child-port-options"),
    showPorts, profile, inferred?.child_port);
  document.querySelectorAll("[data-router]").forEach((field) => { field.hidden = server || snmp; });
  f.username.required = !server && !snmp;
  $("snmp-option").hidden = server || snmp;
  $("remember-option").hidden = server || !state.can_remember_credentials;
  $("credential-note").hidden = server;
  const showSnmp = !server && (snmp || f.snmp.checked);
  $("snmp-details").hidden = !showSnmp;
  $("snmp-details").open = showSnmp;
  for (const field of $("snmp-details").querySelectorAll("input")) field.disabled = !showSnmp;
}

function openProfile(p) {
  editorDevice = p?.id || "";
  profileForm.reset();
  const f = profileForm.elements;
  f.id.value = editorDevice;
  options(f.role, Object.entries(state.roles));
  options(f.vendor, Object.entries(state.vendors));
  options(f.parent, apparatusChoices().filter(([id]) => canBeUpstream(id, editorDevice)), "Da definire");
  f.role.value = p?.role || (state.profiles.some((a) => a.role === "gateway") ? "switch" : "gateway");
  const firstRouter = Object.keys(state.vendors).find((vendor) => vendor !== "snmp" && !serverDrivers.has(vendor));
  f.vendor.value = p?.vendor || ({switch: "snmp", server: "homeassistant"})[f.role.value] || firstRouter;
  f.scheme.value = p?.scheme || "http";
  f.admin_url.value = p?.admin_url_override || "";
  f.parent.value = p?.parent || "";
  f.medium.value = p?.medium || "wired";
  f.parent_port.value = p?.parent_port || "";
  f.child_port.value = p?.child_port || "";
  for (const key of ["label", "host", "username"]) {
    if (p?.[key] != null) f[key].value = p[key];
  }
  f.wifi.checked = Boolean(p?.wifi);
  f.snmp.checked = Boolean(p?.snmp && p.vendor !== "snmp");
  f.remember_credentials.checked = Boolean(p?.remember_credentials);
  $("remember-option").hidden = !state.can_remember_credentials;
  text($("credential-note"), state.can_remember_credentials
    ? (p?.credentials_saved ? "Credenziali già salvate. Lascia vuoti i campi che vuoi conservare." :
      state.desktop ? "Con Ricorda le credenziali, dopo una lettura riuscita vengono salvate in Gestione credenziali di Windows." :
      "Le credenziali vengono ricordate dopo una lettura riuscita.")
    : "Le credenziali restano in memoria fino all’arresto del servizio.");
  text($("profile-title"), p ? `Modifica ${p.label}` : state.profiles.length ? "Aggiungi apparato" : "Configura il primo apparato");
  syncProfileFields();
  setEditorStage(1);
  if (!editor.open) editor.showModal();
}

function setEditorStage(step) {
  const server = profileForm.elements.role.value === "server";
  editorStage = step;
  text($("profile-step"), {1: "Topologia", 2: server ? "Indirizzo" : "Accesso", 3: "Raccolta dati"}[step]);
  $("profile-topology").hidden = step !== 1;
  $("profile-access").hidden = step !== 2;
  for (const id of ["profile-back", "profile-test", "profile-save"]) $(id).hidden = step !== 2;
  $("profile-test").hidden ||= server;
  text($("profile-save"), server ? "Salva apparato" : "Salva e raccogli");
  $("profile-next").hidden = step !== 1;
  profileForm.hidden = step === 3;
  $("profile-progress").hidden = step !== 3;
  if (step === 3) {
    delete $("profile-progress").dataset.signature;
    $("profile-progress").replaceChildren(el("p", "Avvio raccolta…"));
  }
  profileFeedback("");
}

function profileFeedback(message, failed = false) {
  const p = $("profile-feedback");
  p.hidden = !message;
  p.className = failed ? "error" : "";
  text(p, message);
}

async function editorRequest(work) {
  if (editorBusy) return;
  editorBusy = true;
  for (const id of ["profile-test", "profile-save", "profile-back", "profile-close"]) $(id).disabled = true;
  try {
    await work();
  } catch (error) {
    profileFeedback(error.message, true);
  } finally {
    editorBusy = false;
    for (const id of ["profile-test", "profile-save", "profile-back", "profile-close"]) $(id).disabled = false;
  }
}

function profilePayload() {
  const data = fields(profileForm);
  data.snmp = profileForm.elements.snmp.checked;
  data.wifi = profileForm.elements.wifi.checked;
  data.remember_credentials = profileForm.elements.remember_credentials.checked;
  return data;
}

function canBeUpstream(id, child) {
  for (let current = id; current; current = profileById(current)?.parent) {
    if (current === child) return false;
  }
  return true;
}

function renderCollectionProgress() {
  const p = profileById(editorDevice);
  const box = $("profile-progress");
  const job = p?.job;
  if (box.dataset.signature === JSON.stringify(job)) return;
  box.dataset.signature = JSON.stringify(job);
  const message = !job || activeJob(p) ? "Prima raccolta in corso…" : job.phase === "done" ? "Raccolta completata" :
    job.phase === "partial" ? "Raccolta parziale" : "Prima raccolta non riuscita";
  const status = el("p", message);
  status.setAttribute("role", "status");
  box.replaceChildren(status);
  if (job?.total) box.append(el("p", `Letture completate · ${job.done}/${job.total}`));
  if (!job || activeJob(p)) {
    const progress = el("progress");
    progress.setAttribute("aria-label", "Avanzamento lettura");
    if (job?.total) {
      progress.max = job.total;
      progress.value = job.done;
    }
    box.append(progress, el("p", capabilityNames[job?.capability] || "Connessione all’apparato"));
  } else {
    if (p.remember_credentials)
      box.append(el("p", p.credentials_saved ? "Credenziali salvate per i prossimi riavvii." : "Credenziali ancora da verificare prima del salvataggio."));
    const checks = readingDetails(p);
    checks.open = job.phase !== "done";
    box.append(checks);
    if (job.phase !== "done") box.append(button("Riprova raccolta", () => queueRead(p)));
  }
  box.append(button("Vai alla mappa", () => { editor.close(); view("inventory"); }));
}

function configurePortField(label, input, list, visible, profile, inferred) {
  label.hidden = input.disabled = !visible;
  input.placeholder = inferred || "Automatica";
  list.replaceChildren(...(profile?.port_options || []).map((port) => new Option(port, port)));
}

function edgeEditor(node, choices, parent) {
  const row = el("div");
  row.className = "grid edge-editor";
  const target = el("select"), link = el("select");
  options(target, choices, "Da definire");
  options(link, [["wired", "Cablato"], ["wifi", "Wi-Fi"]]);
  target.value = parent || "";
  link.value = node.medium || "wired";
  const parentLabel = el("label", `${node.label} · Apparato a monte`);
  const linkLabel = el("label", "Tipo di collegamento");
  parentLabel.append(target);
  linkLabel.append(link);
  row.append(parentLabel, linkLabel);
  const portFields = [
    ["parent_port", "Porta sull’apparato a monte"],
    ...(node.role === "local" ? [] : [["child_port", "Porta su questo apparato"]]),
  ].map(([name, caption]) => {
    const label = el("label", caption), input = el("input"), list = el("datalist");
    list.id = `edge-${node.id}-${name}`;
    input.setAttribute("list", list.id);
    input.maxLength = 64;
    input.value = parent === node.parent ? node[name] || "" : "";
    row.append(label);
    label.append(input, list);
    return {name, label, input, list};
  });
  function syncPorts() {
    for (const {name, label, input, list} of portFields) {
      configurePortField(label, input, list, Boolean(target.value) && link.value === "wired",
        name === "parent_port" ? profileById(target.value) : node);
    }
  }
  target.onchange = () => {
    for (const {input} of portFields) input.value = "";
    syncPorts();
  };
  link.onchange = syncPorts;
  syncPorts();
  return {row, value: () => ({
    parent: target.value, medium: link.value,
    ...Object.fromEntries(portFields.filter(({input}) => !input.disabled).map(({name, input}) => [name, input.value])),
  })};
}

function topologyDialog(title, items, action, label) {
  const dialog = $("topology-editor");
  text($("topology-editor-title"), title);
  const feedback = el("p");
  feedback.className = "error";
  feedback.hidden = true;
  feedback.setAttribute("role", "status");
  $("topology-form").replaceChildren(...items, feedback, button(label, async () => {
    try {
      const result = await action();
      dialog.close();
      await update();
      notice(result.message);
    } catch (error) {
      feedback.hidden = false;
      text(feedback, error.message);
    }
  }));
  dialog.showModal();
}

function editHost() {
  const local = profileById(state.local.profile_id) || state.local;
  const edge = edgeEditor({...local, label: "Host locale", role: "local"},
    apparatusChoices().filter(([id]) => canBeUpstream(id, local.id)), local.parent);
  topologyDialog("Collegamento host", [edge.row], () => api("host-link", edge.value()), "Salva collegamento");
}

function removeProfile(p) {
  const children = state.profiles.filter((a) => a.parent === p.id);
  if (!state.local.profile_id && state.local.parent === p.id) children.push({...state.local, label: "Host locale", role: "local"});
  const edges = children.map((child) => [child.id,
    edgeEditor(child, apparatusChoices().filter(([id]) => id !== p.id && canBeUpstream(id, child.id)), "")]);
  topologyDialog(`Rimuovi ${p.label}`, [el("p", "La rimozione riguarda l’inventario dell’app."),
    ...(edges.length ? [el("p", "Riassegna i collegamenti a valle o lasciali da definire."), ...edges.map(([, edge]) => edge.row)] : [])],
  () => api("remove-profile", {host: p.host, children: Object.fromEntries(edges.map(([id, edge]) => [id, edge.value()]))}),
  "Rimuovi dall’inventario");
}

$("profile-next").onclick = () => {
  const fields = [...$("profile-topology").querySelectorAll("input, select")];
  if (!fields.every((field) => field.reportValidity())) return;
  const role = profileForm.elements.role.value;
  if (role === "gateway" && state.profiles.some((p) => p.role === role && p.id !== editorDevice)) {
    profileFeedback("È già presente un gateway.", true);
    return;
  }
  setEditorStage(2);
  profileForm.elements.host.focus();
};
$("profile-back").onclick = () => setEditorStage(1);
$("profile-close").onclick = () => editor.close();
$("profile-test").onclick = () => editorRequest(async () => {
  if (![...$("profile-access").querySelectorAll("input")].every((f) => f.reportValidity())) return;
  profileFeedback("Verifica in sola lettura in corso…");
  const result = await api("test-profile", profilePayload());
  const capabilities = result.capabilities.map((c) => capabilityNames[c]).filter(Boolean);
  profileFeedback([result.message, capabilities.length ? capabilities.join(", ") + "." : ""].filter(Boolean).join(" "));
});
profileForm.onsubmit = (event) => {
  event.preventDefault();
  if (editorStage !== 2) return;
  editorRequest(async () => {
    const result = await api("profile", profilePayload());
    editorDevice = result.id;
    for (const field of profileForm.querySelectorAll('[type="password"]')) field.value = "";
    if (profileForm.elements.role.value === "server") {
      editor.close();
      await update();
      notice(result.message);
      return;
    }
    setEditorStage(3);
    await update();
  });
};
editor.oncancel = (event) => { if (editorBusy) event.preventDefault(); };
for (const field of ["role", "snmp", "medium"]) profileForm.elements[field].onchange = syncProfileFields;
profileForm.elements.parent.onchange = () => {
  const f = profileForm.elements;
  f.parent_port.value = f.child_port.value = "";
  syncProfileFields();
};
profileForm.elements.vendor.onchange = () => {
  const f = profileForm.elements;
  f.snmp.checked = false;
  if (state.wifi_drivers.includes(f.vendor.value)) f.wifi.checked = true;
  if (f.vendor.value === "netgear_ex6120" && f.username.value === f.username.defaultValue) f.username.value = "";
  syncProfileFields();
};
for (const id of ["add-device", "add-profile"]) $(id).onclick = () => openProfile();
$("edit-host").onclick = editHost;
$("topology-close").onclick = () => $("topology-editor").close();
$("client-close").onclick = () => $("client-editor").close();
$("desktop-import").onclick = () => task(async () => {
  const result = await api("desktop-profiles", {});
  await update();
  notice(result.message);
});
$("refresh-all").onclick = () => task(async () => {
  if (!state.profiles.length) return openProfile();
  await Promise.all(state.profiles.filter((p) => !isServer(p)).map(requestDeviceRead));
  await update(true);
});
$("sync").onclick = () => task(async () => {
  try {
    const result = await api("sync-ha", {});
    notice(result.message);
  } finally {
    await update(true);
  }
});
$("save-clients").onclick = () => task(async () => {
  const value = $("bulk-category").value;
  const result = await api("clients", {keys: [...selectedClients], ...(value ? {category: value === "unclassified" ? "" : value} : {})});
  selectedClients.clear();
  await update(true);
  notice(result.message);
});
$("filter-apparatus").onchange = () => selectNode($("filter-apparatus").value);
for (const id of ["filter-presence", "filter-category"]) $(id).onchange = drawClients;
$("search").oninput = drawClients;
compactGraph.addEventListener("change", () => { if (state) drawGraph(); });

let lastPoll = 0;
setInterval(async () => {
  if (!state || working || editorBusy || polling) return;
  const active = state.profiles.some(activeJob);
  if (!active && Date.now() - lastPoll < 5000) return;
  polling = true;
  try {
    await update(true);
    lastPoll = Date.now();
  } catch (error) {
    notice(error.message, true);
  } finally {
    polling = false;
  }
}, 1100);

task(update);
