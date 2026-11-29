"use strict";
const $ = (id) => document.getElementById(id);
let state,
  pending,
  working = false;
const text = (el, value) => {
  el.textContent = value;
  return el;
};
const el = (tag, value = "") => text(document.createElement(tag), value);
const fields = (form) => Object.fromEntries(new FormData(form));
function notice(message, error = false) {
  const p = $("notice");
  p.hidden = !message;
  p.className = error ? "error" : "";
  text(p, message);
}
async function task(fn) {
  if (working) return;
  working = true;
  notice("");
  try {
    await fn();
  } catch (error) {
    notice(error.message, true);
  } finally {
    working = false;
  }
}
async function api(action, payload, retrySession = true) {
  const opts =
    payload === undefined
      ? {}
      : {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-NM-Token": document.querySelector('meta[name="nm-token"]')
              .content,
          },
          body: JSON.stringify(payload),
        };
  const response = await fetch("api/" + action, opts);
  if (!response.headers.get("content-type")?.includes("application/json")) {
    if ([401, 403].includes(response.status)) throw Error("Accesso alla webapp scaduto. Riaprila da Home Assistant.");
    throw Error(`La webapp non ha risposto correttamente (HTTP ${response.status}).`);
  }
  const result = await response.json();
  if (result.code === "csrf_expired" && retrySession && payload !== undefined) {
    const session = await api("session");
    document.querySelector('meta[name="nm-token"]').content = session.token;
    return api(action, payload, false);
  }
  if (!response.ok) throw Error(result.error || "Richiesta rifiutata.");
  return result;
}
let operationsPolling = false, operationSignature = "";
async function updateOperations() {
  if (operationsPolling) return;
  operationsPolling = true;
  const box = $("operation-status");
  try {
    const jobs = await api("operations");
    const signature = JSON.stringify(jobs);
    if (signature === operationSignature) return;
    operationSignature = signature;
    if (!jobs.length) {
      box.replaceChildren(el("p", "Nessuna operazione in corso"));
      return;
    }
    const list = el("ol");
    let position = 0;
    for (const job of jobs) {
      const running = job.phase === "running";
      const item = el("li");
      item.dataset.phase = job.phase;
      item.append(
        el("strong", job.target),
        el("span", `${job.kind === "read" ? "Lettura" : "Scrittura"} · ${job.label}`),
      );
      let status;
      if (running) {
        const step = capabilityNames[job.step] || job.step || "Lettura apparato";
        status = job.total ? `In corso · ${step} · ${Math.min(job.done + 1, job.total)}/${job.total}` : `In corso · ${step}`;
      } else {
        status = `In coda · posizione ${++position}`;
      }
      item.append(el("small", status));
      list.append(item);
    }
    box.replaceChildren(list);
  } catch {
    operationSignature = "";
    if (box.textContent !== "Stato operazioni non disponibile") {
      box.replaceChildren(el("p", "Stato operazioni non disponibile"));
    }
  } finally {
    operationsPolling = false;
  }
}
setInterval(updateOperations, 1000);
function button(title, run) {
  const b = el("button", title);
  b.type = "button";
  b.onclick = () => task(run);
  return b;
}
function options(select, entries, placeholder) {
  const previous = select.value;
  select.replaceChildren();
  if (placeholder) select.add(new Option(placeholder, ""));
  for (const [value, label] of entries) select.add(new Option(label, value));
  if ([...select.options].some((o) => o.value === previous))
    select.value = previous;
}
function view(id) {
  document
    .querySelectorAll("main>section")
    .forEach((s) => (s.hidden = s.id !== id));
  document.querySelectorAll("nav button").forEach((b) => {
    if (b.dataset.view === id) {
      b.setAttribute("aria-current", "page");
      text($("heading"), b.lastChild.textContent.trim());
    } else b.removeAttribute("aria-current");
  });
  if (id === "dhcp" && state) drawDhcp();
  if (id === "settings" && state) drawSettings();
}
document
  .querySelectorAll("[data-view]")
  .forEach((b) => (b.onclick = () => view(b.dataset.view)));
