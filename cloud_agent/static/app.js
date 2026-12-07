// Everything from the server is put on the page as text, never as markup.
const app = document.getElementById("app");
const el = (tag, props = {}, ...kids) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...kids);
  return node;
};
const call = async (method, path, body) => {
  const response = await fetch(path, {
    method, headers: body ? {"Content-Type": "application/json"} : {}, body: body && JSON.stringify(body),
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || response.status);
  return data;
};
const show = (text) => app.append(el("p", {className: "error"}, text));
let timer;

async function home() {
  const repo = el("input", {type: "text", placeholder: "owner/name"});
  const request = el("textarea", {rows: 4, placeholder: "What should the agent do?"});
  const error = el("p", {className: "error"});
  const list = el("div");
  const send = el("button", {textContent: "Start"});
  send.onclick = async () => {
    try {
      const {id} = await call("POST", "/api/tasks", {repo: repo.value, request: request.value});
      location.href = "/tasks/" + id;
    } catch (e) { error.textContent = e.message; }
  };
  app.replaceChildren(repo, request, send, error, el("h2", {}, "Tasks"), list);
  const refresh = async () => {
    const tasks = (await call("GET", "/api/tasks")).reverse();
    list.replaceChildren(...tasks.map((t) => el("a", {className: "task", href: "/tasks/" + t.id},
      el("span", {className: "status"}, t.status), " ", t.repo, " ",
      el("span", {className: "meta"}, t.creator || "", " — ", t.request.slice(0, 100)))));
  };
  await refresh();
  timer = setInterval(() => refresh().catch(() => {}), 3000);
}

async function one(id) {
  const head = el("div");
  const stream = el("div");
  const controls = el("div");
  app.replaceChildren(head, controls, stream);
  let seen = 0, shownStatus = null;
  const poll = async () => {
    const task = await call("GET", "/api/tasks/" + id);
    head.replaceChildren(el("h2", {}, task.repo), el("p", {className: "meta"}, task.creator || "", " — ", task.request),
      el("p", {}, el("span", {className: "status"}, task.status), task.reason ? " — " + task.reason : "",
        task.pull_request ? [" — ", el("a", {href: task.pull_request}, task.pull_request)] : ""));
    const group = task.status === "queued" ? "running" : task.status; // typing survives the start
    if (shownStatus !== group) {
      shownStatus = group;
      controls.replaceChildren();
      // anyone may press these: the server refuses whoever did not create the Task
      if (task.status === "queued" || task.status === "running") {
        const text = el("textarea", {rows: 2, placeholder: "Tell the agent something; it reads this before its next step"});
        controls.append(el("button", {textContent: "Stop", onclick: () => act("stop")}), text,
          el("button", {textContent: "Send message", onclick: async () => { if (await act("message", {text: text.value})) text.value = ""; }}));
      }
      if (task.status === "paused") controls.append(el("button", {textContent: "Continue", onclick: () => act("resume")}));
      if (task.pull_request && !["queued", "running", "paused"].includes(task.status)) {
        const message = el("textarea", {rows: 3, placeholder: "More work on this pull request"});
        controls.append(message, el("button", {textContent: "Send", onclick: () => act("follow-up", {message: message.value})}));
      }
    }
    for (const e of await call("GET", `/api/tasks/${id}/events?after=${seen}`)) {
      seen++;
      if (e.type === "tool_started" || e.type === "attempt") continue;
      const text = e.text || e.output || e.reason || e.command || (e.tool_calls || []).map((c) => c.name + " " + JSON.stringify(c.input)).join("\n") || "";
      stream.append(el("div", {className: "event"}, el("span", {className: "meta"}, e.type), el("pre", {}, text)));
    }
  };
  const act = async (what, body = {}) => {
    try { await call("POST", `/api/tasks/${id}/${what}`, body); return true; } catch (e) { show(e.message); return false; }
  };
  await poll();
  timer = setInterval(() => poll().catch(() => {}), 1000);
}

const match = location.pathname.match(/^\/tasks\/([^/]+)$/);
(match ? one(match[1]) : home()).catch((e) => show(e.message));
