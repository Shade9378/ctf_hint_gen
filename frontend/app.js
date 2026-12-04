const $ = (id) => document.getElementById(id);
const config = window.HINT_DEMO_CONFIG || {};
const apiBase = (config.apiBase || "").replace(/\/$/, "");
const pageEvent = crypto.randomUUID();
const state = { challenges: [], selected: null, token: null, online: false, busy: false, cwd: "/challenge", history: [], historyIndex: 0, solved: false, guidance: {}, collapsed: new Set(), connecting: false, system: "hybrid", maxOutputTokens: 8192, workspaceOpen: false, instance: null };
let noticeTimer;
let previousToken = null;
let panelVersion = 0;
let panelRequest = false;
const logEvents = { "llm-log": [], "hybrid-log": [] };
let hybridGenerating = false;
let workspaceStarting = false;
let llmGenerating = false;
const cancelling = { llm: false, hybrid: false };
let darkMode = false;
try { darkMode = localStorage.getItem("ctf-theme") === "dark"; } catch {}
document.documentElement.dataset.theme = darkMode ? "dark" : "light";
$("dark-mode").checked = darkMode;
try {
  previousToken = sessionStorage.getItem("ctf-workspace");
  sessionStorage.removeItem("ctf-workspace");
  sessionStorage.removeItem("ctf-hint-system");
} catch {}

function persistToken(token) {
  state.token = token;
  try {
    if (token) sessionStorage.setItem("ctf-workspace", token);
    else sessionStorage.removeItem("ctf-workspace");
  } catch {}
}

function notice(message) {
  $("notice").textContent = message;
  $("notice").hidden = false;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => { $("notice").hidden = true; }, 8000);
}