function table(headers, rows) {
  const wrap = el("div");
  wrap.className = "scroll";
  const t = el("table"),
    header = t.createTHead().insertRow(),
    body = t.createTBody();
  headers.forEach((h) => header.append(el("th", h)));
  for (const row of rows) {
    const tr = body.insertRow();
    for (const value of row)
      tr.insertCell().append(
        value instanceof Node ? value : String(value ?? "—"),
      );
  }
  wrap.append(t);
  return wrap;
}
function sortHeaders(grid, columns, sorting, redraw, offset = 0) {
  const headers = [...grid.querySelectorAll("th")].slice(offset);
  for (const [index, column] of columns.entries()) {
    const header = headers[index];
    const selected = sorting.key === column.key;
    header.scope = "col";
    header.setAttribute("aria-sort", selected ? sorting.direction === 1 ? "ascending" : "descending" : "none");
    const sort = button(column.label, () => {
      sorting.direction = selected ? -sorting.direction : 1;
      sorting.key = column.key;
      redraw();
    });
    sort.className = "column-sort";
    sort.dataset.sort = column.key;
    sort.setAttribute("aria-label", `Ordina per ${column.label}`);
    if (selected) {
      const arrow = el("span", sorting.direction === 1 ? " ↑" : " ↓");
      arrow.setAttribute("aria-hidden", "true");
      sort.append(arrow);
    }
    header.replaceChildren(sort);
  }
}
function empty(message) {
  const box = el("div", message);
  box.className = "empty";
  return box;
}
function host(id) {
  const value = $(id).value;
  if (!value) throw Error("Selezionare un apparato configurato.");
  return value;
}
function download(name, data) {
  const url = URL.createObjectURL(
    new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }),
  );
  const a = el("a");
  a.href = url;
  a.download = name + ".json";
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1500);
}
async function update(inventoryOnly = false) {
  state = await api("state");
  const {scrollX, scrollY} = window;
  renderInventory();
  if (inventoryOnly && !$("dhcp").hidden) drawDhcpTables();
  if (!$("settings").hidden) drawSettings();
  if (window.scrollX !== scrollX || window.scrollY !== scrollY)
    window.scrollTo({left: scrollX, top: scrollY, behavior: "instant"});
  if (inventoryOnly) return;
  const choices = state.profiles.filter((p) => p.role !== "server").map((p) => [p.host, p.label + " · " + p.host]);

  options($("migration-host"), choices, "Seleziona apparato");
  options(
    $("dhcp-host"),
    state.profiles
      .filter((p) => p.edit_sections.includes("dhcp"))
      .map((p) => [p.host, p.label + " · " + p.host]),
    "Seleziona server",
  );
  if (!$("dhcp-host").value && state.dhcp_servers.length === 1) {
    const server = state.profiles.find((p) => p.id === state.dhcp_servers[0]);
    if (server?.edit_sections.includes("dhcp")) $("dhcp-host").value = server.host;
  }

  drawDhcp();
  $("backups").replaceChildren(
    ...state.backups.map((k) =>
      button(k, async () =>
        download("backup", await api("backup", { key: k })),
      ),
    ),
  );
  if (!state.backups.length)
    $("backups").append(
      empty("Le copie compariranno dopo la prima scrittura."),
    );
}
const scheduleForm = $("schedule-form");
const scheduleInputs = Array.from(scheduleForm.querySelectorAll("input"));
function syncFullScheduleField() {
  scheduleForm.elements.full_interval_hours.disabled = Boolean(scheduleForm.elements.full_at.value);
}
scheduleForm.elements.full_at.oninput = syncFullScheduleField;
scheduleForm.onsubmit = (event) => {
  event.preventDefault();
  task(async () => {
    const values = Object.fromEntries(scheduleInputs.filter((input) => !input.disabled).map((input) => [
      input.name, input.type === "checkbox" ? input.checked :
        input.type === "number" ? input.valueAsNumber : input.value.trim(),
    ]));
    const result = await api("schedule-settings", values);
    await update(true);
    notice(result.message);
  });
};

