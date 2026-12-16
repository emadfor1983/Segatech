const state = { scan: null, verifications: [], challenge: null };

const $ = (id) => document.getElementById(id);

async function api(path, options) {
  const response = await fetch(path, options);
  const text = await response.text();
  const body = text ? JSON.parse(text) : null;
  if (!response.ok) {
    const detail = body && body.detail;
    const reasons = detail && detail.reasons_ar;
    const message = Array.isArray(reasons) ? reasons.join(" ") : (typeof detail === "string" ? detail : "الطلب ما مشي");
    const error = new Error(message);
    error.status = response.status;
    error.body = body;
    throw error;
  }
  return body;
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

function show(tab) {
  document.querySelectorAll(".tab").forEach((button) => {
    button.classList.toggle("active", button.dataset.tab === tab);
  });
  document.querySelectorAll(".panel").forEach((panel) => {
    panel.hidden = panel.id !== `panel-${tab}`;
  });
  if (tab === "report") loadReport();
  if (tab === "audit") loadAudit();
  if (tab === "repair") renderRepair();
  if (tab === "clear") renderClear();
}

async function loadScenarios() {
  const rows = await api("/api/scenarios");
  const select = $("scenario");
  rows.forEach((row) => {
    const option = document.createElement("option");
    option.value = row.id;
    option.textContent = row.title_ar;
    select.appendChild(option);
  });
  select.value = "evap_cap";
}

async function connect() {
  if ($("connect").disabled) return;
  const hadScan = state.scan !== null;
  let opened = false;
  $("connect").disabled = true;
  $("scan").disabled = true;
  try {
  await api("/api/session/symptom", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text: $("symptom").value }),
  });
  await api("/api/session/powertrain", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ value: $("powertrain").value }),
  });
  await api("/api/session", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ scenario: $("scenario").value }),
  });
  opened = true;
  $("scan").disabled = false;
  state.scan = null;
  state.verifications = [];
  state.challenge = null;
  $("panel-scan").replaceChildren(el("p", null, "متصلة. اضغط افحص."));
  } finally {
    $("connect").disabled = false;
    $("scan").disabled = !(opened || hadScan);
  }
}

async function scan() {
  if ($("scan").disabled) return;
  $("connect").disabled = true;
  $("scan").disabled = true;
  try {
  await api("/api/session/symptom", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text: $("symptom").value }),
  });
  await api("/api/session/powertrain", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ value: $("powertrain").value }),
  });
  state.scan = await api("/api/session/scan", { method: "POST" });
  const session = await api("/api/session");
  state.verifications = session.verifications;
  renderScan();
  show("scan");
  } finally {
    $("connect").disabled = false;
    $("scan").disabled = false;
  }
}

