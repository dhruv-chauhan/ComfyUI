"use strict";
const $ = id => document.getElementById(id);
const hints = {
  open: "Creators can submit confirmed paid jobs within their limits.",
  review: "Each paid Creator job needs your approval. Owner jobs are exempt.",
  paused: "Block new paid jobs for everyone. Local and in-flight jobs continue."
};
let auth, account, scopes, state, draft, busy = false;
let visible = 6;
const nameOf = id => state.names[id] || (id === state.owner ? "Owner" : id.slice(0,8));
const format = n => n.toLocaleString();
const when = ts => new Date(ts * 1000).toLocaleString("en-GB", {
  month:"short", day:"numeric", hour:"2-digit", minute:"2-digit", timeZone:"UTC"
});

function el(tag, value, className) {
  const node = document.createElement(tag);
  if (value !== undefined) node.textContent = value;
  if (className) node.className = className;
  return node;
}

function message(text, error=false) {
  $("notice").hidden = !text;
  $("notice").textContent = text;
  $("notice").className = error ? "error" : "";
}

function dirty() {
  return draft && JSON.stringify(state.policy) !== JSON.stringify(draft);
}

function changed() {
  $("save").disabled = busy || !dirty();
  $("refresh").disabled = busy;
  $("refresh").textContent = dirty() ? "Discard" : "Refresh";
  $("modelTitle").textContent = "Model availability · " + (state.models.length - draft.blocked.length)
    + " of " + state.models.length + " enabled";
  $("hint").textContent = hints[draft.mode];
  document.querySelectorAll(".segment button").forEach(btn =>
    btn.setAttribute("aria-pressed", String(btn.dataset.mode === draft.mode)));
  document.querySelectorAll("#requests button").forEach(btn => btn.disabled = busy || dirty());
  if (dirty()) message("Unsaved changes. Saving will invalidate outstanding reviews.");
  else message("");
}

function limit(input, target, key) {
  input.value = target[key] ?? "";
  input.oninput = () => {
    target[key] = input.value === "" ? null : input.valueAsNumber;
    changed();
  };
}

function person(id, member) {
  const row = el("div", undefined, "grid member");
  const person = el("div", undefined, "person");
  const name = nameOf(id);
  person.title = id;
  person.append(el("span", name.split(/\s+/).slice(0,2).map(s => s[0]).join("").toUpperCase(), "avatar"),
    el("span", name));
  const access = el("select");
  access.setAttribute("aria-label", name + " access");
  for (const role of ["Creator", "Editor", "Viewer", "Suspended"]) access.append(new Option(role, role));
  access.value = member.access;
  access.onchange = () => { member.access = access.value; changed(); };
  const field = el("input");
  Object.assign(field, {type:"number", min:1, max:1000000, placeholder:"Unlimited"});
  field.setAttribute("aria-label", name + " daily limit");
  limit(field, member, "daily");
  const label = el("label");
  label.append(field);
  row.append(person, id === state.owner ? el("span", "Owner") : access,
    el("div", format(state.today[id] || 0), "usage"), label);
  return row;
}

function activity() {
  $("events").replaceChildren();
  for (const item of state.events.slice(0, visible)) {
    const line = el("div", undefined, "event");
    const detail = el("div");
    detail.append(el("strong", item.action), el("span", " · " + item.detail));
    line.append(el("span", when(item.at)), el("div", nameOf(item.actor)), detail);
    if (item.id) line.title = item.id;
    $("events").append(line);
  }
  if (!state.events.length) $("events").append(el("p", "Policy changes and job decisions will appear here."));
  $("more").hidden = visible >= state.events.length;
}