function drawSettings() {
  const signature = JSON.stringify(state.schedule);
  if (scheduleForm.dataset.schedule !== signature) {
    for (const input of scheduleInputs) {
      const value = state.schedule[input.name];
      if (input.type === "checkbox") input.checked = value;
      else input.value = value;
    }
    syncFullScheduleField();
    scheduleForm.dataset.schedule = signature;
  }

  const runtime = state.runtime_settings;
  const details = $("runtime-settings");
  details.replaceChildren(...[
    ["Archivio dati", runtime.data_directory],
    ["Home Assistant", runtime.home_assistant ? "Configurato" : "Da configurare"],
    ["Music Assistant", runtime.music_assistant ? "Configurato" : "Da configurare"],
    ["Archivio credenziali", state.can_remember_credentials ? "Disponibile" : "Non disponibile"],
    ["Controllo pianificazione letture", `Ogni ${runtime.poll_seconds} secondi`],
    ["Inizializzazione verifica prenotazioni", `Dopo ${runtime.initial_lease_read_minutes} minuti in modalità a intervallo`],
    ["Dati client considerati datati", `Dopo ${runtime.client_stale_minutes} minuti`],
    ["Configurazione considerata datata", `Dopo ${runtime.config_stale_hours} ore`],
    ["Validità del Wi-Fi letto da Home Assistant", `${runtime.wifi_stale_minutes} minuti`],
  ].map(([label, value]) => {
    const item = el("div");
    item.append(el("dt", label), el("dd", value));
    return item;
  }));

  const box = $("apparatus-capabilities");
  const rows = state.profiles.map((profile) => {
    const name = el("div", profile.label);
    name.append(el("small", state.vendors[profile.vendor]));
    const readings = el("ul");
    const [presence, , presenceDetail] = nodePresence(profile);
    const ping = el("li", "Raggiungibilità");
    const pingStatus = el("small", presence);
    pingStatus.title = presenceDetail;
    ping.append(pingStatus);
    readings.append(ping);
    const statusLabels = {ok: "Letto", error: "Errore di lettura", unavailable: "Non esposto"};
    for (const capability of profile.read_capabilities) {
      const item = el("li", capability === "dhcp" ? "Parametri IP e DHCP" : capabilityNames[capability] || capability);
      const check = profile.checks.find((value) => value.capability === capability);
      const status = !check ? "Da leggere" : check.outcome === "ok" && check.stale ? "Dati datati" : statusLabels[check.outcome];
      item.append(el("small", [status, check && dateLabel(check.observed_at)].filter(Boolean).join(" · ")));
      readings.append(item);
    }
    if (profile.vendor === "homeassistant") readings.append(el("li", "Registro e associazioni Home Assistant"));
    const writes = profile.edit_sections.map((key) => ({ip: "IP LAN", dhcp: "Impostazioni DHCP", wifi: "Impostazioni Wi-Fi"})[key]);
    if (profile.can_reserve) writes.push("Prenotazioni DHCP e migrazione");
    const actions = el("div", profile.can_reboot ? "Riavvio supportato" : "—");
    actions.append(el("br"), administrationLink(profile));
    return [name, readings, writes.join(" · ") || "—", actions];
  });
  replaceScrollableTable(box, rows.length
    ? table(["Apparato", "Letture e ultimo esito", "Modifiche supportate", "Gestione"], rows)
    : empty("Aggiungi un apparato per vederne le funzionalità."));
}

const dhcpRulesSort = {key: "ip", direction: 1};
const dhcpClientsSort = {key: "label", direction: 1};
const dhcpSelection = new Map();
const dhcpIdentity = [{key: "label", label: "Tag"}, {key: "mac", label: "MAC"}];
let dhcpDraftHost = "", dhcpTableKey = "";

function drawDhcp() {
  const address = $("dhcp-host").value,
    snap = state.snapshots[address],
    box = $("dhcp-summary");
  box.replaceChildren();
  const canReserve = state.profiles.find((p) => p.host === address)?.can_reserve;
  $("reserve-form").hidden = !canReserve;
  $("settings-form").hidden = !address;
  drawDhcpTables();
  if (!address) return;
  box.append(
    button("Leggi configurazione", async () => {
      await api("refresh", { host: address });
      await update();
    }),
  );
  const f = $("settings-form");
  for (const k of ["start_ip", "end_ip", "lease_time"])
    f.elements[k].value = snap?.pool?.[k] ?? "";
  if (!snap?.time) return;
  const readings = state.profiles.find((p) => p.host === address)?.checks || [];
  if (readings.some((c) => ["dhcp", "reservations", "leases"].includes(c.capability) && c.stale))
    box.append(tag("Dati DHCP in cache · controlla le letture", "warn"));
  box.append(
    el(
      "p",
      "DHCP " +
        (snap.enabled ? "attivo" : "disattivo") +
        " · Gateway " +
        (snap.gateway?.ipaddr || "sconosciuto"),
    ),
  );
}

function dhcpMacKey(mac) {
  return mac.replace(/[:-]/g, "").toLowerCase();
}