function renderScan() {
  const scan = state.scan;
  const panel = $("panel-scan");
  panel.replaceChildren();
  if (!scan) {
    panel.appendChild(el("p", null, "لسا ما في فحص."));
    return;
  }
  $("identity").hidden = false;
  $("vin").textContent = scan.vin;
  $("gateway").textContent = scan.gateway.state === "present" ? "بوابة 0x33" : scan.gateway.detail_ar;
  $("standing").textContent = scan.standing_warning_ar;

  scan.warnings_ar.forEach((warning) => panel.appendChild(el("p", "warn", warning)));

  const stamp = el("p", `stamp ${scan.gateway.state}`, scan.gateway.detail_ar);
  panel.appendChild(stamp);

  const codes = scan.stored.length ? scan.stored : [];
  if (!codes.length && !scan.pending.length && !(scan.permanent || []).length) {
    panel.appendChild(el("p", "ok", "ما في كود مخزّن ولا معلّق ولا دائم."));
  }
  codes.forEach((code) => panel.appendChild(codeCard(code, "مخزّن")));
  scan.pending.forEach((code) => {
    if (!codes.some((item) => item.code === code.code)) panel.appendChild(codeCard(code, "معلّق"));
  });
  (scan.permanent || []).forEach((code) => panel.appendChild(codeCard(code, "دائم")));

  const live = el("div", "card");
  live.appendChild(el("h2", null, "قراءات طلبها الوكيل"));
  scan.pids.forEach((pid) => {
    live.appendChild(el("p", null, `${pid.name_ar}: ${pid.value} ${pid.unit}`));
  });
  panel.appendChild(live);

  if (scan.freeze.length) {
    const frame = el("div", "card");
    frame.appendChild(el("h2", null, `لقطة التجمد ${scan.freeze[0].code}`));
    Object.entries(scan.freeze[0].values).forEach(([name, value]) => {
      frame.appendChild(el("p", null, `${name}: ${value}`));
    });
    panel.appendChild(frame);
  }

  const mode = el("div", "card");
  mode.appendChild(el("h2", null, "Mode 06"));
  if (!scan.mode06.length) mode.appendChild(el("p", null, "ما في فحوصات."));
  scan.mode06.forEach((test) => {
    const hot = test.value > test.limit ? "warn" : "";
    mode.appendChild(el("p", hot, `${test.name_ar}: ${test.value} / حد ${test.limit}`));
  });
  panel.appendChild(mode);

  scan.insights.forEach((insight) => {
    const card = el("div", "card");
    card.appendChild(el("h3", null, insight.title_ar));
    card.appendChild(el("p", null, insight.detail_ar));
    panel.appendChild(card);
  });

  const ready = el("div", "card");
  ready.appendChild(el("h2", null, scan.clear_ready ? "المسح صار ممكن بعد التأكيد" : "المسح مو جاهز"));
  scan.clear_blockers_ar.forEach((reason) => ready.appendChild(el("p", null, reason)));
  panel.appendChild(ready);

  const trace = el("div", "card");
  trace.appendChild(el("h2", null, "شو طلب الوكيل"));
  const list = el("ol", "trace");
  scan.tool_trace.forEach((step) => list.appendChild(el("li", null, step)));
  trace.appendChild(list);
  panel.appendChild(trace);
}

function codeCard(code, kind) {
  const card = el("article", "card");
  const row = el("div", "row");
  row.appendChild(el("span", "code", code.code));
  row.appendChild(el("span", `badge ${code.severity}`, severityLabel(code.severity)));
  row.appendChild(el("span", "badge", kind));
  if (code.license === "red") row.appendChild(el("span", "badge red", code.withheld ? "مخفي" : "مصدر أحمر"));
  card.appendChild(row);
  card.appendChild(el("h2", null, code.title_ar));
  card.appendChild(el("p", null, code.explanation_ar));
  card.appendChild(el("p", null, code.drive_advice_ar));
  if (code.causes_ar.length) {
    card.appendChild(el("h3", null, "الأرخص أولاً"));
    const list = el("ol");
    code.causes_ar.forEach((cause) => list.appendChild(el("li", null, cause)));
    card.appendChild(list);
  }
  card.appendChild(el("p", null, `المصدر: ${code.source}`));
  return card;
}

function severityLabel(severity) {
  if (severity === "stop") return "وقف";
  if (severity === "caution") return "بحذر";
  return "السواقة ممكنة";
}

async function renderRepair() {
  const panel = $("panel-repair");
  panel.replaceChildren();
  const scan = state.scan;
  if (!scan) {
    panel.appendChild(el("p", null, "اعمل فحص أولاً."));
    return;
  }
  const guides = scan.actions.filter((action) => action.kind === "guided_repair");
  const refers = scan.actions.filter((action) => action.kind === "refer_workshop");
  refers.forEach((action) => {
    const card = el("div", "card");
    card.appendChild(el("h2", null, action.title_ar));
    card.appendChild(el("p", null, action.detail_ar));
    panel.appendChild(card);
  });
  if (!guides.length) {
    panel.appendChild(el("p", null, "ما في إصلاح يدوي بهالفحص. إذا في تحويل للورشة، التقرير هو التسليم."));
    return;
  }
  for (const action of guides) {
    const guide = await api(`/api/repairs/${action.repair_id}`);
    const card = el("article", "card");
    card.appendChild(el("h2", null, guide.title_ar));
    card.appendChild(el("p", null, guide.summary_ar));
    const steps = el("ol", "steps");
    guide.steps_ar.forEach((step) => steps.appendChild(el("li", null, step)));
    card.appendChild(steps);
    card.appendChild(el("p", null, guide.verify_ar));
    card.appendChild(el("p", "warn", guide.stop_ar));
    const check = el("label", "check");
    const box = document.createElement("input");
    box.type = "checkbox";
    box.id = `attest-${guide.id}`;
    check.appendChild(box);
    check.appendChild(document.createTextNode("نفّذت الخطوات متل ما هي"));
    card.appendChild(check);
    const button = el("button", null, "تحقق من القراءات");
    button.type = "button";
    button.addEventListener("click", () => verifyRepair(guide.id, box.checked));
    card.appendChild(button);
    const previous = state.verifications.find((item) => item.repair_id === guide.id);
    if (previous) card.appendChild(el("p", previous.status === "failed" ? "warn" : "ok", previous.detail_ar));
    panel.appendChild(card);
  }
}

