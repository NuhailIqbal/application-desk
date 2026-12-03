"use strict";

const $ = (id) => document.getElementById(id);
const stages = {
  applied: "Applied", replied: "Replied", interview: "Interview", offer: "Offer",
  accepted: "Accepted", rejected: "Rejected", withdrawn: "Withdrawn",
};
const terminal = new Set(["accepted", "rejected", "withdrawn"]);
const pkt = "Asia/Karachi";
const timeFmt = new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeStyle: "short", timeZone: pkt });
const dayFmt = new Intl.DateTimeFormat("en-GB", { year: "numeric", month: "short", day: "numeric", timeZone: "UTC" });
const numeric = new Intl.NumberFormat("en");
const localIso = (value = new Date()) => new Date(+new Date(value) + 5 * 3600000).toISOString();
const today = () => localIso().slice(0, 10);
const day = (value) => value ? dayFmt.format(new Date(value + "T00:00:00Z")) : "—";
const time = (value) => value ? timeFmt.format(new Date(value)) + " PKT" : "—";
let state = { applications: [], agents: [], events: [] };
let authed = false;
let refreshing = false;

const html = (s = "") => String(s ?? "").replace(/[&<>"']/g, (char) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
})[char]);
const initials = (value) => value.trim().split(/\s+/).slice(0, 2).map((part) => part[0]).join("").toUpperCase();
const badge = (stage) => `<span class="pill ${html(stage)}">${html(stages[stage])}</span>`;
const options = (values, selected) => Object.entries(values).map(([key, label]) =>
  `<option value="${html(key)}" ${selected === key ? "selected" : ""}>${html(label)}</option>`).join("");

async function api(path, method = "GET", body) {
  const opt = { method, headers: { "X-Desk-Client": "dashboard" } };
  if (body !== undefined) {
    opt.headers["Content-Type"] = "application/json";
    opt.body = JSON.stringify(body);
  }
  const result = await fetch(path, opt);
  const data = await result.json();
  if (!result.ok) {
    const message = Array.isArray(data.detail)
      ? data.detail.map(({loc,msg}) => loc.slice(1).join(".") + " " + msg).join("; ")
      : data.detail;
    const error = new Error(message || "The request failed.");
    error.status = result.status;
    throw error;
  }
  return data;
}

function notify(message, error = false) {
  const el = $("notice");
  el.textContent = message;
  el.hidden = !message;
  el.classList.toggle("error", error);
}

function salary(item) {
  const { salary_min: low, salary_max: high, currency, pay_period: period } = item;
  if (!low && !high) return '<span class="muted">Not listed</span>';
  const amounts = low && high && low !== high ? numeric.format(low) + "–" + numeric.format(high)
    : (!low ? "Up to " : !high ? "From " : "") + numeric.format(low || high);
  return `<strong>${html(currency)} ${html(amounts)}</strong><small>Per ${html(period)}</small>`;
}

function renderMetrics() {
  const count = Object.fromEntries(Object.keys(stages).map((stage) => [stage, 0]));
  state.applications.forEach(({ stage }) => { count[stage] += 1; });
  const stats = [
    ["Tracked", state.applications.length, "▤", "violet"],
    ["Awaiting response", count.applied, "◷", "blue"],
    ["At interview", count.interview, "◇", "amber"],
    ["Open offers", count.offer, "✓", "green"],
  ];
  $("metrics").innerHTML = stats.map(([name,value,icon,tone]) => `<div class="metric">
    <span>${name}</span><b>${value}</b><span class="metric-icon ${tone}" aria-hidden="true">${icon}</span></div>`).join("");
  const groups = [
    ["applied","Applied",count.applied], ["replied","Replied",count.replied],
    ["interview","Interview",count.interview], ["offer","Offer / accepted",count.offer+count.accepted],
    ["rejected","Rejected",count.rejected], ["withdrawn","Withdrawn",count.withdrawn],
  ];
  $("pipeline").innerHTML = '<div aria-hidden="true" class="pipeline-bar">' +
    groups.filter(([, , statusCount]) => statusCount).map(([stage,, statusCount]) =>
      `<span class="${stage}" style="flex:${statusCount}"></span>`).join("") +
    '</div><div class="pipeline-legend">' + groups.map(([stage,name,value]) =>
      `<div class="legend-row ${stage}"><span class="dot" aria-hidden="true"></span>${name}<b>${value}</b></div>`).join("") + "</div>";
}

