// Implements: T-134, SC-02, SC-14. Text only: nothing from the server is parsed as HTML.
"use strict";

const token = document.querySelector('meta[name="csrf-token"]').content;
const status = document.getElementById("status");

async function call(url, method, body) {
  const options = { method, headers: { "X-CSRF-Token": token } };
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(url, options);
  const data = response.status === 204 ? null : await response.json();
  if (!response.ok) {
    throw new Error(data && data.detail ? data.detail : "The request failed.");
  }
  return data;
}

function add(parent, tag, text) {
  const node = document.createElement(tag);
  node.textContent = text;
  parent.appendChild(node);
  return node;
}

function showAnswer(answer) {
  const article = document.createElement("article");
  add(article, "h3", answer.question);
  add(article, "p", answer.text);
  const list = add(article, "dl", "");
  add(list, "dt", "Outcome");
  add(list, "dd", answer.outcome);
  for (const query of answer.queries) {
    add(list, "dt", "Metric");
    add(list, "dd", query.metric);
    add(list, "dt", "Filters");
    const filters = Object.entries(query.filters).map(([k, v]) => `${k}=${v}`).join(" ");
    add(list, "dd", filters || "none");
  }
  for (const data of answer.datasets) {
    add(list, "dt", "Data");
    const behind = data.lagging_sources.length ? ` (no recent change from: ${data.lagging_sources.join(", ")}; idle or delayed)` : "";
    add(list, "dd", `${data.dataset} as of ${data.as_of}${behind}`);
  }
  document.getElementById("new-answers").prepend(article);
}

async function poll(url, show) {
  for (let attempt = 0; attempt < 30; attempt += 1) {
    const data = await call(url, "GET");
    if (data.status !== "pending") {
      show(data);
      return;
    }
    await new Promise((resolve) => setTimeout(resolve, 2000));
  }
  status.textContent = "Still waiting. Try again later.";
}

function body(form) {
  const data = Object.fromEntries(new FormData(form));
  if ("record_ids" in data) {
    data.record_ids = [data.record_ids];
  }
  if ("column" in data) {
    return { values: { [data.column]: data.value }, reason: data.reason };
  }
  if ("comment" in data && !data.comment) {
    delete data.comment;
  }
  return data;
}

async function submit(form) {
  if (form.hasAttribute("data-ask")) {
    showAnswer(await call("/v1/questions", "POST", body(form)));
    status.textContent = "Answered.";
  } else if (form.dataset.send) {
    await call(form.dataset.send, form.dataset.method || "POST", body(form));
    status.textContent = "Saved.";
  } else if (form.dataset.trace) {
    const trace = await call(`/v1/answers/${encodeURIComponent(form.dataset.trace)}/traces`, "POST");
    await poll(`/v1/traces/${trace.trace_id}?limit=100`, (data) => {
      document.getElementById("trace").textContent = JSON.stringify(data.items, null, 2);
      status.textContent = `Trace ${data.status}.`;
    });
  } else if (form.dataset.file) {
    const request = await call(`/v1/review/supplier-files/${form.dataset.file}/retrievals`, "POST");
    await poll(`/v1/review/retrievals/${request.retrieval_id}`, (data) => {
      if (data.download_url) {
        window.location.assign(data.download_url);
      }
      status.textContent = `File request ${data.status}.`;
    });
  }
}

document.addEventListener("submit", (event) => {
  const form = event.target;
  if (form.getAttribute("method") === "get") {
    return;
  }
  event.preventDefault();
  status.textContent = "Working.";
  submit(form).catch((error) => {
    status.textContent = error.message;
  });
});

document.querySelector("[data-signout]").addEventListener("click", () => {
  call("/auth/logout", "POST").then(() => window.location.assign("/auth/login"));
});
