const API = "/api";

function round2(n) { return Math.round(n * 100) / 100; }

// Form and CSV values should appear as plain text in HTML and SVG templates.
function escapeText(value) {
  return String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;").replaceAll('"', "&quot;").replaceAll("'", "&#39;");
}

let CACHE = { faculty: [], subjects: [], rooms: [], classes: [], days: [], periods: [] };

// -------------------------------------------------- auth -----------------
document.getElementById("loginForm").addEventListener("submit", async e => {
  e.preventDefault();
  const fd = new FormData(e.target);
  const errEl = document.getElementById("loginError");
  errEl.textContent = "";
  try {
    await api("/login", { method: "POST", body: JSON.stringify({
      username: fd.get("username"), password: fd.get("password") }) });
    e.target.reset();
    document.getElementById("loginOverlay").style.display = "none";
    document.getElementById("appRoot").style.display = "flex";
    bootstrap();
  } catch (err) {
    errEl.textContent = "Invalid username or password.";
  }
});

document.getElementById("logoutBtn").addEventListener("click", async () => {
  await api("/logout", { method: "POST" });
  document.getElementById("loginOverlay").style.display = "flex";
  document.getElementById("appRoot").style.display = "none";
});

async function checkSession() {
  const data = await api("/me");
  if (data.user) {
    document.getElementById("loginOverlay").style.display = "none";
    document.getElementById("appRoot").style.display = "flex";
    bootstrap();
  }
}

// -------------------------------------------------- navigation ----------
document.querySelectorAll(".nav-item").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".nav-item").forEach(b => b.classList.remove("active"));
    document.querySelectorAll(".view").forEach(v => v.classList.remove("active"));
    btn.classList.add("active");
    document.getElementById("view-" + btn.dataset.view).classList.add("active");
    if (btn.dataset.view === "dashboard") refreshDashboard();
    if (btn.dataset.view === "graph") loadConflictGraph();
  });
});

