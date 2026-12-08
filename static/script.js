// ============ STATE ============
let sessions = {};
let activeSession = null;
let pollTimer = null;

let fmCurrentPath = "/";
let fmSelected = new Set();
let fmClipboard = { sources: [], cut: false };
let fmShowHidden = false;

// ============ VIEW SWITCH ============
function switchView(view) {
  document.getElementById("terminal-view").style.display = view === "term" ? "flex" : "none";
  document.getElementById("files-view").style.display = view === "files" ? "flex" : "none";
  document.querySelectorAll(".view-btn").forEach(b => b.classList.remove("active"));
  document.getElementById(view === "term" ? "btn-view-term" : "btn-view-files").classList.add("active");
  if (view === "files") refreshFiles();
}
document.getElementById("btn-view-term").onclick = () => switchView("term");
document.getElementById("btn-view-files").onclick = () => switchView("files");

// ============ TERMINAL ============
async function loadSessions() {
  try {
    const r = await fetch("/api/sessions");
    const d = await r.json();
    const activeIds = new Set(d.sessions.map(s => s.id));
    d.sessions.forEach(s => {
      if (!sessions[s.id]) sessions[s.id] = { name: s.name, output: "" };
    });
    Object.keys(sessions).forEach(id => { if (!activeIds.has(id)) delete sessions[id]; });
    if (activeSession && !activeIds.has(activeSession)) {
      activeSession = d.sessions.length ? d.sessions[0].id : null;
    }
    if (!activeSession && d.sessions.length) activeSession = d.sessions[0].id;
    renderTabs();
  } catch (e) { /* ignore */ }
}

function renderTabs() {
  const container = document.getElementById("tabs-container");
  container.innerHTML = "";
  Object.entries(sessions).forEach(([sid, info]) => {
    const tab = document.createElement("div");
    tab.className = "tab" + (sid === activeSession ? " active" : "");
    tab.innerHTML = `<span>${info.name}</span><span class="close-x" title="Close">✖</span>`;
    tab.onclick = (e) => {
      if (e.target.classList.contains("close-x")) closeSession(sid);
      else { activeSession = sid; renderTabs(); renderConsole(); }
    };
    container.appendChild(tab);
  });
}

function renderConsole() {
  const consoleEl = document.getElementById("console");
  const form = document.getElementById("cmd-form");
  if (!activeSession) {
    consoleEl.textContent = "Select or create a terminal to start...";
    form.style.display = "none";
    return;
  }
  consoleEl.textContent = sessions[activeSession].output || "";
  consoleEl.scrollTop = consoleEl.scrollHeight;
  form.style.display = "flex";
}

async function createSession() {
  const name = prompt("Terminal name:", `Terminal ${Object.keys(sessions).length + 1}`);
  if (name === null) return;
  const r = await fetch("/api/session/create", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  });
  const d = await r.json();
  if (d.ok) {
    sessions[d.id] = { name: d.name, output: "" };
    activeSession = d.id;
    renderTabs();
    renderConsole();
    startPolling();
  } else alert("Failed to create: " + d.error);
}

async function closeSession(sid) {
  if (!confirm("Close this terminal?")) return;
  await fetch("/api/session/close", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id: sid }),
  });
  delete sessions[sid];
  if (activeSession === sid) activeSession = Object.keys(sessions)[0] || null;
  renderTabs();
  renderConsole();
}

document.getElementById("btn-new-tab").onclick = createSession;

document.getElementById("cmd-form").onsubmit = async (e) => {
  e.preventDefault();
  if (!activeSession) return;
  const input = document.getElementById("cmd-input");
  const cmd = input.value;
  if (!cmd) return;
  input.value = "";
  sessions[activeSession].output += cmd + "\n";
  renderConsole();
  await fetch("/api/run", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: activeSession, cmd }),
  });
};

async function pollOutput() {
  if (!activeSession || !sessions[activeSession]) return;
  try {
    const r = await fetch(`/api/output?session_id=${activeSession}`);
    const d = await r.json();
    if (d.output) {
      sessions[activeSession].output += d.output;
      if (sessions[activeSession].output.length > 200000) {
        sessions[activeSession].output = sessions[activeSession].output.slice(-150000);
      }
      renderConsole();
    }
  } catch (e) { /* ignore */ }
}