function renderPaySummary() {
  const groups = new Map();
  for (const item of state.applications) {
    if (!item.salary_min && !item.salary_max) continue;
    const key = item.currency + "/" + item.pay_period;
    const group = groups.get(key) || {currency:item.currency, period:item.pay_period, low:Infinity, high:0, count:0};
    group.low = Math.min(group.low, item.salary_min || item.salary_max);
    group.high = Math.max(group.high, item.salary_max || item.salary_min);
    group.count += 1;
    groups.set(key,group);
  }
  $("pay-summary").innerHTML = groups.size ? [...groups.values()].map(({currency,period,low,high,count}) =>
    `<div class="pay-row"><div><strong>${html(currency)} ${numeric.format(low)}${low === high ? "" : "–" + numeric.format(high)}</strong>
    <small>Per ${html(period)}</small></div><span>${count} listing${count === 1 ? "" : "s"}</span></div>`).join("")
    : '<p class="muted">Salary ranges appear when a listing includes pay.</p>';
}

function renderAttention() {
  const queue = [];
  const current = today();
  for (const item of state.applications) {
    if (terminal.has(item.stage)) continue;
    if (item.stage === "offer") queue.push({item, label:"Review offer", icon:"✓", when:"Open offer", order:current});
    else if (item.interview_at && +new Date(item.interview_at) >= Date.now()) queue.push({
      item, label:"Interview scheduled", icon:"◇", when:time(item.interview_at), order:localIso(item.interview_at),
    });
    else if (item.follow_up_on) queue.push({
      item, label:"Follow up", icon:"◷", when:day(item.follow_up_on),
      order:item.follow_up_on, overdue:item.follow_up_on < current,
    });
    else if (item.stage === "replied") queue.push({item, label:"Review employer reply", icon:"↳", when:"Reply received", order:current});
  }
  queue.sort((a,b) => a.order.localeCompare(b.order));
  $("attention-count").textContent = queue.length + " open";
  $("attention-list").innerHTML = queue.length ? queue.map(({ item,label,icon,when,overdue }) => `
    <button class="attention-row" data-open="${item.id}">
      <span class="attention-type" aria-hidden="true">${icon}</span>
      <span class="attention-copy"><strong>${html(label)} · ${html(item.company)}</strong><small>${html(item.role)}</small></span>
      <span class="attention-date ${overdue ? "overdue" : ""}">${overdue ? "Overdue · " : ""}${html(when)}</span>
    </button>`).join("") : '<p class="empty">No open follow-ups or interviews.</p>';
}

function renderApplications() {
  const search = $("search").value.trim().toLowerCase();
  const stage = $("stage-filter").value, agent = $("agent-filter").value;
  const shown = state.applications.filter((item) =>
    (!stage || item.stage === stage) && (!agent || String(item.agent_id || "manual") === agent)
    && (!search || [item.company,item.role,item.location,item.source].some((value) => value?.toLowerCase().includes(search))));
  $("filter-count").textContent = `${shown.length} of ${state.applications.length} tracked`;
  $("application-list").innerHTML = shown.length ? shown.map((item) => `
    <tr class="table-row">
      <td><div class="company"><span class="avatar" aria-hidden="true">${html(initials(item.company))}</span>
        <div><button class="table-title" data-open="${item.id}" aria-label="${html(item.company)} · ${html(item.role)}">${html(item.company)}</button><small>${html(item.role)}</small></div></div></td>
      <td>${badge(item.stage)}</td><td class="salary">${salary(item)}</td>
      <td>${html(item.source)}</td><td class="row-date">${html(day(item.applied_on))}</td>
    </tr>`).join("") : '<tr><td colspan="5" class="empty">No applications match these filters.</td></tr>';
}

function activity(event, details = false) {
  const item = state.applications.find(({id}) => id === event.app_id);
  const action = !event.previous_stage ? "Application logged"
    : event.previous_stage !== event.stage ? stages[event.previous_stage] + " → " + stages[event.stage]
    : "Details updated";
  return `<div class="activity-row"><span class="avatar" aria-hidden="true">${html(initials(event.actor))}</span>
    <div class="activity-copy"><strong>${html(action)}${!details && item ? " · " + html(item.company) : ""}</strong>
    <small>${html(event.actor)}</small><p>${html(event.note)}</p></div><time datetime="${html(event.created_at)}">${html(time(event.created_at))}</time></div>`;
}