function orderedDhcpRows(rows, sorting) {
  return rows.sort((a, b) =>
    sorting.direction * clientCollator.compare(a[sorting.key], b[sorting.key]) ||
    clientCollator.compare(a.label, b.label) || clientCollator.compare(a.mac, b.mac));
}

function dhcpTable(id, columns, rows, sorting, {selectAll, last = "", apparatusRows = []} = {}) {
  const box = $(id);
  const focus = box.querySelector(":focus");
  const grid = table(
    [...(selectAll ? [""] : []), ...columns.map((c) => c.label), last],
    rows,
  );
  grid.classList.add("dhcp-table");
  if (apparatusRows.length) {
    grid.querySelectorAll("tbody tr").forEach((row, index) => {
      const apparatus = apparatusRows[index];
      if (!apparatus) return;
      row.dataset.apparatus = apparatus;
    });
  }
  if (selectAll) grid.querySelector("th").append(selectAll);
  sortHeaders(grid, columns, sorting, () => drawDhcpTables(true), selectAll ? 1 : 0);
  replaceScrollableTable(box, grid);
  if (focus?.dataset.sort)
    box.querySelector(`[data-sort="${focus.dataset.sort}"]`)?.focus({preventScroll: true});
  else if (focus?.id)
    $(focus.id)?.focus({preventScroll: true});
}

function reservationReading(rule) {
  if (rule.enable === false) return "Disabilitata";
  const verification = rule.verification;
  if (!verification) return rule.observed ? "IP osservato" : "In attesa del client";
  return {
    verified: "Nuovo IP verificato",
    waiting: "In attesa di scadenza",
    expired: "In attesa del rinnovo",
    "unknown-expiry": "Scadenza non disponibile",
  }[verification.status];
}

function reservationReadingCell(rule) {
  const cell = el("div", rule.reading);
  if (rule.apparatus_by_ip) cell.append(el("small", "Corrispondenza per IP · MAC da verificare"));
  const verification = rule.verification;
  if (!verification) return cell;
  if (verification.verified_at) {
    cell.append(el("small", dateLabel(verification.verified_at)));
  } else {
    if (verification.observed_ip) cell.append(el("small", `IP rilevato · ${verification.observed_ip}`));
    if (verification.expires_at) cell.append(el("small", `Scadenza stimata · ${dateLabel(verification.expires_at)}`));
  }
  return cell;
}

function apparatusAddressStatus(apparatus, selected) {
  const evidence = state.dhcp_apparatus[apparatus.id];
  const issuers = evidence.dhcp_servers.map(profileById).filter(Boolean);
  const relevant = issuers.includes(selected) ? [selected] : issuers;
  const reserved = (relevant.length ? relevant : state.profiles).filter((server) =>
    state.snapshots[server.host]?.rules.some((rule) =>
      rule.apparatus === apparatus.id && rule.enable !== false));
  if (reserved.length)
    return {assignment: "DHCP riservato", reading: `Prenotazione su ${reserved.map((p) => p.label).join(", ")}`};
  if (evidence.static)
    return {assignment: "IP statico", reading: "IP statico rilevato"};
  if (relevant.length) {
    const checked = relevant.every((server) => state.snapshots[server.host]?.reservations_current);
    return {
      assignment: checked ? "DHCP senza prenotazione" : "DHCP",
      reading: `Lease rilevato su ${relevant.map((p) => p.label).join(", ")}${checked ? "" : " · prenotazioni da verificare"}`,
    };
  }
  return {assignment: "Da verificare", reading: "Modalità di assegnazione non rilevata"};
}

function reservationRows(snapshot, selected, withLabel) {
  const covered = new Set();
  const rules = (snapshot?.rules || []).map((rule) => {
    const apparatus = profileById(rule.apparatus);
    if (apparatus && (rule.enable !== false || rule.ip === apparatus.host)) covered.add(apparatus.id);
    const assignment = rule.enable !== false ? "DHCP riservato" :
      apparatus && apparatus.host === rule.ip
        ? apparatusAddressStatus(apparatus, selected).assignment : "Prenotazione disabilitata";
    return {
      ...rule,
      label: apparatus?.label || withLabel(rule).label,
      managementIp: apparatus && apparatus.host !== rule.ip ? apparatus.host : "",
      assignment,
      reading: reservationReading(rule),
      removable: true,
    };
  });
  for (const apparatus of state.profiles) {
    if (covered.has(apparatus.id)) continue;
    rules.push({
      apparatus: apparatus.id,
      label: apparatus.label,
      mac: state.dhcp_apparatus[apparatus.id].mac || "",
      ip: apparatus.host,
      ...apparatusAddressStatus(apparatus, selected),
    });
  }
  return rules;
}

