"use strict";

const $ = (id) => document.getElementById(id);
const locale = new Intl.NumberFormat("en", { maximumFractionDigits: 3 });
const names = { new: "New", reviewing: "Reviewing", escalated: "Escalated", closed: "Closed" };
const dispositions = {
  expected_activity: "Expected activity", investigable: "Worth investigating",
  insufficient_evidence: "Insufficient evidence", duplicate: "Duplicate",
};
const models = {
  rarity: "Historical rarity", isolation_forest: "Isolation Forest",
  graphsage: "GraphSAGE", priority: "Combined priority", fusion: "Fusion (boosting)",
  behavior: "New-destination bursts",
};
const transitions = { new: ["reviewing"], reviewing: ["escalated", "closed"], escalated: ["closed"], closed: ["reviewing"] };
const evidenceNames = {
  account_destination_count_7d: "Account → destination accesses (7 d)",
  source_destination_count_7d: "Source → destination accesses (7 d)",
  source_novel_destinations_10m: "New destinations from source (10 min)",
  source_expected_accesses_10m: "Expected source accesses (10 min)",
  account_novel_destinations_10m: "New destinations for account (10 min)",
  account_distinct_destinations_10m: "Account distinct destinations (10 min)",
  source_distinct_destinations_10m: "Source host distinct destinations (10 min)",
  destination_distinct_sources_10m: "Hosts reaching destination (10 min)",
  destination_distinct_accounts_10m: "Accounts reaching destination (10 min)",
  account_destination_recency_s: "Seconds since last account → destination access",
  complete_7d_history: "Complete 7-day history",
  authentication_count: "Authentications in window",
  process_count: "Scored process starts",
  process_surprise_max: "Max process surprise (nats)",
  process_surprise_mean: "Mean process surprise (nats)",
  process_oov_rate: "Out-of-vocabulary process rate",
  dns_queries: "DNS queries",
  dns_distinct_targets: "Distinct DNS targets",
  flow_out_count: "Outgoing flows available",
  flow_in_count: "Incoming flows available",
  flow_out_bytes: "Outgoing bytes",
  flow_in_bytes: "Incoming bytes",
  flow_distinct_peers: "Distinct network peers",
};
let reports = [];
let page = 1;
let selected = null;
let generation = 0;
let detailGeneration = 0;

function element(tag, value) {
  const node = document.createElement(tag);
  if (value !== undefined) node.textContent = value;
  return node;
}

async function request(path, options) {
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "The operation could not be completed");
  return data;
}

function status(error) {
  $("status").textContent = error ? error.message : "";
}

function options(select, values) {
  select.replaceChildren(...values.map(([id, label]) => {
    const option = element("option", label);
    option.value = id;
    return option;
  }));
}

function path(id) {
  return `/api/runs/${$("run").value}/alerts${id ? "/" + id : ""}`;
}

function excerpt(value) {
  if (value === null || value === undefined) return "—";
  if (typeof value === "number") return locale.format(value);
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (Array.isArray(value)) return value.map(excerpt).join(" / ");
  return value;
}

function evaluation(report, detector) {
  const section = $("evaluation");
  section.replaceChildren();
  const grouped = $("view").value !== "windows";
  const rows = ((grouped ? report.episode_coverage : report.coverage) || []).filter(
    (row) => row.phase === "test" && (row.detector === detector || row.detector === "rarity"),
  );
  if (!rows.length) {
    section.append(element("p", "No test evaluation has been published for this detector."));
    return;
  }
  const table = element("table");
  const header = element("tr");
  for (const label of ["Detector", grouped ? "Episodes/day" : "Alerts/day", "Keys recovered", "Recall", "Daily mean recall"]) {
    header.append(element("th", label));
  }
  const head = element("thead");
  head.append(header);
  const body = element("tbody");
  for (const row of rows) {
    const tr = element("tr");
    const coverage = row.coverage === null ? "No labels" : `${excerpt(100 * row.coverage)} %`;
    const daily = row.macro_day_coverage == null ? "—" : `${excerpt(100 * row.macro_day_coverage)} %`;
    for (const value of [
      models[row.detector] || row.detector, row.budget,
      `${row.recovered} / ${row.reference_keys}`, coverage, daily,
    ]) tr.append(element("td", value));
    body.append(tr);
  }
  table.append(head, body);
  const scroll = element("div");
  scroll.className = "scroll";
  scroll.append(table);
  section.append(scroll);
  if (report.replay_scenario) {
    section.append(element("p", `Replay scenario: ${report.replay_scenario.name}`));
  }
}

function readout(parent, values) {
  const dl = element("dl");
  dl.className = "readout";
  for (const [label, value] of values) dl.append(element("dt", label), element("dd", excerpt(value)));
  parent.append(dl);
}