async function verifyRepair(repairId, attested) {
  $("connect").disabled = true;
  $("scan").disabled = true;
  try {
    await api(`/api/session/repairs/${repairId}/verify`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ attested }),
    });
    const session = await api("/api/session");
    state.scan = session.scan;
    state.verifications = session.verifications;
    renderScan();
    await renderRepair();
  } finally {
    $("connect").disabled = false;
    $("scan").disabled = false;
  }
}

function renderClear() {
  const panel = $("panel-clear");
  panel.replaceChildren();
  const scan = state.scan;
  if (!scan) {
    panel.appendChild(el("p", null, "اعمل فحص أولاً."));
    return;
  }
  panel.appendChild(el("h2", null, "مسح الأكواد"));
  panel.appendChild(el("p", null, "المسح عملية واحدة. ما في موافقة شاملة. بيضيع دليل التجمد والجاهزية وعدادات الاختلال."));
  if (!scan.clear_ready) {
    scan.clear_blockers_ar.forEach((reason) => panel.appendChild(el("p", "warn", reason)));
  }
  const prep = el("button", null, "اعرض المسح للتأكيد");
  prep.type = "button";
  prep.addEventListener("click", prepareClear);
  panel.appendChild(prep);
  if (!state.challenge) return;
  const card = el("div", "card");
  card.appendChild(el("p", null, state.challenge.summary_ar));
  state.challenge.risks_ar.forEach((risk) => card.appendChild(el("p", "warn", risk)));
  card.appendChild(el("p", null, `الأكواد: ${state.challenge.codes.join("، ")}`));
  card.appendChild(el("p", null, `اكتب هالجملة بحرفها: ${state.challenge.phrase}`));
  const input = document.createElement("input");
  input.type = "text";
  input.id = "phrase";
  card.appendChild(input);
  const check = el("label", "check");
  const box = document.createElement("input");
  box.type = "checkbox";
  box.id = "accepted";
  check.appendChild(box);
  check.appendChild(document.createTextNode("قرأت المخاطر، وموافقتي لهاالمسح بس"));
  card.appendChild(check);
  const go = el("button", null, "امسح الأكواد");
  go.type = "button";
  go.addEventListener("click", () => doClear(input.value, box.checked));
  card.appendChild(go);
  panel.appendChild(card);
}

async function prepareClear() {
  $("connect").disabled = true;
  $("scan").disabled = true;
  try {
    state.challenge = await api("/api/session/clear/challenge", { method: "POST" });
    renderClear();
  } catch (error) {
    state.challenge = null;
    renderClear();
    $("panel-clear").appendChild(el("p", "warn", error.message));
  } finally {
    $("connect").disabled = false;
    $("scan").disabled = state.scan === null;
  }
}

