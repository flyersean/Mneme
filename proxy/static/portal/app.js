(() => {
  const STORAGE_KEY = "mneme_portal_hosts_v1";
  const ACTIVE_KEY = "mneme_portal_active_host_v1";

  const CORE_ITEMS = [
    {
      title: "Dashboard",
      sub: "Live status & metrics",
      path: "/",
      tone: "",
      icon: '<rect x="3" y="3" width="7" height="9" rx="1.5"/><rect x="14" y="3" width="7" height="5" rx="1.5"/><rect x="14" y="12" width="7" height="9" rx="1.5"/><rect x="3" y="16" width="7" height="5" rx="1.5"/>'
    },
    {
      title: "Runs",
      sub: "Autonomous harness",
      path: "/runs/ui",
      tone: "teal",
      icon: '<polygon points="6 3 20 12 6 21 6 3"/>'
    },
    {
      title: "Memory",
      sub: "Chunks & provenance",
      path: "/memory",
      tone: "violet",
      icon: '<ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5v14c0 1.66 4.03 3 9 3s9-1.34 9-3V5"/><path d="M3 12c0 1.66 4.03 3 9 3s9-1.34 9-3"/>'
    },
    {
      title: "Skills & Tools",
      sub: "Library & MCP",
      path: "/skills/ui",
      tone: "",
      icon: '<path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/>'
    },
    {
      title: "Desktop Chat",
      sub: "Full IDE-style chat",
      path: "/chat",
      tone: "teal",
      icon: '<rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8M12 17v4"/>'
    },
    {
      title: "Canvas IDE",
      sub: "Workspace & preview",
      path: "__canvas__",
      tone: "violet",
      icon: '<polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/>'
    }
  ];

  const SYSTEM_ITEMS = [
    ["Health", "/health/ui"],
    ["Strategies", "/strategies/ui"],
    ["Extensions", "/extensions"],
    ["Inspector", "/inspector"],
    ["Ollama", "/ollama"],
    ["Instructions", "/instructions"],
    ["Templates", "/templates"],
    ["Secrets", "/secrets"],
    ["Users", "/users"]
  ];

  function defaultHosts() {
    const list = [
      { id: "vps", name: "VPS", tag: "Tailscale", url: "http://mneme-vps:8080", canvasUrl: "" },
      { id: "laptop", name: "Laptop", tag: "Tailscale", url: "http://mneme-laptop:8080", canvasUrl: "" }
    ];
    if (window.location.protocol.startsWith("http") && window.location.hostname) {
      const origin = `${window.location.protocol}//${window.location.hostname}:8080`;
      list.unshift({
        id: "current",
        name: "This Host",
        tag: "Local",
        url: origin,
        canvasUrl: ""
      });
    }
    return list;
  }

  function loadHosts() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (Array.isArray(parsed) && parsed.length) return parsed;
      }
    } catch (_) {}
    return defaultHosts();
  }

  function saveHosts() {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(hosts));
      localStorage.setItem(ACTIVE_KEY, activeId);
    } catch (_) {}
  }

  function normalizeBase(url) {
    return (url || "").trim().replace(/\/+$/, "");
  }

  function deriveCanvasUrl(host) {
    if (host.canvasUrl && host.canvasUrl.trim()) {
      return normalizeBase(host.canvasUrl);
    }
    try {
      const u = new URL(host.url);
      u.port = "9090";
      u.pathname = "";
      return u.toString().replace(/\/+$/, "");
    } catch (_) {
      return normalizeBase(host.url);
    }
  }

  function buildTargetUrl(host, path) {
    if (path === "__canvas__") return deriveCanvasUrl(host);
    return normalizeBase(host.url) + path;
  }

  let hosts = loadHosts();
  let activeId = localStorage.getItem(ACTIVE_KEY) || (hosts[0] && hosts[0].id) || "";
  if (!hosts.some((h) => h.id === activeId)) {
    activeId = hosts[0] ? hosts[0].id : "";
  }
  const statusMap = {};

  // DOM refs
  const statusOrb = document.getElementById("status-orb");
  const activeHostSub = document.getElementById("active-host-sub");
  const hostPills = document.getElementById("host-pills");
  const hostUrlDisplay = document.getElementById("host-url-display");
  const hostStatusText = document.getElementById("host-status-text");
  const heroChatLink = document.getElementById("hero-chat-link");
  const coreGrid = document.getElementById("core-grid");
  const systemGrid = document.getElementById("system-grid");
  const pingBtn = document.getElementById("ping-btn");
  const manageBtn = document.getElementById("manage-hosts-btn");
  const addHostQuick = document.getElementById("add-host-quick");

  const sheet = document.getElementById("host-sheet");
  const sheetBackdrop = document.getElementById("sheet-backdrop");
  const sheetClose = document.getElementById("sheet-close");
  const hostListEl = document.getElementById("host-list");
  const hostForm = document.getElementById("host-form");
  const formTitle = document.getElementById("form-title");
  const editIdInput = document.getElementById("edit-id");
  const nameInput = document.getElementById("host-name");
  const tagInput = document.getElementById("host-tag");
  const urlInput = document.getElementById("host-url");
  const canvasUrlInput = document.getElementById("host-canvas-url");
  const submitBtn = document.getElementById("form-submit-btn");

  const installBanner = document.getElementById("install-banner");
  const installBtn = document.getElementById("install-btn");

  function getActiveHost() {
    return hosts.find((h) => h.id === activeId) || hosts[0];
  }

  function applyStatusUI() {
    const active = getActiveHost();
    if (!active) return;
    const st = statusMap[active.id] || "checking";
    statusOrb.className = "orb " + st;
    hostStatusText.className = "host-status " + st;
    hostStatusText.textContent =
      st === "online" ? "online" : st === "offline" ? "unreachable" : "checking…";
  }

  async function probeHost(host) {
    statusMap[host.id] = "checking";
    renderPills();
    applyStatusUI();

    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 3200);
    const target = normalizeBase(host.url) + "/health";

    try {
      await fetch(target, { mode: "no-cors", cache: "no-store", signal: ctrl.signal });
      statusMap[host.id] = "online";
    } catch (_) {
      statusMap[host.id] = "offline";
    } finally {
      clearTimeout(timer);
      renderPills();
      applyStatusUI();
    }
  }

  function probeAll() {
    hosts.forEach((h) => probeHost(h));
  }

  function renderPills() {
    hostPills.innerHTML = "";
    hosts.forEach((h) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "host-pill" + (h.id === activeId ? " active" : "");
      const st = statusMap[h.id] || "checking";
      btn.innerHTML = `
        <span class="pill-dot ${st}"></span>
        <span>${escapeHtml(h.name)}</span>
        <span class="pill-tag">${escapeHtml(h.tag || "Node")}</span>
      `;
      btn.addEventListener("click", () => {
        activeId = h.id;
        saveHosts();
        renderAll();
        probeHost(h);
      });
      hostPills.appendChild(btn);
    });
  }

  function renderLinks() {
    const host = getActiveHost();
    if (!host) return;

    activeHostSub.textContent = `${host.name} · ${host.tag || "Node"}`;
    hostUrlDisplay.textContent = normalizeBase(host.url);
    heroChatLink.href = buildTargetUrl(host, "/mobile-chat");

    coreGrid.innerHTML = "";
    CORE_ITEMS.forEach((item) => {
      const a = document.createElement("a");
      a.className = "nav-card";
      a.href = buildTargetUrl(host, item.path);
      const displayPath = item.path === "__canvas__" ? ":9090" : item.path;
      a.innerHTML = `
        <div class="nav-card-top">
          <span class="card-ico ${item.tone}"><svg viewBox="0 0 24 24">${item.icon}</svg></span>
          <span class="card-path">${escapeHtml(displayPath)}</span>
        </div>
        <div>
          <div class="card-title">${escapeHtml(item.title)}</div>
          <div class="card-sub">${escapeHtml(item.sub)}</div>
        </div>
      `;
      coreGrid.appendChild(a);
    });

    systemGrid.innerHTML = "";
    SYSTEM_ITEMS.forEach(([label, path]) => {
      const a = document.createElement("a");
      a.className = "mini-link";
      a.href = buildTargetUrl(host, path);
      a.textContent = label;
      systemGrid.appendChild(a);
    });
  }

  function renderSheetList() {
    hostListEl.innerHTML = "";
    hosts.forEach((h) => {
      const row = document.createElement("div");
      row.className = "host-row" + (h.id === activeId ? " active" : "");
      row.innerHTML = `
        <div class="host-row-info">
          <div class="host-row-name">${escapeHtml(h.name)} <span class="pill-tag">${escapeHtml(h.tag || "Node")}</span></div>
          <div class="host-row-url">${escapeHtml(h.url)}</div>
        </div>
        <button type="button" class="row-btn" data-act="edit">Edit</button>
        ${hosts.length > 1 ? '<button type="button" class="row-btn danger" data-act="del">Del</button>' : ""}
      `;
      row.querySelector('[data-act="edit"]').addEventListener("click", () => {
        editIdInput.value = h.id;
        nameInput.value = h.name;
        tagInput.value = h.tag || "Tailscale";
        urlInput.value = h.url;
        canvasUrlInput.value = h.canvasUrl || "";
        formTitle.textContent = "Edit Node";
        submitBtn.textContent = "Update Node";
        nameInput.focus();
      });
      const delBtn = row.querySelector('[data-act="del"]');
      if (delBtn) {
        delBtn.addEventListener("click", () => {
          hosts = hosts.filter((x) => x.id !== h.id);
          if (activeId === h.id) activeId = hosts[0].id;
          saveHosts();
          renderAll();
          renderSheetList();
        });
      }
      hostListEl.appendChild(row);
    });
  }

  function resetForm() {
    editIdInput.value = "";
    nameInput.value = "";
    tagInput.value = "Tailscale";
    urlInput.value = "";
    canvasUrlInput.value = "";
    formTitle.textContent = "Add Node";
    submitBtn.textContent = "Save Node";
  }

  function openSheet() {
    resetForm();
    renderSheetList();
    sheet.classList.add("open");
    sheetBackdrop.classList.add("open");
    sheet.setAttribute("aria-hidden", "false");
  }

  function closeSheet() {
    sheet.classList.remove("open");
    sheetBackdrop.classList.remove("open");
    sheet.setAttribute("aria-hidden", "true");
  }

  hostForm.addEventListener("submit", (e) => {
    e.preventDefault();
    const name = nameInput.value.trim();
    const tag = tagInput.value;
    const url = normalizeBase(urlInput.value);
    const canvasUrl = normalizeBase(canvasUrlInput.value);
    if (!name || !url) return;

    const editId = editIdInput.value;
    if (editId) {
      const idx = hosts.findIndex((h) => h.id === editId);
      if (idx !== -1) {
        hosts[idx] = { ...hosts[idx], name, tag, url, canvasUrl };
      }
    } else {
      const id = "node_" + Date.now().toString(36);
      hosts.push({ id, name, tag, url, canvasUrl });
      activeId = id;
    }

    saveHosts();
    resetForm();
    renderAll();
    renderSheetList();
    const active = getActiveHost();
    if (active) probeHost(active);
  });

  function renderAll() {
    renderPills();
    renderLinks();
    applyStatusUI();
  }

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  manageBtn.addEventListener("click", openSheet);
  addHostQuick.addEventListener("click", openSheet);
  sheetClose.addEventListener("click", closeSheet);
  sheetBackdrop.addEventListener("click", closeSheet);
  pingBtn.addEventListener("click", probeAll);

  // PWA install prompt
  let deferredPrompt = null;
  window.addEventListener("beforeinstallprompt", (e) => {
    e.preventDefault();
    deferredPrompt = e;
    installBanner.classList.add("show");
  });

  installBtn.addEventListener("click", async () => {
    if (!deferredPrompt) return;
    deferredPrompt.prompt();
    await deferredPrompt.userChoice;
    deferredPrompt = null;
    installBanner.classList.remove("show");
  });

  if ("serviceWorker" in navigator) {
    window.addEventListener("load", () => {
      navigator.serviceWorker.register("./sw.js").catch(() => {});
    });
  }

  renderAll();
  probeAll();
})();