async function loadRuns() {
  reports = await request("/api/runs");
  options($("run"), reports.map((report) => [report.run_id, `${report.profile} · ${report.run_id.slice(0, 8)}`]));
  const preferred = new URLSearchParams(location.search).get("run");
  if (reports.some((report) => report.run_id === preferred)) $("run").value = preferred;
  if (!reports.length) return status(new Error("No runs have been published yet."));
  await loadRun();
}

async function loadRun() {
  const report = reports.find((r) => r.run_id === $("run").value);
  if (!report) return;
  selected = null;
  detailGeneration++;
  $("detail").replaceChildren(element("h2", "Alert detail"),
    element("p", "Select a destination in the queue to see its evidence."));
  $("total").textContent = excerpt(report.auth.accepted);
  $("labels").textContent = excerpt(report.matched_label_keys);
  $("detectors").textContent = excerpt(report.detectors?.length || 0);
  const missing = (report.missing_telemetry || []).map((name) => ({proc: "processes", dns: "DNS", flows: "flows"}[name]));
  $("subtitle").textContent = missing.length ? `Missing sources: ${missing.join(", ")}` : "Authentication, processes, DNS and flows";
  const detectors = report.detectors || [];
  $("view").options[0].disabled = !report.episode_coverage?.length;
  $("view").value = report.episode_coverage?.length ? "episodes" : "windows";
  options($("detector"), detectors.map((key) => [key, models[key] || key]));
  const preferred = report.benchmark?.preferred_detector;
  $("detector").value = detectors.includes(preferred) ? preferred : detectors[0] || "";
  const reviewBudget = report.benchmark?.budget ?? 50;
  const rows = $("view").value === "episodes" ? report.episode_coverage : report.coverage;
  const coverage = rows?.find((row) => row.phase === "test"
    && row.detector === $("detector").value && row.budget === reviewBudget);
  if (coverage?.coverage !== undefined && coverage.coverage !== null) {
    const unit = $("view").value === "episodes" ? "episodes" : "windows";
    $("subtitle").textContent += ` · Test: ${coverage.recovered}/${coverage.reference_keys} keys at ${reviewBudget} ${unit} per day`;
  }
  evaluation(report, $("detector").value);
  page = 1;
  await loadAlerts();
  const linked = new URLSearchParams(location.search).get("alert");
  if (linked && /^[0-9a-f]{24}$/.test(linked) && reports[0]?.run_id) await selectAlert(linked);
}

async function loadAlerts() {
  const requestId = ++generation;
  const query = new URLSearchParams({
    page, detector: $("view").value === "sample" ? "" : $("detector").value,
    phase: $("view").value === "sample" ? "test" : $("phase").value, host: $("host").value,
    state: $("state").value, view: $("view").value,
  });
  $("export").href = `${path()}.csv?${query}`;
  const result = await request(`${path()}?${query}`);
  if (requestId !== generation) return;
  const tbody = $("alerts");
  tbody.replaceChildren();
  for (const alert of result.items) {
    const tr = element("tr");
    if (alert.id === selected) tr.className = "selected";
    const button = element("button", alert.destination_host);
    button.type = "button";
    button.addEventListener("click", () => selectAlert(alert.id).catch(status));
    const host = element("td");
    host.append(button);
    tr.append(element("td", alert.rank), host, element("td", alert.day),
      element("td", names[alert.state] || alert.state));
    tbody.append(tr);
  }
  if (!result.items.length) {
    const row = element("tr");
    const cell = element("td", "No alerts match these filters.");
    cell.colSpan = 4;
    row.append(cell);
    tbody.append(row);
  }
  $("pagination").textContent = `${result.page} / ${Math.max(1, Math.ceil(result.count / 50))}`;
  $("prev").disabled = page <= 1;
  $("next").disabled = page * 50 >= result.count;
  const summary = $("review-summary");
  summary.textContent = "";
  if ($("view").value === "sample") {
    const review = await request(`/api/runs/${$("run").value}/review-summary`);
    if (requestId !== generation) return;
    const share = review.investigable_share === null ? "" : ` · Worth investigating: ${excerpt(100 * review.investigable_share)} %`;
    const elapsed = review.mean_elapsed_seconds === null ? "" : ` · Mean time to close: ${excerpt(review.mean_elapsed_seconds)} s`;
    summary.textContent = `${review.closed} of ${review.sample_size} episodes closed${share}${elapsed}`;
  }
  status(null);
}

async function selectAlert(id) {
  selected = id;
  const requestId = ++detailGeneration;
  const detail = await request(path(id));
  if (requestId !== detailGeneration) return;
  renderDetail(detail);
  await loadAlerts();
}