function renderAgents() {
  $("agent-list").innerHTML = state.agents.length ? state.agents.map((agent) => {
    const count = state.applications.filter(({agent_id}) => agent_id === agent.id).length;
    return `<div class="agent-row"><span class="avatar">${html(initials(agent.name))}</span>
      <div class="agent-copy"><strong>${html(agent.name)}</strong><small>${count} applications · ${agent.active ? "Key active" : "Key revoked"}</small></div>
      <button class="button secondary" data-rotate="${agent.id}">${agent.active ? "Rotate" : "Enable"}</button>
      ${agent.active ? `<button class="button secondary" data-revoke="${agent.id}">Revoke</button>` : ""}</div>`;
  }).join("") : '<p class="empty">Add an agent to issue its first API key.</p>';
  $("sidebar-agents").innerHTML = state.agents.filter((agent) => agent.active).slice(0,4).map(({name}) =>
    `<div class="side-agent"><span class="avatar" aria-hidden="true">${html(initials(name))}</span>${html(name)}</div>`).join("");
  const value = $("agent-filter").value;
  const sources = {manual:"Manual"};
  state.agents.forEach(({id,name}) => { sources[id] = name; });
  $("agent-filter").innerHTML = '<option value="">All sources</option>' + options(sources, value);
}

function render() {
  $("mode").textContent = state.demo ? "Portfolio demo · sample data" : "Private workspace";
  $("logout").hidden = Boolean(state.demo);
  renderAgents();
  renderMetrics();
  renderPaySummary();
  renderAttention();
  renderApplications();
  $("activity-list").innerHTML = state.events.length ? state.events.map((event) => activity(event)).join("")
    : '<p class="empty">Application changes will appear here.</p>';
}

async function refresh(force = false) {
  if (refreshing && !force) return;
  refreshing = true;
  try {
    state = await api("/api/state");
    authed = true;
    $("signin").hidden = true;
    $("desk").hidden = false;
    render();
  } catch (error) {
    if (error.status !== 401) throw error;
    authed = false;
    state = { applications: [], agents: [], events: [] };
    render();
    $("desk").hidden = true;
    $("signin").hidden = false;
  } finally {
    refreshing = false;
  }
}

function openDialog(title, subtitle, content) {
  $("dialog-content").innerHTML = `<header class="dialog-head"><div><h2 id="dialog-title">${html(title)}</h2><p>${html(subtitle)}</p></div>
    <button class="icon-button" data-close aria-label="Close dialog">×</button></header><div class="dialog-body">${content}</div>`;
  $("dialog").setAttribute("aria-labelledby", "dialog-title");
  if (!$("dialog").open) $("dialog").showModal();
}

function payFields(item = {}) {
  return `<label>Salary minimum <input name="salary_min" type="number" min="1" max="1000000000" value="${html(item.salary_min)}"></label>
    <label>Salary maximum <input name="salary_max" type="number" min="1" max="1000000000" value="${html(item.salary_max)}"></label>
    <label>Currency <input name="currency" placeholder="USD" maxlength="3" pattern="[a-zA-Z]{3}" value="${html(item.currency)}"></label>
    <label>Pay period <select name="pay_period"><option value="">Select period</option>${options({hour:"Hourly",month:"Monthly",year:"Yearly"},item.pay_period)}</select></label>`;
}

const formEnd = (label) => `<div class="form-footer"><p class="form-error" role="alert"></p><button class="button primary" type="submit">${label}</button></div>`;
const formValue = (data, name) => String(data.get(name) || "").trim() || null;
function formPay(data) {
  return {
    salary_min: formValue(data,"salary_min") ? Number(data.get("salary_min")) : null,
    salary_max: formValue(data,"salary_max") ? Number(data.get("salary_max")) : null,
    currency: formValue(data,"currency")?.toUpperCase() || null,
    pay_period: formValue(data,"pay_period"),
  };
}

function formAction(id, handler) {
  $(id).addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const submit = form.querySelector('button[type="submit"]');
    submit.disabled = true;
    form.querySelector(".form-error").textContent = "";
    try { await handler(new FormData(form)); }
    catch (error) { form.querySelector(".form-error").textContent = error.message; }
    finally { submit.disabled = false; }
  });
}