function drawDhcpTables(force = false) {
  const address = $("dhcp-host").value;
  const snapshot = state.snapshots[address];
  const profile = state.profiles.find((p) => p.host === address);
  if (dhcpDraftHost !== address) {
    dhcpSelection.clear();
    dhcpDraftHost = address;
  }
  const clients = new Map(state.devices.filter((d) => d.mac).map((d) => [dhcpMacKey(d.mac), d.label]));
  const withLabel = (r) => ({...r, label: clients.get(dhcpMacKey(r.mac)) || r.hostname || r.mac});
  const rules = reservationRows(snapshot, profile, withLabel);
  const showCandidates = Boolean(snapshot?.enabled && profile?.can_reserve);
  const candidates = showCandidates ? (snapshot.candidates || []).map((d) => ({
    ...withLabel(d), ip: d.ips.join(", "),
  })) : [];
  const key = JSON.stringify([address, Boolean(snapshot), rules, showCandidates, candidates]);
  if (!force && dhcpTableKey === key) return;
  dhcpTableKey = key;
  $("dhcp-reserved").hidden = !(snapshot || rules.length);
  $("dhcp-unreserved").hidden = !showCandidates;
  if (rules.length) {
    orderedDhcpRows(rules, dhcpRulesSort);
    const rows = rules.map((rule) => {
      const name = rule.apparatus ? el("strong", rule.label) : rule.label;
      const ip = el("div", rule.ip);
      if (rule.managementIp) ip.append(el("small", `IP di gestione · ${rule.managementIp}`));
      const remove = rule.removable
        ? button("Rimuovi", () => preview("delete", {host: address, mac: rule.mac, ip: rule.ip}))
        : "";
      const assignment = rule.assignment === "DHCP senza prenotazione" ? tag(rule.assignment, "warn") : rule.assignment;
      return [name, rule.mac || "—", ip, assignment, reservationReadingCell(rule), remove];
    });
    dhcpTable("dhcp-rules", [...dhcpIdentity, {key: "ip", label: "IPv4"},
      {key: "assignment", label: "Assegnazione IP"}, {key: "reading", label: "Ultima lettura"}],
    rows, dhcpRulesSort, {apparatusRows: rules.map((rule) => rule.apparatus)});
  } else {
    $("dhcp-rules").replaceChildren(empty("Nessuna prenotazione su questo server."));
  }
  drawDhcpCandidates(orderedDhcpRows(candidates, dhcpClientsSort));
}

function drawDhcpCandidates(rows) {
  const visible = new Set(rows.map((d) => d.mac));
  for (const mac of dhcpSelection.keys())
    if (!visible.has(mac)) dhcpSelection.delete(mac);
  if (!rows.length) {
    $("dhcp-candidates").replaceChildren(empty("Nessun client senza prenotazione con un IPv4 osservato di recente."));
    text($("bulk-reserve-count"), "");
    $("bulk-reserve-preview").disabled = true;
    return;
  }
  const checkAll = el("input");
  checkAll.type = "checkbox";
  checkAll.id = "dhcp-select-all";
  checkAll.setAttribute("aria-label", "Seleziona tutti i client senza prenotazione");
  const checks = new Map();
  const updateSelection = () => {
    checkAll.checked = dhcpSelection.size === rows.length;
    checkAll.indeterminate = dhcpSelection.size > 0 && !checkAll.checked;
    $("bulk-reserve-preview").disabled = !dhcpSelection.size;
    text($("bulk-reserve-count"), `${dhcpSelection.size} selezionati`);
  };
  const cells = rows.map((d) => {
    const check = el("input"), input = el("input");
    check.type = "checkbox";
    check.id = `dhcp-check-${dhcpMacKey(d.mac)}`;
    check.setAttribute("aria-label", `Seleziona ${d.label}`);
    check.checked = dhcpSelection.has(d.mac);
    input.id = `dhcp-ip-${dhcpMacKey(d.mac)}`;
    input.setAttribute("aria-label", `IPv4 da riservare per ${d.label}`);
    input.inputMode = "decimal";
    input.placeholder = "Inserisci IPv4";
    input.value = dhcpSelection.get(d.mac) ?? (d.ips.length === 1 ? d.ips[0] : "");
    input.disabled = !check.checked;
    input.required = true;
    input.oninput = () => dhcpSelection.set(d.mac, input.value);
    const select = () => {
      input.disabled = !check.checked;
      if (check.checked) dhcpSelection.set(d.mac, input.value);
      else dhcpSelection.delete(d.mac);
    };
    checks.set(check, select);
    check.onchange = () => { select(); updateSelection(); };
    return [check, d.label, d.mac, d.ip, input];
  });
  checkAll.onchange = () => {
    for (const [check, select] of checks) {
      check.checked = checkAll.checked;
      select();
    }
    updateSelection();
  };
  updateSelection();
  dhcpTable("dhcp-candidates", [...dhcpIdentity, {key: "ip", label: "IPv4 osservato"}],
    cells, dhcpClientsSort, {selectAll: checkAll, last: "IPv4 da riservare"});
}