function renderDetail(alert) {
  const panel = $("detail");
  panel.replaceChildren(element("h2", alert.destination_host));
  const episode = alert.evidence.episode;
  readout(panel, [
    ["Detector", models[alert.detector] || alert.detector], ["Score", alert.score],
    ["Day / rank", `${alert.day} / ${alert.rank}`],
    ["Window", `${alert.window_start}–${alert.window_end} s`], ["State", names[alert.state]],
  ]);
  panel.append(element("h3", "Observed authentication"));
  const event = alert.event;
  readout(panel, [
    ["Account", event.source_account], ["Source host", event.source_host],
    ["Logon type", event.logon_type], ["Result", event.result],
    ["Second / source row", `${event.time} / ${event.row_number}`],
  ]);
  if (Object.keys(alert.additional_fields || {}).length) {
    panel.append(element("h3", "Additional authentication fields"));
    readout(panel, Object.entries(alert.additional_fields));
  }
  panel.append(element("h3", "Window evidence"));
  const { signals = {}, telemetry = {}, graph_relations = [], signal_percentiles = {}, episode: _, ...context } = alert.evidence;
  readout(panel, Object.entries({ ...context, ...telemetry }).map(([key, value]) => [evidenceNames[key] || key, value]));
  if (Object.keys(signals).length) {
    panel.append(element("h3", "Scores by signal"));
    readout(panel, Object.entries(signals).map(([key, value]) => [models[key] || key, value]));
  }
  if (Object.keys(signal_percentiles).length) {
    const channelNames = { isolation: models.isolation_forest, graph: models.graphsage, behavior: models.behavior };
    panel.append(element("h3", "Reference percentiles"));
    readout(panel, Object.entries(signal_percentiles).map(([name, value]) => [
      channelNames[name] || name, `${excerpt(100 * value)} %`,
    ]));
  }
  if (graph_relations.length) {
    panel.append(element("h3", "Graph relations before the access"));
    const list = element("ul");
    for (const edge of graph_relations) {
      list.append(element("li", `${edge.node} → ${edge.neighbor} · ${edge.relation} · last seen at ${edge.last_seen} s`));
    }
    panel.append(list);
  }
  if (episode) {
    panel.append(element("h3", "Episode timeline"));
    readout(panel, [["Source host", episode.source_host], ["Account", episode.account],
      ["Destinations", episode.destinations.length], ["Available at", `${episode.available_at} s`]]);
    const list = element("ul");
    for (const block of episode.timeline) {
      const row = element("li", `${block.start} s · ${block.count} destinations`);
      const witnesses = element("ul");
      for (const item of block.witnesses) {
        witnesses.append(element("li", `${item.destination} · ${item.time} s · row ${item.row}`));
      }
      row.append(witnesses);
      list.append(row);
    }
    panel.append(list);
  }
  panel.append(element("h3", "Review"));
  const form = element("form");
  const mode = element("select");
  mode.setAttribute("aria-label", "New state");
  options(mode, transitions[alert.state].map((state) => [state, names[state]]));
  const note = element("textarea");
  note.placeholder = "Review note";
  note.setAttribute("aria-label", "Note");
  note.required = true;
  note.maxLength = 2000;
  const disposition = element("select");
  disposition.setAttribute("aria-label", "Closing disposition");
  options(disposition, [["", "Closing disposition"], ...Object.entries(dispositions)]);
  const showDisposition = () => {
    disposition.hidden = mode.value !== "closed";
    disposition.required = !disposition.hidden;
  };
  mode.addEventListener("change", showDisposition);
  showDisposition();
  const save = element("button", "Save review");
  form.append(mode, disposition, note, save);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    save.disabled = true;
    try {
      const updated = await request(`${path(alert.id)}/reviews`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Review-Token": alert.csrf },
        body: JSON.stringify({ state: mode.value, note: note.value,
          disposition: mode.value === "closed" ? disposition.value : null }),
      });
      if (selected === alert.id) renderDetail(updated);
      await loadAlerts();
    } catch (error) {
      status(error);
      save.disabled = false;
    }
  });
  panel.append(form);
  if (alert.history.length) {
    const list = element("ul");
    for (const item of [...alert.history].reverse()) {
      const classification = item.disposition ? ` · ${dispositions[item.disposition]}` : "";
      list.append(element("li", `${item.created_at} UTC · ${names[item.state]}${classification} · ${item.note}`));
    }
    panel.append(list);
  }
}

$("run").addEventListener("change", () => loadRun().catch(status));
for (const id of ["view", "detector", "phase", "state", "host"]) {
  $(id).addEventListener(id === "host" ? "input" : "change", () => {
    page = 1;
    if (id === "detector" || id === "view") {
      const report = reports.find((r) => r.run_id === $("run").value);
      if (report) evaluation(report, $("detector").value);
    }
    loadAlerts().catch(status);
  });
}
$("prev").addEventListener("click", () => { if (page > 1) --page; loadAlerts().catch(status); });
$("next").addEventListener("click", () => { ++page; loadAlerts().catch(status); });
loadRuns().catch(status);