function newApplication() {
  openDialog("Log application", "Add an application you submitted yourself.", `
    <form id="application-form"><div class="form-grid">
      <label>Company <input name="company" autocomplete="organization" required maxlength="120"></label>
      <label>Role <input name="role" required maxlength="120"></label>
      <label>Location <input name="location" maxlength="120" placeholder="Lahore or worldwide"></label>
      <label>Work arrangement <select name="arrangement">${options({unknown:"Unspecified",remote:"Remote",hybrid:"Hybrid",onsite:"On-site"},"unknown")}</select></label>
      <label>Application date <input name="applied_on" type="date" value="${today()}"></label>
      <label>Job link <input name="url" type="url" placeholder="https://…"></label>
      <label class="span">Application summary <textarea name="summary" required maxlength="2000"></textarea></label>
      ${payFields()}
    </div>${formEnd("Save application")}</form>`);
  formAction("application-form", async (data) => {
    const item = { ...formPay(data) };
    for (const field of ["company","role","location","arrangement","applied_on","url","summary"]) item[field] = formValue(data,field);
    await api("/api/applications", "POST", item);
    $("dialog").close();
    await refresh(true);
    notify("Application logged.");
  });
}

async function applicationDetail(appId) {
  const item = state.applications.find(({id}) => id === appId);
  if (!item) return;
  const history = await api("/api/applications/" + item.id + "/events");
  openDialog(item.company, [item.role, item.source, item.location, item.arrangement === "unknown" ? null : item.arrangement].filter(Boolean).join(" · "), `
    ${item.url ? `<p><a href="${html(item.url)}" target="_blank" rel="noopener">Open job listing ↗</a></p>` : ""}
    ${item.interview_at ? `<p><a href="/api/applications/${item.id}/interview.ics" download>Download calendar event ↓</a></p>` : ""}
    <form id="update-form"><div class="form-grid">
      <label class="span">Application summary <textarea name="summary" required maxlength="2000">${html(item.summary)}</textarea></label>
      <label>Outcome <select name="stage">${options(stages,item.stage)}</select></label>
      <label>Follow-up date <input name="follow_up_on" type="date" value="${html(item.follow_up_on)}"></label>
      <label class="span">Interview time (PKT) <input name="interview_at" type="datetime-local" value="${item.interview_at ? localIso(item.interview_at).slice(0,16) : ""}"></label>
      ${payFields(item)}
      <label class="span">Activity note <textarea name="note" maxlength="1000" placeholder="What did the employer say?"></textarea></label>
    </div>${formEnd("Save changes")}</form>
    <section class="detail-timeline"><h3>History</h3>${history.map((event) => activity(event,true)).join("")}</section>`);
  formAction("update-form", async (data) => {
    const interview = formValue(data,"interview_at");
    await api("/api/applications/" + item.id, "PATCH", {
      ...formPay(data), stage: formValue(data,"stage"), expected_stage: item.stage, expected_updated_at: item.updated_at,
      summary: formValue(data,"summary"), follow_up_on: formValue(data,"follow_up_on"),
      interview_at: interview ? interview + ":00+05:00" : null, note: formValue(data,"note") || "",
    });
    $("dialog").close();
    await refresh(true);
    notify(item.company + " updated.");
  });
}

function showKey(agent) {
  openDialog(agent.name, "Copy this key into the agent’s secret settings. It is shown once.", `
    <div class="key-box"><code id="issued-key">${html(agent.key)}</code></div>
    <div class="actions"><button id="copy-key" class="button primary">Copy key</button><button data-close class="button secondary">Done</button></div>
    <p id="key-feedback" role="status"></p>`);
  $("copy-key").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText($("issued-key").textContent);
      $("key-feedback").textContent = "Copied.";
    } catch {
      $("key-feedback").textContent = "Select the key above and copy it manually.";
    }
  });
}

function newAgent() {
  openDialog("Add agent", "Give each agent its own name and API key.", `
    <form id="agent-form"><label>Agent name<input name="name" required maxlength="120" placeholder="Muse agent"></label>
    ${formEnd("Create key")}</form>`);
  formAction("agent-form", async (data) => {
    const agent = await api("/api/agents","POST",{ name: formValue(data,"name") });
    await refresh(true);
    showKey(agent);
  });
}