async function api(path, opts = {}) {
  const res = await fetch(API + path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  if (!res.ok) {
    let msg = res.statusText;
    try {
      const body = await res.json();
      msg = body.message || body.error || msg;
    } catch (e) {}
    if (res.status === 401 && path === "/login") {
      throw new Error(msg);
    } else if (res.status === 401) {
      // session expired / not logged in - bounce back to login instead of
      // failing silently, and don't leave the user staring at a dead form.
      document.getElementById("loginOverlay").style.display = "flex";
      document.getElementById("appRoot").style.display = "none";
      showToast("You were signed out \u2014 please sign in again.", "error");
    } else {
      showToast(msg, "error");
    }
    throw new Error(msg);
  }
  return res.json();
}

// -------------------------------------------------- toast notifications --
function showToast(message, kind = "info") {
  let host = document.getElementById("toastHost");
  if (!host) {
    host = document.createElement("div");
    host.id = "toastHost";
    host.className = "toast-host";
    document.body.appendChild(host);
  }
  const el = document.createElement("div");
  el.className = `toast toast-${kind}`;
  el.textContent = message;
  host.appendChild(el);
  requestAnimationFrame(() => el.classList.add("show"));
  setTimeout(() => {
    el.classList.remove("show");
    setTimeout(() => el.remove(), 250);
  }, 3500);
}

// wrap a form-submit or click handler so any thrown error becomes a visible
// toast instead of a silent, invisible failure in the console.
function safeHandler(fn) {
  return async (...args) => {
    try {
      await fn(...args);
    } catch (err) {
      // api() already toasts; this catches anything else (bad JSON, etc.)
      if (!(err instanceof Error) || !err.message) showToast("Something went wrong.", "error");
    }
  };
}

function fmtDayPeriod(d, p) {
  const day = CACHE.days.find(x => x.day_index === d);
  const period = CACHE.periods.find(x => x.period_index === p);
  return `${day ? day.name : "Day " + d} · ${period ? period.label : "P" + p}`;
}

// -------------------------------------------------- config / dropdowns --
async function loadConfig() {
  const data = await api("/config");
  CACHE.days = data.days;
  CACHE.periods = data.periods;
  const daySel = document.getElementById("availDay");
  const periodSel = document.getElementById("availPeriod");
  daySel.innerHTML = data.days.map(d => `<option value="${d.day_index}">${d.name}</option>`).join("");
  periodSel.innerHTML = data.periods.map(p => `<option value="${p.period_index}">${p.label}</option>`).join("");
  renderBreakPeriods();
}

// Tick a period to make it a break (e.g. lunch) on every day.
function renderBreakPeriods() {
  const box = document.getElementById("breakPeriods");
  box.innerHTML = CACHE.periods.map(p => `
    <label><input type="checkbox" data-id="${p.id}" ${p.is_break ? "checked" : ""}> ${p.label}</label>`).join("");
  box.querySelectorAll("input").forEach(cb => cb.onchange = safeHandler(async () => {
    await api(`/periods/${cb.dataset.id}`, { method: "PUT", body: JSON.stringify({ is_break: cb.checked }) });
    showToast(cb.checked ? "Break added." : "Break removed.", "success");
    await loadConfig();
  }));
}

async function loadAll() {
  const [f, s, r, c] = await Promise.all([
    api("/faculty"), api("/subjects"), api("/rooms"), api("/classes"),
  ]);
  CACHE.faculty = f.faculty; CACHE.subjects = s.subjects; CACHE.rooms = r.rooms; CACHE.classes = c.classes;
  renderFaculty(); renderSubjects(); renderRooms(); renderClasses();
  populateAssignSelects(); populateAvailFaculty();
  await refreshDashboard();
}

// -------------------------------------------------- FACULTY -------------
function renderFaculty() {
  const tbody = document.querySelector("#facultyTable tbody");
  tbody.innerHTML = CACHE.faculty.map(f => {
    const assigned = f.assigned_hours || 0;
    const max = f.max_load_per_week || 1;
    const pct = Math.min(100, Math.round((assigned / max) * 100));
    const barClass = assigned > max ? "over" : (assigned === 0 ? "empty" : "");
    return `
    <tr>
      <td>${escapeText(f.name)}</td>
      <td>
        <div class="load-cell">
          <span class="load-text">${assigned} / ${max} hrs/week</span>
          <div class="load-bar-track"><div class="load-bar-fill ${barClass}" style="width:${pct}%"></div></div>
        </div>
      </td>
      <td><button class="del-btn" data-id="${f.id}">Remove</button></td>
    </tr>`;
  }).join("") || `<tr><td colspan="3" class="muted">No faculty yet. Add one above to get started.</td></tr>`;
  tbody.querySelectorAll(".del-btn").forEach(b => b.onclick = safeHandler(async () => {
    await api(`/faculty/${b.dataset.id}`, { method: "DELETE" });
    showToast("Teacher removed.", "success");
    loadAll();
  }));
}
document.getElementById("facultyForm").addEventListener("submit", safeHandler(async e => {
  e.preventDefault();
  const fd = new FormData(e.target);
  await api("/faculty", { method: "POST", body: JSON.stringify({
    name: fd.get("name"), max_load_per_week: Number(fd.get("max_load_per_week")) }) });
  showToast(`Teacher "${fd.get("name")}" added.`, "success");
  e.target.reset();
  loadAll();
}));

// -------------------------------------------------- SUBJECTS ------------
const labCheckbox = document.getElementById("isLabCheckbox");
const labBlockField = document.getElementById("labBlockField");
const labRoomWarning = document.getElementById("labRoomWarning");
function syncLabFieldVisibility() {
  const isLab = labCheckbox.checked;
  labBlockField.style.display = isLab ? "flex" : "none";
  labRoomWarning.style.display = isLab ? "block" : "none";
}
labCheckbox.addEventListener("change", syncLabFieldVisibility);
syncLabFieldVisibility();

function renderSubjects() {
  const tbody = document.querySelector("#subjectsTable tbody");
  tbody.innerHTML = CACHE.subjects.map(s => {
    const scheduled = s.scheduled_periods || 0;
    const scheduledLabel = scheduled === 0
      ? `<span class="muted">not scheduled yet</span>`
      : `<span class="result-ok">${scheduled} period${scheduled === 1 ? "" : "s"}</span>`;
    return `
    <tr>
      <td>${escapeText(s.name)}</td>
      <td>${escapeText(s.code || "")}</td>
      <td><span class="tag ${s.is_lab ? "lab" : "lecture"}">${s.is_lab ? "Lab" : "Lecture"}</span></td>
      <td>${s.hours_per_week}</td>
      <td>${scheduledLabel}</td>
      <td><button class="del-btn" data-id="${s.id}">Remove</button></td>
    </tr>`;
  }).join("") || `<tr><td colspan="6" class="muted">No subjects yet. Add one above to get started.</td></tr>`;
  tbody.querySelectorAll(".del-btn").forEach(b => b.onclick = safeHandler(async () => {
    await api(`/subjects/${b.dataset.id}`, { method: "DELETE" });
    showToast("Subject removed.", "success");
    loadAll();
  }));
}
document.getElementById("subjectForm").addEventListener("submit", safeHandler(async e => {
  e.preventDefault();
  const fd = new FormData(e.target);
  await api("/subjects", { method: "POST", body: JSON.stringify({
    name: fd.get("name"), code: fd.get("code"),
    is_lab: fd.get("is_lab") === "on",
    hours_per_week: Number(fd.get("hours_per_week")),
    lab_block_length: Number(fd.get("lab_block_length")) }) });
  showToast(`Subject "${fd.get("name")}" added.`, "success");
  e.target.reset();
  syncLabFieldVisibility();
  loadAll();
}));

// -------------------------------------------------- ROOMS ----------------
function renderRooms() {
  const tbody = document.querySelector("#roomsTable tbody");
  tbody.innerHTML = CACHE.rooms.map(r => `
    <tr>
      <td>${escapeText(r.name)}</td>
      <td><span class="tag ${r.room_type === "lab" ? "lab" : "lecture"}">${escapeText(r.room_type)}</span></td>
      <td>${r.capacity}</td>
      <td><button class="del-btn" data-id="${r.id}">Remove</button></td>
    </tr>`).join("") || `<tr><td colspan="4" class="muted">No rooms yet.</td></tr>`;
  tbody.querySelectorAll(".del-btn").forEach(b => b.onclick = safeHandler(async () => {
    await api(`/rooms/${b.dataset.id}`, { method: "DELETE" });
    showToast("Room removed.", "success");
    loadAll();
  }));
}
document.getElementById("roomForm").addEventListener("submit", safeHandler(async e => {
  e.preventDefault();
  const fd = new FormData(e.target);
  await api("/rooms", { method: "POST", body: JSON.stringify({
    name: fd.get("name"), room_type: fd.get("room_type"),
    capacity: Number(fd.get("capacity")) || 60 }) });
  showToast(`Room "${fd.get("name")}" added.`, "success");
  e.target.reset();
  loadAll();
}));

// -------------------------------------------------- CLASSES --------------
function renderClasses() {
  const tbody = document.querySelector("#classesTable tbody");
  tbody.innerHTML = CACHE.classes.map(c => `
    <tr>
      <td>${escapeText(c.name)}</td>
      <td>${c.strength}</td>
      <td>${c.lab_batches}</td>
      <td><button class="del-btn" data-id="${c.id}">Remove</button></td>
    </tr>`).join("") || `<tr><td colspan="4" class="muted">No classes yet.</td></tr>`;
  tbody.querySelectorAll(".del-btn").forEach(b => b.onclick = safeHandler(async () => {
    await api(`/classes/${b.dataset.id}`, { method: "DELETE" });
    showToast("Class removed.", "success");
    loadAll();
  }));
}
document.getElementById("classForm").addEventListener("submit", safeHandler(async e => {
  e.preventDefault();
  const fd = new FormData(e.target);
  await api("/classes", { method: "POST", body: JSON.stringify({
    name: fd.get("name"), strength: Number(fd.get("strength")),
    lab_batches: Number(fd.get("lab_batches")) }) });
  showToast(`Class "${fd.get("name")}" added.`, "success");
  e.target.reset();
  loadAll();
}));

// -------------------------------------------------- ASSIGN ---------------
function populateAssignSelects() {
  document.getElementById("assignClass").innerHTML =
    CACHE.classes.map(c => `<option value="${c.id}" data-batches="${c.lab_batches}">${escapeText(c.name)}</option>`).join("");
  document.getElementById("assignSubject").innerHTML =
    CACHE.subjects.map(s => `<option value="${s.id}" data-lab="${s.is_lab ? 1 : 0}">${escapeText(s.name)} (${s.hours_per_week}h${s.is_lab ? ", lab" : ""})</option>`).join("");
  document.getElementById("assignFaculty").innerHTML =
    CACHE.faculty.map(f => `<option value="${f.id}">${escapeText(f.name)}</option>`).join("");
  syncAssignWarning();
}
function syncAssignWarning() {
  const subjSel = document.getElementById("assignSubject");
  const classSel = document.getElementById("assignClass");
  const warning = document.getElementById("assignBatchWarning");
  const isLab = subjSel.selectedOptions[0]?.dataset.lab === "1";
  const batches = Number(classSel.selectedOptions[0]?.dataset.batches || 1);
  warning.style.display = (isLab && batches > 1) ? "block" : "none";
}
document.getElementById("assignSubject").addEventListener("change", syncAssignWarning);
document.getElementById("assignClass").addEventListener("change", syncAssignWarning);

async function renderAssign() {
  const data = await api("/class-subjects");
  const tbody = document.querySelector("#assignTable tbody");
  tbody.innerHTML = data.class_subjects.map(r => `
    <tr>
      <td>${escapeText(r.class_name)}</td>
      <td>${escapeText(r.subject_name)}</td>
      <td><span class="tag ${r.is_lab ? "lab" : "lecture"}">${r.is_lab ? "Lab" : "Lecture"}</span></td>
      <td>${r.hours_per_week}</td>
      <td>${escapeText(r.faculty_name)}</td>
      <td><button class="del-btn" data-c="${r.class_id}" data-s="${r.subject_id}">Remove</button></td>
    </tr>`).join("") || `<tr><td colspan="6" class="muted">No links yet.</td></tr>`;
  tbody.querySelectorAll(".del-btn").forEach(b => b.onclick = safeHandler(async () => {
    await api("/class-subjects", { method: "DELETE", body: JSON.stringify({
      class_id: Number(b.dataset.c), subject_id: Number(b.dataset.s) }) });
    showToast("Link removed.", "success");
    renderAssign(); refreshDashboard();
  }));
}
document.getElementById("assignForm").addEventListener("submit", safeHandler(async e => {
  e.preventDefault();
  const fd = new FormData(e.target);
  await api("/class-subjects", { method: "POST", body: JSON.stringify({
    class_id: Number(fd.get("class_id")),
    subject_id: Number(fd.get("subject_id")),
    faculty_id: Number(fd.get("faculty_id")) }) });
  showToast("Added.", "success");
  renderAssign(); refreshDashboard();
}));

// -------------------------------------------------- AVAILABILITY ---------
let availMode = "faculty";
document.querySelectorAll('[data-avail]').forEach(t => t.addEventListener("click", () => {
  document.querySelectorAll('[data-avail]').forEach(x => x.classList.remove("active"));
  t.classList.add("active");
  availMode = t.dataset.avail;
  document.getElementById("availFaculty").style.display = availMode === "faculty" ? "" : "none";
  document.getElementById("availRoom").style.display = availMode === "room" ? "" : "none";
  document.getElementById("availColHead").textContent = availMode === "faculty" ? "Teacher" : "Room";
  renderAvailability();
}));

function populateAvailFaculty() {
  document.getElementById("availFaculty").innerHTML =
    CACHE.faculty.map(f => `<option value="${f.id}">${escapeText(f.name)}</option>`).join("");
  document.getElementById("availRoom").innerHTML =
    CACHE.rooms.map(r => `<option value="${r.id}">${escapeText(r.name)}</option>`).join("");
}
async function renderAvailability() {
  const endpoint = availMode === "faculty" ? "/faculty-unavailability" : "/room-unavailability";
  const data = await api(endpoint);
  const rows = data.unavailability;
  const tbody = document.querySelector("#availTable tbody");
  tbody.innerHTML = rows.map(r => `
    <tr>
      <td>${escapeText(availMode === "faculty" ? r.faculty_name : r.room_name)}</td>
      <td>${CACHE.days.find(d => d.day_index === r.day_index)?.name ?? r.day_index}</td>
      <td>${CACHE.periods.find(p => p.period_index === r.period_index)?.label ?? r.period_index}</td>
      <td><button class="del-btn" data-e="${availMode === "faculty" ? r.faculty_id : r.room_id}" data-d="${r.day_index}" data-p="${r.period_index}">Remove</button></td>
    </tr>`).join("") || `<tr><td colspan="4" class="muted">No blocks yet &mdash; everyone/everywhere assumed available.</td></tr>`;
  tbody.querySelectorAll(".del-btn").forEach(b => b.onclick = safeHandler(async () => {
    const idKey = availMode === "faculty" ? "faculty_id" : "room_id";
    await api(endpoint, { method: "DELETE", body: JSON.stringify({
      [idKey]: Number(b.dataset.e), day_index: Number(b.dataset.d), period_index: Number(b.dataset.p) }) });
    showToast("Unavailable time removed.", "success");
    renderAvailability();
  }));
}
document.getElementById("availForm").addEventListener("submit", safeHandler(async e => {
  e.preventDefault();
  const fd = new FormData(e.target);
  const endpoint = availMode === "faculty" ? "/faculty-unavailability" : "/room-unavailability";
  const idKey = availMode === "faculty" ? "faculty_id" : "room_id";
  const idVal = availMode === "faculty" ? fd.get("faculty_id") : fd.get("room_id");
  await api(endpoint, { method: "POST", body: JSON.stringify({
    [idKey]: Number(idVal),
    day_index: Number(fd.get("day_index")),
    period_index: Number(fd.get("period_index")) }) });
  showToast("Marked as unavailable.", "success");
  renderAvailability();
}));

// -------------------------------------------------- CSV IMPORT -----------
const IMPORT_HINTS = {
  faculty: "Column names to use: name, max_load_per_week (optional)",
  subjects: "Column names to use: name, code, is_lab (0 or 1), hours_per_week, lab_block_length",
  rooms: "Column names to use: name, room_type (lecture or lab), capacity (optional)",
  classes: "Column names to use: name, strength (optional)",
};
function updateImportHint() {
  document.getElementById("importHeaderHint").textContent =
    IMPORT_HINTS[document.getElementById("importEntity").value];
}
document.getElementById("importEntity").addEventListener("change", updateImportHint);
updateImportHint();

document.getElementById("importForm").addEventListener("submit", safeHandler(async e => {
  e.preventDefault();
  const fd = new FormData(e.target);
  const box = document.getElementById("importResult");
  box.style.display = "block";
  box.innerHTML = `<p class="muted">Importing\u2026</p>`;
  const result = await api("/import/csv", { method: "POST", body: JSON.stringify({
    entity: fd.get("entity"), csv: fd.get("csv") }) });
  const errRows = result.errors.map(er => `<tr><td>${er.row}</td><td>${escapeText(JSON.stringify(er.data))}</td><td class="result-bad">${escapeText(er.error)}</td></tr>`).join("");
  box.innerHTML = `
    <p class="${result.failed ? "result-bad" : "result-ok"}">Imported ${result.inserted} row(s), ${result.failed} failed.</p>
    ${result.failed ? `<table class="data-table"><thead><tr><th>Row</th><th>Data</th><th>Error</th></tr></thead><tbody>${errRows}</tbody></table>` : ""}`;
  showToast(`Imported ${result.inserted} row(s).`, result.failed ? "error" : "success");
  document.getElementById("importCsv").value = "";
  loadAll();
}));

// -------------------------------------------------- GENERATE -------------
document.getElementById("generateForm").addEventListener("submit", async e => {
  e.preventDefault();
  const fd = new FormData(e.target);
  const btn = document.getElementById("generateBtn");
  const box = document.getElementById("generateResult");
  btn.disabled = true; btn.textContent = "Creating your timetable\u2026";
  box.style.display = "block";
  box.innerHTML = `<p class="muted">Working out the best arrangement of lessons. Please wait a few seconds\u2026</p>`;
  try {
    const result = await api("/generate", { method: "POST", body: JSON.stringify({
      population_size: Number(fd.get("population_size")),
      generations: Number(fd.get("generations")),
      time_budget_seconds: Number(fd.get("time_budget_seconds")),
      refine_seconds: Number(fd.get("refine_seconds")) }) });
    renderGenerateResult(result, "Genetic search");
    await loadAll();
    populateViewerSelect();
    loadConflictGraph();
  } catch (err) {
    box.innerHTML = `<p class="result-bad">Error: ${escapeText(err.message)}</p>`;
  } finally {
    btn.disabled = false; btn.textContent = "Create timetable";
  }
});

document.getElementById("generateBacktrackBtn").addEventListener("click", async () => {
  const fd = new FormData(document.getElementById("generateForm"));
  const btn = document.getElementById("generateBacktrackBtn");
  const box = document.getElementById("generateResult");
  btn.disabled = true; btn.textContent = "Running\u2026";
  box.style.display = "block";
  box.innerHTML = `<p class="muted">Trying the basic method for comparison\u2026</p>`;
  try {
    const result = await api("/generate/backtracking", { method: "POST", body: JSON.stringify({
      max_attempts: 25, time_budget_seconds: Number(fd.get("time_budget_seconds")) }) });
    renderGenerateResult(result, "Backtracking");
    await loadAll();
    populateViewerSelect();
  } catch (err) {
    box.innerHTML = `<p class="result-bad">Error: ${escapeText(err.message)}</p>`;
  } finally {
    btn.disabled = false; btn.textContent = "Try the basic method (for comparison)";
  }
});

function renderGenerateResult(r, methodLabel) {
  const box = document.getElementById("generateResult");
  const gaLogPanel = document.getElementById("gaLogPanel");
  if (r.status !== "success") {
    if (r.setup_problems && r.setup_problems.length) {
      box.innerHTML = `
        <p class="result-bad"><b>Can't generate yet &mdash; a few things need fixing first:</b></p>
        <ul class="setup-problems">${r.setup_problems.map(p => `<li>${escapeText(p)}</li>`).join("")}</ul>`;
    } else {
      box.innerHTML = `<p class="result-bad">${escapeText(r.message || "Sorry, a timetable could not be created.")}</p>`;
    }
    gaLogPanel.style.display = "none";
    return;
  }
  const b = r.penalty_breakdown;
  const meta = r.generations_run !== undefined
    ? `${r.generations_run} ${r.generations_run === 1 ? "round" : "rounds"}`
    : `${r.attempts} ${r.attempts === 1 ? "attempt" : "attempts"}`;
  const refineLine = (r.score_before_refinement !== undefined && r.score_before_refinement > r.score)
    ? `<p class="result-ok" style="margin-top:6px">Fine-tuning improved the score from <b>${round2(r.score_before_refinement)}</b> to <b>${round2(r.score)}</b> (\u2212${round2(r.score_before_refinement - r.score)}).</p>`
    : "";
  box.innerHTML = `
    <p class="result-ok"><b>Timetable created!</b> (${methodLabel}) ${r.sessions_scheduled} ${r.sessions_scheduled === 1 ? "session" : "sessions"} scheduled
    after ${meta}. ${r.hard_conflicts_found.length} conflicts found.</p>
    ${refineLine}
    <div class="score-grid">
      <div class="score-item"><div class="k">Total penalty</div><div class="v">${b.total_penalty}</div></div>
      <div class="score-item"><div class="k">Gaps between classes</div><div class="v">${b.gap_penalty}</div></div>
      <div class="score-item"><div class="k">Excess consecutive periods</div><div class="v">${b.consecutive_penalty}</div></div>
      <div class="score-item"><div class="k">Workload imbalance</div><div class="v">${b.imbalance_penalty}</div></div>
    </div>
    <p class="muted" style="margin-top:14px">Open <b>View timetables</b> to check the weekly schedule or download a copy.</p>`;

  if (r.generation_log && r.generation_log.length) {
    gaLogPanel.style.display = "block";
    const rows = r.generation_log.map(g => `
      <tr><td>${g.generation}</td><td>${g.best_fitness_penalty}</td>
      <td>${g.best_feasible_score ?? "&mdash;"}</td><td>${g.population_size}</td></tr>`).join("");
    document.getElementById("gaLogBody").innerHTML = `
      <table class="data-table"><thead><tr><th>Round</th><th>Best result</th>
      <th>Best complete timetable score</th><th>Options tried</th></tr></thead>
      <tbody>${rows}</tbody></table>`;
  } else {
    gaLogPanel.style.display = "none";
  }
}

// -------------------------------------------------- VIEWER ---------------
let viewerMode = "class";
document.querySelectorAll(".tab[data-mode]").forEach(t => t.addEventListener("click", () => {
  document.querySelectorAll(".tab[data-mode]").forEach(x => x.classList.remove("active"));
  t.classList.add("active");
  viewerMode = t.dataset.mode;
  populateViewerSelect();
}));

function populateViewerSelect() {
  const sel = document.getElementById("viewerSelect");
  const list = viewerMode === "class" ? CACHE.classes : viewerMode === "faculty" ? CACHE.faculty : CACHE.rooms;
  sel.innerHTML = list.map(x => `<option value="${x.id}">${escapeText(x.name)}</option>`).join("");
  if (list.length) { loadTimetableGrid(list[0].id); updateExportLinks(list[0].id); }
  else document.getElementById("timetableGrid").innerHTML = `<p class="muted">Nothing to show yet.</p>`;
}
document.getElementById("viewerSelect").addEventListener("change", e => {
  loadTimetableGrid(e.target.value);
  updateExportLinks(e.target.value);
});
function updateExportLinks(id) {
  document.getElementById("exportPdf").href = `${API}/export/pdf/${viewerMode}/${id}`;
  document.getElementById("exportXlsx").href = `${API}/export/xlsx/${viewerMode}/${id}`;
}

async function loadTimetableGrid(id) {
  if (!id) return;
  const data = await api(`/timetable/${viewerMode}/${id}`);
  const grid = document.getElementById("timetableGrid");
  if (!data.timetable.length) {
    grid.innerHTML = `<p class="muted">No sessions scheduled yet for this selection. Create a timetable first (see &ldquo;Create timetable&rdquo; in the menu).</p>`;
    return;
  }
  const days = CACHE.days;
  const periods = CACHE.periods;
  const cellFor = (d, p) => data.timetable.find(t => t.day_index === d.day_index && t.period_index === p.period_index);
  const entityName = document.getElementById("viewerSelect").selectedOptions[0]?.textContent || "";
  const modeLabel = viewerMode === "class" ? "Class" : viewerMode === "faculty" ? "Teacher" : "Room";

  let html = `
    <div class="tt-header-bar">
      <div><span class="tt-header-k">${modeLabel}</span><span class="tt-header-v">${escapeText(entityName)}</span></div>
      <div class="tt-header-legend">
        <span><span class="dot dot-lecture"></span>Theory</span>
        <span><span class="dot dot-lab"></span>Lab</span>
      </div>
    </div>
    <table class="tt-grid"><thead><tr><th>Slot</th>${periods.map(p => `<th>${p.label}</th>`).join("")}</tr></thead><tbody>`;
  for (const d of days) {
    html += `<tr><td class="tt-day-cell">${d.name}</td>`;
    for (const p of periods) {
      if (p.is_break) { html += `<td class="tt-break">Break</td>`; continue; }
      const cell = cellFor(d, p);
      if (!cell) { html += `<td></td>`; continue; }
      const subjectLabel = cell.subject_code ? `${cell.subject_code} - ${cell.subject_name}` : cell.subject_name;
      const roleLabel = viewerMode === "class" ? cell.faculty_name
        : viewerMode === "faculty" ? cell.class_name
        : cell.class_name;
      const roomLabel = viewerMode === "room" ? cell.faculty_name : cell.room_name;
      html += `<td><div class="${cell.is_lab ? "cell-lab" : "cell-lecture"}">
                  <div class="cell-subject">${escapeText(subjectLabel)}</div>
                  <div class="cell-role">${escapeText(roleLabel)}</div>
                  <div class="cell-foot">
                    <span class="cell-badge ${cell.is_lab ? "lab" : "lecture"}">${cell.is_lab ? "Lab" : "Theory"}</span>
                    ${cell.batch_label ? `<span class="cell-batch">${cell.batch_label}</span>` : ""}
                  </div>
                  <div class="cell-room">${escapeText(roomLabel)}</div>
                </div></td>`;
    }
    html += `</tr>`;
  }
  html += `</tbody></table>`;
  grid.innerHTML = html;
}

// -------------------------------------------------- CONFLICT GRAPH -------
const DAY_COLOURS = ["#5ee6c8", "#f0a35e", "#e26d6d", "#8a8ef0", "#e6d95e"];

async function loadConflictGraph() {
  const wrap = document.getElementById("graphWrap");
  const legend = document.getElementById("graphLegend");
  try {
    const data = await api("/conflict-graph");
    if (!data.nodes.length) {
      wrap.innerHTML = `<p class="muted">Generate a timetable first.</p>`;
      legend.innerHTML = "";
      return;
    }
    legend.innerHTML = CACHE.days.map((d, i) =>
      `<span><span class="dot" style="background:${DAY_COLOURS[i % DAY_COLOURS.length]}"></span>${d.name}</span>`
    ).join("") + `<span><span class="dot" style="background:#333;border:2px solid var(--lab)"></span>Lab lesson (ring)</span>`;
    wrap.innerHTML = renderGraphSvg(data.nodes, data.edges);
  } catch (e) {
    wrap.innerHTML = `<p class="muted">Generate a timetable first.</p>`;
  }
}

function renderGraphSvg(nodes, edges) {
  const W = 900, H = 620, cx = W / 2, cy = H / 2, R = Math.min(W, H) / 2 - 70;
  const n = nodes.length;
  const pos = {};
  nodes.forEach((node, i) => {
    const angle = (2 * Math.PI * i) / n - Math.PI / 2;
    pos[node.session_key] = { x: cx + R * Math.cos(angle), y: cy + R * Math.sin(angle) };
  });

  let edgeSvg = "";
  edges.forEach(e => {
    const a = pos[e.a], b = pos[e.b];
    if (!a || !b) return;
    edgeSvg += `<line class="graph-edge" x1="${a.x.toFixed(1)}" y1="${a.y.toFixed(1)}" x2="${b.x.toFixed(1)}" y2="${b.y.toFixed(1)}"/>`;
  });

  let nodeSvg = "";
  nodes.forEach(node => {
    const p = pos[node.session_key];
    const colour = DAY_COLOURS[node.day_index % DAY_COLOURS.length];
    const ring = node.is_lab ? `stroke="${colour}" stroke-width="3" fill="#141a23"` : `fill="${colour}"`;
    nodeSvg += `
      <g>
        <circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="9" ${ring}>
          <title>${escapeText(node.class_name)} / ${escapeText(node.subject_name)} / ${escapeText(node.faculty_name)} \u2014 degree ${node.degree}</title>
        </circle>
      </g>`;
  });

  return `<svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg">
    ${edgeSvg}
    ${nodeSvg}
  </svg>
  <p class="muted" style="margin-top:10px">${nodes.length} ${nodes.length === 1 ? "session" : "sessions"} · ${edges.length} pairs that cannot overlap. Hover over a dot for details.</p>`;
}

// -------------------------------------------------- DASHBOARD ------------
async function refreshDashboard() {
  document.getElementById("statFaculty").textContent = CACHE.faculty.length;
  document.getElementById("statSubjects").textContent = CACHE.subjects.length;
  document.getElementById("statClasses").textContent = CACHE.classes.length;
  document.getElementById("statRooms").textContent = CACHE.rooms.length;
  try {
    const cs = await api("/class-subjects");
    document.getElementById("statSessions").textContent = cs.session_count;
    document.getElementById("statPeriods").textContent =
      cs.period_count + (cs.period_count === 1 ? " weekly period" : " weekly periods");
  } catch (e) {}
  try {
    const all = await api("/timetable/all");
    document.getElementById("statScore").textContent = "—";
    document.getElementById("lastRunPanel").style.display = "none";
    document.getElementById("workloadPanel").style.display = "none";
    if (all.last_run && all.last_run.status === "success") {
      const b = JSON.parse(all.last_run.penalty_breakdown);
      document.getElementById("statScore").textContent = b.total_penalty;
      document.getElementById("lastRunPanel").style.display = "block";
      document.getElementById("lastRunBody").innerHTML = `
        <div class="score-grid">
          <div class="score-item"><div class="k">Total penalty</div><div class="v">${b.total_penalty}</div></div>
          <div class="score-item"><div class="k">Gaps between classes</div><div class="v">${b.gap_penalty}</div></div>
          <div class="score-item"><div class="k">Excess consecutive periods</div><div class="v">${b.consecutive_penalty}</div></div>
          <div class="score-item"><div class="k">Workload imbalance</div><div class="v">${b.imbalance_penalty}</div></div>
        </div>`;
      await renderWorkloadChart();
    }
  } catch (e) {}
}

// -------------------------------------------------- workload chart -------
async function renderWorkloadChart() {
  const data = await api("/analytics/workload");
  if (!data.workload.length) return;
  const panel = document.getElementById("workloadPanel");
  const host = document.getElementById("workloadChart");
  panel.style.display = "block";

  const facultyNames = [...new Set(data.workload.map(w => w.faculty_name))];
  const byFaculty = Object.create(null);
  facultyNames.forEach(name => { byFaculty[name] = data.days.map(() => 0); });
  data.workload.forEach(w => {
    byFaculty[w.faculty_name][w.day_index] = w.lecture_count;
  });

  const maxVal = Math.max(1, ...Object.values(byFaculty).flat());
  const barW = 16, gap = 4, groupGap = 28, chartH = 116, leftPad = 12, topPad = 10;
  const groupW = data.days.length * (barW + gap) + groupGap;
  const W = leftPad + facultyNames.length * groupW + 20;
  const H = topPad + chartH + 30;
  const dayColours = DAY_COLOURS;

  let bars = "";
  facultyNames.forEach((name, fi) => {
    const gx = leftPad + fi * groupW;
    byFaculty[name].forEach((count, di) => {
      const h = (count / maxVal) * chartH;
      const x = gx + di * (barW + gap);
      const y = topPad + (chartH - h);
      bars += `<rect x="${x}" y="${y}" width="${barW}" height="${h}" fill="${dayColours[di % dayColours.length]}" rx="2">
        <title>${escapeText(name)} \u2014 ${data.days[di].name}: ${count} lecture(s)</title></rect>`;
    });
    bars += `<text x="${gx + (groupW - groupGap) / 2}" y="${topPad + chartH + 18}" text-anchor="middle" class="graph-node-label" style="font-size:10px">${escapeText(name)}</text>`;
  });

  host.innerHTML = `<svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;max-width:${W}px">
    <line x1="${leftPad - 10}" y1="${topPad + chartH}" x2="${W - 10}" y2="${topPad + chartH}" stroke="#2a3547"/>
    ${bars}
  </svg>
  <p class="muted" style="margin-top:6px">Each group shows the periods taught from Monday to Friday. Hover over a bar for the daily total.</p>`;
}

// -------------------------------------------------- seed sample ---------
const seedButton = document.getElementById("seedBtn");
const seedDialog = document.getElementById("seedDialog");
seedButton.addEventListener("click", () => {
  // Escape must be a cancellation even after a previous confirmation.
  seedDialog.returnValue = "cancel";
  seedDialog.showModal();
});

seedDialog.addEventListener("close", safeHandler(async () => {
  if (seedDialog.returnValue !== "replace" || seedButton.disabled) return;
  seedButton.disabled = true;
  seedButton.textContent = "Loading…";
  try {
    await api("/seed-sample", {
      method: "POST", body: JSON.stringify({ confirm_replace: true })
    });
    for (const id of ["generateResult", "gaLogPanel", "importResult"]) {
      document.getElementById(id).style.display = "none";
    }
    await bootstrap();
    if (document.getElementById("view-graph").classList.contains("active")) {
      await loadConflictGraph();
    }
    showToast("Sample data loaded.", "success");
  } finally {
    seedButton.disabled = false;
    seedButton.textContent = "Load sample data";
  }
}));

// -------------------------------------------------- boot -----------------
async function bootstrap() {
  try {
    await loadConfig();
    await loadAll();
    await renderAssign();
    await renderAvailability();
    populateViewerSelect();
    document.getElementById("dbStatus").textContent = "Ready";
  } catch (e) {
    document.getElementById("dbStatus").textContent = "Cannot reach the server";
    console.error(e);
  }
}
// Buttons on the Home page (data-goto="...") jump to that page, same as the menu.
document.querySelectorAll("[data-goto]").forEach(el => el.addEventListener("click", () => {
  document.querySelector(`.nav-item[data-view="${el.dataset.goto}"]`).click();
}));

checkSession();