$("dhcp-host").onchange = drawDhcp;
$("bulk-reserve-form").onsubmit = (event) => {
  event.preventDefault();
  task(() => preview("reserve-many", {
    host: host("dhcp-host"),
    items: [...dhcpSelection].map(([mac, ip]) => ({mac, ip: ip.trim()})),
  }));
};
async function preview(action, data) {
  const result = await api(action, data);
  if (!result.changes.length) {
    notice("L’apparato ha già la configurazione richiesta.");
    return;
  }
  pending = { action, data: { ...data, confirm: result.confirm } };
  text($("destination"), "Destinazione · " + data.host);
  const showValue = (value) =>
    value == null
      ? "Assente"
      : typeof value === "boolean"
        ? value ? "Attivo" : "Disattivato"
      : typeof value === "object"
        ? JSON.stringify(value, null, 2)
        : value;
  const settingFields = {
    ip: "IPv4 LAN", subnet: "Subnet mask", dns: "DNS", start_ip: "Inizio pool",
    end_ip: "Fine pool", enable: "DHCP", enabled: "Wi-Fi", ssid: "SSID",
    password: "Password Wi-Fi", channel: "Canale",
  };
  const clientLabels = action === "reserve-many"
    ? new Map(state.devices.filter((d) => d.mac).map((d) => [dhcpMacKey(d.mac), d.label]))
    : new Map();
  $("diff").replaceChildren(
    table(
      ["Impostazione", "Attuale", "Proposta"],
      result.changes.map((c) => {
        let label = settingFields[c.field] || c.mac || (c.kind === "pool" ? "Pool DHCP" : c.kind);
        const name = c.mac && clientLabels.get(dhcpMacKey(c.mac));
        if (name && dhcpMacKey(name) !== dhcpMacKey(c.mac)) {
          label = el("div", name);
          label.append(el("small", c.mac));
        }
        return [label, el("pre", showValue(c.before)), el("pre", showValue(c.after))];
      }),
    ),
  );
  $("review").showModal();
}
$("cancel").onclick = () => $("review").close();
$("review").addEventListener("close", () => { if (!$("review").open) pending = null; });
$("apply").onclick = () =>
  task(async () => {
    const request = pending;
    if (!request) return;
    $("review").close();
    try {
      const result = await api(request.action, request.data);
      await update();
      notice(result.message || "Modifica riletta e verificata sull’apparato.");
    } catch (error) {
      if (request.action === "device-settings") await update(true).catch(() => {});
      if (request.action === "reserve-many") await update(true).catch(() => {});
      throw error;
    }
  });
for (const [id, action] of [
  ["reserve-form", "reserve"],
  ["settings-form", "settings"],
]) {
  $(id).onsubmit = (e) => {
    e.preventDefault();
    task(() =>
      preview(action, { ...fields(e.target), host: host("dhcp-host") }),
    );
  };
}
$("export").onclick = () =>
  task(async () => {
    const address = host("migration-host");
    download("dhcp-" + address, await api("export", { host: address }));
  });
$("import-form").onsubmit = (e) => {
  e.preventDefault();
  task(async () => {
    const address = host("migration-host"),
      file = e.target.elements.file.files[0];
    if (file.size > 900000) throw Error("Profilo oltre il limite di 900 KB.");
    const profile = JSON.parse(await file.text());
    return preview("import", { host: address, profile });
  });
};
view("inventory");