function startPolling() {
  if (pollTimer) return;
  pollTimer = setInterval(async () => {
    await loadSessions();
    await pollOutput();
  }, 800);
}

document.getElementById("btn-import").onclick = async () => {
  const status = document.getElementById("status");
  status.textContent = "Importing...";
  const r = await fetch("/api/import", { method: "POST" });
  const d = await r.json();
  status.textContent = d.ok ? "Import done ✓" : "Import failed";
  alert(d.output.slice(0, 2000));
};

// ============ FILE MANAGER ============
function fmtSize(b) {
  if (b < 1024) return b + " B";
  if (b < 1024 * 1024) return (b / 1024).toFixed(1) + " KB";
  if (b < 1024 * 1024 * 1024) return (b / 1024 / 1024).toFixed(1) + " MB";
  return (b / 1024 / 1024 / 1024).toFixed(2) + " GB";
}

async function refreshFiles() {
  const r = await fetch(`/api/fs/list?path=${encodeURIComponent(fmCurrentPath)}`);
  const d = await r.json();
  if (!d.ok) { alert("Error: " + d.error); return; }
  fmCurrentPath = d.path;
  document.getElementById("fm-path").textContent = fmCurrentPath;
  fmSelected.clear();
  renderFileList(d.items);
  updateClipboardInfo();
}

function renderFileList(items) {
  const list = document.getElementById("fm-list");
  list.innerHTML = "";
  items.forEach(it => {
    if (it.hidden && !fmShowHidden) return;
    const row = document.createElement("div");
    row.className = "fm-item" + (fmSelected.has(it.path) ? " selected" : "");
    row.dataset.path = it.path;
    const icon = it.is_dir ? "📁" : "📄";
    const meta = it.is_dir ? "" : fmtSize(it.size);
    row.innerHTML = `
      <span class="icon">${icon}</span>
      <span class="name">${escapeHtml(it.name)}</span>
      <span class="meta">${meta}</span>
      <span class="actions"></span>
    `;
    const actions = row.querySelector(".actions");
    const mkBtn = (label, title, handler) => {
      const b = document.createElement("button");
      b.textContent = label;
      b.title = title;
      b.onclick = (e) => { e.stopPropagation(); handler(it); };
      actions.appendChild(b);
    };
    if (it.is_dir) {
      mkBtn("📂", "Open", (it) => { fmCurrentPath = it.path; refreshFiles(); });
      mkBtn("🗜", "Compress to zip", (it) => compressItem(it));
    } else {
      mkBtn("👁", "Preview", (it) => previewFile(it.path));
      mkBtn("⬇", "Download", (it) => {
        window.location.href = `/api/fs/download?path=${encodeURIComponent(it.path)}`;
      });
      if (/\.(zip|tar|tar\.gz|tgz|tar\.bz2|tbz2|tar\.xz|txz)$/i.test(it.name)) {
        mkBtn("📦", "Extract here", (it) => extractArchive(it));
      }
      mkBtn("🗜", "Compress to zip", (it) => compressItem(it));
    }
    mkBtn("✏", "Rename", (it) => renameItem(it));
    mkBtn("🗑", "Delete", (it) => deleteItem(it));
    mkBtn("📋", "Copy", (it) => { fmClipboard = { sources: [it.path], cut: false }; updateClipboardInfo(); });

    row.onclick = (e) => {
      if (e.target.tagName === "BUTTON") return;
      if (e.ctrlKey || e.metaKey) {
        if (fmSelected.has(it.path)) fmSelected.delete(it.path);
        else fmSelected.add(it.path);
        renderFileList(items);
      } else if (it.is_dir) {
        fmCurrentPath = it.path;
        refreshFiles();
      } else previewFile(it.path);
    };
    list.appendChild(row);
  });
}

async function previewFile(path) {
  const r = await fetch(`/api/fs/read?path=${encodeURIComponent(path)}`);
  const d = await r.json();
  if (!d.ok) { alert("Cannot read: " + d.error); return; }
  const panel = document.getElementById("fm-preview");
  panel.style.display = "flex";
  panel.dataset.path = path;
  document.getElementById("fm-preview-name").textContent = path;
  document.getElementById("fm-preview-content").value = d.content;
}