function confirmAgent(id, action) {
  const target = state.agents.find((item) => item.id === id);
  const verb = action === "revoke" ? "Revoke" : target.active ? "Rotate" : "Enable";
  openDialog(verb + " key", target.name, `<form id="confirm-form">
    <p>${action === "revoke" ? "The agent will lose API access immediately." : "A new key will be shown once. Any previous key will stop working."}</p>
    ${formEnd(verb + " key")}</form>`);
  formAction("confirm-form", async () => {
    const result = await api("/api/agents/" + id + "/" + action,"POST");
    await refresh(true);
    if (action === "rotate") showKey(result);
    else { $("dialog").close(); notify("Agent key revoked."); }
  });
}

const setup = `Report actual submissions and employer updates to my Application Desk.
API base: ${window.location.origin}
Keep the API key in your secret settings and send it as Authorization: Bearer <key>.
Use a stable external_id for each application. PUT /api/agent/applications/{external_id} with JSON:
{"company":"Example Company","role":"Integration Engineer","summary":"Submitted a tailored CV.","arrangement":"remote","currency":"USD","salary_min":1800,"salary_max":2400,"pay_period":"month"}
Omit salary fields when pay is undisclosed.
For an update use PATCH on the same URL with a unique request_id and the outcome:
{"request_id":"event-001","stage":"interview","interview_at":"2026-12-15T14:00:00+05:00","note":"Employer confirmed a technical screen."}
Reuse the same request_id on retries. Use GET /api/agent/applications to check your own records.
Only report events you have evidence for. Keep employer messages and private details out of the application summary.`;

function selectView(view) {
  $("overview").hidden = view !== "applications";
  $("activity-view").hidden = view !== "activity";
  $("agents-view").hidden = view !== "agents";
  document.querySelectorAll("[data-view]").forEach((button) => {
    const active = button.dataset.view === view;
    button.classList.toggle("active", active);
    if (active) button.setAttribute("aria-current","page");
    else button.removeAttribute("aria-current");
  });
  notify("");
}

$("stage-filter").innerHTML += options(stages,"");
$("workspace-date").textContent = new Intl.DateTimeFormat("en-GB", { dateStyle:"full",timeZone:pkt }).format(new Date()) + " · PKT";
for (const id of ["search","stage-filter","agent-filter"]) $(id).addEventListener("input",renderApplications);
$("new-application").addEventListener("click",newApplication);
$("new-agent").addEventListener("click",newAgent);
$("refresh").addEventListener("click", () => refresh(true).then(() => notify("Workspace refreshed.")).catch((error) => notify(error.message,true)));
$("dialog").addEventListener("close", () => { $("dialog-content").replaceChildren(); });
document.addEventListener("click", (event) => {
  const target = event.target.closest("button[data-view], button[data-open], button[data-close], button[data-rotate], button[data-revoke]");
  if (!target) return;
  if (target.dataset.view) selectView(target.dataset.view);
  if (target.hasAttribute("data-close")) $("dialog").close();
  if (target.dataset.open) applicationDetail(Number(target.dataset.open)).catch((error) => notify(error.message,true));
  if (target.dataset.rotate) confirmAgent(Number(target.dataset.rotate),"rotate");
  if (target.dataset.revoke) confirmAgent(Number(target.dataset.revoke),"revoke");
});
$("copy-setup").addEventListener("click", async () => {
  try { await navigator.clipboard.writeText(setup); notify("Agent setup instructions copied."); }
  catch { openDialog("Agent setup instructions","Copy the instructions below.",`<pre class="key-box" style="white-space:pre-wrap">${html(setup)}</pre>`); }
});
$("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await api("/api/session","POST",{token:new FormData(event.currentTarget).get("token")});
    $("login-form").reset();
    await refresh(true);
  } catch (error) { $("login-feedback").textContent = error.message; }
});
$("logout").addEventListener("click", async () => {
  try { await api("/api/session","DELETE"); selectView("applications"); await refresh(true); }
  catch (error) { notify(error.message,true); }
});
refresh().catch((error) => { $("signin").hidden = false; $("login-feedback").textContent = error.message; });
setInterval(() => {
  if (authed && !$("dialog").open && !document.hidden) refresh().catch((error) => notify(error.message,true));
}, 20000);