async function doClear(phrase, accepted) {
  $("connect").disabled = true;
  $("scan").disabled = true;
  try {
    const result = await api("/api/session/clear", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token: state.challenge.token, phrase, accepted }),
    });
    state.challenge = null;
    const session = await api("/api/session");
    state.scan = session.scan;
    state.verifications = session.verifications;
    renderScan();
    renderClear();
    const message = result.cleared ? "تم المسح. إذا العطل لسا موجود اللمبة بترجع." : result.reasons_ar.join(" ");
    $("panel-clear").appendChild(el("p", result.cleared ? "ok" : "warn", message));
  } catch (error) {
    state.challenge = null;
    try {
      const session = await api("/api/session");
      state.scan = session.scan;
      state.verifications = session.verifications;
      renderScan();
    } catch {
      // The follow-up read failed too. Drop the used confirmation anyway.
    }
    renderClear();
    $("panel-clear").appendChild(el("p", "warn", error.message));
  } finally {
    $("connect").disabled = false;
    $("scan").disabled = false;
  }
}

async function loadReport() {
  const panel = $("panel-report");
  panel.replaceChildren();
  if (!state.scan) {
    panel.appendChild(el("p", null, "اعمل فحص أولاً."));
    return;
  }
  const report = await api("/api/session/report");
  const sheet = el("article", "report");
  sheet.appendChild(el("h2", null, report.title_ar));
  sheet.appendChild(el("p", null, `VIN ${report.vin}`));
  sheet.appendChild(el("p", null, `العرض: ${report.symptom_ar}`));
  addList(sheet, "الأكواد", report.codes_ar);
  addList(sheet, "لقطة التجمد", report.freeze_ar);
  addList(sheet, "القياسات", report.measurements_ar);
  addList(sheet, "Mode 06", report.mode06_ar);
  addList(sheet, "ما انستبعد", report.ruled_out_ar);
  addList(sheet, "المشتبه", report.suspected_ar);
  sheet.appendChild(el("p", null, `رقم القطعة: ${report.part_number_ar}`));
  sheet.appendChild(el("p", null, `الصعوبة: ${report.difficulty_ar}`));
  report.notes_ar.forEach((note) => sheet.appendChild(el("p", null, note)));
  sheet.appendChild(el("p", null, report.footer_ar));
  panel.appendChild(sheet);
  const print = el("button", "secondary", "اطبع التقرير");
  print.type = "button";
  print.addEventListener("click", () => window.print());
  panel.appendChild(print);
}

function addList(parent, title, items) {
  parent.appendChild(el("h3", null, title));
  const list = el("ul");
  items.forEach((item) => list.appendChild(el("li", null, item)));
  parent.appendChild(list);
}

async function loadAudit() {
  const panel = $("panel-audit");
  panel.replaceChildren();
  const audit = await api("/api/audit");
  panel.appendChild(el("p", audit.ok ? "ok" : "warn", audit.detail_ar));
  if (!audit.records.length) {
    panel.appendChild(el("p", null, "السجل فاضي. المسح المرفوض أو المنفّذ بينكتب هون، والفحص لحاله ما بينكتب."));
    return;
  }
  audit.records.forEach((record) => {
    const card = el("article", "card");
    card.appendChild(el("h3", null, `${record.kind} · ${record.operation || ""}`));
    card.appendChild(el("p", null, record.ts || ""));
    if (record.vin) card.appendChild(el("p", "code", record.vin));
    if (record.reasons_ar) record.reasons_ar.forEach((reason) => card.appendChild(el("p", null, reason)));
    if (record.detail_ar) card.appendChild(el("p", null, record.detail_ar));
    if (record.codes_before) card.appendChild(el("p", null, `قبل: ${record.codes_before.join("، ")}`));
    if (record.codes_after) card.appendChild(el("p", null, `بعد: ${record.codes_after.join("، ") || "لا شيء"}`));
    panel.appendChild(card);
  });
}

document.querySelectorAll(".tab").forEach((button) => {
  button.addEventListener("click", () => show(button.dataset.tab));
});
$("connect").addEventListener("click", () => connect().catch((error) => {
  $("panel-scan").replaceChildren(el("p", "warn", error.message));
  show("scan");
}));
$("scan").addEventListener("click", () => scan().catch((error) => {
  $("panel-scan").replaceChildren(el("p", "warn", error.message));
}));

loadScenarios().catch((error) => {
  $("panel-scan").replaceChildren(el("p", "warn", error.message));
});
