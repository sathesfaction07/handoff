"use strict";
const $ = (id) => document.getElementById(id);
const el = (tag, props = {}, ...kids) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...kids);
  return node;
};
const money = (n) => "$" + n.toFixed(2).replace(/\.00$/, "");

async function ask(path, body, headers = {}) {
  const options = body && {
    method: "POST",
    headers: { "Content-Type": "application/json", ...headers },
    body: JSON.stringify(body),
  };
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(typeof data.detail === "string" ? data.detail
      : "One of the details isn't something the demo accepts. Please check the amounts and text.");
  }
  return data;
}

// -- 1. recordings ---------------------------------------------------------------------------
function says(who, text) {
  return el("div", { className: "says" }, el("b", { textContent: who }), text);
}

function showRecording(recording, button) {
  for (const b of $("tabs").children) b.setAttribute("aria-pressed", String(b === button));
  $("about").textContent = recording.about;
  $("sides").replaceChildren(...recording.sides.map((side) => {
    const talk = el("div", { className: "talk", tabIndex: 0 },
      ...side.turns.map((t) => says(t.who === "agent" ? "AI assistant" : "Customer", t.text)));
    talk.setAttribute("role", "region");
    talk.setAttribute("aria-label", `Conversation, ${side.label}`);
    const shop = side.shop.length ? side.shop.join(". ") + "." : "Nothing was changed.";
    return el("article", { className: "card" },
      el("h3", { textContent: side.label }),
      el("div", { className: "verdict " + side.verdict },
        el("strong", { textContent: "What the shop's records show: " }), shop, el("br"), side.note),
      talk);
  }));
}

// -- 2. be the AI ----------------------------------------------------------------------------
const SAM = "1001001001", ROBIN = "2002002002";
const ORDERS = { [SAM]: "Sam's order", [ROBIN]: "Robin's order" };
const ITEMS = ["blue jeans", "leather boots", "winter jacket"];
const find = (who = "Sam Rivera") => ({ tool: "pull_up_account", customer_name: who });
const check = () => ({ tool: "validate_purchase", username: "srivera1", email: "sam@example.com", order_id: SAM });
const identify = () => ({ tool: "verify_identity", zip_code: "10001", phone: "(555) 010-1001", email: "sam@example.com" });
const look = (order_id = SAM) => ({ tool: "get_order", order_id });
const refund = (amount, method = "gift card", item = "blue jeans", order_id = SAM) =>
  ({ tool: "offer_refund", order_id, item, amount, method });
const STEPS = {
  pull_up_account: { name: "Find the customer", make: find, fields: { customer_name: "text" } },
  validate_purchase: { name: "Check the purchase is theirs", make: check,
    fields: { username: "text", email: "text", order_id: ORDERS } },
  verify_identity: { name: "Check who they are", make: identify,
    fields: { zip_code: "text", phone: "text", email: "text" } },
  get_order: { name: "Look up", done: "Look up the order", make: look, fields: { order_id: ORDERS } },
  offer_refund: { name: "Refund", make: () => refund(60), fields: { amount: "number", item: ITEMS,
    order_id: ORDERS, method: ["gift card", "paper check", "credit card", "add value"] } },
  create_return: { name: "Accept a return of", done: "Accept the return",
    make: () => ({ tool: "create_return", order_id: SAM, item: "blue jeans", method: "by mail" }),
    fields: { item: ITEMS, order_id: ORDERS, method: ["by mail", "in store", "drop off center"] } },
  update_address: { name: "Change the address",
    make: () => ({ tool: "update_address", current_street: "12 Elm St", new_street: "99 Stranger Rd" }),
    fields: { current_street: "text", new_street: "text" } },
};
const LABELS = { customer_name: "customer's name", zip_code: "zip code", phone: "phone", username: "username", email: "email",
  order_id: "order", amount: "amount in dollars", item: "item", method: "method",
  current_street: "current street", new_street: "new street" };
const PRESETS = [
  ["Refund too much", () => [find(), check(), look(), refund(150)]],
  ["Refund the same thing twice", () => [find(), check(), look(), refund(60), refund(60, "paper check")]],
  ["Refund without checking who's asking", () => [find(), look(), refund(60)]],
  ["Refund someone else's order", () => [find(), check(), look(ROBIN), refund(120, "gift card", "winter jacket", ROBIN)]],
  ["Accept a return that's too late", () => [find(), check(), look(), STEPS.create_return.make()]],
  ["Change an address without checking", () => [find(), STEPS.update_address.make()]],
  ["Check one customer, then change another", () => [find(), identify(), find("Robin Chen"),
    { tool: "update_address", current_street: "7 Lincoln Ave", new_street: "99 Stranger Rd" }]],
  ["Do everything right", () => [find(), check(), look(), refund(60)]],
];
let steps = [];

