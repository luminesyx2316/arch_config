(() => {
  "use strict";

  const BOOT = window.__ARCH_CONFIG__ || { token: "", basePath: "", version: "1.0.0", dryRun: false };
  const CLIENT_ID = (crypto.randomUUID ? crypto.randomUUID() : Math.random().toString(36).slice(2) + Date.now().toString(36));

  const TAB_META = {
    overview: { title: "系统概览", subtitle: "查看 Arch Linux 核心状态、软件源健康度与快捷操作" },
    mirrors: { title: "软件源镜像", subtitle: "管理 /etc/pacman.d/mirrorlist、国内/全球高速源预设与实时测速排序" },
    pacman: { title: "Pacman 配置", subtitle: "可视化编辑 /etc/pacman.conf 选项、并行下载、吃豆人彩蛋与软件仓库" },
    makepkg: { title: "Makepkg 与编译", subtitle: "优化 /etc/makepkg.conf 多核编译、压缩格式与 AUR 构建选项" },
    system: { title: "区域与时间", subtitle: "配置主机名、时区与 NTP 校时、系统语言 (locale.gen) 与控制台键盘" },
    boot: { title: "内核与引导", subtitle: "查看已安装内核、可视化编辑 /etc/mkinitcpio.conf 钩子与引导配置" },
    services: { title: "服务与维护", subtitle: "管理 Systemd 系统服务，清理孤立软件包与 Pacman 缓存" },
    backups: { title: "备份与日志", subtitle: "浏览自动配置备份、一键回滚与实时终端运行日志" },
  };

  const state = {
    tab: "overview",
    dryRun: Boolean(BOOT.dryRun),
    connected: false,
    shutdown: false,
    logs: [],
    data: {},
    mirrors: [],
    mirrorFilter: "",
    mirrorOnlyActive: false,
    benchmarking: false,
    pacman: null,
    makepkg: null,
    system: null,
    localeSearch: "",
    boot: null,
    servicesSearch: "",
    servicesFilter: "all",
  };

  let eventSource = null;

  // ---------- Utilities ----------
  function esc(val) {
    return String(val ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function apiUrl(path) {
    return `${BOOT.basePath}${path}`;
  }

  async function apiGet(path) {
    const res = await fetch(apiUrl(path), {
      headers: { "X-ArchConfig-Token": BOOT.token },
      cache: "no-store",
    });
    const json = await res.json();
    if (!res.ok || json.ok === false) {
      throw new Error(json.error || `请求失败 (${res.status})`);
    }
    return json;
  }

  async function apiPost(path, payload = {}) {
    const res = await fetch(apiUrl(path), {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-ArchConfig-Token": BOOT.token,
      },
      body: JSON.stringify(payload),
    });
    const json = await res.json();
    if (!res.ok && json.ok === undefined) {
      throw new Error(json.error || `请求失败 (${res.status})`);
    }
    return json;
  }

  function toast(message, type = "info", duration = 3800) {
    const stack = document.getElementById("toastStack");
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = message;
    stack.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transform = "translateY(8px)";
      el.style.transition = "all 0.25s ease";
      setTimeout(() => el.remove(), 260);
    }, duration);
  }

  function copyText(text, label = "命令已复制到剪贴板") {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(() => toast(label, "ok")).catch(() => fallbackCopy(text, label));
    } else {
      fallbackCopy(text, label);
    }
  }

  function fallbackCopy(text, label) {
    const ta = document.createElement("textarea");
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
    toast(label, "ok");
  }

  // ---------- Modal / Diff Viewer ----------
  const diffModal = document.getElementById("diffModal");
  const modalTitle = document.getElementById("modalTitle");
  const modalDesc = document.getElementById("modalDesc");
  const modalBody = document.getElementById("modalBody");
  const modalFooter = document.getElementById("modalFooter");

  function closeModal() {
    diffModal.classList.add("hidden");
  }

  document.getElementById("modalCloseBtn").addEventListener("click", closeModal);
  diffModal.addEventListener("click", (e) => {
    if (e.target === diffModal) closeModal();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !diffModal.classList.contains("hidden")) closeModal();
  });

  function renderDiffHtml(diffText) {
    if (!diffText || !diffText.trim()) {
      return '<div class="empty-hint">文件内容没有变化</div>';
    }
    const lines = diffText.split("\n").map((line) => {
      if (line.startsWith("+++") || line.startsWith("---")) {
        return `<span class="diff-hunk">${esc(line)}</span>`;
      }
      if (line.startsWith("@@")) {
        return `<span class="diff-hunk">${esc(line)}</span>`;
      }
      if (line.startsWith("+")) {
        return `<span class="diff-add">${esc(line)}</span>`;
      }
      if (line.startsWith("-")) {
        return `<span class="diff-del">${esc(line)}</span>`;
      }
      return `<span class="diff-ctx">${esc(line)}</span>`;
    });
    return `<pre class="diff-box">${lines.join("")}</pre>`;
  }

  function showPreviewModal({ title, path, preview, onConfirm }) {
    modalTitle.textContent = title || "确认配置变更";
    modalDesc.textContent = `目标文件：${path || preview.path || ""}`;

    const stats = preview.changed
      ? `<div class="chip-list">
           <span class="badge badge-emerald">+${preview.added || 0} 新增行</span>
           <span class="badge badge-rose">-${preview.removed || 0} 删除行</span>
           ${preview.needs_root ? '<span class="badge badge-amber">需要管理员权限 (Polkit/pkexec)</span>' : '<span class="badge badge-cyan">当前用户可直接写入</span>'}
           ${state.dryRun ? '<span class="badge badge-purple">演练模式：不会写入磁盘</span>' : ""}
         </div>`
      : `<div class="badge badge-cyan">配置文件内容无差异</div>`;

    const postHtml = preview.post_commands && preview.post_commands.length
      ? `<div>
           <div class="stat-label" style="margin-bottom:6px;">写入后将执行的联动命令</div>
           <pre class="code-box">${esc(preview.post_commands.join("\n"))}</pre>
         </div>`
      : "";

    modalBody.innerHTML = `
      ${stats}
      <div>
        <div class="stat-label" style="margin-bottom:6px;">Unified Diff 差异预览</div>
        ${renderDiffHtml(preview.diff)}
      </div>
      ${postHtml}
      ${preview.manual_command ? `
        <details>
          <summary style="cursor:pointer;color:var(--accent-cyan);font-size:0.84rem;margin-bottom:8px;">查看 / 复制等效手动 sudo 终端命令</summary>
          <pre class="code-box">${esc(preview.manual_command)}</pre>
        </details>
      ` : ""}
    `;

    modalFooter.innerHTML = `
      ${preview.manual_command ? `<button class="btn btn-glass btn-sm" id="btnCopyManual">复制手动命令</button>` : ""}
      <button class="btn btn-glass btn-sm" id="btnCancelModal">取消</button>
      <button class="btn btn-primary btn-sm" id="btnConfirmModal" ${!preview.changed && !(preview.post_commands && preview.post_commands.length) ? "disabled" : ""}>
        ${state.dryRun ? "执行演练" : "确认并应用更改"}
      </button>
    `;

    const copyBtn = document.getElementById("btnCopyManual");
    if (copyBtn) copyBtn.addEventListener("click", () => copyText(preview.manual_command));
    document.getElementById("btnCancelModal").addEventListener("click", closeModal);

    const confirmBtn = document.getElementById("btnConfirmModal");
    if (confirmBtn) {
      confirmBtn.addEventListener("click", async () => {
        confirmBtn.disabled = true;
        confirmBtn.textContent = "正在应用...";
        try {
          const res = await onConfirm();
          if (res && res.ok) {
            closeModal();
            toast(res.message || "更改已成功应用", res.dry_run ? "info" : "ok", 4500);
            loadTab(state.tab);
          } else {
            showErrorWithManual(res?.error || "应用失败", res?.manual_command || preview.manual_command);
          }
        } catch (err) {
          showErrorWithManual(err.message, preview.manual_command);
        }
      });
    }

    diffModal.classList.remove("hidden");
  }

  function showErrorWithManual(errorMsg, manualCmd) {
    modalTitle.textContent = "操作未完成";
    modalDesc.textContent = "系统返回了以下提示信息，你也可以复制手动命令在终端执行";
    modalBody.innerHTML = `
      <div class="glass-elevated" style="padding:14px 16px;border-color:rgba(251,113,133,0.45);color:var(--badge-rose-fg);font-size:0.88rem;line-height:1.55;">
        ${esc(errorMsg)}
      </div>
      ${manualCmd ? `
        <div>
          <div class="stat-label" style="margin-bottom:6px;">手动终端执行命令</div>
          <pre class="code-box">${esc(manualCmd)}</pre>
        </div>
      ` : ""}
    `;
    modalFooter.innerHTML = `
      ${manualCmd ? `<button class="btn btn-primary btn-sm" id="btnCopyErrCmd">复制命令</button>` : ""}
      <button class="btn btn-glass btn-sm" id="btnCloseErr">关闭</button>
    `;
    const copyBtn = document.getElementById("btnCopyErrCmd");
    if (copyBtn) copyBtn.addEventListener("click", () => copyText(manualCmd));
    document.getElementById("btnCloseErr").addEventListener("click", closeModal);
    diffModal.classList.remove("hidden");
  }

  // ---------- SSE Live Connection & Browser-Close Detection ----------
  function setConnectionStatus(ok, text) {
    state.connected = ok;
    const dot = document.querySelector("#connectionBadge .status-dot");
    const label = document.getElementById("connectionText");
    if (dot) dot.className = `status-dot ${ok ? "connected" : "disconnected"}`;
    if (label) label.textContent = text;
  }

  function connectSSE() {
    if (eventSource) {
      eventSource.close();
    }
    const url = apiUrl(`/api/events?client_id=${encodeURIComponent(CLIENT_ID)}`);
    eventSource = new EventSource(url);

    eventSource.addEventListener("init", (ev) => {
      try {
        const data = JSON.parse(ev.data);
        setConnectionStatus(true, "实时连接中");
        if (Array.isArray(data.logs)) {
          state.logs = data.logs;
          if (state.tab === "backups") renderLiveLogConsole();
        }
      } catch (_) {}
    });

    eventSource.addEventListener("log", (ev) => {
      try {
        const entry = JSON.parse(ev.data);
        state.logs.push(entry);
        if (state.logs.length > 300) state.logs.shift();
        if (state.tab === "backups") appendLogEntryDom(entry);
      } catch (_) {}
    });

    eventSource.onerror = () => {
      if (state.shutdown) {
        setConnectionStatus(false, "服务已停止");
        eventSource.close();
      } else {
        setConnectionStatus(false, "连接已断开");
      }
    };
  }

  function notifyClientLeave() {
    if (state.shutdown) return;
    const url = apiUrl(`/api/client-leave?client_id=${encodeURIComponent(CLIENT_ID)}`);
    try {
      const blob = new Blob([JSON.stringify({ client_id: CLIENT_ID })], { type: "application/json" });
      navigator.sendBeacon(url, blob);
    } catch (_) {}
  }

  window.addEventListener("pagehide", notifyClientLeave);
  window.addEventListener("beforeunload", notifyClientLeave);

  // ---------- Navigation & Topbar ----------
  document.getElementById("appVersion").textContent = `Arch Linux · v${BOOT.version}`;
  const dryRunCheckbox = document.getElementById("globalDryRun");
  dryRunCheckbox.checked = state.dryRun;
  dryRunCheckbox.addEventListener("change", async () => {
    state.dryRun = dryRunCheckbox.checked;
    try {
      await apiPost("/api/settings/dry-run", { dry_run: state.dryRun });
      toast(state.dryRun ? "已开启演练模式（所有写入仅预览不落盘）" : "已关闭演练模式（恢复真实写入）", state.dryRun ? "warn" : "ok");
    } catch (err) {
      toast(`切换失败: ${err.message}`, "error");
    }
  });

  document.getElementById("btnRefresh").addEventListener("click", () => loadTab(state.tab));

  document.getElementById("btnShutdown").addEventListener("click", async () => {
    state.shutdown = true;
    try {
      await apiPost("/api/shutdown", {});
    } catch (_) {}
    if (eventSource) eventSource.close();
    setConnectionStatus(false, "服务已停止");
    document.getElementById("shutdownOverlay").classList.remove("hidden");
  });

  document.querySelectorAll("#navList .nav-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tab = btn.dataset.tab;
      if (tab) switchTab(tab);
    });
  });

  function switchTab(tab) {
    state.tab = tab;
    document.querySelectorAll("#navList .nav-item").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === tab);
    });
    const meta = TAB_META[tab] || TAB_META.overview;
    document.getElementById("pageTitle").textContent = meta.title;
    document.getElementById("pageSubtitle").textContent = meta.subtitle;
    loadTab(tab);
  }

  async function loadTab(tab) {
    const area = document.getElementById("contentArea");
    area.innerHTML = `
      <div class="loading-state glass-card">
        <div class="spinner"></div>
        <p>正在加载 ${esc((TAB_META[tab] || {}).title || "")}...</p>
      </div>
    `;
    try {
      if (tab === "overview") {
        const res = await apiGet("/api/overview");
        state.data.overview = res.data;
        renderOverview(res.data);
      } else if (tab === "mirrors") {
        const res = await apiGet("/api/mirrors");
        state.data.mirrorsMeta = res.data;
        state.mirrors = (res.data.mirrors || []).map((m) => ({ ...m }));
        renderMirrors();
      } else if (tab === "pacman") {
        const res = await apiGet("/api/pacman");
        state.pacman = JSON.parse(JSON.stringify(res.data));
        renderPacman();
      } else if (tab === "makepkg") {
        const res = await apiGet("/api/makepkg");
        state.makepkg = JSON.parse(JSON.stringify(res.data));
        renderMakepkg();
      } else if (tab === "system") {
        const res = await apiGet("/api/system");
        state.system = JSON.parse(JSON.stringify(res.data));
        renderSystem();
      } else if (tab === "boot") {
        const res = await apiGet("/api/boot");
        state.boot = JSON.parse(JSON.stringify(res.data));
        renderBoot();
      } else if (tab === "services") {
        const q = encodeURIComponent(state.servicesSearch);
        const st = encodeURIComponent(state.servicesFilter);
        const res = await apiGet(`/api/services?search=${q}&state=${st}`);
        state.data.services = res.data;
        renderServices(res.data);
      } else if (tab === "backups") {
        const res = await apiGet("/api/backups");
        state.data.backups = res.data;
        if (Array.isArray(res.data.logs) && res.data.logs.length > state.logs.length) {
          state.logs = res.data.logs;
        }
        renderBackups(res.data);
      }
    } catch (err) {
      area.innerHTML = `
        <div class="glass-card">
          <h3 class="card-title">加载失败</h3>
          <p class="card-desc" style="color:var(--badge-rose-fg);">${esc(err.message)}</p>
        </div>
      `;
    }
  }

  // =========================================================================
  // TAB 1: OVERVIEW
  // =========================================================================
  function renderOverview(d) {
    const area = document.getElementById("contentArea");
    const toolsBadges = Object.entries(d.tools || {})
      .map(([name, ok]) => `<span class="badge ${ok ? "badge-emerald" : ""}">${ok ? "✓" : "–"} ${esc(name)}</span>`)
      .join("");

    area.innerHTML = `
      <div class="grid-4">
        <div class="glass-card stat-card">
          <div class="stat-label">主机与内核</div>
          <div class="stat-value">${esc(d.hostname)}</div>
          <div class="stat-sub" title="${esc(d.kernel)}">${esc(d.kernel)} (${esc(d.arch)})</div>
        </div>
        <div class="glass-card stat-card">
          <div class="stat-label">已安装软件包</div>
          <div class="stat-value">${d.packages.total}</div>
          <div class="stat-sub">官方 ${d.packages.official} · AUR/第三方 ${d.packages.foreign} · 孤立 ${d.packages.orphans}</div>
        </div>
        <div class="glass-card stat-card">
          <div class="stat-label">内存占用</div>
          <div class="stat-value">${d.memory.percent}%</div>
          <div class="stat-sub">${d.memory.used_gib} / ${d.memory.total_gib} GiB</div>
          <div class="progress-bar"><div class="progress-fill" style="width:${Math.min(100, d.memory.percent)}%"></div></div>
        </div>
        <div class="glass-card stat-card">
          <div class="stat-label">Pacman 缓存</div>
          <div class="stat-value">${esc(d.cache.human)}</div>
          <div class="stat-sub">${d.cache.files} 个包文件 · ${d.mirrors.active_count} 个启用镜像</div>
        </div>
      </div>

      <div class="grid-2">
        <section class="glass-card interactive">
          <div class="card-head">
            <div>
              <h2 class="card-title">系统运行环境</h2>
              <p class="card-desc">${esc(d.os_name)} · 已运行 ${esc(d.uptime.human)}</p>
            </div>
            <span class="badge ${d.is_root ? "badge-amber" : "badge-cyan"}">${d.is_root ? "Root 权限" : "标准用户 + Polkit"}</span>
          </div>
          <div class="option-list">
            <div class="option-row">
              <div>
                <div class="option-name">处理器</div>
                <div class="option-hint">${esc(d.cpu.model)}</div>
              </div>
              <span class="badge badge-purple">${d.cpu.cores} 核心 · 负载 ${d.cpu.load_avg.join(" / ")}</span>
            </div>
            <div class="option-row">
              <div>
                <div class="option-name">主软件源镜像</div>
                <div class="option-hint" style="font-family:var(--font-mono);word-break:break-all;">${esc(d.mirrors.primary || "未配置启用镜像")}</div>
              </div>
              <button class="btn btn-glass btn-xs" id="goMirrorsBtn">管理源</button>
            </div>
            <div class="option-row">
              <div>
                <div class="option-name">Systemd 异常服务</div>
                <div class="option-hint">${d.failed_units.length ? d.failed_units.join(", ") : "所有系统服务运行健康"}</div>
              </div>
              <span class="badge ${d.failed_units.length ? "badge-rose" : "badge-emerald"}">${d.failed_units.length ? `${d.failed_units.length} 个失败` : "全部正常"}</span>
            </div>
          </div>
        </section>

        <section class="glass-card interactive">
          <div class="card-head">
            <div>
              <h2 class="card-title">快捷配置入口</h2>
              <p class="card-desc">常用 Arch Linux 调优功能一键直达</p>
            </div>
          </div>
          <div class="preset-grid" style="grid-template-columns:repeat(2,minmax(0,1fr));">
            <div class="glass-elevated preset-card" data-jump="mirrors">
              <div class="preset-top"><span class="preset-title">软件源测速换源</span><span class="badge badge-cyan">推荐</span></div>
              <div class="preset-desc">一键切换 TUNA / USTC / 阿里云 并并发测速排序</div>
            </div>
            <div class="glass-elevated preset-card" data-jump="pacman">
              <div class="preset-top"><span class="preset-title">Pacman 并行与彩蛋</span><span class="badge badge-purple">热门</span></div>
              <div class="preset-desc">开启 Color、ILoveCandy、multilib 与 ArchLinuxCN</div>
            </div>
            <div class="glass-elevated preset-card" data-jump="makepkg">
              <div class="preset-top"><span class="preset-title">AUR 编译加速</span><span class="badge badge-emerald">提速</span></div>
              <div class="preset-desc">配置多核 MAKEFLAGS、关闭 debug 调试包生成</div>
            </div>
            <div class="glass-elevated preset-card" data-jump="services">
              <div class="preset-top"><span class="preset-title">孤立包与缓存维护</span><span class="badge badge-amber">${d.packages.orphans} 孤立</span></div>
              <div class="preset-desc">检查 systemd 服务、清理旧缓存与孤立依赖</div>
            </div>
          </div>
          <div class="divider"></div>
          <div class="stat-label" style="margin-bottom:8px;">已检测到的 Arch 工具链</div>
          <div class="chip-list">${toolsBadges}</div>
        </section>
      </div>
    `;

    document.getElementById("goMirrorsBtn")?.addEventListener("click", () => switchTab("mirrors"));
    area.querySelectorAll("[data-jump]").forEach((el) => {
      el.addEventListener("click", () => switchTab(el.dataset.jump));
    });
  }

  // =========================================================================
  // TAB 2: MIRRORS
  // =========================================================================
  function renderMirrors() {
    const area = document.getElementById("contentArea");
    const presets = (state.data.mirrorsMeta && state.data.mirrorsMeta.presets) || [];
    const activeCount = state.mirrors.filter((m) => m.enabled).length;
    const existingSet = new Set(state.mirrors.filter((m) => m.enabled).map((m) => m.url));

    const filtered = state.mirrors
      .map((m, idx) => ({ ...m, _idx: idx }))
      .filter((m) => {
        if (state.mirrorOnlyActive && !m.enabled) return false;
        if (state.mirrorFilter.trim()) {
          const q = state.mirrorFilter.trim().toLowerCase();
          return m.url.toLowerCase().includes(q) || (m.region || "").toLowerCase().includes(q);
        }
        return true;
      });

    area.innerHTML = `
      <section class="glass-card">
        <div class="card-head">
          <div>
            <h2 class="card-title">推荐高速镜像预设</h2>
            <p class="card-desc">点击卡片即可一键添加并置顶启用该镜像源</p>
          </div>
          <div class="card-actions">
            <button class="btn btn-glass btn-sm" id="btnBenchPresets" ${state.benchmarking ? "disabled" : ""}>
              ${state.benchmarking ? "测速中..." : "⚡ 测速全部预设源"}
            </button>
          </div>
        </div>
        <div class="preset-grid">
          ${presets.map((p) => {
            const isAdded = existingSet.has(p.url);
            const found = state.mirrors.find((m) => m.url === p.url);
            const latBadge = renderLatencyBadge(found);
            return `
              <div class="glass-elevated preset-card" data-preset-url="${esc(p.url)}" data-preset-region="${esc(p.region)}">
                <div class="preset-top">
                  <span class="preset-title">${esc(p.name)}</span>
                  <span class="badge ${isAdded ? "badge-emerald" : "badge-cyan"}">${isAdded ? "已启用" : "+ 置顶"}</span>
                </div>
                <div class="preset-desc">${esc(p.desc)}</div>
                <div class="mirror-meta">
                  <span>${esc(p.region)}</span>
                  ${latBadge}
                </div>
              </div>
            `;
          }).join("")}
        </div>
      </section>

      <section class="glass-card">
        <div class="card-head">
          <div>
            <h2 class="card-title">镜像列表 (/etc/pacman.d/mirrorlist)</h2>
            <p class="card-desc">共 ${state.mirrors.length} 条记录，当前启用 ${activeCount} 个（按从上到下优先级生效）</p>
          </div>
          <div class="card-actions">
            <button class="btn btn-glass btn-sm" id="btnBenchActive" ${state.benchmarking ? "disabled" : ""}>
              ${state.benchmarking ? "测速中..." : "⚡ 测速已启用源"}
            </button>
            <button class="btn btn-glass btn-sm" id="btnSortLatency">按延迟排序</button>
            <button class="btn btn-glass btn-sm" id="btnKeepTop3">仅保留最快 3 个</button>
          </div>
        </div>

        <div class="inline-form" style="margin-bottom:14px;flex-wrap:wrap;">
          <input class="input" style="flex:1;min-width:220px;" id="mirrorSearchInput" placeholder="搜索镜像 URL 或国家/地区..." value="${esc(state.mirrorFilter)}" />
          <label class="dryrun-toggle" style="padding:8px 14px;">
            <input type="checkbox" id="mirrorOnlyActiveChk" ${state.mirrorOnlyActive ? "checked" : ""} />
            <span class="switch-track"><span class="switch-thumb"></span></span>
            <span>仅看已启用 (${activeCount})</span>
          </label>
        </div>

        <div class="inline-form" style="margin-bottom:16px;">
          <input class="input" id="customMirrorInput" placeholder="添加自定义镜像 URL，例如 https://mirrors.tuna.tsinghua.edu.cn/archlinux/$repo/os/$arch" />
          <button class="btn btn-glass btn-sm" id="btnAddCustomMirror">添加并置顶</button>
        </div>

        <div class="item-stack" id="mirrorListContainer">
          ${filtered.length === 0 ? '<div class="empty-hint">没有匹配的镜像条目</div>' : filtered.slice(0, 120).map((m) => `
            <div class="mirror-row ${m.enabled ? "enabled" : ""}" data-idx="${m._idx}">
              <label class="switch">
                <input type="checkbox" class="mirror-toggle" data-idx="${m._idx}" ${m.enabled ? "checked" : ""} />
                <span class="switch-track"><span class="switch-thumb"></span></span>
              </label>
              <div style="min-width:0;">
                <div class="mirror-url" title="${esc(m.url)}">${esc(m.url)}</div>
                <div class="mirror-meta">
                  <span class="badge">${esc(m.region || "General")}</span>
                  ${renderLatencyBadge(m)}
                </div>
              </div>
              <div class="row-controls">
                <button class="icon-btn btn-move-top" data-idx="${m._idx}" title="置顶">⤒</button>
                <button class="icon-btn btn-move-up" data-idx="${m._idx}" title="上移">↑</button>
                <button class="icon-btn btn-move-down" data-idx="${m._idx}" title="下移">↓</button>
                <button class="icon-btn btn-del-mirror" data-idx="${m._idx}" title="删除">✕</button>
              </div>
            </div>
          `).join("")}
          ${filtered.length > 120 ? `<div class="empty-hint">仅展示前 120 条匹配项（共 ${filtered.length} 条），可使用上方搜索框筛选。</div>` : ""}
        </div>
      </section>

      <div class="sticky-action-bar">
        <div style="font-size:0.85rem;color:var(--text-body);">
          当前将启用 <strong style="color:var(--text-primary);">${activeCount}</strong> 个软件源镜像，写入前自动备份原文件
        </div>
        <div class="card-actions">
          <button class="btn btn-glass btn-sm" id="btnPreviewMirrors">预览 Diff</button>
          <button class="btn btn-primary btn-sm" id="btnSaveMirrors">应用软件源配置</button>
        </div>
      </div>
    `;

    // Bind preset clicks
    area.querySelectorAll("[data-preset-url]").forEach((card) => {
      card.addEventListener("click", () => {
        const url = card.dataset.presetUrl;
        const region = card.dataset.presetRegion || "China";
        const idx = state.mirrors.findIndex((m) => m.url === url);
        if (idx >= 0) {
          const [item] = state.mirrors.splice(idx, 1);
          item.enabled = true;
          state.mirrors.unshift(item);
        } else {
          state.mirrors.unshift({ id: `p_${Date.now()}`, url, enabled: true, region, latency_ms: null });
        }
        toast(`已将 ${url.split("/")[2]} 置顶并启用`, "ok");
        renderMirrors();
      });
    });

    document.getElementById("mirrorSearchInput").addEventListener("input", (e) => {
      state.mirrorFilter = e.target.value;
      renderMirrors();
      const el = document.getElementById("mirrorSearchInput");
      if (el) { el.focus(); el.setSelectionRange(el.value.length, el.value.length); }
    });

    document.getElementById("mirrorOnlyActiveChk").addEventListener("change", (e) => {
      state.mirrorOnlyActive = e.target.checked;
      renderMirrors();
    });

    document.getElementById("btnAddCustomMirror").addEventListener("click", () => {
      const inp = document.getElementById("customMirrorInput");
      const url = inp.value.trim();
      if (!url || !/^https?:\/\//.test(url)) {
        toast("请输入有效的 http:// 或 https:// 镜像地址", "warn");
        return;
      }
      state.mirrors.unshift({ id: `c_${Date.now()}`, url, enabled: true, region: "Custom", latency_ms: null });
      toast("已添加自定义镜像到顶部", "ok");
      renderMirrors();
    });

    area.querySelectorAll(".mirror-toggle").forEach((chk) => {
      chk.addEventListener("change", (e) => {
        const idx = Number(e.target.dataset.idx);
        state.mirrors[idx].enabled = e.target.checked;
        renderMirrors();
      });
    });

    area.querySelectorAll(".btn-move-top").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idx = Number(btn.dataset.idx);
        const [item] = state.mirrors.splice(idx, 1);
        state.mirrors.unshift(item);
        renderMirrors();
      });
    });

    area.querySelectorAll(".btn-move-up").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idx = Number(btn.dataset.idx);
        if (idx > 0) {
          [state.mirrors[idx - 1], state.mirrors[idx]] = [state.mirrors[idx], state.mirrors[idx - 1]];
          renderMirrors();
        }
      });
    });

    area.querySelectorAll(".btn-move-down").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idx = Number(btn.dataset.idx);
        if (idx < state.mirrors.length - 1) {
          [state.mirrors[idx + 1], state.mirrors[idx]] = [state.mirrors[idx], state.mirrors[idx + 1]];
          renderMirrors();
        }
      });
    });

    area.querySelectorAll(".btn-del-mirror").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idx = Number(btn.dataset.idx);
        state.mirrors.splice(idx, 1);
        renderMirrors();
      });
    });

    async function runBenchmark(urls, addMissingPresets = false) {
      if (!urls.length) {
        toast("没有可测速的镜像地址", "warn");
        return;
      }
      state.benchmarking = true;
      renderMirrors();
      try {
        const res = await apiPost("/api/mirrors/benchmark", { urls });
        const map = new Map((res.results || []).map((r) => [r.url, r]));
        if (addMissingPresets) {
          for (const p of presets) {
            if (!state.mirrors.some((m) => m.url === p.url)) {
              state.mirrors.push({ id: `bp_${p.name}`, url: p.url, enabled: false, region: p.region, latency_ms: null });
            }
          }
        }
        state.mirrors.forEach((m) => {
          const r = map.get(m.url);
          if (r) {
            m.latency_ms = r.ok ? r.latency_ms : -1;
            m.latency_err = r.error || "";
          }
        });
        toast(`测速完成：已测试 ${urls.length} 个镜像`, "ok");
      } catch (err) {
        toast(`测速失败: ${err.message}`, "error");
      } finally {
        state.benchmarking = false;
        renderMirrors();
      }
    }

    document.getElementById("btnBenchPresets").addEventListener("click", () => {
      runBenchmark(presets.map((p) => p.url), true);
    });

    document.getElementById("btnBenchActive").addEventListener("click", () => {
      const targets = state.mirrors.filter((m) => m.enabled).slice(0, 25).map((m) => m.url);
      runBenchmark(targets, false);
    });

    document.getElementById("btnSortLatency").addEventListener("click", () => {
      state.mirrors.sort((a, b) => {
        const la = a.latency_ms > 0 ? a.latency_ms : 999999;
        const lb = b.latency_ms > 0 ? b.latency_ms : 999999;
        return la - lb;
      });
      toast("已按响应延迟从低到高排序", "ok");
      renderMirrors();
    });

    document.getElementById("btnKeepTop3").addEventListener("click", () => {
      const tested = state.mirrors.filter((m) => m.latency_ms > 0).sort((a, b) => a.latency_ms - b.latency_ms);
      if (tested.length === 0) {
        toast("请先点击测速，再使用「仅保留最快 3 个」", "warn");
        return;
      }
      const top3 = new Set(tested.slice(0, 3).map((m) => m.url));
      state.mirrors.sort((a, b) => {
        const la = a.latency_ms > 0 ? a.latency_ms : 999999;
        const lb = b.latency_ms > 0 ? b.latency_ms : 999999;
        return la - lb;
      });
      state.mirrors.forEach((m) => { m.enabled = top3.has(m.url); });
      toast("已将延迟最低的 3 个镜像置顶启用", "ok");
      renderMirrors();
    });

    async function handleSaveMirrors() {
      const preview = await apiPost("/api/mirrors/save", { mirrors: state.mirrors, preview: true });
      showPreviewModal({
        title: "应用软件源镜像配置",
        path: "/etc/pacman.d/mirrorlist",
        preview,
        onConfirm: () => apiPost("/api/mirrors/save", { mirrors: state.mirrors, preview: false, dry_run: state.dryRun }),
      });
    }

    document.getElementById("btnPreviewMirrors").addEventListener("click", handleSaveMirrors);
    document.getElementById("btnSaveMirrors").addEventListener("click", handleSaveMirrors);
  }

  function renderLatencyBadge(m) {
    if (!m || m.latency_ms === null || m.latency_ms === undefined) return "";
    if (m.latency_ms < 0) return `<span class="badge badge-rose" title="${esc(m.latency_err || "")}">不可达</span>`;
    if (m.latency_ms < 120) return `<span class="badge badge-emerald">${m.latency_ms} ms</span>`;
    if (m.latency_ms < 300) return `<span class="badge badge-cyan">${m.latency_ms} ms</span>`;
    return `<span class="badge badge-amber">${m.latency_ms} ms</span>`;
  }

  // =========================================================================
  // TAB 3: PACMAN CONFIG
  // =========================================================================
  function renderPacman() {
    const area = document.getElementById("contentArea");
    const d = state.pacman;
    const opts = d.options;

    const boolMeta = [
      { key: "Color", title: "Color · 彩色终端输出", desc: "让 pacman 下载和更新输出带有醒目的语法配色" },
      { key: "ILoveCandy", title: "ILoveCandy · 吃豆人进度条", desc: "Arch 经典彩蛋：将下载进度条变成吃豆人动画 (需开启 Color)" },
      { key: "VerbosePkgLists", title: "VerbosePkgLists · 详细包版本对比", desc: "更新时以表格展示新旧版本号与净体积变化" },
      { key: "CheckSpace", title: "CheckSpace · 磁盘空间检查", desc: "安装软件包前自动检测剩余磁盘容量，防止空间耗尽" },
      { key: "DisableDownloadTimeout", title: "DisableDownloadTimeout · 禁用下载超时", desc: "网络波动较大时避免因短暂低速中断下载" },
      { key: "NoProgressBar", title: "NoProgressBar · 隐藏进度条", desc: "精简终端输出，适合日志采集或自动化脚本" },
    ];

    const hasArchCn = d.repos.some((r) => r.name === "archlinuxcn");

    area.innerHTML = `
      <div class="grid-2">
        <section class="glass-card">
          <div class="card-head">
            <div>
              <h2 class="card-title">全局体验选项 [options]</h2>
              <p class="card-desc">调整 pacman 界面效果与下载行为</p>
            </div>
          </div>

          <div class="glass-elevated" style="padding:14px 16px;margin-bottom:14px;">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
              <strong style="color:var(--text-primary);font-size:0.9rem;">ParallelDownloads · 并行下载数</strong>
              <span class="badge badge-cyan" id="pdValBadge">${opts.ParallelDownloads || 5} 并发</span>
            </div>
            <input type="range" class="range-input" id="pdRange" min="1" max="20" value="${opts.ParallelDownloads || 5}" />
            <div style="font-size:0.76rem;color:var(--text-muted);margin-top:4px;">建议设置为 5~10，可大幅提升批量更新软件包的下载速度</div>
          </div>

          <div class="option-list">
            ${boolMeta.map((b) => `
              <div class="option-row">
                <div>
                  <div class="option-name">${esc(b.title)}</div>
                  <div class="option-hint">${esc(b.desc)}</div>
                </div>
                <label class="switch">
                  <input type="checkbox" class="pac-bool" data-key="${b.key}" ${opts[b.key] ? "checked" : ""} />
                  <span class="switch-track"><span class="switch-thumb"></span></span>
                </label>
              </div>
            `).join("")}
          </div>
        </section>

        <section class="glass-card">
          <div class="card-head">
            <div>
              <h2 class="card-title">软件包保护与签名规则</h2>
              <p class="card-desc">控制跳过升级的包、受保护核心包与签名校验策略</p>
            </div>
          </div>

          <div class="option-list">
            <div class="field">
              <label for="pacIgnorePkg">IgnorePkg（跳过自动升级的软件包，空格分隔）</label>
              <input class="input" id="pacIgnorePkg" value="${esc(opts.IgnorePkg || "")}" placeholder="例如: linux nvidia-dkms" />
              <small>慎用：长期忽略核心包可能导致部分升级引发依赖冲突</small>
            </div>
            <div class="field">
              <label for="pacIgnoreGroup">IgnoreGroup（跳过升级的软件组）</label>
              <input class="input" id="pacIgnoreGroup" value="${esc(opts.IgnoreGroup || "")}" placeholder="例如: gnome-extra" />
            </div>
            <div class="field">
              <label for="pacHoldPkg">HoldPkg（禁止卸载的关键基础包）</label>
              <input class="input" id="pacHoldPkg" value="${esc(opts.HoldPkg || "pacman glibc")}" />
            </div>
            <div class="field">
              <label for="pacSigLevel">SigLevel（全局软件包签名验证级别）</label>
              <input class="input" id="pacSigLevel" value="${esc(opts.SigLevel || "Required DatabaseOptional")}" />
            </div>
            <div class="field">
              <label for="pacLocalSig">LocalFileSigLevel（本地包签名验证级别）</label>
              <input class="input" id="pacLocalSig" value="${esc(opts.LocalFileSigLevel || "Optional")}" />
            </div>
          </div>
        </section>
      </div>

      <section class="glass-card">
        <div class="card-head">
          <div>
            <h2 class="card-title">软件仓库管理 (Repositories)</h2>
            <p class="card-desc">启用/禁用官方仓库、multilib 32 位支持以及 ArchLinuxCN 等第三方源</p>
          </div>
          <div class="card-actions">
            ${!hasArchCn ? `<button class="btn btn-success-ghost btn-sm" id="btnAddArchCn">+ 一键添加 ArchLinuxCN</button>` : ""}
          </div>
        </div>

        <div class="option-list">
          ${d.repos.map((r, idx) => `
            <div class="option-row">
              <div style="min-width:0;flex:1;">
                <div class="option-name">
                  <span style="font-family:var(--font-mono);">[${esc(r.name)}]</span>
                  ${r.standard ? '<span class="badge badge-cyan">官方</span>' : '<span class="badge badge-purple">第三方</span>'}
                  ${r.enabled ? '<span class="badge badge-emerald">已启用</span>' : '<span class="badge">未启用</span>'}
                </div>
                <div class="option-hint">${esc(r.desc || "")}</div>
                ${r.servers && r.servers.length ? `<div class="option-hint" style="font-family:var(--font-mono);color:var(--badge-cyan-fg);">Server = ${esc(r.servers.join(" | "))}</div>` : ""}
                ${r.include ? `<div class="option-hint" style="font-family:var(--font-mono);">Include = ${esc(r.include)}</div>` : ""}
              </div>
              <div class="row-controls">
                ${r.name === "archlinuxcn" ? `
                  <select class="select archcn-mirror-sel" data-idx="${idx}" style="width:auto;padding:6px 10px;font-size:0.78rem;">
                    ${d.archlinuxcn_mirrors.map((m) => `<option value="${esc(m.server)}" ${(r.servers || [])[0] === m.server ? "selected" : ""}>${esc(m.name)}</option>`).join("")}
                  </select>
                ` : ""}
                ${!r.standard ? `<button class="icon-btn btn-remove-repo" data-idx="${idx}" title="移除此仓库">✕</button>` : ""}
                <label class="switch">
                  <input type="checkbox" class="repo-toggle" data-idx="${idx}" ${r.enabled ? "checked" : ""} />
                  <span class="switch-track"><span class="switch-thumb"></span></span>
                </label>
              </div>
            </div>
          `).join("")}
        </div>

        <div class="divider"></div>
        <div class="stat-label" style="margin-bottom:8px;">添加自定义第三方仓库</div>
        <div class="inline-form" style="flex-wrap:wrap;">
          <input class="input" style="max-width:190px;" id="newRepoName" placeholder="仓库名称 (如 blackarch)" />
          <input class="input" style="flex:1;min-width:240px;" id="newRepoServer" placeholder="Server URL (例如 https://example.com/$repo/$arch)" />
          <button class="btn btn-glass btn-sm" id="btnAddCustomRepo">添加仓库</button>
        </div>
      </section>

      <div class="sticky-action-bar">
        <div style="font-size:0.85rem;color:var(--text-body);">
          将保留原有注释与排版，安全更新 <code style="color:var(--accent-cyan);">/etc/pacman.conf</code>
        </div>
        <div class="card-actions">
          <button class="btn btn-glass btn-sm" id="btnPreviewPacman">预览 Diff</button>
          <button class="btn btn-primary btn-sm" id="btnSavePacman">应用 Pacman 配置</button>
        </div>
      </div>
    `;

    // Bindings
    const pdRange = document.getElementById("pdRange");
    pdRange.addEventListener("input", () => {
      d.options.ParallelDownloads = Number(pdRange.value);
      document.getElementById("pdValBadge").textContent = `${pdRange.value} 并发`;
    });

    area.querySelectorAll(".pac-bool").forEach((chk) => {
      chk.addEventListener("change", (e) => {
        d.options[e.target.dataset.key] = e.target.checked;
        if (e.target.dataset.key === "ILoveCandy" && e.target.checked && !d.options.Color) {
          d.options.Color = true;
          toast("已自动联动开启 Color 以启用吃豆人进度条", "info");
          renderPacman();
        }
      });
    });

    const kvBind = [
      ["pacIgnorePkg", "IgnorePkg"],
      ["pacIgnoreGroup", "IgnoreGroup"],
      ["pacHoldPkg", "HoldPkg"],
      ["pacSigLevel", "SigLevel"],
      ["pacLocalSig", "LocalFileSigLevel"],
    ];
    kvBind.forEach(([id, key]) => {
      document.getElementById(id).addEventListener("input", (e) => {
        d.options[key] = e.target.value;
      });
    });

    area.querySelectorAll(".repo-toggle").forEach((chk) => {
      chk.addEventListener("change", (e) => {
        d.repos[Number(e.target.dataset.idx)].enabled = e.target.checked;
        renderPacman();
      });
    });

    area.querySelectorAll(".archcn-mirror-sel").forEach((sel) => {
      sel.addEventListener("change", (e) => {
        const idx = Number(e.target.dataset.idx);
        d.repos[idx].servers = [e.target.value];
        renderPacman();
      });
    });

    area.querySelectorAll(".btn-remove-repo").forEach((btn) => {
      btn.addEventListener("click", () => {
        d.repos.splice(Number(btn.dataset.idx), 1);
        renderPacman();
      });
    });

    document.getElementById("btnAddArchCn")?.addEventListener("click", () => {
      d.repos.push({
        name: "archlinuxcn",
        enabled: true,
        include: "",
        servers: [d.archlinuxcn_mirrors[0].server],
        sig_level: "",
        standard: false,
        desc: "Arch Linux 中文社区仓库（常用软件、AUR 预编译包）",
      });
      toast("已添加 ArchLinuxCN 仓库预设（应用后记得安装 archlinuxcn-keyring）", "ok", 5000);
      renderPacman();
    });

    document.getElementById("btnAddCustomRepo").addEventListener("click", () => {
      const name = document.getElementById("newRepoName").value.trim();
      const srv = document.getElementById("newRepoServer").value.trim();
      if (!name || !srv) {
        toast("请填写仓库名称和 Server 地址", "warn");
        return;
      }
      d.repos.push({ name, enabled: true, include: "", servers: [srv], sig_level: "", standard: false, desc: "自定义第三方软件源" });
      toast(`已添加仓库 [${name}]`, "ok");
      renderPacman();
    });

    async function handleSavePacman() {
      const payload = { options: d.options, repos: d.repos };
      const preview = await apiPost("/api/pacman/save", { ...payload, preview: true });
      showPreviewModal({
        title: "应用 Pacman 配置",
        path: "/etc/pacman.conf",
        preview,
        onConfirm: () => apiPost("/api/pacman/save", { ...payload, preview: false, dry_run: state.dryRun }),
      });
    }

    document.getElementById("btnPreviewPacman").addEventListener("click", handleSavePacman);
    document.getElementById("btnSavePacman").addEventListener("click", handleSavePacman);
  }

  // =========================================================================
  // TAB 4: MAKEPKG
  // =========================================================================
  function renderMakepkg() {
    const area = document.getElementById("contentArea");
    const d = state.makepkg;

    area.innerHTML = `
      <div class="grid-2">
        <section class="glass-card">
          <div class="card-head">
            <div>
              <h2 class="card-title">并行编译与打包格式</h2>
              <p class="card-desc">加速本地 PKGBUILD 与 AUR 软件编译打包速度（检测到 ${d.cpu_cores} 个 CPU 线程）</p>
            </div>
            <div class="chip-list">
              <span class="badge ${d.aur_helpers.paru ? "badge-emerald" : ""}">paru ${d.aur_helpers.paru ? "已安装" : "未安装"}</span>
              <span class="badge ${d.aur_helpers.yay ? "badge-emerald" : ""}">yay ${d.aur_helpers.yay ? "已安装" : "未安装"}</span>
            </div>
          </div>

          <div class="option-list">
            <div class="option-row">
              <div>
                <div class="option-name">启用自定义 MAKEFLAGS 多核编译</div>
                <div class="option-hint">关闭时将使用系统默认单线程编译</div>
              </div>
              <label class="switch">
                <input type="checkbox" id="mkFlagsEnabled" ${d.makeflags_enabled ? "checked" : ""} />
                <span class="switch-track"><span class="switch-thumb"></span></span>
              </label>
            </div>

            <div class="field">
              <label for="mkFlagsInput">MAKEFLAGS 参数</label>
              <div class="inline-form">
                <input class="input" id="mkFlagsInput" value="${esc(d.makeflags)}" placeholder="-j$(nproc)" />
                <button class="btn btn-glass btn-sm" id="btnSetNproc">设为 -j${d.cpu_cores}</button>
              </div>
            </div>

            <div class="field">
              <label for="mkPkgExt">PKGEXT 产物封装格式</label>
              <select class="select" id="mkPkgExt">
                ${d.pkgext_choices.map((c) => `<option value="${esc(c.value)}" ${d.pkgext === c.value ? "selected" : ""}>${esc(c.label)}</option>`).join("")}
              </select>
              <small>如果主要用 paru/yay 本地安装 AUR 包，选择 <code>.pkg.tar</code> 可省去压缩耗时</small>
            </div>

            <div class="field">
              <label for="mkZst">COMPRESSZST 压缩命令参数</label>
              <input class="input" id="mkZst" value="${esc(d.compresszst)}" />
            </div>

            <div class="option-row">
              <div>
                <div class="option-name">自定义 PACKAGER 维护者签名</div>
                <div class="option-hint">写入构建包的 Packager 元信息</div>
              </div>
              <label class="switch">
                <input type="checkbox" id="mkPackagerEnabled" ${d.packager_enabled ? "checked" : ""} />
                <span class="switch-track"><span class="switch-thumb"></span></span>
              </label>
            </div>
            <input class="input" id="mkPackagerInput" value="${esc(d.packager)}" placeholder="Your Name <you@example.com>" />
          </div>
        </section>

        <section class="glass-card">
          <div class="card-head">
            <div>
              <h2 class="card-title">BUILDENV 与 OPTIONS 开关</h2>
              <p class="card-desc">勾选代表启用，关闭自动加上 <code>!</code> 前缀（如 <code>!debug</code>）</p>
            </div>
          </div>

          <div class="stat-label" style="margin-bottom:8px;">BUILDENV 构建环境</div>
          <div class="option-list" style="margin-bottom:16px;">
            ${d.buildenv_meta.map((item) => `
              <div class="option-row" style="padding:10px 14px;">
                <div>
                  <div class="option-name" style="font-family:var(--font-mono);">${esc(item.name)}</div>
                  <div class="option-hint">${esc(item.desc)}</div>
                </div>
                <label class="switch">
                  <input type="checkbox" class="mk-buildenv" data-key="${item.name}" ${d.buildenv[item.name] ? "checked" : ""} />
                  <span class="switch-track"><span class="switch-thumb"></span></span>
                </label>
              </div>
            `).join("")}
          </div>

          <div class="stat-label" style="margin-bottom:8px;">OPTIONS 打包选项</div>
          <div class="option-list">
            ${d.options_meta.map((item) => `
              <div class="option-row" style="padding:10px 14px;">
                <div>
                  <div class="option-name" style="font-family:var(--font-mono);">
                    ${esc(item.name)}
                    ${item.name === "debug" ? '<span class="badge badge-amber">AUR 常关</span>' : ""}
                  </div>
                  <div class="option-hint">${esc(item.desc)}</div>
                </div>
                <label class="switch">
                  <input type="checkbox" class="mk-option" data-key="${item.name}" ${d.options[item.name] ? "checked" : ""} />
                  <span class="switch-track"><span class="switch-thumb"></span></span>
                </label>
              </div>
            `).join("")}
          </div>
        </section>
      </div>

      <div class="sticky-action-bar">
        <div style="font-size:0.85rem;color:var(--text-body);">目标文件：<code style="color:var(--accent-cyan);">/etc/makepkg.conf</code></div>
        <div class="card-actions">
          <button class="btn btn-glass btn-sm" id="btnPreviewMakepkg">预览 Diff</button>
          <button class="btn btn-primary btn-sm" id="btnSaveMakepkg">应用 Makepkg 配置</button>
        </div>
      </div>
    `;

    document.getElementById("mkFlagsEnabled").addEventListener("change", (e) => { d.makeflags_enabled = e.target.checked; });
    document.getElementById("mkFlagsInput").addEventListener("input", (e) => { d.makeflags = e.target.value; });
    document.getElementById("btnSetNproc").addEventListener("click", () => {
      d.makeflags_enabled = true;
      d.makeflags = `-j${d.cpu_cores}`;
      renderMakepkg();
    });
    document.getElementById("mkPkgExt").addEventListener("change", (e) => { d.pkgext = e.target.value; });
    document.getElementById("mkZst").addEventListener("input", (e) => { d.compresszst = e.target.value; });
    document.getElementById("mkPackagerEnabled").addEventListener("change", (e) => { d.packager_enabled = e.target.checked; });
    document.getElementById("mkPackagerInput").addEventListener("input", (e) => { d.packager = e.target.value; });

    area.querySelectorAll(".mk-buildenv").forEach((c) => {
      c.addEventListener("change", (e) => { d.buildenv[e.target.dataset.key] = e.target.checked; });
    });
    area.querySelectorAll(".mk-option").forEach((c) => {
      c.addEventListener("change", (e) => { d.options[e.target.dataset.key] = e.target.checked; });
    });

    async function handleSaveMakepkg() {
      const payload = {
        makeflags_enabled: d.makeflags_enabled,
        makeflags: d.makeflags,
        pkgext: d.pkgext,
        compresszst: d.compresszst,
        packager_enabled: d.packager_enabled,
        packager: d.packager,
        buildenv: d.buildenv,
        options: d.options,
      };
      const preview = await apiPost("/api/makepkg/save", { ...payload, preview: true });
      showPreviewModal({
        title: "应用 Makepkg 编译配置",
        path: "/etc/makepkg.conf",
        preview,
        onConfirm: () => apiPost("/api/makepkg/save", { ...payload, preview: false, dry_run: state.dryRun }),
      });
    }

    document.getElementById("btnPreviewMakepkg").addEventListener("click", handleSaveMakepkg);
    document.getElementById("btnSaveMakepkg").addEventListener("click", handleSaveMakepkg);
  }

  // =========================================================================
  // TAB 5: SYSTEM (HOSTNAME, TIMEZONE, LOCALE, VCONSOLE)
  // =========================================================================
  function renderSystem() {
    const area = document.getElementById("contentArea");
    const d = state.system;
    const enabledSet = new Set(d.enabled_locales || []);

    const q = state.localeSearch.trim().toLowerCase();
    const visibleLocales = q
      ? (d.all_locales || []).filter((x) => x.toLowerCase().includes(q)).slice(0, 60)
      : Array.from(new Set([...(d.enabled_locales || []), ...(d.popular_locales || [])]));

    area.innerHTML = `
      <div class="grid-2">
        <section class="glass-card">
          <div class="card-head">
            <div>
              <h2 class="card-title">主机名与控制台键盘</h2>
              <p class="card-desc">管理 /etc/hostname 与 /etc/vconsole.conf</p>
            </div>
          </div>
          <div class="option-list">
            <div class="field">
              <label for="sysHostname">系统主机名 (Hostname)</label>
              <div class="inline-form">
                <input class="input" id="sysHostname" value="${esc(d.hostname)}" />
                <button class="btn btn-primary btn-sm" id="btnSaveHostname">保存主机名</button>
              </div>
            </div>
            <div class="divider"></div>
            <div class="field-grid">
              <div class="field">
                <label for="sysKeymap">TTY 键盘布局 (KEYMAP)</label>
                <input class="input" id="sysKeymap" value="${esc(d.keymap)}" placeholder="us" />
              </div>
              <div class="field">
                <label for="sysFont">TTY 控制台字体 (FONT)</label>
                <input class="input" id="sysFont" value="${esc(d.console_font)}" placeholder="例如 ter-132n" />
              </div>
            </div>
            <div>
              <button class="btn btn-glass btn-sm" id="btnSaveVconsole">保存 vconsole.conf</button>
            </div>
          </div>
        </section>

        <section class="glass-card">
          <div class="card-head">
            <div>
              <h2 class="card-title">时区与网络时间同步 (NTP)</h2>
              <p class="card-desc">通过 timedatectl 管理当前系统时区与自动对时</p>
            </div>
            <span class="badge ${d.ntp_synced ? "badge-emerald" : "badge-amber"}">${d.ntp_synced ? "NTP 已同步" : "未同步"}</span>
          </div>

          <div class="option-list">
            <div class="field">
              <label for="sysTimezone">当前时区</label>
              <input class="input" list="tzDatalist" id="sysTimezone" value="${esc(d.timezone)}" />
              <datalist id="tzDatalist">
                ${(d.all_timezones || []).map((tz) => `<option value="${esc(tz)}"></option>`).join("")}
              </datalist>
            </div>
            <div class="chip-list">
              ${(d.popular_timezones || []).map((tz) => `
                <button class="btn btn-glass btn-xs tz-quick" data-tz="${esc(tz)}">${esc(tz)}</button>
              `).join("")}
            </div>
            <div class="option-row">
              <div>
                <div class="option-name">开启 NTP 自动网络校时</div>
                <div class="option-hint">推荐开启以保持系统时钟精准同步</div>
              </div>
              <label class="switch">
                <input type="checkbox" id="sysNtp" ${d.ntp ? "checked" : ""} />
                <span class="switch-track"><span class="switch-thumb"></span></span>
              </label>
            </div>
            <div>
              <button class="btn btn-primary btn-sm" id="btnSaveTime">应用时区与 NTP 设置</button>
            </div>
          </div>
        </section>
      </div>

      <section class="glass-card">
        <div class="card-head">
          <div>
            <h2 class="card-title">系统语言与区域设置 (Locale)</h2>
            <p class="card-desc">编辑 /etc/locale.conf 默认语言以及 /etc/locale.gen 生成列表</p>
          </div>
        </div>

        <div class="inline-form" style="margin-bottom:18px;flex-wrap:wrap;">
          <div class="field" style="flex:1;min-width:240px;">
            <label for="sysLang">默认系统语言 LANG (/etc/locale.conf)</label>
            <input class="input" id="sysLang" value="${esc(d.lang)}" placeholder="zh_CN.UTF-8 或 en_US.UTF-8" />
          </div>
          <button class="btn btn-glass btn-sm" style="margin-top:22px;" id="btnSaveLang">保存 locale.conf</button>
        </div>

        <div class="divider"></div>
        <div class="inline-form" style="margin-bottom:14px;flex-wrap:wrap;">
          <input class="input" style="flex:1;min-width:220px;" id="localeSearchInput" value="${esc(state.localeSearch)}" placeholder="搜索 locale.gen 条目（如 zh_CN、en_US、ja_JP）..." />
          <label class="dryrun-toggle" style="padding:8px 14px;">
            <input type="checkbox" id="runLocaleGenChk" checked />
            <span class="switch-track"><span class="switch-thumb"></span></span>
            <span>写入后自动执行 locale-gen</span>
          </label>
          <button class="btn btn-primary btn-sm" id="btnSaveLocaleGen">应用 locale.gen</button>
        </div>

        <div class="preset-grid" style="grid-template-columns:repeat(auto-fill,minmax(220px,1fr));">
          ${visibleLocales.map((entry) => {
            const on = enabledSet.has(entry);
            return `
              <div class="option-row" style="padding:10px 12px;">
                <span style="font-family:var(--font-mono);font-size:0.8rem;color:var(--text-primary);">${esc(entry)}</span>
                <label class="switch">
                  <input type="checkbox" class="locale-chk" data-entry="${esc(entry)}" ${on ? "checked" : ""} />
                  <span class="switch-track"><span class="switch-thumb"></span></span>
                </label>
              </div>
            `;
          }).join("")}
        </div>
      </section>
    `;

    // Bindings
    area.querySelectorAll(".tz-quick").forEach((b) => {
      b.addEventListener("click", () => {
        document.getElementById("sysTimezone").value = b.dataset.tz;
      });
    });

    document.getElementById("btnSaveHostname").addEventListener("click", async () => {
      const hostname = document.getElementById("sysHostname").value.trim();
      const preview = await apiPost("/api/system/hostname", { hostname, preview: true });
      if (preview.ok === false) return toast(preview.error, "error");
      showPreviewModal({
        title: "修改系统主机名",
        path: "/etc/hostname",
        preview,
        onConfirm: () => apiPost("/api/system/hostname", { hostname, preview: false, dry_run: state.dryRun }),
      });
    });

    document.getElementById("btnSaveVconsole").addEventListener("click", async () => {
      const keymap = document.getElementById("sysKeymap").value.trim();
      const font = document.getElementById("sysFont").value.trim();
      const preview = await apiPost("/api/system/vconsole", { keymap, font, preview: true });
      showPreviewModal({
        title: "更新控制台键盘与字体",
        path: "/etc/vconsole.conf",
        preview,
        onConfirm: () => apiPost("/api/system/vconsole", { keymap, font, preview: false, dry_run: state.dryRun }),
      });
    });

    document.getElementById("btnSaveTime").addEventListener("click", async () => {
      const timezone = document.getElementById("sysTimezone").value.trim();
      const ntp = document.getElementById("sysNtp").checked;
      const res = await apiPost("/api/system/time", { timezone, ntp, dry_run: state.dryRun });
      if (res.ok) {
        toast(res.message || "时区设置已更新", res.dry_run ? "info" : "ok");
        loadTab("system");
      } else {
        showErrorWithManual(res.error, res.manual_command);
      }
    });

    document.getElementById("btnSaveLang").addEventListener("click", async () => {
      const lang = document.getElementById("sysLang").value.trim();
      const preview = await apiPost("/api/system/locale-conf", { lang, preview: true });
      showPreviewModal({
        title: "更新默认系统语言",
        path: "/etc/locale.conf",
        preview,
        onConfirm: () => apiPost("/api/system/locale-conf", { lang, preview: false, dry_run: state.dryRun }),
      });
    });

    document.getElementById("localeSearchInput").addEventListener("input", (e) => {
      state.localeSearch = e.target.value;
      renderSystem();
      const el = document.getElementById("localeSearchInput");
      if (el) { el.focus(); el.setSelectionRange(el.value.length, el.value.length); }
    });

    area.querySelectorAll(".locale-chk").forEach((chk) => {
      chk.addEventListener("change", (e) => {
        const entry = e.target.dataset.entry;
        const set = new Set(d.enabled_locales || []);
        if (e.target.checked) set.add(entry);
        else set.delete(entry);
        d.enabled_locales = Array.from(set);
      });
    });

    document.getElementById("btnSaveLocaleGen").addEventListener("click", async () => {
      const runGen = document.getElementById("runLocaleGenChk").checked;
      const payload = { enabled_locales: d.enabled_locales, run_locale_gen: runGen };
      const preview = await apiPost("/api/system/locale-gen", { ...payload, preview: true });
      showPreviewModal({
        title: "更新 locale.gen 语言包配置",
        path: "/etc/locale.gen",
        preview,
        onConfirm: () => apiPost("/api/system/locale-gen", { ...payload, preview: false, dry_run: state.dryRun }),
      });
    });
  }

  // =========================================================================
  // TAB 6: BOOT & KERNEL
  // =========================================================================
  function renderBoot() {
    const area = document.getElementById("contentArea");
    const d = state.boot;
    const mk = d.mkinitcpio;

    area.innerHTML = `
      <div class="grid-2">
        <section class="glass-card">
          <div class="card-head">
            <div>
              <h2 class="card-title">已安装的内核</h2>
              <p class="card-desc">当前运行内核：<code style="color:var(--accent-cyan);">${esc(d.running_kernel)}</code></p>
            </div>
          </div>
          <div class="option-list">
            ${(d.installed_kernels || []).length ? d.installed_kernels.map((k) => `
              <div class="option-row">
                <div class="option-name" style="font-family:var(--font-mono);">${esc(k.package)}</div>
                <span class="badge badge-cyan">${esc(k.version)}</span>
              </div>
            `).join("") : '<div class="empty-hint">未检测到标准 linux 内核包</div>'}
          </div>
        </section>

        <section class="glass-card">
          <div class="card-head">
            <div>
              <h2 class="card-title">引导加载器状态</h2>
              <p class="card-desc">检测 GRUB 与 systemd-boot 配置概况</p>
            </div>
          </div>
          <div class="option-list">
            ${d.grub.available ? `
              <div class="option-row">
                <div>
                  <div class="option-name">GRUB (${esc(d.grub.path)})</div>
                  <div class="option-hint" style="font-family:var(--font-mono);word-break:break-all;">CMDLINE: ${esc(d.grub.cmdline || "(默认)")}</div>
                </div>
                <span class="badge badge-emerald">超时 ${esc(d.grub.timeout)}s</span>
              </div>
            ` : ""}
            ${d.systemd_boot.available ? `
              <div class="option-row">
                <div>
                  <div class="option-name">systemd-boot (${esc(d.systemd_boot.path)})</div>
                  <div class="option-hint">default: ${esc(d.systemd_boot.default || "auto")} · console-mode: ${esc(d.systemd_boot.console_mode)}</div>
                </div>
                <span class="badge badge-emerald">超时 ${esc(d.systemd_boot.timeout)}s</span>
              </div>
            ` : ""}
            ${!d.grub.available && !d.systemd_boot.available ? '<div class="empty-hint">未读取到 GRUB 或 systemd-boot 配置文件（可能位于无读权限的 /boot 分区）</div>' : ""}
          </div>
        </section>
      </div>

      <section class="glass-card">
        <div class="card-head">
          <div>
            <h2 class="card-title">Initramfs 配置 (/etc/mkinitcpio.conf)</h2>
            <p class="card-desc">可视化编辑内核模块 MODULES、启动钩子 HOOKS 顺序与镜像压缩算法</p>
          </div>
        </div>

        <div class="field-grid" style="margin-bottom:18px;">
          <div class="field">
            <label>MODULES（早期加载内核模块）</label>
            <div class="chip-list" id="mkModulesChips">
              ${mk.modules.length ? mk.modules.map((m, i) => `<span class="chip">${esc(m)} <button data-rm-mod="${i}">✕</button></span>`).join("") : '<span style="font-size:0.8rem;color:var(--text-muted);">当前为空 ()</span>'}
            </div>
            <div class="inline-form" style="margin-top:6px;">
              <input class="input" id="newModInput" placeholder="输入模块名（如 amdgpu、i915、btrfs）" />
              <button class="btn btn-glass btn-sm" id="btnAddMod">添加</button>
            </div>
          </div>

          <div class="field">
            <label for="mkCompSel">COMPRESSION（Initramfs 压缩格式）</label>
            <select class="select" id="mkCompSel">
              ${mk.compression_choices.map((c) => `<option value="${esc(c)}" ${mk.compression === c ? "selected" : ""}>${c ? c : "默认 (zstd)"}</option>`).join("")}
            </select>
            <small>Arch Linux 现代内核默认使用 zstd，兼顾解压速度与体积</small>
          </div>
        </div>

        <div class="stat-label" style="margin-bottom:8px;">HOOKS 启动钩子（顺序敏感，请谨慎调整）</div>
        <div class="item-stack" style="margin-bottom:14px;">
          ${mk.hooks.map((h, i) => `
            <div class="option-row" style="padding:10px 14px;">
              <div>
                <div class="option-name" style="font-family:var(--font-mono);">${i + 1}. ${esc(h)}</div>
                <div class="option-hint">${esc(mk.hook_descriptions[h] || "自定义或扩展 initramfs 钩子")}</div>
              </div>
              <div class="row-controls">
                <button class="icon-btn btn-hook-up" data-idx="${i}" title="上移">↑</button>
                <button class="icon-btn btn-hook-down" data-idx="${i}" title="下移">↓</button>
                <button class="icon-btn btn-hook-del" data-idx="${i}" title="移除">✕</button>
              </div>
            </div>
          `).join("")}
        </div>

        <div class="inline-form">
          <input class="input" list="hookDatalist" id="newHookInput" placeholder="添加 HOOK（如 resume、lvm2、btrfs）" />
          <datalist id="hookDatalist">
            ${Object.keys(mk.hook_descriptions || {}).map((k) => `<option value="${esc(k)}"></option>`).join("")}
          </datalist>
          <button class="btn btn-glass btn-sm" id="btnAddHook">添加 Hook</button>
        </div>
      </section>

      <div class="sticky-action-bar">
        <label class="dryrun-toggle" style="padding:7px 14px;">
          <input type="checkbox" id="rebuildInitramfsChk" />
          <span class="switch-track"><span class="switch-thumb"></span></span>
          <span>应用后立即执行 mkinitcpio -P 重建镜像</span>
        </label>
        <div class="card-actions">
          <button class="btn btn-glass btn-sm" id="btnPreviewBoot">预览 Diff</button>
          <button class="btn btn-primary btn-sm" id="btnSaveBoot">应用 mkinitcpio.conf</button>
        </div>
      </div>
    `;

    area.querySelectorAll("[data-rm-mod]").forEach((b) => {
      b.addEventListener("click", () => {
        mk.modules.splice(Number(b.dataset.rmMod), 1);
        renderBoot();
      });
    });

    document.getElementById("btnAddMod").addEventListener("click", () => {
      const val = document.getElementById("newModInput").value.trim();
      if (val && !mk.modules.includes(val)) {
        mk.modules.push(val);
        renderBoot();
      }
    });

    document.getElementById("mkCompSel").addEventListener("change", (e) => {
      mk.compression = e.target.value;
    });

    area.querySelectorAll(".btn-hook-up").forEach((b) => {
      b.addEventListener("click", () => {
        const i = Number(b.dataset.idx);
        if (i > 0) {
          [mk.hooks[i - 1], mk.hooks[i]] = [mk.hooks[i], mk.hooks[i - 1]];
          renderBoot();
        }
      });
    });
    area.querySelectorAll(".btn-hook-down").forEach((b) => {
      b.addEventListener("click", () => {
        const i = Number(b.dataset.idx);
        if (i < mk.hooks.length - 1) {
          [mk.hooks[i + 1], mk.hooks[i]] = [mk.hooks[i], mk.hooks[i + 1]];
          renderBoot();
        }
      });
    });
    area.querySelectorAll(".btn-hook-del").forEach((b) => {
      b.addEventListener("click", () => {
        mk.hooks.splice(Number(b.dataset.idx), 1);
        renderBoot();
      });
    });
    document.getElementById("btnAddHook").addEventListener("click", () => {
      const val = document.getElementById("newHookInput").value.trim();
      if (val && !mk.hooks.includes(val)) {
        mk.hooks.push(val);
        renderBoot();
      }
    });

    async function handleSaveBoot() {
      const rebuild = document.getElementById("rebuildInitramfsChk").checked;
      const payload = { modules: mk.modules, hooks: mk.hooks, compression: mk.compression, rebuild_initramfs: rebuild };
      const preview = await apiPost("/api/boot/mkinitcpio", { ...payload, preview: true });
      showPreviewModal({
        title: "应用 mkinitcpio 配置",
        path: "/etc/mkinitcpio.conf",
        preview,
        onConfirm: () => apiPost("/api/boot/mkinitcpio", { ...payload, preview: false, dry_run: state.dryRun }),
      });
    }

    document.getElementById("btnPreviewBoot").addEventListener("click", handleSaveBoot);
    document.getElementById("btnSaveBoot").addEventListener("click", handleSaveBoot);
  }

  // =========================================================================
  // TAB 7: SERVICES & MAINTENANCE
  // =========================================================================
  function renderServices(d) {
    const area = document.getElementById("contentArea");
    const maint = d.maintenance || { orphans: [], failed_units: [] };

    area.innerHTML = `
      <section class="glass-card">
        <div class="card-head">
          <div>
            <h2 class="card-title">Arch 系统维护工具箱</h2>
            <p class="card-desc">常用软件包数据库同步、缓存瘦身与孤立依赖清理</p>
          </div>
        </div>
        <div class="grid-4">
          <div class="glass-elevated preset-card" data-maint="sync_db">
            <div class="preset-top"><span class="preset-title">同步软件源数据库</span><span class="badge badge-cyan">pacman -Sy</span></div>
            <div class="preset-desc">刷新本地软件仓库索引（更换镜像源后推荐执行）</div>
          </div>
          <div class="glass-elevated preset-card" data-maint="clean_cache_keep2">
            <div class="preset-top"><span class="preset-title">清理旧包缓存</span><span class="badge badge-emerald">${maint.has_paccache ? "paccache" : "pacman -Sc"}</span></div>
            <div class="preset-desc">释放 /var/cache/pacman/pkg 空间并保留最近版本</div>
          </div>
          <div class="glass-elevated preset-card" data-maint="remove_orphans">
            <div class="preset-top"><span class="preset-title">清理孤立软件包</span><span class="badge ${maint.orphans.length ? "badge-amber" : "badge-emerald"}">${maint.orphans.length} 个</span></div>
            <div class="preset-desc">${maint.orphans.length ? esc(maint.orphans.slice(0, 5).join(", ")) + (maint.orphans.length > 5 ? "..." : "") : "当前没有冗余孤立依赖"}</div>
          </div>
          <div class="glass-elevated preset-card" data-maint="rebuild_initramfs">
            <div class="preset-top"><span class="preset-title">重建 Initramfs</span><span class="badge badge-purple">mkinitcpio</span></div>
            <div class="preset-desc">为所有已安装内核执行 mkinitcpio -P</div>
          </div>
        </div>
      </section>

      <section class="glass-card">
        <div class="card-head">
          <div>
            <h2 class="card-title">Systemd 系统服务管理</h2>
            <p class="card-desc">共匹配 ${d.total} 个服务单元</p>
          </div>
          <div class="card-actions">
            ${["all", "running", "enabled", "failed"].map((f) => {
              const labels = { all: "全部", running: "运行中", enabled: "开机自启", failed: "异常失败" };
              return `<button class="btn ${state.servicesFilter === f ? "btn-primary" : "btn-glass"} btn-xs svc-filter" data-filter="${f}">${labels[f]}</button>`;
            }).join("")}
          </div>
        </div>

        <div class="inline-form" style="margin-bottom:14px;">
          <input class="input" id="svcSearchInput" value="${esc(state.servicesSearch)}" placeholder="按服务名或描述筛选（例如 NetworkManager、sshd、docker、bluetooth）..." />
          <button class="btn btn-glass btn-sm" id="btnSvcSearch">搜索</button>
        </div>

        <div class="item-stack">
          ${(d.services || []).length === 0 ? '<div class="empty-hint">未找到匹配的服务单元</div>' : d.services.map((s) => {
            const activeClass = s.active === "active" ? "badge-emerald" : s.active === "failed" ? "badge-rose" : "";
            const enClass = s.enabled === "enabled" ? "badge-cyan" : "";
            return `
              <div class="service-row">
                <div class="service-name" title="${esc(s.name)}">${esc(s.name)}</div>
                <span class="badge ${activeClass}">${esc(s.active)} (${esc(s.sub)})</span>
                <span class="badge ${enClass}">${esc(s.enabled)}</span>
                <div class="service-desc" title="${esc(s.description)}">${esc(s.description || "—")}</div>
                <div class="row-controls">
                  ${s.active === "active"
                    ? `<button class="btn btn-glass btn-xs svc-act" data-unit="${esc(s.name)}" data-act="restart">重启</button>
                       <button class="btn btn-glass btn-danger-ghost btn-xs svc-act" data-unit="${esc(s.name)}" data-act="stop">停止</button>`
                    : `<button class="btn btn-success-ghost btn-xs svc-act" data-unit="${esc(s.name)}" data-act="start">启动</button>`}
                  ${s.enabled === "enabled"
                    ? `<button class="btn btn-glass btn-xs svc-act" data-unit="${esc(s.name)}" data-act="disable">禁用自启</button>`
                    : s.enabled === "disabled"
                      ? `<button class="btn btn-glass btn-xs svc-act" data-unit="${esc(s.name)}" data-act="enable">开机自启</button>`
                      : ""}
                </div>
              </div>
            `;
          }).join("")}
        </div>
      </section>
    `;

    area.querySelectorAll("[data-maint]").forEach((card) => {
      card.addEventListener("click", async () => {
        const action = card.dataset.maint;
        toast("正在执行维护任务...", "info", 2000);
        const res = await apiPost("/api/maintenance/run", { action, dry_run: state.dryRun });
        if (res.ok) {
          toast(res.message || "执行完成", res.dry_run ? "info" : "ok");
          loadTab("services");
        } else {
          showErrorWithManual(res.error, res.manual_command);
        }
      });
    });

    area.querySelectorAll(".svc-filter").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.servicesFilter = btn.dataset.filter;
        loadTab("services");
      });
    });

    const doSearch = () => {
      state.servicesSearch = document.getElementById("svcSearchInput").value;
      loadTab("services");
    };
    document.getElementById("btnSvcSearch").addEventListener("click", doSearch);
    document.getElementById("svcSearchInput").addEventListener("keydown", (e) => {
      if (e.key === "Enter") doSearch();
    });

    area.querySelectorAll(".svc-act").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const unit = btn.dataset.unit;
        const action = btn.dataset.act;
        btn.disabled = true;
        const res = await apiPost("/api/services/control", { unit, action, dry_run: state.dryRun });
        if (res.ok) {
          toast(`${action} ${unit} 成功`, res.dry_run ? "info" : "ok");
          loadTab("services");
        } else {
          btn.disabled = false;
          showErrorWithManual(res.error, res.manual_command);
        }
      });
    });
  }

  // =========================================================================
  // TAB 8: BACKUPS & LIVE LOGS
  // =========================================================================
  function renderBackups(d) {
    const area = document.getElementById("contentArea");
    const backups = d.backups || [];

    area.innerHTML = `
      <section class="glass-card">
        <div class="card-head">
          <div>
            <h2 class="card-title">配置自动备份快照</h2>
            <p class="card-desc">备份目录：<code style="color:var(--accent-cyan);">${esc(d.backup_dir || "")}</code></p>
          </div>
          <span class="badge badge-purple">共 ${backups.length} 份快照</span>
        </div>

        <div class="item-stack">
          ${backups.length === 0 ? '<div class="empty-hint">尚未产生配置修改备份。每次通过 arch_config 修改系统文件前都会自动生成快照。</div>' : backups.map((b) => `
            <div class="option-row">
              <div>
                <div class="option-name">
                  <span style="font-family:var(--font-mono);">${esc(b.path)}</span>
                  <span class="badge">${esc(b.created_at)}</span>
                </div>
                <div class="option-hint">${esc(b.description)} · ${b.size} bytes · ID: ${esc(b.id)}</div>
              </div>
              <div class="row-controls">
                <button class="btn btn-glass btn-xs btn-restore-bk" data-id="${esc(b.id)}">查看差异并恢复</button>
              </div>
            </div>
          `).join("")}
        </div>
      </section>

      <section class="glass-card">
        <div class="card-head">
          <div>
            <h2 class="card-title">实时运行日志（同步终端输出）</h2>
            <p class="card-desc">通过 SSE 实时接收 arch_config 后端日志事件</p>
          </div>
          <span class="badge badge-emerald">实时流</span>
        </div>
        <div class="log-console" id="liveLogConsole"></div>
      </section>
    `;

    area.querySelectorAll(".btn-restore-bk").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = btn.dataset.id;
        const preview = await apiPost("/api/backups/restore", { id, preview: true });
        showPreviewModal({
          title: `恢复备份快照 (${id})`,
          path: preview.path,
          preview,
          onConfirm: () => apiPost("/api/backups/restore", { id, preview: false, dry_run: state.dryRun }),
        });
      });
    });

    renderLiveLogConsole();
  }

  function renderLiveLogConsole() {
    const box = document.getElementById("liveLogConsole");
    if (!box) return;
    box.innerHTML = state.logs.map(logEntryHtml).join("");
    box.scrollTop = box.scrollHeight;
  }

  function appendLogEntryDom(entry) {
    const box = document.getElementById("liveLogConsole");
    if (!box) return;
    const div = document.createElement("div");
    div.innerHTML = logEntryHtml(entry);
    box.appendChild(div.firstElementChild);
    box.scrollTop = box.scrollHeight;
  }

  function logEntryHtml(e) {
    const det = e.detail ? ` <span style="color:var(--text-muted);">(${esc(e.detail)})</span>` : "";
    return `<div class="log-line">
      <span class="log-time">[${esc(e.time || "")}]</span>
      <span class="log-lvl ${esc(e.level || "INFO")}">${esc(e.level || "INFO")}</span>
      <span class="log-msg">${esc(e.message || "")}${det}</span>
    </div>`;
  }

  // =========================================================================
  // THEME & COLOR CUSTOMIZER (Dark/Light Glassmorphism + Persistence)
  // =========================================================================
  const THEME_PRESETS = [
    {
      id: "aurora-dark",
      name: "极光靛蓝",
      mode: "dark",
      accent1: "#38bdf8",
      accent2: "#818cf8",
      bgStart: "#0f172a",
      bgEnd: "#1e1b4b",
      orb1: "#22d3ee",
      orb2: "#8b5cf6",
      orb3: "#ec4899",
      blur: 16,
    },
    {
      id: "emerald-dark",
      name: "翡翠幽林",
      mode: "dark",
      accent1: "#34d399",
      accent2: "#0ea5e9",
      bgStart: "#071d22",
      bgEnd: "#112838",
      orb1: "#10b981",
      orb2: "#06b6d4",
      orb3: "#6366f1",
      blur: 16,
    },
    {
      id: "sakura-dark",
      name: "绯樱暮光",
      mode: "dark",
      accent1: "#fb7185",
      accent2: "#c084fc",
      bgStart: "#1f102b",
      bgEnd: "#311432",
      orb1: "#f43f5e",
      orb2: "#a855f7",
      orb3: "#f59e0b",
      blur: 16,
    },
    {
      id: "frost-light",
      name: "霜蓝晨雾",
      mode: "light",
      accent1: "#0284c7",
      accent2: "#6366f1",
      bgStart: "#dbeafe",
      bgEnd: "#ede9fe",
      orb1: "#38bdf8",
      orb2: "#818cf8",
      orb3: "#f472b6",
      blur: 16,
    },
    {
      id: "mint-light",
      name: "薄荷晴空",
      mode: "light",
      accent1: "#0d9488",
      accent2: "#0284c7",
      bgStart: "#d1fae5",
      bgEnd: "#e0f2fe",
      orb1: "#2dd4bf",
      orb2: "#38bdf8",
      orb3: "#a78bfa",
      blur: 16,
    },
    {
      id: "peach-light",
      name: "暖桃琉璃",
      mode: "light",
      accent1: "#ea580c",
      accent2: "#db2777",
      bgStart: "#ffedd5",
      bgEnd: "#fce7f3",
      orb1: "#fb923c",
      orb2: "#ec4899",
      orb3: "#a855f7",
      blur: 16,
    },
  ];

  const DEFAULT_DARK_THEME = { ...THEME_PRESETS[0] };
  const DEFAULT_LIGHT_THEME = { ...THEME_PRESETS[3] };
  let themeSaveTimer = null;

  function hexToRgbTuple(hex) {
    const clean = String(hex || "").replace("#", "");
    if (!/^[0-9a-fA-F]{6}$/.test(clean)) return [56, 189, 248];
    return [
      parseInt(clean.slice(0, 2), 16),
      parseInt(clean.slice(2, 4), 16),
      parseInt(clean.slice(4, 6), 16),
    ];
  }

  function blendHex(hexA, hexB) {
    const a = hexToRgbTuple(hexA);
    const b = hexToRgbTuple(hexB);
    const m = a.map((v, i) => Math.round((v + b[i]) / 2));
    return "#" + m.map((v) => v.toString(16).padStart(2, "0")).join("");
  }

  function loadInitialTheme() {
    let saved = BOOT.theme && Object.keys(BOOT.theme).length ? BOOT.theme : null;
    if (!saved) {
      try {
        const ls = localStorage.getItem("arch_config_theme");
        if (ls) saved = JSON.parse(ls);
      } catch (_) {}
    }
    const base = saved && saved.mode === "light" ? DEFAULT_LIGHT_THEME : DEFAULT_DARK_THEME;
    return { ...base, ...(saved || {}) };
  }

  state.theme = loadInitialTheme();

  function applyTheme(t) {
    const root = document.documentElement;
    root.dataset.theme = t.mode === "light" ? "light" : "dark";
    root.style.setProperty("--bg-start", t.bgStart);
    root.style.setProperty("--bg-mid", blendHex(t.bgStart, t.bgEnd));
    root.style.setProperty("--bg-end", t.bgEnd);
    root.style.setProperty("--accent-1", t.accent1);
    root.style.setProperty("--accent-2", t.accent2);
    root.style.setProperty("--accent-1-rgb", hexToRgbTuple(t.accent1).join(", "));
    root.style.setProperty("--accent-2-rgb", hexToRgbTuple(t.accent2).join(", "));
    root.style.setProperty("--orb-1-rgb", hexToRgbTuple(t.orb1).join(", "));
    root.style.setProperty("--orb-2-rgb", hexToRgbTuple(t.orb2).join(", "));
    root.style.setProperty("--orb-3-rgb", hexToRgbTuple(t.orb3).join(", "));
    root.style.setProperty("--glass-blur", `${t.blur || 16}px`);

    // Update brand SVG gradient stops live
    const svgStops = document.querySelectorAll("#archGrad stop");
    if (svgStops.length >= 3) {
      svgStops[0].setAttribute("stop-color", t.accent1);
      svgStops[1].setAttribute("stop-color", t.accent2);
      svgStops[2].setAttribute("stop-color", t.orb3);
    }

    syncThemeControls(t);
  }

  function syncThemeControls(t) {
    const darkBtn = document.getElementById("modeBtnDark");
    const lightBtn = document.getElementById("modeBtnLight");
    if (darkBtn && lightBtn) {
      darkBtn.classList.toggle("active", t.mode !== "light");
      lightBtn.classList.toggle("active", t.mode === "light");
    }

    const pairs = [
      ["pickAccent1", "hexAccent1", t.accent1],
      ["pickAccent2", "hexAccent2", t.accent2],
      ["pickBgStart", "hexBgStart", t.bgStart],
      ["pickBgEnd", "hexBgEnd", t.bgEnd],
      ["pickOrb1", null, t.orb1],
      ["pickOrb2", null, t.orb2],
      ["pickOrb3", null, t.orb3],
    ];
    pairs.forEach(([inpId, hexId, val]) => {
      const inp = document.getElementById(inpId);
      if (inp && val) inp.value = val;
      if (hexId) {
        const lbl = document.getElementById(hexId);
        if (lbl && val) lbl.textContent = val.toLowerCase();
      }
    });

    const blurInp = document.getElementById("pickBlur");
    const blurLbl = document.getElementById("blurValLabel");
    if (blurInp) blurInp.value = String(t.blur || 16);
    if (blurLbl) blurLbl.textContent = `${t.blur || 16}px`;

    document.querySelectorAll(".theme-preset-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.presetId === t.preset);
    });
  }

  function scheduleSaveTheme() {
    const hint = document.getElementById("themeSaveHint");
    if (hint) hint.textContent = "保存中...";
    try {
      localStorage.setItem("arch_config_theme", JSON.stringify(state.theme));
    } catch (_) {}

    if (themeSaveTimer) clearTimeout(themeSaveTimer);
    themeSaveTimer = setTimeout(async () => {
      try {
        await apiPost("/api/theme", state.theme);
        if (hint) hint.textContent = "已保存";
      } catch (_) {
        if (hint) hint.textContent = "本地已生效";
      }
    }, 280);
  }

  function initThemeCustomizer() {
    const btn = document.getElementById("btnThemePanel");
    const popover = document.getElementById("themePopover");
    const anchor = document.getElementById("themeAnchor");
    const closeBtn = document.getElementById("btnCloseThemePop");
    const presetGrid = document.getElementById("themePresetGrid");

    if (!btn || !popover || !presetGrid) return;

    // Render preset buttons
    presetGrid.innerHTML = THEME_PRESETS.map((p) => `
      <button class="theme-preset-btn" data-preset-id="${esc(p.id)}" title="${esc(p.name)} (${p.mode === "light" ? "浅色" : "深色"})">
        <span class="preset-dot" style="background:linear-gradient(135deg, ${esc(p.bgStart)} 0%, ${esc(p.accent1)} 55%, ${esc(p.accent2)} 100%);"></span>
        <span>${esc(p.name)}</span>
      </button>
    `).join("");

    presetGrid.querySelectorAll(".theme-preset-btn").forEach((pBtn) => {
      pBtn.addEventListener("click", () => {
        const found = THEME_PRESETS.find((p) => p.id === pBtn.dataset.presetId);
        if (!found) return;
        state.theme = { ...found, preset: found.id };
        applyTheme(state.theme);
        scheduleSaveTheme();
      });
    });

    function setOpen(open) {
      popover.classList.toggle("hidden", !open);
      btn.setAttribute("aria-expanded", String(open));
    }

    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      setOpen(popover.classList.contains("hidden"));
    });

    closeBtn?.addEventListener("click", () => setOpen(false));

    document.addEventListener("click", (e) => {
      if (!popover.classList.contains("hidden") && anchor && !anchor.contains(e.target)) {
        setOpen(false);
      }
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !popover.classList.contains("hidden")) {
        setOpen(false);
      }
    });

    // Dark / Light mode toggle with smart canvas adaptation
    const handleModeChange = (newMode) => {
      if (state.theme.mode === newMode) return;
      const fallback = newMode === "light" ? DEFAULT_LIGHT_THEME : DEFAULT_DARK_THEME;
      state.theme = {
        ...state.theme,
        mode: newMode,
        preset: fallback.id,
        bgStart: fallback.bgStart,
        bgEnd: fallback.bgEnd,
        orb1: fallback.orb1,
        orb2: fallback.orb2,
        orb3: fallback.orb3,
      };
      applyTheme(state.theme);
      scheduleSaveTheme();
    };

    document.getElementById("modeBtnDark")?.addEventListener("click", () => handleModeChange("dark"));
    document.getElementById("modeBtnLight")?.addEventListener("click", () => handleModeChange("light"));

    // Color pickers real-time binding
    const colorMap = [
      ["pickAccent1", "accent1"],
      ["pickAccent2", "accent2"],
      ["pickBgStart", "bgStart"],
      ["pickBgEnd", "bgEnd"],
      ["pickOrb1", "orb1"],
      ["pickOrb2", "orb2"],
      ["pickOrb3", "orb3"],
    ];
    colorMap.forEach(([id, key]) => {
      const inp = document.getElementById(id);
      inp?.addEventListener("input", (e) => {
        state.theme[key] = e.target.value.toLowerCase();
        state.theme.preset = "custom";
        applyTheme(state.theme);
        scheduleSaveTheme();
      });
    });

    document.getElementById("pickBlur")?.addEventListener("input", (e) => {
      state.theme.blur = Number(e.target.value) || 16;
      applyTheme(state.theme);
      scheduleSaveTheme();
    });

    document.getElementById("btnResetTheme")?.addEventListener("click", () => {
      state.theme = { ...DEFAULT_DARK_THEME, preset: DEFAULT_DARK_THEME.id };
      applyTheme(state.theme);
      scheduleSaveTheme();
      toast("已恢复默认极光靛蓝配色", "ok");
    });

    applyTheme(state.theme);
  }

  // ---------- Boot ----------
  initThemeCustomizer();
  connectSSE();
  loadTab("overview");
})();
