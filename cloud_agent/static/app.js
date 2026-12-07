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

const choose = (providers) => el("select", {}, ...providers.map((p) => el("option", {value: p.name, textContent: `${p.name} (${p.model})`})));

async function settings(box, refresh) {
  const mine = await call("GET", "/api/providers");
  const field = (placeholder, type = "text") => el("input", {type, placeholder});
  const name = field("name"), model = field("model"), key = field("API key", "password"), url = field("base URL (optional)");
  const format = el("select", {}, el("option", {value: "anthropic", textContent: "Anthropic"}),
    el("option", {value: "openai", textContent: "OpenAI-compatible"}));
  const error = el("p", {className: "error"});
  const save = el("button", {textContent: "Save provider", onclick: async () => {
    try {
      await call("POST", "/api/providers", {name: name.value, format: format.value, model: model.value, key: key.value, base_url: url.value});
      key.value = ""; await refresh();
    } catch (e) { error.textContent = e.message; }
  }});
  box.replaceChildren(el("h2", {}, "Your providers"),
    ...mine.map((p) => el("p", {}, `${p.name}: ${p.format}, ${p.model} `,
      el("button", {textContent: "Remove", onclick: async () => { await call("POST", `/api/providers/${encodeURIComponent(p.name)}/remove`, {}); await refresh(); }}))),
    name, format, model, key, url, save, error);
  return mine;
}

async function home() {
  const repo = el("input", {type: "text", placeholder: "owner/name"});
  const request = el("textarea", {rows: 4, placeholder: "What should the agent do?"});
  const error = el("p", {className: "error"});
  const list = el("div");
  const send = el("button", {textContent: "Start"});
  const box = el("div");
  let picker = el("select");
  const reload = async () => { const mine = await settings(box, reload); picker = choose(mine); form.replaceChildren(repo, request, picker, send, error); };
  const form = el("div");
  send.onclick = async () => {
    try {
      const {id} = await call("POST", "/api/tasks", {repo: repo.value, request: request.value, provider: picker.value});
      location.href = "/tasks/" + id;
    } catch (e) { error.textContent = e.message; }
  };
  app.replaceChildren(form, el("h2", {}, "Tasks"), list, box);
  await reload();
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
      if (task.status === "paused") {
        const pick = choose(await call("GET", "/api/providers"));
        pick.value = task.provider || pick.value;
        controls.append(pick, el("button", {textContent: "Switch provider and continue", onclick: async () => {
          if (await act("switch-provider", {name: pick.value})) await act("resume");
        }}), el("button", {textContent: "Continue", onclick: () => act("resume")}));
      }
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
