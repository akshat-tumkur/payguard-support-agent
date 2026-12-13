const byId = (id) => document.getElementById(id);
const support = byId("support");
const review = byId("review");
let selectedId = null;
let moneySymbol = "$";
let busy = false;
let retry = null;

async function api(path, options) {
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) {
    const detail = data.detail;
    const message = typeof detail === "string" ? detail : detail?.message;
    throw new Error(message || `Request failed (HTTP ${response.status}).`);
  }
  return data;
}

function post(path, body, key) {
  const headers = {"Content-Type": "application/json"};
  if (key) headers["Idempotency-Key"] = key;
  return api(path, {method: "POST", headers, body: JSON.stringify(body)});
}

function describe(value) {
  return String(value).replaceAll("_", " ");
}

function facts(list, entries) {
  list.replaceChildren();
  for (const [label, value] of entries) {
    if (value == null) continue;
    const term = document.createElement("dt");
    const info = document.createElement("dd");
    term.textContent = label;
    info.textContent = String(value);
    list.append(term, info);
  }
  list.hidden = list.childElementCount === 0;
}

function actionFacts(action) {
  if (!action) return [];
  return [
    ["Action", describe(action.action_type)],
    ["Customer", action.customer_id],
    ["Reference", action.reference_id],
    ["Amount", action.amount_cents == null ? null : `${moneySymbol}${(action.amount_cents / 100).toFixed(2)}`],
    ["Target plan", action.target_plan],
  ];
}

async function loadTimeline(id) {
  const target = byId("events");
  target.replaceChildren();
  byId("audit-status").textContent = "Loading events…";
  const {events} = await api(`/cases/${encodeURIComponent(id)}/audit`);
  byId("audit-status").textContent = `Case ${id}`;
  for (const event of events) {
    const item = document.createElement("li");
    const label = document.createElement("strong");
    const timestamp = document.createElement("time");
    const details = document.createElement("details");
    const summary = document.createElement("summary");
    const content = document.createElement("pre");
    label.textContent = describe(event.event_type);
    timestamp.textContent = `${event.created_at} UTC`;
    summary.textContent = "Event details";
    content.textContent = JSON.stringify(event.details, null, 2);
    details.append(summary, content);
    item.append(label, timestamp, details);
    target.append(item);
  }
}

async function selectCase(id) {
  const item = await api(`/approvals/${encodeURIComponent(id)}`);
  selectedId = id;
  byId("selected").hidden = false;
  review.hidden = item.status !== "pending";
  facts(byId("case-details"), [
    ["Status", describe(item.status)], ...actionFacts(item.action),
    ["Policy", item.policy_reason], ["Customer message", item.source_message],
  ]);
  for (const button of byId("queue").querySelectorAll("button")) {
    button.setAttribute("aria-pressed", String(button.dataset.caseId === id));
  }
  await loadTimeline(id);
}

async function loadQueue() {
  const cases = await api("/approvals");
  const list = byId("queue");
  list.replaceChildren();
  byId("queue-status").textContent = cases.length ? "" : "No pending cases.";
  for (const item of cases) {
    const row = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.caseId = item.case_id;
    button.setAttribute("aria-pressed", String(item.case_id === selectedId));
    button.textContent = `${describe(item.action.action_type)} · ${item.action.customer_id} · ${item.case_id.slice(0, 8)}`;
    button.addEventListener("click", () => run("review-status", async () => {
      byId("note").value = "";
      await selectCase(item.case_id);
    }));
    row.append(button);
    list.append(row);
  }
}

async function run(statusId, task) {
  if (busy) return;
  busy = true;
  const status = byId(statusId);
  status.textContent = "";
  const buttons = [...document.querySelectorAll("button:not(:disabled)")];
  buttons.forEach((button) => { button.disabled = true; });
  try {
    await task(status);
  } catch (error) {
    status.textContent = error.message;
  } finally {
    buttons.forEach((button) => { button.disabled = false; });
    busy = false;
  }
}

for (const button of document.querySelectorAll("[data-message]")) {
  button.addEventListener("click", () => {
    byId("message").value = button.dataset.message;
    byId("customer").value = "demo-customer";
    byId("message").focus();
  });
}

support.addEventListener("submit", (event) => {
  event.preventDefault();
  const data = Object.fromEntries(new FormData(support));
  data.message = data.message.trim();
  if (!data.message) {
    byId("support-status").textContent = "Enter a customer message.";
    return;
  }
  run("support-status", async (status) => {
    const signature = JSON.stringify(data);
    if (retry?.signature !== signature) retry = {signature, key: crypto.randomUUID()};
    const result = await post("/support/messages", data, retry.key);
    retry = null;
    status.textContent = result.message;
    facts(byId("receipt"), [
      ["Status", describe(result.status)], ...actionFacts(result.action),
      ["Policy", result.policy_reason],
      ...Object.entries(result.result || {}).map(([key, value]) => [describe(key), describe(value)]),
    ]);
    byId("note").value = "";
    if (result.status === "pending_approval") {
      await loadQueue();
      await selectCase(result.case_id);
    } else {
      selectedId = null;
      byId("selected").hidden = true;
      await loadQueue();
      await loadTimeline(result.case_id);
    }
  });
});

review.addEventListener("submit", (event) => {
  event.preventDefault();
  const decision = event.submitter?.value;
  if (!selectedId || !decision) return;
  const data = Object.fromEntries(new FormData(review));
  data.reviewer = data.reviewer.trim();
  data.decision_note = data.decision_note.trim();
  if (!data.reviewer || (decision === "reject" && !data.decision_note)) {
    byId("review-status").textContent = "Enter a reviewer and include a note when rejecting.";
    return;
  }
  run("review-status", async (status) => {
    const id = selectedId;
    try {
      const result = await post(`/approvals/${encodeURIComponent(id)}/${decision}`, data);
      status.textContent = result.message || describe(result.result?.status || result.status);
    } finally {
      await loadQueue();
      await selectCase(id);
    }
  });
});

byId("refresh").addEventListener("click", () => run("queue-status", async () => {
  await loadQueue();
  if (selectedId) await selectCase(selectedId);
}));
run("queue-status", async () => {
  const { mode } = await api("/health");
  const example = byId("refund-example");
  for (const button of document.querySelectorAll(".mock-example")) button.hidden = mode !== "mock_only";
  if (mode === "razorpay_sandbox") {
    moneySymbol = "₹";
    example.dataset.message = "Refund ₹25 for order-demo-01";
    example.textContent = "Refund test payment";
  } else if (mode === "razorpay_checkout") {
    moneySymbol = "₹";
    const presets = document.querySelectorAll("[data-message]");
    presets[0].dataset.message = "Create test checkout for ₹25";
    presets[0].textContent = "Create test checkout";
    presets[1].dataset.message = "Check checkout status for fixture";
    presets[1].textContent = "Check checkout status";
    example.dataset.message = "Check payment status for fixture";
    example.textContent = "Check payment status";
  } else if (mode === "stripe_sandbox") {
    example.dataset.message = "Refund $25 for order-demo-01";
    example.textContent = "Refund test payment";
  }
  await loadQueue();
});