document.getElementById("fm-preview-close").onclick = () => {
  document.getElementById("fm-preview").style.display = "none";
};
document.getElementById("fm-preview-save").onclick = async () => {
  const panel = document.getElementById("fm-preview");
  const path = panel.dataset.path;
  const content = document.getElementById("fm-preview-content").value;
  const r = await fetch("/api/fs/write", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path, content }),
  });
  const d = await r.json();
  if (d.ok) alert("Saved ✓");
  else alert("Error: " + d.error);
};

async function deleteItem(it) {
  if (!confirm(`Delete ${it.name}${it.is_dir ? " (folder & contents)" : ""}?`)) return;
  const r = await fetch("/api/fs/delete", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path: it.path }),
  });
  const d = await r.json();
  if (d.ok) refreshFiles();
  else alert("Error: " + d.error);
}

async function renameItem(it) {
  const nn = prompt("New name:", it.name);
  if (!nn || nn === it.name) return;
  const r = await fetch("/api/fs/rename", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path: it.path, new_name: nn }),
  });
  const d = await r.json();
  if (d.ok) refreshFiles();
  else alert("Error: " + d.error);
}

async function extractArchive(it) {
  const r = await fetch("/api/fs/extract", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path: it.path, dest: fmCurrentPath }),
  });
  const d = await r.json();
  if (d.ok) { alert("Extracted ✓"); refreshFiles(); }
  else alert("Error: " + d.error);
}

async function compressItem(it) {
  const base = it.is_dir ? it.name : it.name.replace(/\.[^.]+$/, "");
  const name = prompt("Archive name:", base + ".zip");
  if (!name) return;
  const r = await fetch("/api/fs/compress", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ sources: [it.path], dest: fmCurrentPath, name }),
  });
  const d = await r.json();
  if (d.ok) { alert("Created: " + d.path); refreshFiles(); }
  else alert("Error: " + d.error);
}

document.getElementById("fm-up").onclick = () => {
  const parts = fmCurrentPath.replace(/\/$/, "").split("/").filter(Boolean);
  if (parts.length === 0) return;
  parts.pop();
  fmCurrentPath = "/" + parts.join("/");
  if (!fmCurrentPath.startsWith("/")) fmCurrentPath = "/" + fmCurrentPath;
  refreshFiles();
};
document.getElementById("fm-refresh").onclick = refreshFiles;
document.getElementById("fm-show-hidden").onchange = (e) => { fmShowHidden = e.target.checked; refreshFiles(); };

document.getElementById("fm-mkdir").onclick = async () => {
  const name = prompt("Folder name:");
  if (!name) return;
  const path = fmCurrentPath.replace(/\/$/, "") + "/" + name;
  const r = await fetch("/api/fs/mkdir", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path }),
  });
  const d = await r.json();
  if (d.ok) refreshFiles();
  else alert("Error: " + d.error);
};

document.getElementById("fm-upload").onclick = () => {
  document.getElementById("fm-file-input").click();
};

document.getElementById("fm-file-input").onchange = async (e) => {
  const files = e.target.files;
  if (!files.length) return;
  const fd = new FormData();
  fd.append("path", fmCurrentPath);
  for (const f of files) fd.append("files", f);
  const r = await fetch("/api/fs/upload", { method: "POST", body: fd });
  const d = await r.json();
  if (d.ok) { alert("Uploaded: " + d.saved.join(", ")); refreshFiles(); }
  else alert("Error: " + d.error);
  e.target.value = "";
};

document.getElementById("fm-paste").onclick = async () => {
  if (!fmClipboard.sources.length) return;
  const r = await fetch("/api/fs/copy", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ sources: fmClipboard.sources, dest: fmCurrentPath }),
  });
  const d = await r.json();
  if (d.ok) { alert("Pasted ✓"); refreshFiles(); }
  else alert("Error: " + d.error);
  fmClipboard = { sources: [], cut: false };
  updateClipboardInfo();
};

function updateClipboardInfo() {
  const el = document.getElementById("fm-clipboard-info");
  const pasteBtn = document.getElementById("fm-paste");
  if (fmClipboard.sources.length) {
    el.textContent = `Clipboard: ${fmClipboard.sources.length} item(s) — paste into current folder`;
    pasteBtn.disabled = false;
  } else {
    el.textContent = "";
    pasteBtn.disabled = true;
  }
}

function escapeHtml(s) {
  return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

// ============ INIT ============
loadSessions().then(() => { renderTabs(); renderConsole(); startPolling(); });