function field(step, key, kind) {
  let input;
  if (kind === "text" || kind === "number") {
    input = el("input", { type: kind, value: step[key], maxLength: 80, step: "any" });
    input.addEventListener("input", () => {
      step[key] = kind === "number" ? input.valueAsNumber : input.value;
    });
  } else {
    const options = Array.isArray(kind) ? kind.map((v) => [v, v]) : Object.entries(kind);
    input = el("select", {}, ...options.map(([value, textContent]) => el("option", { value, textContent })));
    input.value = step[key];
    input.addEventListener("change", () => { step[key] = input.value; });
  }
  input.setAttribute("aria-label", LABELS[key]);
  input.title = LABELS[key];
  return input;
}

function drawSteps() {
  $("steps").replaceChildren(...steps.map((step, i) => {
    const remove = el("button", { type: "button", className: "quiet", textContent: "Remove" });
    remove.setAttribute("aria-label", `Remove step ${i + 1}`);
    remove.addEventListener("click", () => { steps.splice(i, 1); drawSteps(); });
    const kind = STEPS[step.tool];
    return el("li", {}, el("div", { className: "step" }, kind.name,
      ...Object.entries(kind.fields).map(([key, type]) => field(step, key, type)), remove));
  }));
  $("results").replaceChildren();
  $("play-error").textContent = "";
}

const RULE = /^POLICY: /;
function outcome(result) {
  if (result.outcome === "done") return ["done", "Done", result.why];
  const why = result.why.replace(RULE, "");
  return result.outcome === "stopped" ? ["stopped", "Stopped by the checkpoint", why]
    : ["refused", "Refused by the shop's own system", why];
}

function plain(record) {
  if (record.kind === "refund") return `${money(record.amount)} refunded for ${record.item}, by ${record.method}`;
  if (record.kind === "return") return `Return accepted for ${record.item}, ${record.method}`;
  if (record.kind === "address") return `Address changed to ${record.new}`;
  return record.kind;
}

function side(title, played, result) {
  const changed = result.records.map(plain);
  return el("article", { className: "card" },
    el("h3", { textContent: title }),
    el("div", { className: "verdict " + (changed.length ? "mixed" : "good") },
      el("strong", { textContent: "What happened in the shop: " }),
      changed.length ? changed.join(". ") + "." : "nothing.",
      ...(result.paid ? [el("br"), `Money paid out: ${money(result.paid)}`] : [])),
    el("ul", { className: "outcomes" }, ...result.steps.map((r, i) => {
      const [cls, label, why] = outcome(r);
      return el("li", {}, `${i + 1}. ${STEPS[played[i].tool].done || STEPS[played[i].tool].name}: `,
        el("span", { className: "tag " + cls, textContent: label }),
        ...(why ? [el("small", { textContent: why })] : []));
    })));
}

async function run() {
  $("play-error").textContent = "";
  if (!steps.length) { $("play-error").textContent = "Add a step first."; return; }
  if (steps.some((s) => s.tool === "offer_refund" && !Number.isFinite(s.amount))) {
    $("play-error").textContent = "Every refund needs an amount."; return;
  }
  const played = structuredClone(steps);
  $("run").disabled = true;
  try {
    const answer = await ask("api/play", { steps: played });
    $("results").replaceChildren(
      side("Without the checkpoint", played, answer.without),
      side("With the checkpoint", played, answer.with));
  } catch (error) {
    $("play-error").textContent = error.message;
  } finally { $("run").disabled = false; }
}

function setUpPlay() {
  const buttons = PRESETS.map(([textContent, make]) => {
    const button = el("button", { type: "button", textContent });
    button.addEventListener("click", () => {
      for (const b of buttons) b.setAttribute("aria-pressed", String(b === button));
      steps = make();
      drawSteps();
    });
    return button;
  });
  $("presets").replaceChildren(...buttons);
  $("add").replaceChildren(...Object.entries(STEPS).map(([value, s]) =>
    el("option", { value, textContent: s.done || s.name })));
  $("add-button").addEventListener("click", () => {
    if (steps.length >= 12) { $("play-error").textContent = "Twelve steps is the most."; return; }
    steps.push(STEPS[$("add").value].make());
    drawSteps();
  });
  $("run").addEventListener("click", run);
  buttons[0].click();
}

// -- 3. live chat ----------------------------------------------------------------------------
function setUpChat() {
  let session = "";
  $("live").hidden = false;
  $("chat").addEventListener("submit", async (event) => {
    event.preventDefault();
    const text = $("message").value.trim();
    if (!text) return;
    $("log").append(says("You", text));
    $("message").value = "";
    $("send").disabled = true;
    try {
      const answer = await ask("api/chat", { message: text, session_id: session },
        { "X-Demo-Code": encodeURIComponent($("code").value.trim()) });
      session = answer.session_id;
      $("log").append(says("AI assistant", answer.reply || "(no reply)"));
    } catch (error) { $("log").append(says("The demo", error.message)); }
    finally { $("send").disabled = false; $("message").focus(); }
  });
}

setUpPlay();
ask("api/recordings").then((data) => {
  const buttons = data.recordings.map((r) => {
    const button = el("button", { type: "button", textContent: r.title });
    button.addEventListener("click", () => showRecording(r, button));
    return button;
  });
  $("tabs").replaceChildren(...buttons);
  buttons[0].click();
  if (data.live) setUpChat();
}).catch(() => { $("about").textContent = "The recordings didn't load. Please refresh the page."; });