function render(data) {
  state = data;
  $("missing").hidden = true;
  draft = structuredClone(state.policy);
  $("gate").hidden = true;
  $("controls").hidden = false;
  $("logout").hidden = false;
  $("owner").textContent = nameOf(data.owner) + " · Owner";
  $("mode").textContent = {open:"Allowed", review:"Review", paused:"Paused"}[draft.mode];
  $("mode").dataset.mode = draft.mode;
  $("usage").textContent = format(data.used) + (draft.monthly ? " / " + format(draft.monthly) : "");
  $("count").textContent = (data.models.length - draft.blocked.length) + " / " + data.models.length;
  limit($("monthly"), draft, "monthly");
  $("people").replaceChildren(...Object.entries(draft.members).map(([id, member]) => person(id, member)));
  $("choices").replaceChildren();
  for (const model of data.models) {
    const label = el("label"), field = el("input");
    field.type = "checkbox";
    field.checked = !draft.blocked.includes(model);
    field.onchange = () => {
      draft.blocked = data.models.filter((_,i) => !$("choices").children[i].firstChild.checked);
      changed();
    };
    label.append(field, model);
    $("choices").append(label);
  }
  const pending = Object.entries(data.requests).filter(([, item]) => item.status === "pending");
  $("pending").textContent = pending.length;
  $("reviews").hidden = !pending.length;
  $("requests").replaceChildren();
  for (const [id, item] of pending) {
    const row = el("div", undefined, "review");
    const info = el("div");
    info.append(el("strong", nameOf(item.owner) + " · " + item.path),
      el("p", "Expires " + when(item.expires) + " UTC · " + id.slice(0,8)));
    item.models.forEach((model,i) => info.append(el("p", model + " · " +
      Object.entries(item.settings[i]).map(([k,v]) => k + " " + v).join(", "))));
    if (item.inputs.length) info.append(el("p", "Inputs · " + item.inputs.join(", ")));
    row.append(info);
    const buttons = el("div", undefined, "actions");
    for (const decision of ["denied", "approved"]) {
      const button = el("button", decision === "approved" ? "Approve" : "Deny",
        decision === "approved" ? "primary" : "");
      button.onclick = () => sync({action:"review", id, decision});
      buttons.append(button);
    }
    row.append(buttons);
    $("requests").append(row);
  }
  activity();
  changed();
}

async function sync(body) {
  if (busy) return;
  busy = true;
  $("save").disabled = $("refresh").disabled = true;
  $("policy").inert = true;
  try {
    const token = await auth.acquireTokenSilent({account, scopes});
    const response = await fetch("/admin/api", {
      method: body ? "POST" : "GET", headers: {Authorization:"Bearer " + token.accessToken,
        "Content-Type":"application/json"}, body: body && JSON.stringify(body)
    });
    if ([401,403].includes(response.status)) {
      $("controls").hidden = true;
      $("gate").hidden = false;
      $("login").disabled = false;
      $("logout").hidden = false;
    }
    const data = await response.json();
    if (!response.ok) {
      if (data.missing) {
        $("missing").hidden = false;
        $("gate").hidden = true;
        $("controls").hidden = true;
        $("logout").hidden = false;
      }
      throw new Error(data.error || "Refresh and try again.");
    }
    render(data);
    if (body) message(body.action === "save" ? "Policy saved." : "Decision recorded.");
  } catch (e) {
    if (e.errorCode) {
      $("gate").hidden = false;
      $("controls").hidden = true;
      $("login").disabled = false;
    }
    message(e.errorCode ? "Sign in again to continue." : e.message, true);
  } finally {
    busy = false;
    $("policy").inert = false;
    $("refresh").disabled = false;
    $("save").disabled = !dirty();
    document.querySelectorAll("#requests button").forEach(btn => btn.disabled = !!dirty());
  }
}

async function start() {
  const config = await (await fetch("/admin/config")).json();
  scopes = [config.scope];
  auth = new msal.PublicClientApplication({
    auth: {clientId:config.clientId, authority:config.authority, redirectUri:location.origin + "/admin",
      postLogoutRedirectUri:location.origin + "/admin"}, cache:{cacheLocation:"sessionStorage"}
  });
  await auth.initialize();
  $("login").onclick = () => auth.loginRedirect({scopes, prompt:"select_account"});
  $("logout").onclick = () => auth.logoutRedirect({account});
  $("login").disabled = false;
  const redirect = await auth.handleRedirectPromise();
  account = redirect?.account || auth.getActiveAccount();
  if (account) {
    auth.setActiveAccount(account);
    await sync();
  }
}

document.querySelectorAll(".segment button").forEach(btn => {
  btn.onclick = () => { draft.mode = btn.dataset.mode; changed(); };
});
$("policy").onsubmit = e => e.preventDefault();
$("more").onclick = () => { visible += 10; activity(); };
$("initialize").onclick = () => {
  if (confirm("Create a new policy with paid jobs allowed and no quotas?")) sync({action:"initialize"});
};
$("refresh").onclick = () => { if (dirty()) render(state); sync(); };
$("save").onclick = () => {
  if ($("policy").reportValidity()) sync({action:"save", revision:state.revision, policy:draft});
};
window.addEventListener("beforeunload", e => { if (dirty()) { e.preventDefault(); e.returnValue = ""; } });
start().catch(() => message("Could not complete Microsoft sign-in. Reload or sign in again.", true));