async function api(path, { method = "GET", body, timeout = 240000, auth = true } = {}) {
  const token = auth ? state.token : null;
  const controller = new AbortController();
  const timer = timeout === null ? null : setTimeout(() => controller.abort(), timeout);
  try {
    const headers = {};
    if (body !== undefined) headers["Content-Type"] = "application/json";
    if (token) headers.Authorization = `Bearer ${token}`;
    const response = await fetch(`${apiBase}${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body), signal: controller.signal, cache: "no-store", credentials: "omit" });
    if (response.status === 204) return null;
    const data = await response.json();
    if (!response.ok) {
      if (response.status === 401 && token && token === state.token) { resetWorkspaceState(); updateControls(); }
      const detail = Array.isArray(data.detail) ? data.detail.map((item) => item.msg).join("; ") : data.detail;
      throw new Error(detail || `Request failed (${response.status}).`);
    }
    return data;
  } catch (error) {
    if (error.name === "AbortError") throw new Error("Request timed out. The server may still be working; wait before retrying.");
    throw error;
  } finally { clearTimeout(timer); }
}

function updateControls() {
  const active = Boolean(state.token);
  const available = state.online && !state.busy;
  $("workspace-launcher").hidden = active && state.workspaceOpen;
  $("terminal").hidden = !active || !state.workspaceOpen;
  $("start-session").disabled = !available || !state.selected?.ready;
  $("start-session").textContent = workspaceStarting ? "Starting..." : "Open workspace";
  $("end-session").disabled = !available;
  for (const id of ["flag", "submit-flag"]) $(id).disabled = !active || !available;
  for (const id of ["command", "run-command"]) $(id).disabled = !active || !state.workspaceOpen || !available;
  const running = Boolean(state.instance?.running);
  $("instance-controls").hidden = !state.selected?.has_instance;
  $("launch-instance").hidden = running;
  $("stop-instance").hidden = !running;
  $("launch-instance").disabled = !available || !state.selected?.ready;
  $("stop-instance").disabled = !available;
  $("instance-details").textContent = running ? `Host: ${state.instance.host}\nPort: ${state.instance.port}\nUsername: ${state.instance.username}` : "Additional details appear once you launch your instance.";
  $("hint-system").disabled = !available;
  const remaining = state.solved ? 0 : (state.guidance[$("hint-system").value]?.remaining ?? 4);
  $("request-hint").textContent = `Hint (${remaining} left)`;
  $("request-hint").disabled = !active || !available || remaining === 0 || !state.guidance[$("hint-system").value];
  $("request-hint").title = remaining ? "Reveal the next hint level" : "All levels revealed for this step";
  const mode = $("hint-system").value;
  document.querySelector(".description-column").dataset.mode = mode;
  $("rule-panel").hidden = mode !== "rulebased";
  $("llm-panel").hidden = mode !== "llm";
  $("hybrid-panel").hidden = mode !== "hybrid";
  const tokenParent = mode === "llm" ? $("llm-panel") : document.querySelector(".generation-limits");
  if ($("token-limit-param").parentElement !== tokenParent) tokenParent.prepend($("token-limit-param"));
  $("max-output-tokens").disabled = !available || hybridGenerating || llmGenerating;
  $("generate-model").disabled = !active || !available || hybridGenerating;
  $("generate-model").hidden = hybridGenerating;
  $("cancel-llm").hidden = !active || !llmGenerating;
  $("cancel-generation").hidden = !active || !hybridGenerating;
  $("cancel-llm").disabled = cancelling.llm;
  $("cancel-generation").disabled = cancelling.hybrid;
  $("cancel-llm").textContent = cancelling.llm ? "Stopping..." : "Cancel";
  $("cancel-generation").textContent = cancelling.hybrid ? "Stopping..." : "Cancel";
  for (const id of ["solving-loops", "max-steps", "max-time", "solution-paths"]) $(id).disabled = hybridGenerating;
  $("prompt").textContent = `ctf:${state.cwd}$`;
}

async function working(action) {
  if (state.busy) return;
  state.busy = true;
  updateControls();
  try { await action(); }
  catch (error) { notice(error.message); }
  finally { state.busy = false; updateControls(); }
}

function renderLibrary() {
  $("challenge-list").replaceChildren();
  for (const category of ["Cryptography", "Reverse Engineering", "Forensics"]) {
    const section = document.createElement("details");
    section.className = "category-group";
    section.open = !state.collapsed.has(category);
    const label = document.createElement("summary");
    label.textContent = category;
    section.append(label);
    section.addEventListener("toggle", () => {
      if (section.open) state.collapsed.delete(category);
      else state.collapsed.add(category);
    });
    for (const item of state.challenges.filter((item) => item.category === category)) {
      const button = document.createElement("button");
      button.className = `challenge-item${state.selected?.id === item.id ? " active" : ""}`;
      button.setAttribute("aria-pressed", String(state.selected?.id === item.id));
      const title = document.createElement("span");
      title.textContent = item.title;
      const tier = document.createElement("span");
      tier.className = "tier";
      tier.dataset.tier = item.difficulty;
      tier.textContent = item.difficulty[0].toUpperCase() + item.difficulty.slice(1);
      button.append(title, tier);
      button.addEventListener("click", () => {
        if (state.busy) return;
        if (state.token && state.selected?.id !== item.id) {
          if (!window.confirm("Switch problems? Your current milestone model and workspace files will not be saved.")) return;
          working(async () => {
            await closeWorkspace();
            selectChallenge(item);
          });
          return;
        }
        selectChallenge(item);
      });
      section.append(button);
    }
    $("challenge-list").append(section);
  }
}

function selectChallenge(item) {
  const changed = state.selected?.id !== item.id;
  state.selected = item;
  $("challenge-title").textContent = item.title;
  $("instructions").textContent = item.context.trim();
  $("files").textContent = `Files in /challenge: ${item.files.join(", ")}`;
  const labels = { hybrid: "Hybrid", rulebased: "Rule-based", llm: "LLM" };
  $("hint-system").replaceChildren(...item.hint_systems.map((name) => {
    const option = document.createElement("option");
    option.value = name;
    option.textContent = labels[name];
    return option;
  }));
  if (item.hint_systems.includes(state.system)) $("hint-system").value = state.system;
  $("session-message").textContent = item.ready ? "" : "This challenge needs preparation.";
  if (changed && !state.token) {
    clearPanels();
    state.guidance = {};
    $("hint-result").replaceChildren();
    $("flag-result").textContent = "";
    $("flag").value = "";
  }
  renderLibrary();
  updateControls();
}

function terminalLine(entry, cwd = state.cwd) {
  const block = document.createElement("div");
  block.className = `terminal-entry${entry.exit_code ? " terminal-error" : ""}`;
  if (entry.cmd) {
    const command = document.createElement("div");
    command.className = "terminal-command";
    command.textContent = `ctf:${cwd}$ ${entry.cmd}`;
    block.append(command);
  }
  const output = document.createElement("pre");
  output.textContent = entry.output || (entry.exit_code ? `Exit code: ${entry.exit_code}` : "");
  block.append(output);
  $("terminal-output").append(block);
  while ($("terminal-output").children.length > 100) $("terminal-output").firstElementChild.remove();
  $("terminal-output").scrollTop = $("terminal-output").scrollHeight;
}

function applyEntry(entry, cwd = state.cwd) {
  if (entry.guidance) state.guidance = entry.guidance;
  if (entry.solved || entry.accepted) state.solved = true;
  if (entry.action_type === "shell_command") {
    terminalLine(entry, cwd);
    state.cwd = entry.cwd || state.cwd;
  } else if (entry.action_type === "hint_request" && entry.system_selected === $("hint-system").value) {
    const block = document.createElement("div");
    block.className = "hint-entry";
    const label = document.createElement("strong");
    label.textContent = entry.cancelled ? "Cancelled" : entry.exit_code ? "Generation failed" : `Hint ${entry.hint_level || 1}`;
    const text = document.createElement("p");
    text.textContent = entry.output;
    block.append(label, text);
    $("hint-result").append(block);
  } else if (entry.action_type === "flag_submission") {
    $("flag-result").textContent = entry.output;
    $("flag-result").className = `feedback ${entry.accepted ? "success" : "error"}`;
    if (entry.accepted) $("flag").value = "";
  }
  updateControls();
  refreshPanels().catch(() => {});
}

async function connect() {
  if (state.connecting) return;
  state.connecting = true;
  state.online = false;
  updateControls();
  $("retry").hidden = true;
  $("connection-banner").hidden = false;
  const deadline = Date.now() + (config.wakeTimeoutMs || 180000);
  let ready = false;
  let attempt = 0;
  while (Date.now() < deadline) {
    attempt++;
    $("connection-message").textContent = attempt === 1 ? "Connecting..." : "Waking up the server...";
    try {
      const result = await api("/api/visit", { method: "POST", body: { event_id: pageEvent }, auth: false, timeout: Math.min(15000, Math.max(1, deadline - Date.now())) });
      if (result.status === "ok") { ready = true; break; }
    } catch {}
    await new Promise((resolve) => setTimeout(resolve, Math.min(1000 + attempt * 500, 5000)));
  }
  try {
    if (!ready) throw new Error("Server unavailable. Try again.");
    const data = await api("/api/challenges", { auth: false, timeout: 15000 });
    state.challenges = data.challenges;
    state.online = true;
    if (previousToken) {
      const response = await fetch(`${apiBase}/api/session`, { method: "DELETE", headers: { Authorization: `Bearer ${previousToken}` }, signal: AbortSignal.timeout(15000), credentials: "omit" });
      if (!response.ok && response.status !== 401) throw new Error("Could not clear the previous session. Retry.");
      previousToken = null;
    }
    if (!state.token) selectChallenge(state.selected || state.challenges[0]);
    $("connection-banner").hidden = true;
  } catch (error) {
    state.online = false;
    $("connection-message").textContent = error.message;
    $("retry").hidden = false;
  } finally { state.connecting = false; updateControls(); }
}

async function createSession(openWorkspace) {
  if ($("hint-system").value !== "rulebased") await saveTokenLimit();
  const result = await api("/api/sessions", { method: "POST", body: { challenge_id: state.selected.id, open_workspace: openWorkspace, max_output_tokens: state.maxOutputTokens } });
  persistToken(result.token);
  state.cwd = result.cwd;
  state.guidance = result.guidance || {};
  state.instance = result.instance;
  state.workspaceOpen = result.workspace_open;
  state.solved = false;
  state.history = [];
  state.historyIndex = 0;
  $("hint-result").replaceChildren();
  $("flag-result").textContent = "";
}

$("start-session").addEventListener("click", () => working(async () => {
  workspaceStarting = true;
  $("session-message").textContent = "";
  updateControls();
  try {
    if (!state.token) await createSession(true);
    else {
      const result = await api("/api/session/workspace", { method: "POST" });
      state.workspaceOpen = result.workspace_open;
      state.cwd = result.cwd;
      state.instance = result.instance;
    }
    $("terminal-output").replaceChildren();
    $("hint-result").replaceChildren();
    $("flag-result").textContent = "";
    terminalLine({ output: "Files are in /challenge. Type ls to begin." });
    $("session-message").textContent = "";
    await heartbeat();
  } catch (error) { $("session-message").textContent = "Could not open workspace."; throw error; }
  finally { workspaceStarting = false; }
}));

$("launch-instance").addEventListener("click", () => working(async () => {
  const created = !state.token;
  try {
    if (created) await createSession(false);
    $("instance-details").textContent = "Launching instance...";
    const result = await api("/api/session/instance", { method: "POST" });
    state.instance = result.instance;
  } catch (error) {
    if (created && state.token && !state.workspaceOpen) {
      await api("/api/session", { method: "DELETE" });
      persistToken(null);
      state.instance = null;
    }
    throw error;
  }
}));

$("stop-instance").addEventListener("click", () => working(async () => {
  const result = await api("/api/session/instance", { method: "DELETE" });
  state.instance = result.instance;
  if (!state.workspaceOpen) {
    await api("/api/session", { method: "DELETE" });
    resetWorkspaceState();
  }
}));

async function closeWorkspace() {
  await api("/api/session", { method: "DELETE" });
  resetWorkspaceState();
}

function resetWorkspaceState() {
  persistToken(null);
  state.workspaceOpen = false;
  state.instance = null;
  hybridGenerating = false;
  llmGenerating = false;
  cancelling.llm = false;
  cancelling.hybrid = false;
  clearPanels();
  state.solved = false;
  state.guidance = {};
  state.cwd = "/challenge";
  $("hint-result").replaceChildren();
  $("flag-result").textContent = "";
  $("flag").value = "";
  $("terminal-output").replaceChildren();
  $("command").value = "";
  state.history = [];
  state.historyIndex = 0;
}

$("end-session").addEventListener("click", () => working(closeWorkspace));

$("command-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const command = $("command").value.trim();
  if (!command || !state.token || state.busy) return;
  $("hint-result").replaceChildren();
  if (command === "clear") { $("terminal-output").replaceChildren(); $("command").value = ""; return; }
  working(async () => {
    const cwd = state.cwd;
    state.history.push(command);
    state.historyIndex = state.history.length;
    $("command").value = "";
    llmGenerating = /^hint\b.*(?:--llm\b|--sys\s+llm\b)/.test(command);
    updateControls();
    try {
      if (llmGenerating) await saveTokenLimit();
      applyEntry(await api("/api/session/command", { method: "POST", body: { command }, timeout: llmGenerating ? null : 240000 }), cwd);
    }
    catch (error) { terminalLine({ cmd: command, output: error.message, exit_code: 1 }, cwd); }
    finally { llmGenerating = false; cancelling.llm = false; }
  }).then(() => $("command").focus());
});

$("command").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); $("command-form").requestSubmit(); }
  if ((event.key === "ArrowUp" || event.key === "ArrowDown") && !$("command").value.includes("\n")) {
    event.preventDefault();
    state.historyIndex = Math.max(0, Math.min(state.history.length, state.historyIndex + (event.key === "ArrowUp" ? -1 : 1)));
    $("command").value = state.history[state.historyIndex] || "";
  }
  if (event.ctrlKey && event.key.toLowerCase() === "l") { event.preventDefault(); $("terminal-output").replaceChildren(); }
});

$("flag-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const flag = $("flag").value.trim();
  if (flag) working(async () => applyEntry(await api("/api/session/flag", { method: "POST", body: { flag } })));
});

$("request-hint").addEventListener("click", () => working(async () => {
  if ($("hint-system").value === "llm") await saveTokenLimit();
  llmGenerating = $("hint-system").value === "llm";
  cancelling.llm = false;
  updateControls();
  $("request-hint").textContent = "Loading...";
  try {
      applyEntry(await api("/api/session/hint", { method: "POST", body: { system: $("hint-system").value }, timeout: llmGenerating ? null : 240000 }));
  } finally { llmGenerating = false; cancelling.llm = false; }
}));

async function cancelGeneration(system) {
  if (!state.token || cancelling[system]) return;
  cancelling[system] = true;
  updateControls();
  try {
    await api("/api/session/cancel", { method: "POST", body: { system }, timeout: 15000 });
    await refreshPanels();
  } catch (error) {
    cancelling[system] = false;
    notice(error.message);
  }
  updateControls();
}

$("cancel-llm").addEventListener("click", () => cancelGeneration("llm"));
$("cancel-generation").addEventListener("click", () => cancelGeneration("hybrid"));

async function heartbeat() {
  if (!state.token || !state.online || document.visibilityState !== "visible") return;
  try { await api("/api/session/heartbeat", { method: "POST", timeout: 10000 }); }
  catch (error) { if (!state.token) notice(error.message); }
}

document.querySelectorAll(".log-disclosure").forEach((button) => {
  button.addEventListener("click", () => {
    const expanded = button.getAttribute("aria-expanded") !== "true";
    button.setAttribute("aria-expanded", String(expanded));
    $(button.getAttribute("aria-controls")).hidden = !expanded;
    button.closest(".collapsible-section").classList.toggle("collapsed", !expanded);
  });
});
document.querySelectorAll(".download-log").forEach((button) => {
  button.addEventListener("click", async () => {
    const system = button.dataset.system;
    const version = panelVersion;
    const challenge = state.selected?.id;
    button.disabled = true;
    try {
      const events = state.token ? (await api(`/api/session/panels?system=${system}`, { timeout: 10000 })).events : logEvents[`${system}-log`];
      if (version !== panelVersion) return;
      const exportedAt = new Date().toISOString();
      const blob = new Blob([JSON.stringify({ challenge, system, exported_at: exportedAt, events }, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `${challenge || "challenge"}-${system}-log-${exportedAt.replace(/[:.]/g, "-")}.json`;
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) { notice(error.message); }
    finally { button.disabled = !logEvents[`${system}-log`].length; }
  });
});
$("hint-settings").addEventListener("click", () => $("settings-dialog").showModal());
$("dark-mode").addEventListener("change", () => {
  const theme = $("dark-mode").checked ? "dark" : "light";
  document.documentElement.dataset.theme = theme;
  try { localStorage.setItem("ctf-theme", theme); } catch {}
});
async function saveTokenLimit() {
  const input = $("max-output-tokens");
  const value = Number(input.value);
  if (!Number.isSafeInteger(value) || value < 1) throw new Error("Enter a positive whole number for the token limit.");
  if (state.token && value !== state.maxOutputTokens) {
    await api("/api/session/settings", { method: "POST", body: { max_output_tokens: value } });
  }
  state.maxOutputTokens = value;
}
$("close-settings").addEventListener("click", () => $("settings-dialog").close());
$("hint-system").addEventListener("change", () => working(async () => {
  const selected = $("hint-system").value;
  try {
    if (state.token) {
      const result = await api("/api/session/hint/reset", { method: "POST", body: { system: selected } });
      state.guidance = result.guidance;
    }
    state.system = selected;
    clearPanels();
    $("hint-result").replaceChildren();
  } catch (error) {
    $("hint-system").value = state.system;
    throw error;
  }
}));
$("clear-terminal").addEventListener("click", () => $("terminal-output").replaceChildren());
$("retry").addEventListener("click", connect);
document.addEventListener("visibilitychange", heartbeat);
setInterval(heartbeat, 20000);
updateControls();
connect();

function clearPanels() {
  panelVersion++;
  for (const id of Object.keys(logEvents)) logEvents[id] = [];
  document.querySelectorAll(".download-log").forEach((button) => { button.disabled = true; });
  for (const id of ["current-progress", "matched-evidence", "next-milestones", "hybrid-current-progress", "hybrid-matched-evidence", "hybrid-next-milestones", "llm-log", "hybrid-log", "generation-status"]) $(id).replaceChildren();
}

function eventPresentation(event) {
  const kind = event.event || event.action_type || "event";
  let group = event.group || "info";
  const failed = typeof event.exit_code === "number" && event.exit_code !== 0;
  if (kind === "llm_command") {
    return { group: event.exit_code === 0 ? "success" : "error",
             text: event.exit_code === 0 ? "llm_command_succeeded" : "llm_command_failed" };
  } else if (kind === "flag_check") {
    group = event.exit_code === 0 ? "success" : failed ? "error" : "info";
  } else if (["request", "response", "llm_response", "reasoning"].includes(kind)) {
    group = "model";
  } else if (["solution_verified", "milestone_model_ready", "generation_completed", "hint_cache_hit"].includes(kind)) {
    group = "success";
  } else if (failed || /error|failed|rejected|limit_reached|cancel/.test(kind)) {
    group = "error";
  }
  if (kind === "retrieval_error") {
    const sources = event.sources || [];
    if (sources.some((source) => source.text && !source.error)) {
      group = "warning";
    }
  }
  if (kind === "generation_completed" && event.requested_paths != null && event.target_reached === false) {
    group = "warning";
  }
  return { group, text: `${kind}${event.solve_attempt ? ` (solve ${event.solve_attempt})` : ""}${event.attempt ? ` (attempt ${event.attempt})` : ""}` };
}

function renderEvents(id, events) {
  logEvents[id] = events;
  document.querySelector(`.download-log[data-system="${id === "llm-log" ? "llm" : "hybrid"}"]`).disabled = events.length === 0;
  const opened = new Set([...$(id).children].flatMap((node, index) => node.open ? [index] : []));
  $(id).replaceChildren(...events.map((event, index) => {
    const block = document.createElement("details");
    block.open = opened.has(index);
    const presentation = eventPresentation(event);
    block.dataset.group = presentation.group;
    const title = document.createElement("summary");
    const timestamp = document.createElement("time");
    timestamp.className = "event-time";
    const date = new Date(event.time);
    if (!Number.isNaN(date.getTime())) {
      timestamp.dateTime = date.toISOString();
      timestamp.textContent = `${date.toLocaleTimeString([], { hour12: false })} ${date.toLocaleDateString("en-CA")}`;
    } else timestamp.textContent = "Timestamp unavailable";
    const name = document.createElement("span");
    name.className = "event-name";
    name.textContent = presentation.text;
    const expand = document.createElement("img");
    expand.className = "event-toggle";
    expand.src = "icons/chevron-right.svg";
    expand.alt = "";
    expand.width = 14;
    expand.height = 14;
    title.append(timestamp, name, expand);
    const content = document.createElement("pre");
    content.textContent = JSON.stringify(event, null, 2);
    block.append(title, content);
    return block;
  }));
}

function renderProgress(prefix, progress) {
  $(prefix + "current-progress").textContent = !progress ? "Generate a milestone model to track progress." : progress.current ? `${progress.current.id}: ${progress.current.goal} (${progress.current.status})` : "No milestone matched yet.";
  for (const [id, values] of [["matched-evidence", progress?.evidence || []], ["next-milestones", progress?.next || []]]) {
    $(prefix + id).replaceChildren(...values.map((item) => {
      const line = document.createElement("li");
      line.textContent = item.goal ? `${item.id}: ${item.goal}${item.recommended ? " (recommended)" : ""}` : `${item.id} / ${item.source}: ${item.text}`;
      return line;
    }));
  }
}

async function refreshPanels() {
  if (!state.token || !state.online || panelRequest) return;
  const mode = $("hint-system").value;
  const version = panelVersion;
  panelRequest = true;
  try {
    const result = await api(`/api/session/panels?system=${mode}`, { timeout: 10000 });
    if (version !== panelVersion || mode !== $("hint-system").value) return;
    state.guidance = result.guidance;
    if (mode === "rulebased") {
      renderProgress("", result.progress);
    } else {
      renderEvents(mode === "llm" ? "llm-log" : "hybrid-log", result.events);
      if (mode === "hybrid") {
        renderProgress("hybrid-", result.progress);
        hybridGenerating = result.status === "generating";
        if (!hybridGenerating) cancelling.hybrid = false;
        $("generation-status").textContent = result.status === "idle" ? "" : result.status === "ready" ? "Model ready." : result.status === "cancelled" ? "Generation cancelled." : result.error || "Solving and generating...";
        if (result.verified_solutions) $("generation-status").textContent += ` Verified paths: ${result.verified_solutions}.`;
      }
    }
    updateControls();
  } finally { panelRequest = false; }
}

$("generate-model").addEventListener("click", () => working(async () => {
  await saveTokenLimit();
  const readLimit = (id, minimum = 1) => {
    const value = $(id).value.trim();
    if (!value) return null;
    const limit = Number(value);
    if (!Number.isSafeInteger(limit) || limit < minimum) throw new Error(`Enter a whole number of at least ${minimum}, or leave the limit blank.`);
    return limit;
  };
  const maxLoops = readLimit("solving-loops");
  const maxSteps = readLimit("max-steps");
  const maxTime = readLimit("max-time");
  const solutionPaths = readLimit("solution-paths");
  await api("/api/session/hybrid/generate", { method: "POST", body: { max_loops: maxLoops, max_steps: maxSteps, max_time_seconds: maxTime, solution_paths: solutionPaths } });
  hybridGenerating = true;
  cancelling.hybrid = false;
  await refreshPanels();
}));

setInterval(() => {
  const mode = $("hint-system").value;
  if (document.visibilityState === "visible" && ((state.busy && mode === "llm") || (hybridGenerating && mode === "hybrid"))) refreshPanels().catch(() => {});
}, 1000);

window.addEventListener("pagehide", () => {
  if (state.token) fetch(`${apiBase}/api/session`, { method: "DELETE", headers: { Authorization: `Bearer ${state.token}` }, keepalive: true, credentials: "omit" }).catch(() => {});
});
