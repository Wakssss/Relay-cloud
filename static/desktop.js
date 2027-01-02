/* CutVelo Desktop Web App — Matched 1-to-1 with CutVelo iOS */
(() => {
  "use strict";

  const TOKEN_KEY = "relay_cloud_token_v1";
  const SERVER_URL_KEY = "relay_cloud_server_url_v1";
  const LOCAL_EXPLICIT_REMOTE_KEY = "cutvelo_local_explicit_remote_v1";
  const PINNED_KEY = "relay_pinned_campaign_v1";
  const DEFAULT_CLOUD_URL = "https://relay-cloud-lcl2.onrender.com";
  const RETIRED_CLOUD_HOSTS = ["relay-studio-cloud.onrender.com"];

  const SCHEDULE_PRESETS = {
    us_eu: {
      id: "us_eu",
      label: "1st World — US + Europe Peak (3/day · Recommended)",
      slots: ["17:00", "19:30", "22:00"],
      note: "17:00 SAST (10am EST / 3pm UK) · 19:30 SAST (12:30pm EST / 5:30pm UK) · 22:00 SAST (3pm EST / 8pm UK).",
    },
    us_eu_4: {
      id: "us_eu_4",
      label: "1st World — US + Europe High Volume (4/day)",
      slots: ["17:00", "19:30", "22:00", "01:00"],
      note: "All 3 US+EU overlap peaks plus 01:00 SAST (6pm EST / 3pm PST) for US prime evening.",
    },
    us_prime: {
      id: "us_prime",
      label: "USA Prime Only (3/day)",
      slots: ["19:00", "22:00", "01:00"],
      note: "19:00 SAST (12pm EST / 9am PST) · 22:00 SAST (3pm EST / 12pm PST) · 01:00 SAST (6pm EST / 3pm PST).",
    },
    eu_prime: {
      id: "eu_prime",
      label: "UK & Europe Prime (3/day)",
      slots: ["14:00", "18:00", "21:00"],
      note: "14:00 SAST (12pm UK / 1pm CET) · 18:00 SAST (4pm UK / 5pm CET) · 21:00 SAST (7pm UK / 8pm CET).",
    },
    za_local: {
      id: "za_local",
      label: "South Africa Local (3/day)",
      slots: ["08:00", "14:00", "20:00"],
      note: "Local morning (8am), afternoon (2pm), and evening (8pm) SAST.",
    },
  };

  // Exact iOS accountIdentity.ts palettes
  const ACCOUNT_PALETTES = [
    { fg: "#b8ff3b", bg: "#1b290a", border: "#486818", dark: "#0c1204" }, // Lime
    { fg: "#38bdf8", bg: "#0b2535", border: "#1c5d82", dark: "#041520" }, // Cyan
    { fg: "#a78bfa", bg: "#211638", border: "#4c3575", dark: "#120a24" }, // Violet
    { fg: "#f472b6", bg: "#331227", border: "#702452", dark: "#1f0716" }, // Rose
    { fg: "#fbbf24", bg: "#2e220a", border: "#6b4f13", dark: "#1a1203" }, // Amber
    { fg: "#34d399", bg: "#0b2b20", border: "#1c664c", dark: "#041a12" }, // Emerald
  ];

  const CAMPAIGN_CATEGORIES = [
    "All", "Gaming", "Podcasts", "Vlogs & IRL", "Music", "Business", "Sports", "Creators",
  ];

  const TAB_META = {
    library: { title: "Library", sub: "Prepared vertical clips synced with CutVelo Cloud & iOS" },
    deliver: { title: "Deliver", sub: "Hands-Free IG queue + red-glow TikTok & YouTube cross-post tracker" },
    studio: { title: "Clip Studio", sub: "Tight 12–22s hooks · anti-cliffhanger endings · hybrid tight+wide reframing" },
    campaigns: { title: "Campaigns", sub: "Content Rewards & Vyro clipping briefs + live Inspiration Scout" },
    analytics: { title: "Analytics", sub: "Multi-account video performance across Instagram Reels & YouTube Shorts" },
    settings: { title: "Settings", sub: "Connected channels, 1st-world schedule slots, AI brain & Drive backup" },
  };

  const state = {
    isLocal: ["127.0.0.1", "localhost"].includes(window.location.hostname),
    serverBase: "",
    token: "",
    csrf: "",
    tab: (() => {
      const p = window.location.pathname.replace(/\/+$/, "");
      if (p === "/deliver") return "deliver";
      if (p === "/studio") return "studio";
      if (p === "/campaigns") return "campaigns";
      if (p === "/analytics") return "analytics";
      const h = (window.location.hash || "").replace(/^#/, "");
      if (["library", "deliver", "studio", "campaigns", "analytics", "settings"].includes(h)) return h;
      return "library";
    })(),
    appState: null,
    studioState: null,
    selectedSourceId: null,
    campaigns: [],
    campaignsCheckedAt: "",
    alertsState: null,
    musicTracks: [],
    analyticsPlat: "instagram",
    analyticsAccountId: "",
    analyticsData: null,
    libFilter: "all",
    libSearch: "",
    libAccountFilter: "all",
    deliverFilter: "up_next",
    deliverAccountFilter: "all",
    campMode: "discover",
    campSource: "all",
    campStatus: "all",
    campSort: "open_first",
    campCategory: "All",
    campSearch: "",
    pinnedCampaign: null,
    noisyLive: [],
    noisyEnded: [],
    noisyCheckedAt: "",
    noisyLoaded: false,
    noisyStatus: "live",
    noisyVtype: "all",
    noisyNiche: "all",
    noisySort: "highest_cpm",
    noisySearch: "",
    pollTimer: null,
    studioPollTimer: null,
  };

  // ---------- Utilities ----------
  const $ = (id) => document.getElementById(id);
  const esc = (v) =>
    String(v == null ? "" : v)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");

  let toastTimer = null;
  function toast(msg, isError = false) {
    const el = $("toast");
    el.textContent = msg;
    el.className = isError ? "error" : "";
    el.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.hidden = true; }, isError ? 4600 : 3000);
  }

  function hashStr(s) {
    let h = 0;
    for (let i = 0; i < s.length; i++) h = ((h * 31) + s.charCodeAt(i)) >>> 0;
    return h;
  }

  function fmtDur(sec) {
    const n = Number(sec);
    if (!Number.isFinite(n) || n <= 0) return "0:00";
    const m = Math.floor(n / 60);
    const s = Math.round(n % 60);
    return `${m}:${String(s).padStart(2, "0")}`;
  }

  const _htmlCache = new WeakMap();
  function setHtmlIfChanged(el, html) {
    if (!el) return false;
    if (_htmlCache.get(el) === html) return false;
    el.innerHTML = html;
    _htmlCache.set(el, html);
    return true;
  }

  function fmtNum(v) {
    if (v == null || Number.isNaN(Number(v))) return "—";
    const n = Number(v);
    if (n >= 1e6) return `${(n / 1e6).toFixed(1)}M`;
    if (n >= 1e3) return `${(n / 1e3).toFixed(1)}K`;
    return n.toLocaleString();
  }

  function fmtBytes(b) {
    if (!b || b <= 0) return "0 MB";
    const mb = b / (1024 * 1024);
    return mb >= 1024 ? `${(mb / 1024).toFixed(2)} GB` : `${mb.toFixed(1)} MB`;
  }

  function fmtSlotSast(iso) {
    if (!iso) return "";
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return "";
    // Format in Africa/Johannesburg (SAST)
    try {
      return new Intl.DateTimeFormat("en-ZA", {
        timeZone: "Africa/Johannesburg",
        weekday: "short",
        month: "short",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
        hour12: false,
      }).format(dt) + " SAST";
    } catch {
      return dt.toLocaleString();
    }
  }

  function toSastDatetimeLocal(iso) {
    const dt = iso ? new Date(iso) : new Date(Date.now() + 3600 * 1000);
    // Shift UTC -> SAST (+2h)
    const shifted = new Date(dt.getTime() + 2 * 3600 * 1000);
    return shifted.toISOString().slice(0, 16);
  }

  function sastLocalToUtcIso(localVal) {
    // localVal is YYYY-MM-DDTHH:MM interpreted as SAST (+02:00)
    if (!localVal) return null;
    const dt = new Date(`${localVal}:00+02:00`);
    return Number.isNaN(dt.getTime()) ? null : dt.toISOString();
  }

  function relTime(iso) {
    if (!iso) return "Not yet";
    const ts = new Date(iso).getTime();
    if (Number.isNaN(ts)) return "";
    const sec = Math.max(0, Math.floor((Date.now() - ts) / 1000));
    if (sec < 60) return "Just now";
    const m = Math.floor(sec / 60);
    if (m < 60) return `${m}m ago`;
    const h = Math.floor(m / 60);
    if (h < 24) return `${h}h ago`;
    return `${Math.floor(h / 24)}d ago`;
  }

  async function copyText(text, label = "Copied") {
    try {
      await navigator.clipboard.writeText(text);
      toast(`${label} copied to clipboard`);
    } catch {
      const ta = document.createElement("textarea");
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
      toast(`${label} copied to clipboard`);
    }
  }

  // ---------- Account Identity (1-to-1 iOS Parity) ----------
  function getConnectedAccounts(platform) {
    const as = state.appState;
    const list = (as?.accounts_list?.[platform] || []).filter((a) => Boolean(a && a.id && a.connected));
    if (list.length > 0) return list;
    const single = as?.accounts?.[platform];
    if (single?.connected) return [{ ...single, id: single.id || single.channel_id || platform, active: true }];
    return [];
  }

  function formatAccountLabel(platform, acc) {
    if (!acc) return platform === "instagram" ? "Instagram" : "YouTube";
    if (platform === "instagram") {
      if (acc.username) return `@${String(acc.username).replace(/^@+/, "")}`;
      return acc.name || acc.id || "Instagram";
    }
    return acc.name || (acc.username ? `@${String(acc.username).replace(/^@+/, "")}` : acc.channel_id || acc.id || "YouTube");
  }

  function getAccountPalette(platform, accountId, accounts) {
    const id = String(accountId || "").trim();
    const offset = platform === "youtube" ? 1 : 0;
    if (accounts && accounts.length > 0 && id) {
      const idx = accounts.findIndex((a) => String(a.id || a.channel_id || "") === id);
      if (idx >= 0) return ACCOUNT_PALETTES[(idx + offset) % ACCOUNT_PALETTES.length];
    }
    if (!id) return ACCOUNT_PALETTES[offset];
    return ACCOUNT_PALETTES[(hashStr(`${platform}:${id}`) + offset) % ACCOUNT_PALETTES.length];
  }

  function palStyle(pal) {
    return `--acc-fg:${pal.fg};--acc-bg:${pal.bg};--acc-border:${pal.border};--acc-dark:${pal.dark}`;
  }

  function resolveClipAccount(clip, platform) {
    const accounts = getConnectedAccounts(platform);
    const activeAcc = state.appState?.accounts?.[platform];
    const res = clip.results?.[platform];
    const delPlat = clip.delivery?.[platform];
    const explicitId =
      (platform === "instagram" ? clip.delivery?.ig_account_id : clip.delivery?.yt_account_id) ||
      clip.target_accounts?.[platform] || "";
    const postedId = res?.account_id || delPlat?.account_id || "";
    const postedName = res?.account_name || delPlat?.account_name || "";
    const resState = String(res?.state || "").toLowerCase();
    const isPosted = ["published", "complete", "uploaded_unlisted", "uploaded_private"].includes(resState) || delPlat?.status === "posted";
    const targetId = String(
      (isPosted ? postedId : "") || explicitId || postedId || accounts.find((a) => a.active)?.id || activeAcc?.id || accounts[0]?.id || ""
    ).trim();
    if (!targetId && !postedName && accounts.length === 0) return null;
    const matched = accounts.find((a) => String(a.id || a.channel_id || "") === targetId);
    let label = "";
    if (matched) label = formatAccountLabel(platform, matched);
    else if (postedName) label = platform === "instagram" && !postedName.startsWith("@") ? `@${postedName}` : postedName;
    else if (activeAcc?.connected) label = formatAccountLabel(platform, activeAcc);
    else return null;
    return { id: targetId, label, palette: getAccountPalette(platform, targetId, accounts), isPosted, isExplicit: Boolean(explicitId) };
  }

  // ---------- Clip Status Helpers (Exact DeliverScreen.tsx rules) ----------
  function getIgStatus(c) {
    const rs = String(c.results?.instagram?.state || "").toLowerCase();
    if (rs === "published" || rs === "complete" || c.delivery?.instagram?.status === "posted") return "posted";
    if (rs === "submitting" || rs === "processing" || (c.state === "submitting" && (c.platforms || []).includes("instagram"))) return "posting";
    if (["blocked", "failed", "uncertain"].includes(rs) || (c.state === "blocked" && (c.platforms || []).includes("instagram"))) return "error";
    return "idle";
  }
  const isIgPosted = (c) => getIgStatus(c) === "posted";
  const isYtPosted = (c) => c.delivery?.youtube?.status === "posted" || ["published", "complete", "uploaded_unlisted"].includes(String(c.results?.youtube?.state || "").toLowerCase());
  const isTtPosted = (c) => c.delivery?.tiktok?.status === "posted";
  const isAllPosted = (c) => isIgPosted(c) && isYtPosted(c) && isTtPosted(c);
  // Signature Red-Glow Trigger: posted on Instagram, still missing YouTube OR TikTok!
  const needsCrossPost = (c) => isIgPosted(c) && (!isYtPosted(c) || !isTtPosted(c));
  // Electric-Blue Highlight: Scout v2 / Full-Story / Cold-Open clips (Exact iOS Library Parity!)
  const isScoutV2Clip = (c) => {
    const fn = String(c?.filename || "");
    if (/_V5_/i.test(fn)) return true;
    if (c?.cold_open && c.cold_open.enabled) return true;
    const mom = c?.studio_provenance?.moment;
    if (mom && (Number(mom.scout_version || 0) >= 2 || (mom.cold_open_result && mom.cold_open_result.enabled))) return true;
    return false;
  };
  const isDueNow = (c) => {
    const slot = c.delivery?.slot_at || c.scheduled_at;
    if (!slot || isAllPosted(c)) return false;
    const t = new Date(slot).getTime();
    return !Number.isNaN(t) && t <= Date.now();
  };

  function normalizeServerUrl(raw) {
    const s = String(raw || "").trim().replace(/\/+$/, "");
    if (!s) return "";
    const low = s.toLowerCase();
    if (RETIRED_CLOUD_HOSTS.some((h) => low.includes(h))) return DEFAULT_CLOUD_URL;
    return s;
  }

  function isRemoteBase() {
    if (!state.serverBase) return false;
    try {
      return new URL(state.serverBase).origin !== window.location.origin;
    } catch {
      return false;
    }
  }

  function resolveApiUrl(path) {
    if (/^https?:\/\//i.test(path)) return path;
    if (state.serverBase && isRemoteBase()) return `${state.serverBase}${path}`;
    return path;
  }

  // ---------- API Layer ----------
  function authHeaders(extra = {}) {
    const h = { ...extra };
    if (state.token) {
      h["Authorization"] = `Bearer ${state.token}`;
      h["X-Relay-Mobile-Token"] = state.token;
    }
    if (state.csrf) {
      h["X-CSRF-Token"] = state.csrf;
    }
    return h;
  }

  function mediaUrl(path) {
    const full = resolveApiUrl(path);
    if (!state.token) return full;
    const sep = full.includes("?") ? "&" : "?";
    return `${full}${sep}token=${encodeURIComponent(state.token)}`;
  }

  async function apiFetch(path, opts = {}) {
    const method = opts.method || "GET";
    const isJson = opts.body !== undefined && !(opts.body instanceof FormData) && !(opts.body instanceof Blob) && typeof opts.body !== "string";
    const headers = authHeaders({
      ...(isJson ? { "Content-Type": "application/json" } : {}),
      ...(opts.headers || {}),
    });
    const res = await fetch(resolveApiUrl(path), {
      method,
      headers,
      body: isJson ? JSON.stringify(opts.body) : opts.body,
    });
    const txt = await res.text();
    let data = {};
    try { data = txt ? JSON.parse(txt) : {}; } catch { data = { raw: txt }; }
    if (!res.ok) {
      const err = new Error(data.error || `HTTP ${res.status}`);
      err.status = res.status;
      throw err;
    }
    return data;
  }

  // ---------- Auth Gate & Boot ----------
  function showAuthGate(errMsg = "") {
    $("auth-gate").hidden = false;
    window.CutVeloOnboarding?.populateWall?.($("auth-gate-wall"));
    const srvIn = $("auth-server-input");
    if (srvIn && !srvIn.value) srvIn.value = state.serverBase || DEFAULT_CLOUD_URL;
    if (errMsg) {
      $("auth-error").textContent = errMsg;
      $("auth-error").hidden = false;
    } else {
      $("auth-error").hidden = true;
    }
  }

  function hideAuthGate() {
    $("auth-gate").hidden = true;
    window.CutVeloOnboarding?.pauseWall?.($("auth-gate-wall"));
  }

  window.addEventListener("cutvelo:session-changed", () => {
    hideAuthGate();
    refreshState(true);
  });

  async function refreshState(silent = false) {
    try {
      const st = await apiFetch("/api/state");
      state.appState = st;
      if (st.csrf) state.csrf = st.csrf;
      hideAuthGate();
      $("conn-dot").classList.remove("offline");
      const usingCloud = !state.isLocal || isRemoteBase();
      $("conn-label").textContent = usingCloud ? "Cloud Server · Synced" : "Local PC · 4K 60fps HDR";
      $("set-signout").hidden = !usingCloud;
      if ($("set-use-local-pc")) {
        $("set-use-local-pc").hidden = !state.isLocal || !isRemoteBase();
      }
      if ($("set-update-desktop-btn")) {
        $("set-update-desktop-btn").hidden = !state.isLocal || isRemoteBase();
      }
      syncPinnedFromServer();
      renderTopbar();
      renderBadges();
      renderActiveTab();
      return st;
    } catch (err) {
      $("conn-dot").classList.add("offline");
      $("conn-label").textContent = "Disconnected";
      const needsToken = !state.isLocal || isRemoteBase();
      if (err.status === 403 && needsToken) {
        showAuthGate(state.token ? "Token was rejected (403). Paste your CutVelo Cloud token." : "");
      } else if (!silent) {
        toast(err.message || "Could not reach CutVelo server", true);
      }
      return null;
    }
  }

  function syncPinnedFromServer() {
    const s = state.appState?.settings || {};
    if (s.active_campaign_id && s.active_campaign_title) {
      state.pinnedCampaign = { id: s.active_campaign_id, title: s.active_campaign_title };
      try { localStorage.setItem(PINNED_KEY, JSON.stringify(state.pinnedCampaign)); } catch {}
    } else if (!state.pinnedCampaign) {
      try {
        const saved = localStorage.getItem(PINNED_KEY);
        if (saved) state.pinnedCampaign = JSON.parse(saved);
      } catch {}
    }
    if (state.pinnedCampaign?.title) {
      $("sidebar-pinned").hidden = false;
      $("sidebar-pinned-title").textContent = state.pinnedCampaign.title;
    } else {
      $("sidebar-pinned").hidden = true;
    }
  }

  // ---------- Top Bar & Sidebar Badges ----------
  function renderTopbar() {
    const meta = TAB_META[state.tab] || TAB_META.library;
    $("topbar-title").textContent = meta.title;
    $("topbar-sub").textContent = meta.sub;

    const igs = getConnectedAccounts("instagram");
    const yts = getConnectedAccounts("youtube");
    const activeIg = igs.find((a) => a.active) || igs[0] || null;
    const activeYt = yts.find((a) => a.active) || yts[0] || null;
    const total = igs.length + yts.length;
    const pill = $("topbar-channel-pill");
    if (activeIg || activeYt) {
      const plat = activeIg ? "instagram" : "youtube";
      const acc = activeIg || activeYt;
      const pal = getAccountPalette(plat, acc.id || acc.channel_id, plat === "instagram" ? igs : yts);
      pill.setAttribute("style", palStyle(pal));
      $("topbar-channel-label").textContent = formatAccountLabel(plat, acc);
      if (total > 1) {
        $("topbar-channel-count").textContent = String(total);
        $("topbar-channel-count").hidden = false;
      } else {
        $("topbar-channel-count").hidden = true;
      }
      pill.hidden = false;
    } else {
      pill.hidden = true;
    }

    const unread = state.alertsState?.unread_count || 0;
    const bellDot = $("topbar-bell-dot");
    if (unread > 0) {
      bellDot.textContent = unread > 99 ? "99+" : String(unread);
      bellDot.hidden = false;
    } else {
      bellDot.hidden = true;
    }
  }

  function renderBadges() {
    const clips = state.appState?.clips || [];
    $("badge-library").textContent = String(clips.length);

    const crossCount = clips.filter(needsCrossPost).length;
    const dueCount = clips.filter((c) => isDueNow(c) || needsCrossPost(c)).length;
    const delBadge = $("badge-deliver");
    if (crossCount > 0) {
      delBadge.textContent = `${crossCount} !`;
      delBadge.className = "nav-badge danger";
      delBadge.hidden = false;
    } else if (dueCount > 0) {
      delBadge.textContent = String(dueCount);
      delBadge.className = "nav-badge accent";
      delBadge.hidden = false;
    } else {
      delBadge.hidden = true;
    }

    const sources = state.studioState?.sources || [];
    const stBadge = $("badge-studio");
    if (sources.length > 0) {
      stBadge.textContent = String(sources.length);
      stBadge.hidden = false;
    } else {
      stBadge.hidden = true;
    }

    const unread = state.alertsState?.unread_count || 0;
    const cBadge = $("badge-campaigns");
    if (unread > 0) {
      cBadge.textContent = String(unread);
      cBadge.hidden = false;
    } else {
      cBadge.hidden = true;
    }
  }

  function switchTab(nextTab) {
    if (!TAB_META[nextTab]) return;
    state.tab = nextTab;
    document.querySelectorAll(".nav-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === nextTab);
    });
    document.querySelectorAll(".tab-panel").forEach((p) => {
      p.classList.toggle("active", p.id === `panel-${nextTab}`);
    });
    renderTopbar();
    renderActiveTab();
    if (nextTab === "campaigns") {
      setTimeout(() => window.CutVeloMaybeShowCampaignDisclaimer?.(), 140);
    }
  }

  function renderActiveTab() {
    if (!state.appState) return;
    if (state.tab === "library") renderLibrary();
    else if (state.tab === "deliver") renderDeliver();
    else if (state.tab === "studio") loadAndRenderStudio();
    else if (state.tab === "campaigns") loadAndRenderCampaigns();
    else if (state.tab === "analytics") loadAndRenderAnalytics();
    else if (state.tab === "settings") renderSettings();
  }

  // ---------- Account Filter Chips Helper ----------
  function renderAccountFilterBar(containerEl, activeKey, onSelect) {
    const igs = getConnectedAccounts("instagram");
    const yts = getConnectedAccounts("youtube");
    const choices = [
      ...igs.map((a) => ({ key: `instagram:${a.id}`, plat: "instagram", label: `◎ ${formatAccountLabel("instagram", a)}`, pal: getAccountPalette("instagram", a.id, igs) })),
      ...yts.map((a) => ({ key: `youtube:${a.id || a.channel_id}`, plat: "youtube", label: `▶ ${formatAccountLabel("youtube", a)}`, pal: getAccountPalette("youtube", a.id || a.channel_id, yts) })),
    ];
    if (choices.length <= 1) {
      containerEl.hidden = true;
      return;
    }
    containerEl.hidden = false;
    containerEl.innerHTML = [
      `<button type="button" class="account-chip ${activeKey === "all" ? "active" : ""}" data-acc-key="all">All Channels</button>`,
      ...choices.map(
        (ch) => `<button type="button" class="account-chip ${activeKey === ch.key ? "active" : ""}" style="${palStyle(ch.pal)}" data-acc-key="${esc(ch.key)}"><span class="channel-dot" style="background:${ch.pal.fg}"></span>${esc(ch.label)}</button>`
      ),
    ].join("");
    containerEl.querySelectorAll("[data-acc-key]").forEach((btn) => {
      btn.addEventListener("click", () => onSelect(btn.dataset.accKey));
    });
  }

  function clipMatchesAccount(clip, filterKey) {
    if (!filterKey || filterKey === "all") return true;
    const idx = filterKey.indexOf(":");
    if (idx < 0) return true;
    const plat = filterKey.slice(0, idx);
    const id = filterKey.slice(idx + 1);
    const resolved = resolveClipAccount(clip, plat);
    return Boolean(resolved && resolved.id === id);
  }

  // ==================== TAB 1: LIBRARY ====================
  function renderLibrary() {
    const clips = state.appState?.clips || [];
    const counts = {
      all: clips.length,
      ready: clips.filter((c) => c.state === "ready" || c.state === "manual_ready").length,
      scheduled: clips.filter((c) => c.state === "scheduled" || Boolean(c.delivery?.slot_at && !isAllPosted(c))).length,
      published: clips.filter((c) => c.state === "published" || isAllPosted(c) || isIgPosted(c)).length,
      attention: clips.filter((c) => ["blocked", "failed", "uncertain"].includes(c.state) || needsCrossPost(c)).length,
    };

    $("kpi-total").textContent = String(counts.all);
    $("kpi-ready").textContent = String(counts.ready);
    $("kpi-published").textContent = String(counts.published);
    $("kpi-attention").textContent = String(counts.attention);
    const crossCnt = clips.filter(needsCrossPost).length;
    $("kpi-auto-sub").textContent = crossCnt > 0 ? `${crossCnt} posted on IG · need TT/YT` : (state.appState?.settings?.armed ? "Hands-Free Armed · Live" : "Ready for scheduling");

    Object.entries(counts).forEach(([k, v]) => {
      const el = document.querySelector(`[data-lib-cnt="${k}"]`);
      if (el) el.textContent = String(v);
    });
    document.querySelectorAll("[data-lib-filter]").forEach((b) => {
      b.classList.toggle("active", b.dataset.libFilter === state.libFilter);
    });

    $("lib-schedule-all").hidden = counts.ready === 0;
    $("lib-clear-finished").hidden = counts.published === 0;
    $("lib-clear-all").hidden = counts.all === 0;

    renderAccountFilterBar($("lib-account-bar"), state.libAccountFilter, (key) => {
      state.libAccountFilter = key;
      renderLibrary();
    });

    const q = state.libSearch.trim().toLowerCase();
    const filtered = clips.filter((c) => {
      if (!clipMatchesAccount(c, state.libAccountFilter)) return false;
      if (state.libFilter === "ready" && c.state !== "ready" && c.state !== "manual_ready") return false;
      if (state.libFilter === "scheduled" && c.state !== "scheduled" && !(c.delivery?.slot_at && !isAllPosted(c))) return false;
      if (state.libFilter === "published" && c.state !== "published" && !isAllPosted(c) && !isIgPosted(c)) return false;
      if (state.libFilter === "attention" && !["blocked", "failed", "uncertain"].includes(c.state) && !needsCrossPost(c)) return false;
      if (q) {
        const hay = `${c.filename || ""} ${c.metadata?.youtube_title || ""} ${c.metadata?.instagram_title || ""} ${c.metadata?.tiktok_title || ""} ${c.studio_provenance?.campaign?.title || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    const grid = $("lib-grid");
    $("lib-empty").hidden = filtered.length > 0;
    if (!filtered.length) {
      setHtmlIfChanged(grid, "");
      return;
    }

    setHtmlIfChanged(grid, filtered.map((c) => {
      const title = c.metadata?.youtube_title || c.metadata?.title || c.filename || "Clip";
      const dur = fmtDur(c.info?.duration);
      const coverSrc = mediaUrl(`/api/clips/${c.id}/cover?v=${c.cover_version || 0}&thumb=1`);
      const cross = needsCrossPost(c);
      const isBlue = !cross && isScoutV2Clip(c);
      const missingPlats = [!isTtPosted(c) ? "TikTok" : null, !isYtPosted(c) ? "YouTube" : null].filter(Boolean).join(" & ");
      const stClass = c.state === "published" || isAllPosted(c) ? "published" : c.state === "scheduled" ? "scheduled" : ["blocked", "failed", "uncertain"].includes(c.state) ? "danger" : "ready";
      const igAcc = resolveClipAccount(c, "instagram");
      const ytAcc = resolveClipAccount(c, "youtube");
      const rating = Math.round(c.star_rating ?? c.ai_star_rating ?? 0);
      const stars = [1, 2, 3, 4, 5].map((n) => `<button type="button" class="star-btn ${n <= rating ? "filled" : ""}" data-rate-clip="${esc(c.id)}" data-rate-val="${n}" title="Rate ${n} stars">★</button>`).join("");
      const slot = c.delivery?.slot_at || c.scheduled_at;
      const campTitle = c.studio_provenance?.campaign?.title || "";

      return `
        <article class="clip-card ${cross ? "needs-crosspost" : (isBlue ? "scout-v2-highlight" : "")}">
          ${cross ? `<div class="crosspost-banner"><span>● IG Posted — Post to ${esc(missingPlats)}</span><button type="button" class="btn btn-danger btn-xs" data-go-deliver="${esc(c.id)}">Deliver ↗</button></div>` : ""}
          <div class="clip-thumb-wrap" data-preview-clip="${esc(c.id)}">
            <img src="${esc(coverSrc)}" alt="${esc(title)}" loading="lazy">
            <div class="clip-thumb-overlay"></div>
            <div class="clip-thumb-top">
              <div style="display:flex;gap:5px;flex-wrap:wrap">
                <span class="tag-pill ${stClass}">${esc(c.state || "ready")}</span>
                ${isBlue ? `<span class="tag-pill scout-v2">SCOUT v2</span>` : ""}
              </div>
              <span class="dur-badge">${esc(dur)}</span>
            </div>
            <div class="play-fab">▶</div>
            <div class="clip-thumb-bottom">
              <div class="star-row">${stars}</div>
              ${slot ? `<span class="tag-pill scheduled" style="font-size:10px">⏰ ${esc(fmtSlotSast(slot).replace(" SAST", ""))}</span>` : ""}
            </div>
          </div>
          <div class="clip-body">
            <h3 class="clip-title" title="${esc(title)}">${esc(title)}</h3>
            <div class="clip-meta-row">
              ${clipCatPillHtml(c)}
              ${igAcc ? `<span class="tag-pill acc-badge" style="${palStyle(igAcc.palette)}">◎ ${esc(igAcc.label)}${isIgPosted(c) ? " ✓" : ""}</span>` : ""}
              ${ytAcc ? `<span class="tag-pill acc-badge" style="${palStyle(ytAcc.palette)}">▶ ${esc(ytAcc.label)}${isYtPosted(c) ? " ✓" : ""}</span>` : ""}
              ${isTtPosted(c) ? `<span class="tag-pill live">♪ TikTok ✓</span>` : ""}
              ${campTitle ? `<span class="tag-pill vyro" title="${esc(campTitle)}">${esc(campTitle.slice(0, 24))}</span>` : ""}
              ${c.background_music ? `<span class="tag-pill">♪ Mixed Audio</span>` : ""}
              ${c.mini_edit?.enabled ? `<span class="tag-pill ready">⚡ Mini-Edit</span>` : ""}
            </div>
            ${c.error ? `<p class="error-text" style="margin:0">${esc(c.error)}</p>` : ""}
            <div class="clip-actions">
              <button type="button" class="btn btn-secondary btn-xs" data-edit-clip="${esc(c.id)}">Edit</button>
              <button type="button" class="btn btn-secondary btn-xs" data-miniedit-clip="${esc(c.id)}">${c.mini_edit?.enabled && typeof c.mini_edit.drop_time === "number" ? `⚡ Mini-Edit ${Number(c.mini_edit.drop_time).toFixed(1)}s` : "⚡ Mini-Edit"}</button>
              <button type="button" class="btn btn-secondary btn-xs" data-audio-clip="${esc(c.id)}">♪ Audio</button>
              <button type="button" class="btn btn-secondary btn-xs" data-sched-clip="${esc(c.id)}">Schedule</button>
              <button type="button" class="btn btn-primary btn-xs" data-post-ig="${esc(c.id)}">Post IG</button>
              <a class="btn btn-ghost btn-xs" href="${esc(mediaUrl(`/api/clips/${c.id}/video`))}" download="${esc(c.filename || "clip.mp4")}">⬇ MP4</a>
              <button type="button" class="btn btn-danger btn-xs" data-del-clip="${esc(c.id)}" style="margin-left:auto" title="Remove clip">✕</button>
            </div>
          </div>
        </article>`;
    }).join(""));
  }

  // ==================== TAB 2: DELIVER (1-to-1 iOS Parity) ====================
  function renderDeliver() {
    const clips = state.appState?.clips || [];
    const settings = state.appState?.settings || {};
    const igs = getConnectedAccounts("instagram");
    const igConnected = igs.length > 0;
    const isArmed = Boolean(settings.armed);
    const hasAutoIgQueued = clips.some((c) => Boolean(c.delivery?.slot_at && c.delivery?.auto_ig) && getIgStatus(c) === "idle");
    const hfLive = igConnected && isArmed;
    const hfActive = hfLive && (hasAutoIgQueued || clips.some((c) => c.state === "scheduled"));

    const hfBtn = $("deliver-handsfree-btn");
    hfBtn.classList.toggle("on", hfLive);
    $("deliver-hf-dot").classList.toggle("offline", !hfLive);
    $("deliver-hf-label").textContent = hfActive ? "Hands-Free IG: ON" : (hfLive ? "Hands-Free IG: Armed" : "Hands-Free IG: OFF");

    const presetId = settings.schedule_preset || "us_eu";
    const slots = settings.schedule_slots || SCHEDULE_PRESETS.us_eu.slots;
    $("deliver-slots-summary").textContent = `${SCHEDULE_PRESETS[presetId]?.id === "us_eu" ? "1st World US+EU" : (SCHEDULE_PRESETS[presetId]?.label.split("—")[0] || presetId)} · ${slots.join(" · ")} SAST`;

    const crossClips = clips.filter((c) => clipMatchesAccount(c, state.deliverAccountFilter) && needsCrossPost(c));
    const crossPill = $("deliver-crosspost-summary");
    if (crossClips.length > 0) {
      crossPill.textContent = `● ${crossClips.length} posted on IG — need TikTok / YouTube`;
      crossPill.hidden = false;
    } else {
      crossPill.hidden = true;
    }

    // Populate preset select
    const pSel = $("deliver-preset-select");
    if (!pSel.options.length) {
      Object.values(SCHEDULE_PRESETS).forEach((p) => {
        const opt = document.createElement("option");
        opt.value = p.id;
        opt.textContent = p.label;
        pSel.appendChild(opt);
      });
    }
    pSel.value = SCHEDULE_PRESETS[presetId] ? presetId : "us_eu";
    $("deliver-preset-note").textContent = SCHEDULE_PRESETS[pSel.value]?.note || "";
    if (document.activeElement !== $("deliver-slots-input")) {
      $("deliver-slots-input").value = slots.join(", ");
    }

    renderAccountFilterBar($("deliver-account-bar"), state.deliverAccountFilter, (key) => {
      state.deliverAccountFilter = key;
      renderDeliver();
    });

    const accFiltered = clips.filter((c) => clipMatchesAccount(c, state.deliverAccountFilter));
    const upNextList = accFiltered.filter((c) => !isAllPosted(c));
    const dueList = accFiltered.filter((c) => isDueNow(c) || needsCrossPost(c));
    const postedList = accFiltered.filter((c) => isAllPosted(c) || isIgPosted(c) || isYtPosted(c) || isTtPosted(c));

    document.querySelector('[data-del-cnt="up_next"]').textContent = String(upNextList.length);
    document.querySelector('[data-del-cnt="due"]').textContent = String(dueList.length);
    document.querySelector('[data-del-cnt="posted"]').textContent = String(postedList.length);
    document.querySelectorAll("[data-deliver-filter]").forEach((b) => {
      b.classList.toggle("active", b.dataset.deliverFilter === state.deliverFilter);
    });

    const sourceList = state.deliverFilter === "due" ? dueList : state.deliverFilter === "posted" ? postedList : upNextList;
    const sorted = [...sourceList].sort((a, b) => {
      if (state.deliverFilter !== "posted") {
        const ac = needsCrossPost(a) ? 0 : 1;
        const bc = needsCrossPost(b) ? 0 : 1;
        if (ac !== bc) return ac - bc;
        const sa = a.delivery?.slot_at ? new Date(a.delivery.slot_at).getTime() : Number.MAX_SAFE_INTEGER;
        const sb = b.delivery?.slot_at ? new Date(b.delivery.slot_at).getTime() : Number.MAX_SAFE_INTEGER;
        if (sa !== sb) return sa - sb;
      }
      return (b.star_rating || b.ai_star_rating || 0) - (a.star_rating || a.ai_star_rating || 0);
    });

    const listEl = $("deliver-list");
    $("deliver-empty").hidden = sorted.length > 0;
    if (!sorted.length) {
      setHtmlIfChanged(listEl, "");
      return;
    }

    setHtmlIfChanged(listEl, sorted.map((c) => {
      const title = c.metadata?.youtube_title || c.metadata?.title || c.filename || "Clip";
      const coverSrc = mediaUrl(`/api/clips/${c.id}/cover?v=${c.cover_version || 0}&thumb=1`);
      const igSt = getIgStatus(c);
      const ytDone = isYtPosted(c);
      const ttDone = isTtPosted(c);
      const cross = needsCrossPost(c);
      const missingPlats = [!ttDone ? "TikTok" : null, !ytDone ? "YouTube" : null].filter(Boolean).join(" & ");
      const slot = c.delivery?.slot_at || c.scheduled_at;
      const igAcc = resolveClipAccount(c, "instagram");
      const ytAcc = resolveClipAccount(c, "youtube");
      const autoArmed = Boolean(slot && c.delivery?.auto_ig && igSt === "idle");

      return `
        <article class="deliver-card ${cross ? "needs-crosspost" : ""}">
          ${cross ? `<div class="crosspost-banner"><span>● Posted on IG — Still Needs ${esc(missingPlats)}</span><span>Action Needed</span></div>` : ""}
          <div class="deliver-card-main">
            <div class="deliver-thumb" data-preview-clip="${esc(c.id)}">
              <img src="${esc(coverSrc)}" alt="${esc(title)}" loading="lazy">
              <div style="position:absolute;bottom:6px;left:6px;right:6px;display:flex;justify-content:space-between;align-items:center">
                <span class="dur-badge">${esc(fmtDur(c.info?.duration))}</span>
              </div>
            </div>
            <div class="deliver-info">
              <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px">
                <h3 class="clip-title">${esc(title)}</h3>
                <button type="button" class="btn btn-ghost btn-xs" data-sched-clip="${esc(c.id)}" title="Edit slot">${slot ? `⏰ ${esc(fmtSlotSast(slot).replace(" SAST", ""))}` : "+ Slot"}</button>
              </div>
              <div class="clip-meta-row">
                ${clipCatPillHtml(c)}
                ${igAcc ? `<span class="tag-pill acc-badge" style="${palStyle(igAcc.palette)}">◎ ${esc(igAcc.label)}</span>` : ""}
                ${ytAcc ? `<span class="tag-pill acc-badge" style="${palStyle(ytAcc.palette)}">▶ ${esc(ytAcc.label)}</span>` : ""}
                ${autoArmed ? `<span class="tag-pill live">⚡ Auto-IG Armed</span>` : ""}
                <button type="button" class="btn btn-ghost btn-xs" data-miniedit-clip="${esc(c.id)}">⚡ Mini-Edit</button>
                <button type="button" class="btn btn-ghost btn-xs" data-audio-clip="${esc(c.id)}">♪ Audio</button>
              </div>

              <div class="deliver-plat-rows">
                <!-- Instagram Row -->
                <div class="deliver-plat-row">
                  <div class="deliver-plat-label">
                    <span>◎ Instagram Reels</span>
                    ${igSt === "posted" ? `<span class="tag-pill live">Posted ✓</span>` : igSt === "posting" ? `<span class="tag-pill warn">Posting…</span>` : igSt === "error" ? `<span class="tag-pill danger">Retry Needed</span>` : `<span class="tag-pill">Ready</span>`}
                  </div>
                  <div class="deliver-plat-btns">
                    <button type="button" class="btn btn-ghost btn-xs" data-copy-caption="${esc(c.id)}" data-plat="instagram">Copy</button>
                    ${igSt !== "posted" ? `<button type="button" class="btn btn-primary btn-xs" data-post-ig="${esc(c.id)}">${igSt === "error" ? "Retry IG" : "Post Now"}</button>` : ""}
                    ${igSt !== "posted" ? `<button type="button" class="btn btn-secondary btn-xs" data-mark-open="${esc(c.id)}" data-plat="instagram">Mark ✓</button>` : ""}
                  </div>
                </div>

                <!-- TikTok Row -->
                <div class="deliver-plat-row ${cross && !ttDone ? "missing-alert" : ""}">
                  <div class="deliver-plat-label">
                    <span>♪ TikTok</span>
                    ${ttDone ? `<span class="tag-pill live">Posted ✓</span>` : cross ? `<span class="tag-pill danger">Post Needed</span>` : `<span class="tag-pill">Manual</span>`}
                  </div>
                  <div class="deliver-plat-btns">
                    <button type="button" class="btn btn-ghost btn-xs" data-copy-caption="${esc(c.id)}" data-plat="tiktok">Copy</button>
                    <a class="btn btn-secondary btn-xs" href="${esc(mediaUrl(`/api/clips/${c.id}/video`))}" download="${esc(c.filename || "clip.mp4")}">⬇ MP4</a>
                    ${!ttDone ? `<button type="button" class="btn ${cross ? "btn-danger" : "btn-secondary"} btn-xs" data-mark-open="${esc(c.id)}" data-plat="tiktok">Mark Posted</button>` : ""}
                  </div>
                </div>

                <!-- YouTube Row -->
                <div class="deliver-plat-row ${cross && !ytDone ? "missing-alert" : ""}">
                  <div class="deliver-plat-label">
                    <span>▶ YouTube Shorts</span>
                    ${ytDone ? `<span class="tag-pill live">Posted ✓</span>` : cross ? `<span class="tag-pill danger">Post Needed</span>` : `<span class="tag-pill">Ready</span>`}
                  </div>
                  <div class="deliver-plat-btns">
                    <button type="button" class="btn btn-ghost btn-xs" data-copy-caption="${esc(c.id)}" data-plat="youtube">Copy</button>
                    ${!ytDone && getConnectedAccounts("youtube").length > 0 ? `<button type="button" class="btn btn-primary btn-xs" data-post-yt="${esc(c.id)}">Upload YT</button>` : ""}
                    ${!ytDone ? `<button type="button" class="btn ${cross ? "btn-danger" : "btn-secondary"} btn-xs" data-mark-open="${esc(c.id)}" data-plat="youtube">Mark Posted</button>` : ""}
                  </div>
                </div>
              </div>
            </div>
          </div>
        </article>`;
    }).join(""));
  }

  // ==================== TAB 3: STUDIO ====================
  async function loadAndRenderStudio(silent = false) {
    try {
      const st = await apiFetch("/api/studio");
      state.studioState = st;
      renderBadges();
      renderStudioUI();
      populateCampaignDropdowns();
      const anyBusy = (st.sources || []).some((s) =>
        ["importing", "downloading", "inspecting", "transcribing", "rendering", "cancelling", "analysing_music", "automatic"].includes(s.state) ||
        (s.exports || []).some((e) => e.state === "rendering" || e.state === "cancelling")
      );
      clearTimeout(state.studioPollTimer);
      if (anyBusy && state.tab === "studio") {
        state.studioPollTimer = setTimeout(() => loadAndRenderStudio(true), 2500);
      }
    } catch (err) {
      if (!silent) toast(err.message || "Could not load Studio", true);
    }
  }

  function renderStudioUI() {
    const sources = state.studioState?.sources || [];
    $("studio-source-count").textContent = String(sources.length);
    $("studio-sources-empty").hidden = sources.length > 0;
    $("studio-clear-sent-btn").hidden = !sources.some((s) => (s.exports || []).some((e) => e.sent_to_library));

    if (!state.selectedSourceId && sources.length > 0) {
      state.selectedSourceId = sources[0].id;
    } else if (state.selectedSourceId && !sources.some((s) => s.id === state.selectedSourceId)) {
      state.selectedSourceId = sources[0]?.id || null;
    }

    setHtmlIfChanged($("studio-sources-list"), sources.map((s) => {
      const active = s.id === state.selectedSourceId;
      const momentsCnt = (s.moments || []).length;
      const exportsCnt = (s.exports || []).length;
      return `
        <button type="button" class="source-item ${active ? "active" : ""}" data-select-source="${esc(s.id)}">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
            <strong style="font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(s.filename || "Source")}</strong>
            <span class="tag-pill ${s.state === "ready" ? "ready" : s.state === "error" ? "danger" : "warn"}">${esc(s.state || "ready")}</span>
          </div>
          <div class="muted" style="font-size:11.5px">
            ${s.info?.duration ? fmtDur(s.info.duration) : "…"} · ${momentsCnt} hooks · ${exportsCnt} renders
            ${s.progress_stage && s.state !== "ready" ? `<br>${esc(s.progress_stage)}` : ""}
          </div>
        </button>`;
    }).join(""));

    const src = sources.find((s) => s.id === state.selectedSourceId);
    $("studio-detail-empty").hidden = Boolean(src);
    $("studio-detail-body").hidden = !src;
    if (!src) return;

    const moments = src.moments || [];
    const exportsList = src.exports || [];
    const videoUrl = mediaUrl(`/api/studio/${src.id}/video`);
    const posterUrl = mediaUrl(`/api/studio/${src.id}/poster`);
    const hasPlayableVideo = Boolean((src.info && Number(src.info.duration) > 0) || (src.state && !["downloading", "importing", "queued"].includes(src.state)));
    const savedCapStyle = localStorage.getItem("cutvelo_studio_caption_style") || "highlight_reveal";
    const savedCapDensity = localStorage.getItem("cutvelo_studio_caption_density") || "keywords";
    const savedFraming = localStorage.getItem("cutvelo_studio_framing_mode") || "auto";
    const normFraming = savedFraming === "blended_full" ? "fit" : savedFraming;
    const savedAutoReframe = localStorage.getItem("cutvelo_studio_auto_reframe") !== "0";
    const savedTrimSilence = localStorage.getItem("cutvelo_studio_trim_silence") === "1";
    const savedPromptText = $("studio-prompt-input")?.value || localStorage.getItem("cutvelo_studio_prompt") || "";
    const savedPromptCount = Number($("studio-prompt-count")?.value || localStorage.getItem("cutvelo_studio_prompt_count") || 3);
    const savedPromptAutoRender = $("studio-prompt-autorender") ? $("studio-prompt-autorender").checked : (localStorage.getItem("cutvelo_studio_prompt_autorender") !== "0");
    const isBusySrc = ["downloading", "inspecting", "transcribing", "rendering", "cancelling", "analysing_music", "automatic"].includes(src.state);
    const lpr = src.last_prompt_run && src.last_prompt_run.prompt ? src.last_prompt_run : null;

    function _fmtEta(sec) {
      const s = Math.max(0, Math.round(sec));
      if (s < 60) return `${s}s`;
      const m = Math.floor(s / 60), rem = s % 60;
      return rem ? `${m}m ${rem}s` : `${m}m`;
    }
    function _describeStage(stage, st, pct, durSec) {
      const raw = String(stage || st || "").toLowerCase();
      const dur = Number(durSec) || 0;
      let key = "proc", label = "Processing…", est = 18;
      if (raw.includes("download")) { key = "download"; label = "Downloading…"; est = 25; }
      else if (raw.includes("inspect")) { key = "inspect"; label = "Preparing…"; est = 6; }
      else if (raw.includes("transcrib") || raw.includes("whisper")) { key = "transcribe"; label = "Transcribing…"; est = Math.max(10, Math.min(80, Math.round((dur || 180) * 0.07))); }
      else if (raw.includes("scout")) { key = "scout"; label = "Researching…"; est = 5; }
      else if (raw.includes("person finder")) { key = "person_scan"; label = "Scanning video for subject…"; est = 14; }
      else if (raw.includes("groq") || raw.includes("hunt") || raw.includes("scan")) { key = "groq"; label = "Finding clips…"; est = 14; }
      else if (raw.includes("gemini") || raw.includes("frame")) { key = "gemini"; label = "Building hooks…"; est = 20; }
      else {
        const m = String(stage || "").match(/clip\s+(\d+)\s+of\s+(\d+)/i);
        if (m) { key = `render-${m[1]}-${m[2]}`; label = `Rendering ${m[1]}/${m[2]}…`; est = 25; }
        else if (raw.includes("render")) { key = "render"; label = "Rendering…"; est = 25; }
        else if (raw.includes("library")) { key = "library"; label = "Saving to Library…"; est = 5; }
      }
      const fullKey = `${src.id}:${key}`;
      if (!window._cutveloStageClock || window._cutveloStageClock.key !== fullKey) {
        window._cutveloStageClock = { key: fullKey, startedAt: Date.now() };
      }
      const elapsed = Math.max(0, Math.floor((Date.now() - window._cutveloStageClock.startedAt) / 1000));
      const p = Number(pct) || 0;
      if (key === "download" && elapsed >= 4 && p >= 15 && p < 98) {
        est = Math.max(elapsed + 3, Math.min(240, Math.round((elapsed * 100) / p)));
      }
      const left = est - elapsed;
      const elapsedStr = elapsed > 0 ? `${_fmtEta(elapsed)} · ` : "";
      const etaStr = left > 3 ? `~${_fmtEta(left)} left` : "almost done";
      return `${label} · ${elapsedStr}${etaStr}`;
    }
    const busyStageLine = isBusySrc ? _describeStage(src.progress_stage, src.state, src.progress_pct, src.info?.duration) : "";

    const scoutRef = src.scout_references && src.scout_references.count > 0 ? src.scout_references : null;
    const scoutSummary = scoutRef ? (scoutRef.summary || scoutRef.playbook?.summary || "") : "";

    const detailEl = $("studio-detail-body");
    const detailHtml = `
      <div class="panel-card">
        <div class="panel-head">
          <div>
            <h3>${esc(src.filename || "Source Video")}</h3>
            <span class="muted" style="font-size:12px">
              ${src.info ? `${src.info.width}×${src.info.height} · ${fmtDur(src.info.duration)}` : "Inspecting…"}
              ${src.campaign?.title ? ` · Campaign: ${esc(src.campaign.title)}` : ""}
            </span>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap">
            <button type="button" class="btn btn-primary btn-sm" data-studio-autoprep="${esc(src.id)}">✨ Auto-Find &amp; Keep (AI + Scout)</button>
            <button type="button" class="btn btn-secondary btn-sm" data-studio-suggest-ai="${esc(src.id)}">🧠 Suggest AI</button>
            <button type="button" class="btn btn-secondary btn-sm" data-studio-transcribe="${esc(src.id)}">Transcribe</button>
            <button type="button" class="btn btn-secondary btn-sm" data-studio-transcript="${esc(src.id)}">📝 Transcript</button>
            <button type="button" class="btn btn-secondary btn-sm" data-studio-beatsync="${esc(src.id)}">♪ Beat-Sync</button>
            <button type="button" class="btn btn-secondary btn-sm" data-studio-suggest="${esc(src.id)}">Suggest Local</button>
            <button type="button" class="btn btn-danger btn-xs" data-studio-del-src="${esc(src.id)}">Delete Source</button>
          </div>
        </div>
        ${src.error ? `<p class="error-text">${esc(src.error)}</p>` : ""}
        ${isBusySrc ? `
          <div style="margin:8px 0 12px">
            <div style="display:flex;justify-content:space-between;font-size:12px;margin-bottom:4px">
              <strong style="color:var(--accent)">${esc(busyStageLine)}</strong>
              <span class="muted">${Math.round(src.progress_pct || 10)}%</span>
            </div>
            <div class="budget-bar"><div class="budget-bar-fill" style="width:${Math.max(8, Math.min(100, Math.round(src.progress_pct || 10)))}%"></div></div>
          </div>` : ""}
        <div id="studio-transcript-drawer" class="transcript-box" hidden></div>
        ${hasPlayableVideo
          ? `<div data-studio-video-slot="${esc(src.id)}"></div>`
          : `<div class="studio-video" style="display:flex;align-items:center;justify-content:center;min-height:180px;color:var(--muted);font-size:13px">Preparing video preview…</div>`}

        <div class="studio-render-bar">
          <div>
            <label class="field-label" for="studio-framing-mode">Framing Preset</label>
            <select id="studio-framing-mode" class="field-select">
              <option value="auto" ${normFraming === "auto" ? "selected" : ""}>Auto Smart (Bodies, Action &amp; Speakers)</option>
              <option value="vlog_action" ${normFraming === "vlog_action" ? "selected" : ""}>Vlog &amp; Action (Full Bodies, Faces &amp; Action)</option>
              <option value="podcast_hybrid" ${normFraming === "podcast_hybrid" ? "selected" : ""}>Podcast Hybrid (Active Speaker + Blended)</option>
              <option value="fit" ${normFraming === "fit" ? "selected" : ""}>Full + Blended BG (Entire 16:9 Frame)</option>
              <option value="crop" ${normFraming === "crop" ? "selected" : ""}>9:16 Active Crop</option>
            </select>
          </div>
          <div>
            <label class="field-label" for="studio-caption-style">Caption Style</label>
            <select id="studio-caption-style" class="field-select">
              ${[
                ["highlight_reveal", "Highlight Reveal"],
                ["clean_reveal", "Clean Reveal"],
                ["bold_pop", "Bold Pop"],
                ["doom_editorial", "Doom Editorial"],
                ["cinema_serif", "Cinema Serif"],
                ["mint_focus", "Mint Focus"],
                ["editorial_italic", "Editorial Italic"],
                ["comic_punch", "Comic Punch"],
                ["gothic_aura", "Gothic Aura"],
                ["cinema", "Cinema"],
                ["standard", "Standard"],
              ].map(([v, l]) => `<option value="${v}" ${savedCapStyle === v ? "selected" : ""}>${l}</option>`).join("")}
            </select>
          </div>
          <div>
            <label class="field-label" for="studio-caption-density">Caption Density</label>
            <select id="studio-caption-density" class="field-select">
              <option value="keywords" ${savedCapDensity === "keywords" ? "selected" : ""}>Keywords (Sparse)</option>
              <option value="full" ${savedCapDensity === "full" ? "selected" : ""}>Full Transcript</option>
            </select>
          </div>
          <div class="studio-render-checks">
            <label style="display:flex;align-items:center;gap:6px;font-size:12px;cursor:pointer">
              <input type="checkbox" id="studio-auto-reframe" ${savedAutoReframe ? "checked" : ""}>
              Body / Speaker Reframe
            </label>
            <label style="display:flex;align-items:center;gap:6px;font-size:12px;cursor:pointer">
              <input type="checkbox" id="studio-trim-silence" ${savedTrimSilence ? "checked" : ""}>
              Trim Silence
            </label>
          </div>
        </div>
      </div>

      <div class="panel-card" style="border-color:rgba(163,255,18,0.32)">
        <div class="panel-head" style="margin-bottom:8px">
          <h3>✨ Prompt to Clips</h3>
        </div>
        <textarea id="studio-prompt-input" class="field-input" rows="2" maxlength="500" placeholder="e.g. 'clip reactions from mrbeast' or 'best vlog action moments'" style="width:100%;margin-bottom:8px">${esc(savedPromptText)}</textarea>
        <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px">
          ${[
            ["Funny / Reaction", "Funniest reaction or laugh-out-loud story moment with a punchy cold-open hook"],
            ["Deep Story / Contrast", "Most emotional underdog or contrast story with a scroll-stopping payoff hook"],
            ["Hot Take / Debate", "Sharpest controversial take or heated back-and-forth exchange"],
            ["Peak Action / Climax", "Highest-intensity climax or clutch moment under 25 seconds with visual tease hook"],
            ["Vlog & Action", "Best vlog or IRL action moment keeping people's full bodies, faces, and what they're doing in frame with a punchy hook"],
            ["Beat-Drop Edit", "High-energy moment built for a raw hook into beat-drop mini-edit"],
          ].map(([lbl, pr]) => `<button type="button" class="btn btn-ghost btn-xs" data-prompt-preset="${esc(pr)}">${esc(lbl)}</button>`).join("")}
        </div>
        <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">
          <select id="studio-prompt-count" class="field-select" style="width:auto">
            ${[1, 2, 3, 4].map((n) => `<option value="${n}" ${savedPromptCount === n ? "selected" : ""}>${n} clip${n === 1 ? "" : "s"}</option>`).join("")}
          </select>
          <label style="display:flex;align-items:center;gap:6px;font-size:12px;cursor:pointer">
            <input type="checkbox" id="studio-prompt-autorender" ${savedPromptAutoRender ? "checked" : ""}>
            Auto-Render
          </label>
          <button type="button" class="btn btn-primary btn-sm" data-run-prompt-clips="${esc(src.id)}" ${isBusySrc || !src.info ? "disabled" : ""}>
            ${isBusySrc ? `⏳ ${esc(busyStageLine)}` : "⚡ Generate Clips"}
          </button>
        </div>
        ${!isBusySrc && lpr ? `
          <div class="muted" style="font-size:12px;margin-top:8px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">
            “${esc(lpr.prompt)}”${lpr.rendered_count !== undefined ? ` · ${lpr.rendered_count} clip${lpr.rendered_count === 1 ? "" : "s"}` : ""}${(lpr.sent_clip_ids || []).length ? ` · ${lpr.sent_clip_ids.length} in Library` : ""}
          </div>` : ""}
      </div>

      <div class="panel-card">
        <div class="panel-head">
          <h3>Moments (${moments.length})</h3>
          <button type="button" class="btn btn-secondary btn-xs" data-add-manual-cut="${esc(src.id)}" ${!src.info ? "disabled" : ""}>＋ Add Manual Cut</button>
        </div>
        ${!isBusySrc && scoutRef ? `
          <details style="margin-bottom:10px">
            <summary class="muted" style="font-size:12px;cursor:pointer">Scout · ${Number(scoutRef.count || 0)} refs (${esc(scoutRef.query || "")})</summary>
            <div style="margin-top:6px;display:grid;gap:3px">
              ${(scoutRef.items || []).slice(0, 4).map((ref) => `<div class="muted" style="font-size:11.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">• ${ref.views ? `[${esc(ref.views)}] ` : ""}${esc(ref.title || "")}</div>`).join("")}
            </div>
          </details>` : ""}
        ${moments.length === 0 ? `<p class="muted" style="font-size:13px">Type a prompt above or tap <strong>Auto-Find</strong> to generate clips.</p>` : moments.map((m) => {
          const hookOpts = Array.isArray(m.hook_options) ? m.hook_options : [];
          const activeAngle = m.selected_hook_angle || hookOpts[0]?.angle || "";
          const activeOpt = hookOpts.find((o) => o.angle === activeAngle) || hookOpts[0] || null;
          const displayOnScreen = m.on_screen_hook || activeOpt?.on_screen_hook || m.hook || "Moment";
          const displaySpoken = m.spoken_hook || activeOpt?.spoken_hook || "";
          const spliceRec = m.splice_recommendation || activeOpt?.splice_recommendation || null;
          const coObj = m.cold_open && typeof m.cold_open === "object" ? m.cold_open : null;
          const flashEnabled = Boolean(coObj?.enabled);
          const canFlash = spliceRec?.strategy === "flash_payoff_splice" && typeof spliceRec.clip_rel_start === "number" && typeof spliceRec.clip_rel_end === "number";
          const scoreVal = m.meaning_score || m.score;
          const trimSec = Number(m.opening_trimmed_sec || 0);
          return `
          <div class="moment-card ${m.feedback === "keep" ? "kept" : m.feedback === "reject" ? "rejected" : ""}">
            <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:10px;flex-wrap:wrap">
              <div style="flex:1;min-width:240px">
                <div class="muted" style="font-size:11.5px;display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin-bottom:4px">
                  <span>${fmtDur(m.start)} – ${fmtDur(m.end)} (${(Number(m.end) - Number(m.start)).toFixed(1)}s)</span>
                  ${m.idea_type ? `<span class="tag-pill ready">${esc(String(m.idea_type).replace(/_/g, " ").toUpperCase())}</span>` : ""}
                  ${trimSec >= 0.3 ? `<span class="tag-pill">-${trimSec.toFixed(1)}s LEAD-IN</span>` : ""}
                  ${scoreVal ? `<span class="tag-pill live">Score ${esc(String(scoreVal))}</span>` : ""}
                </div>
                <div style="font-weight:800;font-size:14.5px;letter-spacing:0.01em">${esc(displayOnScreen)}</div>
                ${hookOpts.length ? `
                  <div class="hook-angles-box">
                    <div class="hook-chip-row">
                      ${hookOpts.map((opt) => {
                        const sel = opt.angle === activeAngle;
                        const lbl = opt.angle === "contrast_underdog" ? "Contrast / Underdog" : opt.angle === "curiosity_gap" ? "Curiosity Gap" : "Contrarian / Identity";
                        return `<button type="button" class="hook-angle-chip ${sel ? "active" : ""}" data-hook-angle="${esc(m.id)}" data-angle="${esc(opt.angle)}">${esc(lbl)}</button>`;
                      }).join("")}
                    </div>
                    ${displaySpoken ? `<div class="spoken-hook-line">Spoken: “${esc(displaySpoken)}”</div>` : ""}
                    ${spliceRec?.note ? `
                      <div class="splice-row">
                        <span class="muted" style="font-size:11.5px">${esc(spliceRec.note)}</span>
                        ${canFlash ? `<button type="button" class="splice-toggle ${flashEnabled ? "on" : ""}" data-toggle-flash="${esc(m.id)}">${flashEnabled ? "⚡ Flash ON" : "Flash OFF"}</button>` : ""}
                      </div>` : ""}
                  </div>` : ""}
                ${m.story_arc ? `<div style="font-size:12px;color:var(--accent);margin-top:6px">${esc(m.story_arc)}</div>` : ""}
                ${m.reason ? `<div class="muted" style="font-size:11.5px;margin-top:4px">${esc(m.reason.slice(0, 180))}</div>` : ""}
              </div>
              <div style="display:flex;gap:6px;flex-wrap:wrap">
                <button type="button" class="btn btn-secondary btn-xs" data-preview-moment="${esc(m.id)}">▶ Preview</button>
                <button type="button" class="btn btn-primary btn-xs" data-render-moment="${esc(m.id)}">⚡ 1-Tap Render</button>
                <button type="button" class="btn btn-secondary btn-xs" data-customize-moment="${esc(m.id)}">⚙ Customize</button>
                <button type="button" class="btn btn-ghost btn-xs" data-edit-moment="${esc(m.id)}">✎ Edit Cut</button>
                <button type="button" class="btn btn-ghost btn-xs" data-reframe-moment="${esc(m.id)}">◎ Center</button>
                <button type="button" class="btn btn-danger btn-xs" data-delete-moment="${esc(m.id)}">✕ Delete</button>
              </div>
            </div>
          </div>`;
        }).join("")}
      </div>

      <div class="panel-card">
        <div class="panel-head"><h3>Rendered Vertical Exports (${exportsList.length})</h3></div>
        ${exportsList.length === 0 ? `<p class="muted" style="font-size:13px">Rendered clips will appear here ready to preview &amp; send straight to Library.</p>` : `
          <div class="export-grid">
            ${exportsList.map((ex) => {
              const ready = ex.state === "ready";
              const isErr = ex.state === "error" || ex.state === "failed" || ex.state === "interrupted" || ex.state === "cancelled";
              const prefVar = (ex.variants && ex.variants[0]) || "crop";
              const previewUrl = mediaUrl(`/api/studio/${src.id}/exports/${ex.id}/${prefVar}`);
              const fm = ex.moment?.framing_mode || "";
              const fmBadge = fm === "vlog_action" ? "VLOG & ACTION" : fm === "podcast_hybrid" ? "PODCAST HYBRID" : (fm === "fit" || fm === "blended_full" || ex.moment?.burned_text_detected) ? "BLENDED FULL" : "";
              return `
                <div class="moment-card" style="margin:0;display:flex;flex-direction:column;gap:8px">
                  <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap">
                    <span class="tag-pill ${ready ? "ready" : isErr ? "danger" : "warn"}">${esc(ex.state === "rendering" && ex.progress_stage ? ex.progress_stage : ex.state)}</span>
                    ${ex.prompt_generated ? `<span class="tag-pill ready">CO-DIRECTOR</span>` : ""}
                    ${fmBadge ? `<span class="tag-pill blended">${fmBadge}</span>` : ""}
                    <span class="muted" style="font-size:11px">${fmtDur((ex.moment?.end || 0) - (ex.moment?.start || 0))}</span>
                  </div>
                  <div style="font-weight:700;font-size:12.5px">${esc(ex.moment?.on_screen_hook || ex.moment?.hook || "Export")}</div>
                  ${ready ? `<div data-export-video-slot="${esc(ex.id)}" data-export-video-url="${esc(previewUrl)}"></div>` : ""}
                  ${ex.error ? `<p class="error-text" style="margin:0">${esc(ex.error)}</p>` : ""}
                  <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:auto">
                    ${ready ? `<button type="button" class="btn btn-primary btn-xs" data-send-export="${esc(ex.id)}">Send to Library ↗</button>` : ""}
                    ${ex.state === "rendering" ? `<button type="button" class="btn btn-secondary btn-xs" data-cancel-export="${esc(ex.id)}">✕ Cancel</button>` : ""}
                    ${isErr ? `<button type="button" class="btn btn-secondary btn-xs" data-retry-export="${esc(ex.id)}">Retry</button>` : ""}
                    <button type="button" class="btn btn-danger btn-xs" data-del-export="${esc(ex.id)}">Delete</button>
                  </div>
                </div>`;
            }).join("")}
          </div>`}
      </div>`;

    // Skip DOM rebuild completely when nothing changed (zero repaint / zero GPU flash)
    if (_htmlCache.get(detailEl) === detailHtml) return;

    // Rescue ONLY healthy, already-loaded <video> nodes (never rescue an errored or black/unloaded decoder!)
    const rawLiveSrcVideo = detailEl.querySelector(`video.studio-video[data-src-id="${CSS.escape(src.id)}"]`);
    const liveSrcVideo = (rawLiveSrcVideo && !rawLiveSrcVideo.error && rawLiveSrcVideo.readyState >= 1) ? rawLiveSrcVideo : null;
    if (liveSrcVideo) liveSrcVideo.remove();
    const liveExportVideos = new Map();
    detailEl.querySelectorAll("video[data-export-vid]").forEach((v) => {
      if (!v.error && v.readyState >= 1) {
        liveExportVideos.set(v.dataset.exportVid, v);
        v.remove();
      }
    });
    const prevDrawer = $("studio-transcript-drawer");
    const keepDrawer = prevDrawer && !prevDrawer.hidden && prevDrawer.dataset.sid === src.id ? prevDrawer.innerHTML : null;
    const prevPrompt = $("studio-prompt-input");
    const hadPromptFocus = prevPrompt && document.activeElement === prevPrompt;
    const promptSelStart = hadPromptFocus ? prevPrompt.selectionStart : null;
    const promptSelEnd = hadPromptFocus ? prevPrompt.selectionEnd : null;

    detailEl.innerHTML = detailHtml;
    _htmlCache.set(detailEl, detailHtml);

    // Re-attach live source <video> synchronously (or build fresh with poster + preload=auto so it never shows black)
    const srcSlot = detailEl.querySelector("[data-studio-video-slot]");
    if (srcSlot) {
      let vid = liveSrcVideo;
      if (!vid) {
        vid = document.createElement("video");
        vid.className = "studio-video";
        vid.controls = true;
        vid.playsInline = true;
        vid.preload = "auto";
        vid.poster = posterUrl;
        vid.dataset.srcId = src.id;
        vid.src = videoUrl;
        vid.addEventListener("loadeddata", () => {
          if (vid.paused && vid.currentTime < 0.05 && Number.isFinite(vid.duration) && vid.duration > 0.4) {
            try { vid.currentTime = Math.min(0.15, vid.duration * 0.05); } catch {}
          }
        }, { once: true });
      }
      srcSlot.replaceWith(vid);
    }

    // Re-attach live export <video> nodes synchronously (recreating if URL changed or previous load failed)
    detailEl.querySelectorAll("[data-export-video-slot]").forEach((slot) => {
      const exId = slot.dataset.exportVideoSlot;
      const exUrl = slot.dataset.exportVideoUrl;
      let vid = liveExportVideos.get(exId);
      if (!vid || vid.dataset.exportUrl !== exUrl) {
        vid = document.createElement("video");
        vid.controls = true;
        vid.playsInline = true;
        vid.preload = "auto";
        vid.dataset.exportVid = exId;
        vid.dataset.exportUrl = exUrl;
        vid.style.cssText = "width:100%;aspect-ratio:9/16;border-radius:8px;background:#040705";
        vid.src = exUrl;
        vid.addEventListener("loadeddata", () => {
          if (vid.paused && vid.currentTime < 0.05 && Number.isFinite(vid.duration) && vid.duration > 0.4) {
            try { vid.currentTime = Math.min(0.15, vid.duration * 0.05); } catch {}
          }
        }, { once: true });
      }
      slot.replaceWith(vid);
    });

    if (keepDrawer !== null) {
      const newDrawer = $("studio-transcript-drawer");
      if (newDrawer) {
        newDrawer.dataset.sid = src.id;
        newDrawer.innerHTML = keepDrawer;
        newDrawer.hidden = false;
      }
    }
    if (hadPromptFocus) {
      const newPrompt = $("studio-prompt-input");
      if (newPrompt) {
        newPrompt.focus({ preventScroll: true });
        if (promptSelStart !== null && promptSelEnd !== null) {
          try { newPrompt.setSelectionRange(promptSelStart, promptSelEnd); } catch {}
        }
      }
    }
  }

  // ==================== TAB 4: CAMPAIGNS + SCOUT ====================
  function isVyro(c) {
    return c?.source === "vyro" || String(c?.id || "").startsWith("vyro_");
  }

  function isVyroOpen(c) {
    if (!isVyro(c)) return true;
    if (c.vyro_locked) return false;
    const st = String(c.status || "").toLowerCase();
    if (["locked", "ended", "paused", "budget full"].includes(st)) return false;
    if (typeof c.budget_remaining === "number" && c.budget_remaining <= 0) return false;
    return true;
  }

  function getCampaignCategory(c) {
    const hay = `${c.title || ""} ${c.organizer || ""}`.toLowerCase();
    if (/(\bgta\s*6\b|\bfoltyn\b|\broblox\b|\bminecraft\b|\bfortnite\b|\boverwatch\b|\bvalorant\b|\bgaming\b|\besports\b|\bcall of duty\b)/.test(hay)) return "Gaming";
    if (/(\bpodcast\b|\binterview\b|talk show|\bshow\b)/.test(hay)) return "Podcasts";
    if (/(\bmusic\b|\balbum\b|\bsong\b|\brecords\b|\brapper\b|\bdj\b)/.test(hay)) return "Music";
    if (/(\bsports\b|\bnba\b|\bnfl\b|\bufc\b|\bfootball\b|\bsoccer\b|\bfitness\b)/.test(hay)) return "Sports";
    if (/(\bbusiness\b|\bfinance\b|\btrading\b|\bforex\b|\bcrypto\b|\bstartup\b|\bcoach\b)/.test(hay)) return "Business";
    if (/(\bvlog\b|\birl\b|\bkitchen\b|\bcook\b|\bfood\b|\btastebuds\b|\blifestyle\b|\btravel\b)/.test(hay)) return "Vlogs & IRL";
    return "Creators";
  }

  async function loadAndRenderCampaigns(forceRefresh = false) {
    if (!state.campaigns.length || forceRefresh) {
      $("camp-status-line").textContent = forceRefresh ? "Refreshing Content Rewards & Vyro live…" : "Loading campaigns…";
      try {
        const res = forceRefresh
          ? await apiFetch("/api/campaigns/refresh", { method: "POST", body: { source: "all" } })
          : await apiFetch("/api/campaigns");
        state.campaigns = res.data || [];
        state.campaignsCheckedAt = res.checked_at || "";
        populateCampaignDropdowns();
      } catch (err) {
        toast(err.message || "Could not load campaigns", true);
      }
    }
    if (!state.noisyLoaded) {
      loadAndRenderNoisy(false, true);
    }
    renderCampaignsUI();
  }

  function populateCampaignDropdowns() {
    const opts = `<option value="">No campaign</option>` +
      state.campaigns.slice(0, 60).map((c) => `<option value="${esc(c.id)}">${isVyro(c) ? "[Vyro] " : ""}${esc(c.title || c.id)}</option>`).join("");
    ["upload-campaign", "studio-campaign-select"].forEach((id) => {
      const sel = $(id);
      if (sel) {
        const cur = sel.value;
        sel.innerHTML = opts;
        if (cur) sel.value = cur;
      }
    });
  }

  function renderCampaignsUI() {
    document.querySelectorAll("[data-camp-mode]").forEach((b) => b.classList.toggle("active", b.dataset.campMode === state.campMode));
    $("camp-view-discover").hidden = state.campMode !== "discover";
    $("camp-view-noisy").hidden = state.campMode !== "noisy";
    $("camp-view-scout").hidden = state.campMode !== "scout";
    $("camp-view-pinned").hidden = state.campMode !== "pinned";

    if (state.campMode === "noisy") {
      if (!state.noisyLoaded) loadAndRenderNoisy(false);
      else renderNoisyUI();
      return;
    }
    if (state.campMode === "pinned") {
      renderPinnedView();
      return;
    }
    if (state.campMode === "scout") return;

    const all = (state.campaigns || []).filter((c) => {
      if (typeof c.budget_remaining === "number" && c.budget_remaining <= 0) return false;
      if (typeof c.budget_percent === "number" && c.budget_percent >= 100) return false;
      return true;
    });
    const vyroCount = all.filter(isVyro).length;
    const crCount = all.length - vyroCount;
    document.querySelector('[data-src-cnt="all"]').textContent = String(all.length);
    document.querySelector('[data-src-cnt="content_rewards"]').textContent = String(crCount);
    document.querySelector('[data-src-cnt="vyro"]').textContent = String(vyroCount);
    document.querySelectorAll("[data-camp-source]").forEach((b) => b.classList.toggle("active", b.dataset.campSource === state.campSource));

    $("camp-cat-pills").innerHTML = CAMPAIGN_CATEGORIES.map((cat) =>
      `<button type="button" class="pill-tab ${state.campCategory === cat ? "active" : ""}" data-camp-cat="${esc(cat)}">${esc(cat)}</button>`
    ).join("");

    const q = state.campSearch.trim().toLowerCase();
    let list = all.filter((c) => {
      if (state.campSource === "vyro" && !isVyro(c)) return false;
      if (state.campSource === "content_rewards" && isVyro(c)) return false;
      if (state.campStatus === "open" && !isVyroOpen(c)) return false;
      if (state.campStatus === "locked" && isVyroOpen(c)) return false;
      if (state.campCategory !== "All" && getCampaignCategory(c) !== state.campCategory) return false;
      if (q) {
        const hay = `${c.title || ""} ${c.organizer || ""} ${c.description || ""} ${(c.platforms || []).join(" ")}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    const rateNum = (c) => {
      if (typeof c.rate_value === "number") return c.rate_value;
      const m = String(c.rate || c.payout_rate || "").match(/([\d.]+)/);
      return m ? parseFloat(m[1]) : 0;
    };
    const remNum = (c) => (typeof c.budget_remaining === "number" ? c.budget_remaining : Number(c.remaining || 0) || 0);

    list = [...list].sort((a, b) => {
      if (state.campSort === "highest_rate") return rateNum(b) - rateNum(a);
      if (state.campSort === "most_budget") return remNum(b) - remNum(a);
      if (state.campSort === "newest") return String(b.start_date || b.created_at || "").localeCompare(String(a.start_date || a.created_at || ""));
      // open_first
      const ao = isVyroOpen(a) ? 0 : 1;
      const bo = isVyroOpen(b) ? 0 : 1;
      if (ao !== bo) return ao - bo;
      return rateNum(b) - rateNum(a);
    });

    $("camp-status-line").textContent = `${list.length} campaign(s) shown · Updated ${relTime(state.campaignsCheckedAt)}`;
    $("camp-empty").hidden = list.length > 0;
    $("camp-grid").innerHTML = list.map((c) => {
      const vy = isVyro(c);
      const open = isVyroOpen(c);
      const pinned = state.pinnedCampaign?.id === c.id;
      const pct = typeof c.budget_percent === "number" ? Math.max(0, Math.min(100, c.budget_percent)) : null;
      const avatar = c.thumbnail_url || c.image || c.thumbnail || c.logo || "";
      const rateStr = c.rate || c.pay_rate || (typeof c.rate_value === "number" ? `$${c.rate_value.toFixed(2)}/1K` : "See brief");
      const remStr = typeof c.budget_remaining === "number" ? `$${Math.round(c.budget_remaining).toLocaleString()} left` : (c.budget_display || c.budget || "");
      return `
        <article class="campaign-card ${vy ? "vyro-card" : ""}">
          <div class="campaign-hero" data-open-camp="${esc(c.id)}" style="cursor:pointer">
            ${avatar
              ? `<img class="campaign-hero-img" src="${esc(avatar)}" alt="${esc(c.title || "Campaign")}" loading="lazy">`
              : `<div class="campaign-hero-fallback">${vy ? "VYRO" : "CR"}</div>`}
            <div class="campaign-hero-scrim"></div>
            <div class="campaign-hero-top">
              <span class="tag-pill ${vy ? "vyro" : "ready"}">${vy ? "Vyro" : "Content Rewards"}</span>
              ${!open ? `<span class="tag-pill warn">Locked</span>` : `<span class="tag-pill live">Open</span>`}
              ${pinned ? `<span class="tag-pill ready">★ Pinned</span>` : ""}
            </div>
            <div class="campaign-hero-bottom">
              <span class="campaign-hero-rate">${esc(rateStr)}</span>
              ${remStr ? `<span class="campaign-hero-rem">${esc(remStr)}</span>` : ""}
            </div>
          </div>
          <div class="campaign-card-body">
            <div>
              <h3 class="campaign-card-title">${esc(c.title || "Campaign")}</h3>
              ${c.organizer ? `<div class="muted" style="font-size:12.5px;margin-top:3px">${esc(c.organizer)}</div>` : ""}
            </div>
            ${pct !== null ? `<div class="budget-bar"><div class="budget-bar-fill ${vy ? "vyro" : ""}" style="width:${pct}%"></div></div>` : ""}
            <div class="clip-meta-row">
              ${(c.platforms || []).map((p) => `<span class="tag-pill">${esc(p)}</span>`).join("")}
            </div>
            <div style="display:flex;gap:8px;margin-top:auto;padding-top:10px;border-top:1px solid var(--border)">
              <button type="button" class="btn btn-primary btn-xs" data-open-camp="${esc(c.id)}">Open Brief &amp; Rules</button>
              <button type="button" class="btn btn-secondary btn-xs" data-scout-camp="${esc(c.id)}" data-camp-title="${esc(c.title || "")}">Scout</button>
              <button type="button" class="btn btn-ghost btn-xs" data-pin-camp="${esc(c.id)}" data-camp-title="${esc(c.title || "")}">${pinned ? "Pinned ★" : "Pin"}</button>
            </div>
          </div>
        </article>`;
    }).join("");
  }

  function mergeCampaignFiles(savedFiles, crawledFiles) {
    const out = [];
    const seen = new Set();
    for (const f of [...(crawledFiles || []), ...(savedFiles || [])]) {
      const url = String(f?.url || "").trim();
      if (!url || seen.has(url)) continue;
      seen.add(url);
      out.push({
        url,
        kind: f.kind || "link",
        label: f.label || f.title || url,
        importable: f.importable !== false,
      });
    }
    return out;
  }

  async function renderPinnedView() {
    const box = $("pinned-detail-box");
    if (!state.pinnedCampaign?.id) {
      box.innerHTML = `<div class="empty-box"><h3>No Pinned Campaign</h3><p>Pin a campaign from Discover to keep its brief, footage links, and mandatory hashtags one click away.</p></div>`;
      return;
    }
    box.innerHTML = `<div class="panel-card"><p class="muted">Loading pinned campaign brief…</p></div>`;
    try {
      const cid = encodeURIComponent(state.pinnedCampaign.id);
      const [detail, filesRes] = await Promise.all([
        apiFetch(`/api/campaigns/${cid}`),
        apiFetch(`/api/campaigns/${cid}/files`).catch(() => ({ files: [] })),
      ]);
      box.innerHTML = `<div class="panel-card">${renderCampaignDetailHtml(detail, filesRes?.files || [])}</div>`;
    } catch (err) {
      box.innerHTML = `<div class="panel-card"><p class="error-text">${esc(err.message)}</p></div>`;
    }
  }

  function renderCampaignDetailHtml(detail, crawledFiles = []) {
    const d = detail.data || detail;
    const saved = detail.saved_instructions || {};
    const rulesText = saved.text || "";
    const files = mergeCampaignFiles(saved.files || [], crawledFiles);
    const mediaLinks = (d.instructions || []).flatMap((sec) => sec.lines || []);
    return `
      <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:12px;flex-wrap:wrap;margin-bottom:14px">
        <div>
          <span class="tag-pill ${isVyro(d) ? "vyro" : "ready"}">${isVyro(d) ? "Vyro Campaign" : "Content Rewards"}</span>
          <h3 style="margin:8px 0 4px;font-size:18px">${esc(d.title || "Campaign")}</h3>
          <div class="muted" style="font-size:13px">${esc(d.rate || "")} ${d.budget ? `· ${esc(d.budget)}` : ""}</div>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          ${detail.source_url ? `<a class="btn btn-primary btn-sm" href="${esc(detail.source_url)}" target="_blank" rel="noopener noreferrer">Open &amp; Join ↗</a>` : ""}
          <button type="button" class="btn btn-secondary btn-sm" data-pin-camp="${esc(d.id)}" data-camp-title="${esc(d.title || "")}">★ Pin Active</button>
          <button type="button" class="btn btn-secondary btn-sm" data-scout-camp="${esc(d.id)}" data-camp-title="${esc(d.title || "")}">Run Scout</button>
        </div>
      </div>
      <div class="panel-card" style="background:var(--surface-alt);border-color:rgba(110,231,183,0.3);margin-bottom:12px">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap">
          <label style="display:flex;align-items:center;gap:8px;font-size:12.5px;cursor:pointer">
            <input type="checkbox" data-toggle-auto-dl ${localStorage.getItem("cutvelo_auto_dl_campaign") === "1" ? "checked" : ""}>
            <span><strong>Auto-Grab Campaign Footage</strong> <span class="muted">(Frame.io / Drive / MP4)</span></span>
          </label>
          <div style="display:flex;gap:8px">
            <button type="button" class="btn btn-primary btn-xs" data-pull-camp-footage="${esc(d.id)}" data-camp-title="${esc(d.title || "")}">⬇ Grab Footage to Studio</button>
            <button type="button" class="btn btn-secondary btn-xs" data-go-studio>Open Studio</button>
          </div>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px">
          <input type="url" class="field-input" id="camp-brief-url-${esc(d.id)}" placeholder="Paste campaign Google Doc, Drive folder, Notion, or Frame.io link…" style="flex:1;min-width:220px">
          <button type="button" class="btn btn-primary btn-xs" data-grab-brief-url="${esc(d.id)}">Grab Files &amp; Rules</button>
          <label class="btn btn-secondary btn-xs" style="cursor:pointer;display:inline-flex;align-items:center">
            Upload PDF/TXT
            <input type="file" accept=".pdf,.txt,.md,text/plain,application/pdf" data-upload-camp-doc="${esc(d.id)}" hidden>
          </label>
        </div>
        <div id="camp-pull-status-${esc(d.id)}" class="muted" style="font-size:12px;margin-top:6px" hidden></div>
      </div>
      ${d.description ? `<p style="font-size:13px;color:var(--text-muted);white-space:pre-wrap">${esc(d.description)}</p>` : ""}
      ${mediaLinks.length ? `<div class="panel-card" style="background:var(--surface-alt)"><h3>Public Requirements</h3><ul style="margin:6px 0 0 18px;color:var(--text-muted);font-size:12.5px">${mediaLinks.map((l) => `<li>${esc(l)}</li>`).join("")}</ul></div>` : ""}
      ${files.length ? `<div class="panel-card" style="background:var(--surface-alt)"><h3>Campaign Assets &amp; Footage (${files.length})</h3><div style="display:flex;flex-direction:column;gap:8px;margin-top:8px">${files.map((f) => `<div style="display:flex;justify-content:space-between;align-items:center;gap:8px"><a href="${esc(f.url)}" target="_blank" rel="noopener noreferrer" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:70%">${esc(f.label || f.url)} ↗</a><button type="button" class="btn btn-primary btn-xs" data-import-footage="${esc(f.url)}" data-camp-id="${esc(d.id)}">Grab to Studio</button></div>`).join("")}</div></div>` : ""}
      <form data-save-camp-rules="${esc(d.id)}" style="margin-top:14px">
        <label class="field-label">Saved Campaign Rules &amp; Mandatory Hashtags / @Handles</label>
        <textarea class="field-textarea" name="rules_text" rows="5" placeholder="Paste full campaign rules, mandatory hashtags (#mrbeastpartner), @handles (@tastebuds), forbidden words…">${esc(rulesText)}</textarea>
        <div style="display:flex;justify-content:space-between;align-items:center;margin-top:10px;gap:10px;flex-wrap:wrap">
          <label style="display:flex;align-items:center;gap:7px;font-size:12.5px"><input type="checkbox" name="complete" ${saved.complete !== false ? "checked" : ""}> Mark full rules complete (enables Studio preflight)</label>
          <button type="submit" class="btn btn-primary btn-sm">Save Rules to CutVelo Cloud</button>
        </div>
      </form>`;
  }

  async function runScout(query, platform = "all", sort = "relevant") {
    $("scout-status").textContent = `Scouting live viral hooks for "${query}"…`;
    $("scout-grid").innerHTML = "";
    try {
      const qs = new URLSearchParams({ q: query, platform, sort, limit: "24", no_streamers: "1", refresh: "1" });
      const res = await apiFetch(`/api/scout?${qs.toString()}`);
      const items = res.items || [];
      $("scout-status").textContent = `${items.length} viral references found for "${query}" — skip overused hooks and model top pacing.`;
      $("scout-grid").innerHTML = items.map((it) => {
        const isEx = it.source === "campaign_example" || Boolean(it.is_campaign_example);
        return `
        <article class="scout-card">
          <div class="scout-thumb">
            ${it.thumbnail ? `<img src="${esc(it.thumbnail)}" alt="" loading="lazy">` : ""}
            <span class="tag-pill ${isEx ? "example" : ""}" style="position:absolute;top:8px;left:8px;background:${isEx ? "rgba(38,28,6,0.9)" : "rgba(9,15,11,0.85)"}">${isEx ? "EXAMPLE" : esc(it.source || "short")}</span>
            ${it.views ? `<span class="dur-badge" style="position:absolute;bottom:8px;right:8px">${esc(it.views)}</span>` : ""}
          </div>
          <div style="padding:11px;display:flex;flex-direction:column;gap:8px;flex:1">
            <div style="font-size:12.5px;font-weight:650;line-height:1.35">${esc(it.title || "")}</div>
            <div class="muted" style="font-size:11px">${esc(it.subtitle || it.channel || "")}</div>
            <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:auto">
              <a class="btn btn-secondary btn-xs" href="${esc(it.url || "#")}" target="_blank" rel="noopener noreferrer">Watch ↗</a>
              ${it.url ? `<button type="button" class="btn btn-primary btn-xs" data-scout-import="${esc(it.url)}">+ Studio</button>` : ""}
              <button type="button" class="btn btn-ghost btn-xs" data-copy-raw="${esc(it.title || "")}">Copy Title</button>
            </div>
          </div>
        </article>`;
      }).join("");
    } catch (err) {
      $("scout-status").textContent = err.message || "Scout failed";
    }
  }

  // ==================== NOISY MUSIC (noisy.la) ====================
  async function loadAndRenderNoisy(forceRefresh = false, silent = false) {
    if (!silent) {
      $("noisy-status-line").textContent = forceRefresh ? "Refreshing noisy.la live song campaigns…" : "Loading Noisy music campaigns…";
    }
    try {
      const res = forceRefresh
        ? await apiFetch("/api/noisy/refresh", { method: "POST", body: {} })
        : await apiFetch("/api/noisy");
      state.noisyLive = res.data || [];
      state.noisyEnded = res.ended || [];
      state.noisyCheckedAt = res.checked_at || "";
      state.noisyLoaded = true;
      $("noisy-mode-cnt").textContent = String(state.noisyLive.length);
      $("noisy-cnt-live").textContent = String(state.noisyLive.length);
      $("noisy-cnt-ended").textContent = String(state.noisyEnded.length);
      populateNoisyNicheOptions();
      if (state.campMode === "noisy") renderNoisyUI();
    } catch (err) {
      if (!silent) {
        $("noisy-status-line").textContent = err.message || "Could not load Noisy campaigns.";
        toast(err.message || "Could not load Noisy", true);
      }
    }
  }

  function populateNoisyNicheOptions() {
    const sel = $("noisy-niche-filter");
    if (!sel) return;
    const prev = sel.value || "all";
    const labels = new Set();
    [...state.noisyLive, ...state.noisyEnded].forEach((c) => {
      (c.content_type_labels || []).forEach((n) => labels.add(n));
    });
    const sorted = Array.from(labels).sort();
    sel.innerHTML = `<option value="all">All Niches</option>` +
      sorted.map((n) => `<option value="${esc(n)}">${esc(n)}</option>`).join("");
    sel.value = sorted.includes(prev) ? prev : "all";
  }

  function fmtNoisyMoney(val) {
    if (typeof val !== "number" || !Number.isFinite(val)) return "—";
    if (val >= 1000) return `$${Math.round(val).toLocaleString()}`;
    return Number.isInteger(val) ? `$${val}` : `$${val.toFixed(2)}`;
  }

  function renderNoisyUI() {
    document.querySelectorAll("[data-noisy-status]").forEach((b) =>
      b.classList.toggle("active", b.dataset.noisyStatus === state.noisyStatus)
    );
    $("noisy-mode-cnt").textContent = String(state.noisyLive.length);
    $("noisy-cnt-live").textContent = String(state.noisyLive.length);
    $("noisy-cnt-ended").textContent = String(state.noisyEnded.length);

    const baseList = state.noisyStatus === "ended" ? state.noisyEnded : state.noisyLive;
    const q = state.noisySearch.trim().toLowerCase();

    let list = baseList.filter((c) => {
      if (state.noisyVtype !== "all" && !(c.video_types || []).includes(state.noisyVtype)) return false;
      if (state.noisyNiche !== "all" && !(c.content_type_labels || []).includes(state.noisyNiche)) return false;
      if (q) {
        const hay = `${c.title || ""} ${c.artist || ""} ${c.genre || ""} ${c.guidelines || ""} ${(c.content_type_labels || []).join(" ")} ${(c.video_type_labels || []).join(" ")}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    list = [...list].sort((a, b) => {
      if (state.noisySort === "most_budget") return (b.budget_remaining || 0) - (a.budget_remaining || 0);
      if (state.noisySort === "clips_cpm") return (b.clips_cpm_usd || 0) - (a.clips_cpm_usd || 0);
      if (state.noisySort === "most_creators") return (b.creators_count || 0) - (a.creators_count || 0);
      return (b.best_cpm_usd || 0) - (a.best_cpm_usd || 0) || (b.budget_remaining || 0) - (a.budget_remaining || 0);
    });

    $("noisy-status-line").textContent = `${list.length} ${state.noisyStatus} Noisy song campaign(s) · Updated ${relTime(state.noisyCheckedAt)}`;
    $("noisy-empty").hidden = list.length > 0;
    $("noisy-grid").innerHTML = list.map((c) => {
      const remPct = typeof c.budget_percent === "number" ? Math.max(0, Math.min(100, 100 - c.budget_percent)) : null;
      const niches = (c.content_type_labels || []).slice(0, 5);
      const moreNiches = (c.content_type_labels || []).length > 5 ? ` +${c.content_type_labels.length - 5}` : "";
      const editCpmStr = c.edit_cpm_usd > 0
        ? `$${c.edit_cpm_usd.toFixed(2)}${c.edit_tier2_usd && c.edit_tier2_usd > c.edit_cpm_usd ? `–$${c.edit_tier2_usd.toFixed(2)}` : ""}`
        : "—";
      const clipsCpmStr = c.clips_cpm_usd > 0 ? `$${c.clips_cpm_usd.toFixed(2)}` : "—";
      return `
        <article class="noisy-card ${c.is_live ? "" : "ended"}">
          <div class="noisy-hero-media" data-noisy-detail="${esc(c.id)}" style="cursor:pointer">
            ${c.thumbnail_url
              ? `<img class="noisy-hero-img" src="${esc(c.thumbnail_url)}" alt="${esc(c.title || "Track")}" loading="lazy">`
              : `<div class="noisy-hero-fallback">♪</div>`}
            <div class="noisy-hero-scrim"></div>
            <div class="noisy-hero-top">
              <span class="badge badge-noisy">Noisy</span>
              ${c.genre ? `<span class="badge badge-muted">${esc(c.genre)}</span>` : ""}
              <span class="badge ${c.is_live ? "badge-live" : "badge-muted"}">${c.is_live ? "Live" : "Ended"}</span>
              ${c.verify_tiktok_sound ? `<span class="badge badge-warn">Exact TT Sound</span>` : ""}
            </div>
            <div class="noisy-hero-bottom">
              <div class="noisy-hero-title">${esc(c.title)}</div>
              <div class="noisy-hero-artist">${esc(c.artist || "Noisy Campaign")}</div>
            </div>
          </div>

          <div class="noisy-card-body">
            ${c.song_mp3_url ? `<audio class="noisy-audio" controls preload="none" src="${esc(c.song_mp3_url)}"></audio>` : ""}

            <div class="noisy-cpm-strip">
              <div class="noisy-cpm-box highlight">
                <div class="noisy-cpm-label">Edit / 1K</div>
                <div class="noisy-cpm-val">${esc(editCpmStr)}</div>
              </div>
              <div class="noisy-cpm-box">
                <div class="noisy-cpm-label">Clips / 1K</div>
                <div class="noisy-cpm-val">${esc(clipsCpmStr)}</div>
              </div>
              <div class="noisy-cpm-box">
                <div class="noisy-cpm-label">Max / Video</div>
                <div class="noisy-cpm-val">${esc(fmtNoisyMoney(c.max_payout_usd))}</div>
              </div>
            </div>

            ${c.money_left ? `
              <div>
                <div class="noisy-meta-row" style="margin-bottom:5px">
                  <strong style="color:var(--text)">${esc(c.money_left)}</strong>
                  <span>${c.creators_count || 0} creators · ${c.approved_videos_count || 0} approved</span>
                </div>
                ${remPct !== null ? `<div class="noisy-budget-bar"><div class="noisy-budget-fill" style="width:${remPct}%"></div></div>` : ""}
              </div>` : ""}

            ${c.guidelines ? `<div class="noisy-guideline"><strong>Rule:</strong> ${esc(c.guidelines)}</div>` : ""}

            <div style="display:flex;gap:5px;flex-wrap:wrap">
              ${(c.platforms || []).map((p) => `<span class="tag-pill" style="color:var(--accent)">${esc(p)}</span>`).join("")}
              ${(c.video_type_labels || []).map((vt) => `<span class="tag-pill">${esc(vt)}</span>`).join("")}
              ${niches.map((n) => `<span class="tag-pill" style="opacity:0.85">${esc(n)}</span>`).join("")}
              ${moreNiches ? `<span class="tag-pill" style="opacity:0.7">${esc(moreNiches)}</span>` : ""}
            </div>

            <div style="display:flex;gap:7px;flex-wrap:wrap;margin-top:auto;padding-top:8px;border-top:1px solid var(--border)">
              ${c.song_mp3_url ? `<button type="button" class="btn btn-noisy btn-xs" data-noisy-import-song="${esc(c.id)}">♪ Save Song to CutVelo</button>` : ""}
              <button type="button" class="btn btn-secondary btn-xs" data-noisy-detail="${esc(c.id)}">Rates &amp; Rules${c.example_posts?.length ? ` (${c.example_posts.length})` : ""}</button>
              <a class="btn btn-ghost btn-xs" href="https://noisy.la/" target="_blank" rel="noopener">noisy.la ↗</a>
            </div>
          </div>
        </article>`;
    }).join("");
  }

  function openNoisyModal(id) {
    const c = [...state.noisyLive, ...state.noisyEnded].find((x) => x.id === id);
    if (!c) return;
    $("noisy-modal-title").textContent = c.artist ? `${c.title} — ${c.artist}` : c.title;

    const platRows = [];
    Object.entries(c.rates_by_platform || {}).forEach(([plat, types]) => {
      Object.entries(types || {}).forEach(([vt, r]) => {
        platRows.push(`
          <tr>
            <td style="text-transform:capitalize;font-weight:700">${esc(plat)}</td>
            <td style="text-transform:capitalize">${esc(vt.replace("_", " "))}</td>
            <td style="color:var(--noisy);font-weight:800">$${(r.cpm_usd || 0).toFixed(2)} / 1K</td>
            <td>${r.tier1_usd ? `$${r.tier1_usd.toFixed(2)}` : "—"}</td>
            <td>${r.tier2_usd ? `$${r.tier2_usd.toFixed(2)}` : "—"}</td>
            <td>${r.min_like_rate_pct ? `${r.min_like_rate_pct}%` : "—"}</td>
          </tr>`);
      });
    });

    $("noisy-modal-body").innerHTML = `
      <div style="display:flex;gap:14px;align-items:center;flex-wrap:wrap;margin-bottom:14px">
        ${c.thumbnail_url ? `<img class="noisy-cover" style="width:68px;height:68px" src="${esc(c.thumbnail_url)}" alt="">` : `<div class="noisy-cover" style="width:68px;height:68px">♪</div>`}
        <div style="flex:1;min-width:200px">
          <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:6px">
            <span class="badge badge-noisy">Noisy · #${c.noisy_id}</span>
            ${c.genre ? `<span class="badge badge-muted">${esc(c.genre)}</span>` : ""}
            <span class="badge ${c.is_live ? "badge-live" : "badge-muted"}">${c.is_live ? "Live" : "Ended"}</span>
          </div>
          <div style="font-size:13px;color:var(--text-muted)">
            ${esc(c.money_left || "")} · Top earner: <strong style="color:var(--accent)">${esc(fmtNoisyMoney(c.top_earner_usd))}</strong> · Total paid: <strong>${esc(fmtNoisyMoney(c.total_paid_usd))}</strong>
          </div>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          ${c.song_mp3_url ? `<button type="button" class="btn btn-noisy btn-sm" data-noisy-import-song="${esc(c.id)}">♪ Save MP3 to Music Library</button>` : ""}
          ${c.spotify_url ? `<a class="btn btn-secondary btn-sm" href="${esc(c.spotify_url)}" target="_blank" rel="noopener">Spotify ↗</a>` : ""}
          ${c.scenepack_url ? `<a class="btn btn-secondary btn-sm" href="${esc(c.scenepack_url)}" target="_blank" rel="noopener">Scenepack ↗</a>` : ""}
        </div>
      </div>

      ${c.song_mp3_url ? `<audio class="noisy-audio" style="margin-bottom:14px" controls preload="none" src="${esc(c.song_mp3_url)}"></audio>` : ""}

      ${c.guidelines ? `<div class="noisy-guideline" style="margin-bottom:14px"><strong>Campaign Guidelines:</strong> ${esc(c.guidelines)}</div>` : ""}

      ${c.promo_phrase || c.song_artist_copy_phrase ? `
        <div class="panel-card" style="margin-bottom:14px;padding:12px 14px">
          <div style="font-size:11px;font-weight:700;text-transform:uppercase;color:var(--text-dim);margin-bottom:8px">Copy-Ready Promo / Credit Text</div>
          <div style="display:flex;gap:8px;flex-wrap:wrap">
            ${c.song_artist_copy_phrase ? `<button type="button" class="btn btn-secondary btn-xs" data-copy-raw="${esc(c.song_artist_copy_phrase)}">Copy Credit: ${esc(c.song_artist_copy_phrase)}</button>` : ""}
            ${c.promo_phrase ? `<button type="button" class="btn btn-ghost btn-xs" data-copy-raw="${esc(c.promo_phrase)}">Copy Promo: ${esc(c.promo_phrase)}</button>` : ""}
          </div>
        </div>` : ""}

      ${platRows.length ? `
        <div class="panel-card" style="margin-bottom:14px;padding:12px 14px">
          <div style="font-size:11px;font-weight:700;text-transform:uppercase;color:var(--text-dim);margin-bottom:6px">Platform CPM Rates</div>
          <div style="overflow-x:auto">
            <table class="noisy-table">
              <thead><tr><th>Platform</th><th>Type</th><th>Base CPM</th><th>Tier 1</th><th>Tier 2</th><th>Min Like %</th></tr></thead>
              <tbody>${platRows.join("")}</tbody>
            </table>
          </div>
        </div>` : ""}

      ${(c.rules || []).length ? `
        <div class="panel-card" style="margin-bottom:14px;padding:12px 14px">
          <div style="font-size:11px;font-weight:700;text-transform:uppercase;color:var(--text-dim);margin-bottom:8px">Requirements &amp; Payout Rules</div>
          <ul style="margin:0;padding-left:18px;font-size:13px;line-height:1.65;color:var(--text-muted)">
            ${c.rules.map((r) => `<li>${esc(r)}</li>`).join("")}
          </ul>
        </div>` : ""}

      ${(c.content_type_labels || []).length ? `
        <div style="margin-bottom:14px">
          <div style="font-size:11px;font-weight:700;text-transform:uppercase;color:var(--text-dim);margin-bottom:6px">Accepted Niches</div>
          <div style="display:flex;gap:6px;flex-wrap:wrap">
            ${c.content_type_labels.map((n) => `<span class="tag-pill">${esc(n)}</span>`).join("")}
          </div>
        </div>` : ""}

      ${(c.example_posts || []).length ? `
        <div class="panel-card" style="padding:12px 14px">
          <div style="font-size:11px;font-weight:700;text-transform:uppercase;color:var(--text-dim);margin-bottom:8px">Example Winning Edits (${c.example_posts.length})</div>
          <div style="display:flex;gap:8px;flex-wrap:wrap">
            ${c.example_posts.map((ex, i) => `
              ${ex.url ? `<a class="btn btn-secondary btn-xs" href="${esc(ex.url)}" target="_blank" rel="noopener">Example ${i + 1} (${esc(ex.platform)}) ↗</a>` : ""}
              ${ex.download_url ? `<a class="btn btn-ghost btn-xs" href="${esc(ex.download_url)}" target="_blank" rel="noopener">Direct MP4 #${i + 1}</a>` : ""}
            `).join("")}
          </div>
        </div>` : ""}
    `;
    $("modal-noisy").showModal();
  }

  async function importNoisySong(id, btn) {
    if (btn) { btn.disabled = true; btn.textContent = "Saving MP3…"; }
    try {
      const res = await apiFetch(`/api/noisy/${encodeURIComponent(id)}/import-song`, { method: "POST", body: {} });
      const label = res.already_saved ? "Already in CutVelo Music Library ✓" : `Saved "${res.track?.title || "song"}" to Music Library ✓`;
      toast(label);
      if (btn) btn.textContent = "Saved in Music Library ✓";
    } catch (err) {
      toast(err.message || "Could not import song", true);
      if (btn) { btn.disabled = false; btn.textContent = "♪ Save Song to CutVelo"; }
    }
  }

  // ==================== TAB 5: ANALYTICS ====================
  async function loadAndRenderAnalytics(refresh = false) {
    document.querySelectorAll("[data-an-plat]").forEach((b) => b.classList.toggle("active", b.dataset.anPlat === state.analyticsPlat));
    const isTikTok = state.analyticsPlat === "tiktok";
    const accs = isTikTok ? [] : getConnectedAccounts(state.analyticsPlat);
    if (!isTikTok && (!state.analyticsAccountId || !accs.some((a) => String(a.id || a.channel_id) === state.analyticsAccountId))) {
      const def = accs.find((a) => a.active) || accs[0];
      state.analyticsAccountId = def ? String(def.id || def.channel_id || "") : "";
    }

    $("an-channel-pills").innerHTML = isTikTok
      ? `<span class="tag-pill" style="font-size:11px">♪ TikTok Read-Only Analytics (Direct posting is not supported)</span>`
      : accs.map((a) => {
          const id = String(a.id || a.channel_id || "");
          const pal = getAccountPalette(state.analyticsPlat, id, accs);
          return `<button type="button" class="account-chip ${id === state.analyticsAccountId ? "active" : ""}" style="${palStyle(pal)}" data-an-acc="${esc(id)}"><span class="channel-dot" style="background:${pal.fg}"></span>${esc(formatAccountLabel(state.analyticsPlat, a))}</button>`;
        }).join("");

    const qs = !isTikTok && state.analyticsAccountId ? `?account_id=${encodeURIComponent(state.analyticsAccountId)}` : "";
    try {
      if (refresh && !isTikTok) {
        await apiFetch(`/api/analytics/${state.analyticsPlat}/refresh${qs}`, {
          method: "POST",
          body: state.analyticsAccountId ? { account_id: state.analyticsAccountId } : {},
        });
        toast("Analytics refresh triggered");
      }
      const data = await apiFetch(`/api/analytics/${state.analyticsPlat}${qs}`);
      state.analyticsData = data;
      renderAnalyticsUI();
    } catch (err) {
      toast(err.message || "Could not load analytics", true);
    }
  }

  function updateAnalyticsEarnings() {
    const el = $("an-kpi-earnings");
    const rpmInput = $("an-rpm-input");
    if (!el || !rpmInput) return;
    const views = Number(state.analyticsData?.totals?.views?.value || 0);
    const rpm = Math.max(0, parseFloat(rpmInput.value) || 0);
    const est = (views / 1000) * rpm;
    el.textContent = `$${est.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  }

  function renderAnalyticsUI() {
    const d = state.analyticsData;
    if (!d) return;
    const videos = [...(d.videos || [])];
    const sortBy = $("an-sort").value;
    videos.sort((a, b) => {
      if (sortBy === "views") return (b.metrics?.views ?? -1) - (a.metrics?.views ?? -1);
      if (sortBy === "likes") return (b.metrics?.likes ?? -1) - (a.metrics?.likes ?? -1);
      if (sortBy === "comments") return (b.metrics?.comments ?? -1) - (a.metrics?.comments ?? -1);
      return String(b.submitted_at || b.published_at || "").localeCompare(String(a.submitted_at || a.published_at || ""));
    });

    $("an-kpi-videos").textContent = String(videos.length);
    $("an-kpi-account").textContent = d.account?.username ? `@${d.account.username}` : (d.account?.display_name || d.account?.name || "Not connected");
    $("an-kpi-views").textContent = fmtNum(d.totals?.views?.value);
    $("an-kpi-likes").textContent = fmtNum(d.totals?.likes?.value);
    $("an-kpi-comments").textContent = fmtNum(d.totals?.comments?.value);
    updateAnalyticsEarnings();
    const noteParts = [d.scope, d.limitations, d.note].filter(Boolean);
    if (state.analyticsPlat === "tiktok" && !noteParts.length) {
      noteParts.push("Read-only TikTok analytics. Direct posting to TikTok is not supported — download MP4 from Deliver to post manually.");
    }
    $("an-note").textContent = noteParts.join(" · ");

    $("an-empty").hidden = videos.length > 0;
    $("an-tbody").innerHTML = videos.map((v) => `
      <tr>
        <td>
          <div style="font-weight:650;max-width:340px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(v.title || v.filename || "Video")}</div>
          ${v.url ? `<a href="${esc(v.url)}" target="_blank" rel="noopener noreferrer" style="font-size:11.5px">Open post ↗</a>` : ""}
        </td>
        <td><span class="tag-pill ${v.status === "published" ? "live" : "ready"}">${esc(v.status || "tracked")}</span></td>
        <td class="num-cell">${fmtNum(v.metrics?.views)}</td>
        <td class="num-cell">${fmtNum(v.metrics?.likes)}</td>
        <td class="num-cell">${fmtNum(v.metrics?.comments)}</td>
        <td class="muted" style="font-size:12px">${esc(relTime(v.fetched_at || v.updated_at))}</td>
        <td>
          ${state.analyticsPlat === "tiktok" ? `<span class="muted" style="font-size:11px">Read-only</span>` : `<button type="button" class="btn btn-danger btn-xs" data-an-del="${esc(v.clip_id || "")}" data-an-vid="${esc(v.video_id || "")}">Remove</button>`}
        </td>
      </tr>`).join("");
  }

  // ==================== TAB 6: SETTINGS ====================
  async function renderSettings() {
    const as = state.appState;
    if (!as) return;
    const settings = as.settings || {};

    // Connected accounts with per-handle niches & quick Profile button
    const igList = getConnectedAccounts("instagram");
    const ytList = getConnectedAccounts("youtube");
    const profSummary = $("set-profile-summary");
    if (profSummary) {
      const totalAccs = igList.length + ytList.length;
      profSummary.textContent = totalAccs
        ? `${totalAccs} connected handle${totalAccs === 1 ? "" : "s"} (${ytList.length} YouTube · ${igList.length} Instagram) · Auto-learning from posting history`
        : "Connect YouTube or Instagram below to enable per-handle content auto-routing";
    }

    const renderAccList = (plat, elId) => {
      const list = getConnectedAccounts(plat);
      const el = $(elId);
      if (!list.length) {
        el.innerHTML = `<p class="muted" style="font-size:12.5px;margin:4px 0 8px">No ${plat === "instagram" ? "Instagram" : "YouTube"} account connected yet.</p>`;
        return;
      }
      el.innerHTML = list.map((a) => {
        const id = String(a.id || a.channel_id || "");
        const pal = getAccountPalette(plat, id, list);
        const manualNiches = Array.isArray(a.content_niches) ? a.content_niches : [];
        const learnedNiches = Array.isArray(a.learned_niches) ? a.learned_niches : [];
        const nicheNote = manualNiches.length
          ? `Pinned: ${manualNiches.map((n) => nicheInfo(n).short).join(" · ")}`
          : learnedNiches.length
            ? `Auto-learned: ${learnedNiches.map((n) => nicheInfo(n).short).join(" · ")}`
            : "Auto-Select (learns from history)";
        return `
          <div class="account-row ${a.active ? "active-acc" : ""}" style="${palStyle(pal)}">
            <div style="min-width:0;flex:1">
              <div style="display:flex;align-items:center;gap:8px;min-width:0">
                <span class="channel-dot" style="background:${pal.fg}"></span>
                <strong style="font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(formatAccountLabel(plat, a))}</strong>
                ${a.active ? `<span class="tag-pill ready">Active Default</span>` : ""}
              </div>
              <div class="muted" style="font-size:11px;margin-top:3px;padding-left:16px">${esc(nicheNote)}</div>
            </div>
            <div style="display:flex;gap:6px;flex-shrink:0">
              <button type="button" class="btn btn-ghost btn-xs" data-open-profile-acc="${esc(plat)}:${esc(id)}" title="Edit account content profile">Content</button>
              ${!a.active ? `<button type="button" class="btn btn-secondary btn-xs" data-select-acc="${esc(plat)}" data-acc-id="${esc(id)}">Use</button>` : ""}
              <button type="button" class="btn btn-danger btn-xs" data-disc-acc="${esc(plat)}" data-acc-id="${esc(id)}">Disconnect</button>
            </div>
          </div>`;
      }).join("");
    };
    renderAccList("instagram", "set-ig-list");
    renderAccList("youtube", "set-yt-list");

    // TikTok Read-Only status
    if ($("set-tiktok-status")) {
      apiFetch("/api/connections/tiktok/status").then((tt) => {
        const connected = Boolean(tt && tt.connected);
        const handle = tt?.account?.username ? `@${tt.account.username}` : (tt?.account?.display_name || "");
        $("set-tiktok-status").textContent = connected
          ? `Connected: ${handle || "TikTok Account"} (Read-only analytics enabled)`
          : (tt?.configured === false ? "Not configured on server yet (TikTok Login Kit credentials required)." : "Not connected yet.");
        if ($("set-disconnect-tiktok")) $("set-disconnect-tiktok").hidden = !connected;
      }).catch(() => {
        $("set-tiktok-status").textContent = "TikTok status unavailable.";
      });
    }

    // Schedule presets
    const pSel = $("set-preset");
    if (!pSel.options.length) {
      Object.values(SCHEDULE_PRESETS).forEach((p) => {
        const opt = document.createElement("option");
        opt.value = p.id;
        opt.textContent = p.label;
        pSel.appendChild(opt);
      });
    }
    const presetId = settings.schedule_preset || "us_eu";
    pSel.value = SCHEDULE_PRESETS[presetId] ? presetId : "us_eu";
    $("set-preset-note").textContent = SCHEDULE_PRESETS[pSel.value]?.note || "";
    $("set-slots").value = (settings.schedule_slots || SCHEDULE_PRESETS.us_eu.slots).join(", ");
    $("set-armed").checked = Boolean(settings.armed);
    $("set-auto").checked = Boolean(settings.auto);
    $("set-yt-unlisted").checked = Boolean(settings.youtube_unlisted_for_studio);
    $("set-ig-auto-audio").checked = Boolean(settings.instagram_auto_trending_audio);

    // AI brain
    const ai = as.ai || {};
    $("set-ai-status").textContent = `Active: ${ai.active_label || "Local"} · Groq: ${ai.groq_configured ? "Configured ✓" : "Not set"} · Gemini: ${ai.gemini_configured ? "Configured ✓" : "Not set"}`;
    $("set-ai-provider").value = ai.provider || "groq";
    syncAiModelOptions();
    $("set-ai-viral").checked = ai.viral_baseline !== false;
    $("set-ai-whisper").checked = ai.groq_whisper_enabled !== false;

    // Linked Server URL (1-to-1 iOS sync)
    const srvEl = $("set-server-url");
    if (srvEl) srvEl.value = state.serverBase || window.location.origin;

    // Storage
    try {
      const stg = await apiFetch("/api/storage");
      $("set-storage-text").textContent = `Library: ${fmtBytes(stg.library_bytes)} · Studio: ${fmtBytes(stg.studio_bytes)} · Free disk: ${fmtBytes(stg.free_bytes)}`;
    } catch {
      $("set-storage-text").textContent = "Storage metrics unavailable.";
    }
  }

  function syncAiModelOptions() {
    const ai = state.appState?.ai || {};
    const prov = $("set-ai-provider").value;
    const models = prov === "gemini"
      ? (ai.gemini_models || ["gemini-2.5-flash", "gemini-2.5-pro"])
      : (ai.groq_models || ["openai/gpt-oss-120b", "llama-3.3-70b-versatile", "llama-3.1-8b-instant"]);
    const sel = $("set-ai-model");
    sel.innerHTML = models.map((m) => `<option value="${esc(m)}">${esc(m)}</option>`).join("");
    sel.value = prov === "gemini" ? (ai.gemini_model || "gemini-3.8-flash") : (ai.groq_model || models[0]);
  }

  // ==================== MODALS ====================
  let previewMomentBounds = null;
  let _previewSeekCleanup = null;
  function _resetPreviewVideo(vid, srcUrl, posterUrl = "", onReady = null) {
    if (_previewSeekCleanup) { try { _previewSeekCleanup(); } catch {} _previewSeekCleanup = null; }
    vid.pause();
    vid.removeAttribute("src");
    if (posterUrl) vid.poster = posterUrl;
    else vid.removeAttribute("poster");
    vid.load();
    vid.preload = "auto";
    vid.playsInline = true;
    if (typeof onReady === "function") {
      vid.addEventListener("loadedmetadata", onReady, { once: true });
      vid.addEventListener("canplay", onReady, { once: true });
      _previewSeekCleanup = () => {
        vid.removeEventListener("loadedmetadata", onReady);
        vid.removeEventListener("canplay", onReady);
      };
    }
    vid.src = srcUrl;
    vid.load();
  }

  function openPreview(clipId) {
    const clip = (state.appState?.clips || []).find((c) => c.id === clipId);
    if (!clip) return;
    previewMomentBounds = null;
    $("preview-title").textContent = clip.metadata?.youtube_title || clip.filename || "Video Preview";
    if ($("preview-subtitle")) $("preview-subtitle").hidden = true;
    if ($("preview-moment-bar")) $("preview-moment-bar").hidden = true;
    const vid = $("preview-video");
    const coverSrc = mediaUrl(`/api/clips/${clip.id}/cover?v=${clip.cover_version || 0}`);
    _resetPreviewVideo(vid, mediaUrl(`/api/clips/${clip.id}/video`), coverSrc);
    $("modal-preview").showModal();
    vid.play().catch(() => {});
  }

  function openMomentPreview(srcId, moment) {
    if (!srcId || !moment) return;
    const start = Math.max(0, Number(moment.start || 0));
    const end = Math.max(start + 0.5, Number(moment.end || start + 15));
    previewMomentBounds = { start, end };
    $("preview-title").textContent = moment.hook || "Moment Preview";
    if ($("preview-subtitle")) {
      $("preview-subtitle").textContent = `${fmtDur(start)} – ${fmtDur(end)} · ${(end - start).toFixed(1)}s`;
      $("preview-subtitle").hidden = false;
    }
    if ($("preview-moment-bar")) {
      $("preview-moment-range").textContent = `Playing moment ${fmtDur(start)} → ${fmtDur(end)} (${(end - start).toFixed(1)}s)`;
      $("preview-moment-bar").hidden = false;
    }
    const vid = $("preview-video");
    const targetUrl = mediaUrl(`/api/studio/${srcId}/video`);
    const posterUrl = mediaUrl(`/api/studio/${srcId}/poster`);
    let sought = false;
    const seekAndPlay = () => {
      if (sought) return;
      sought = true;
      try { vid.currentTime = start; } catch {}
      vid.play().catch(() => {});
    };
    _resetPreviewVideo(vid, targetUrl, posterUrl, seekAndPlay);
    $("modal-preview").showModal();
  }

  function renderEditThumbOptions(clip) {
    const strip = $("edit-thumb-options");
    if (!strip) return;
    const opts = Array.isArray(clip?.thumbnail_options) ? clip.thumbnail_options : [];
    if (!opts.length) {
      strip.hidden = true;
      strip.innerHTML = "";
      return;
    }
    strip.hidden = false;
    strip.innerHTML = opts.slice(0, 3).map((o, i) => {
      const oid = o.id || String(i);
      const tVal = typeof o.time === "number" ? o.time.toFixed(1) : "";
      const src = mediaUrl(`/api/clips/${clip.id}/thumbnail-options/${encodeURIComponent(oid)}`);
      return `<button type="button" class="thumb-opt-btn" data-thumb-time="${esc(tVal)}" title="Use frame ${esc(tVal)}s"><img src="${esc(src)}" alt="Option ${i + 1}" loading="lazy"></button>`;
    }).join("");
  }

  const DEFAULT_MINI_EDIT_PRESETS = [
    { id: "beat_drop", name: "Beat Drop Punch", badge: "Recommended", summary: "Raw hook, then white impact flash into beat-synced character/subject hero cuts with whip, zoom & diagonal transitions.", default_clip_vol: 35, default_music_vol: 85, default_hook_music_vol: 14 },
    { id: "focal_zoom", name: "Keyframe Zoom-Through", badge: "Eye / Mask / Hole", summary: "Locks onto the character's eye, mask eye lens (Spider-Man), or dark hole/portal, dives straight through for the transition, then whips zoom-out into the next scene.", default_clip_vol: 15, default_music_vol: 92, default_hook_music_vol: 14 },
    { id: "whip_pan_kinetic", name: "Whip-Pan & Match-Zoom", badge: "Kinetic Flow", summary: "High-speed directional whip-pans paired with focal keyframe zoom-throughs across the entire video.", default_clip_vol: 15, default_music_vol: 92, default_hook_music_vol: 14 },
    { id: "portal_warp", name: "Portal Vortex Warp", badge: "VFX / 3D", summary: "Deep tunnel-zooms through eyes, mask lenses & dark holes into radial, circle & squeeze vortex transitions with elastic snap-out reveals.", default_clip_vol: 15, default_music_vol: 95, default_hook_music_vol: 14 },
    { id: "glitch_flash_cut", name: "Glitch Strobe Zoom", badge: "AMV / Hard", summary: "Sharp keyframe strobe zoom-ins into glitch pixelize, slice & exposure flash cuts with hard bass shake.", default_clip_vol: 15, default_music_vol: 95, default_hook_music_vol: 14 },
    { id: "velocity_drop", name: "Velocity Ramp", badge: "TikTok Edit", summary: "Raw hook, then alternating slow-mo (0.68x) & speed-ramp (1.42x) cuts locked to song beats.", default_clip_vol: 15, default_music_vol: 92, default_hook_music_vol: 14 },
    { id: "dark_aura", name: "Dark Aura / Phonk", badge: "Hard Edit", summary: "Raw hook, then moody dark grade, vignette, bass-shake & glitch/pixelize/radial flash transitions on every beat.", default_clip_vol: 20, default_music_vol: 90, default_hook_music_vol: 14 },
    { id: "square_cinema", name: "Square Cinema 1:1", badge: "Anime Edit", summary: "1:1 square on pure black canvas, cold silver-cyan CC, sharp line-art, soft speech bed & beat-synced character montage.", default_clip_vol: 0, default_music_vol: 100, default_hook_music_vol: 14 },
    { id: "hopecore_cinema", name: "Hopecore Cinema", badge: "Emotional", summary: "Tall full-screen framing, warm golden halation glow, whisper-soft music under speech & loud clean-cut drop montage.", default_clip_vol: 0, default_music_vol: 115, default_hook_music_vol: 14 },
    { id: "clean_punch", name: "Clean Punch", badge: "Brand Safe", summary: "Zero flash — crisp beat-synced zoom punches & subtle color pop after the hook.", default_clip_vol: 45, default_music_vol: 75, default_hook_music_vol: 14 },
  ];

  const DEFAULT_TRANSITION_PRESETS = [
    { id: "auto", name: "Style Default", summary: "Uses the selected Mini-Edit style's signature transition mix." },
    { id: "focal_zoom", name: "Keyframe Zoom-Through (Eye / Mask / Hole)", summary: "Dives straight through the character's eye, mask eye lens (Spider-Man), or dark hole/portal, then whips zoom-out into the next scene." },
    { id: "whip_pan_kinetic", name: "Whip-Pan & Match-Zoom", summary: "Alternates directional whip sweeps (left/right/up/down) with keyframe zoom-ins & snap-outs." },
    { id: "portal_warp", name: "Portal Vortex Zoom", summary: "Tunnel-zooms into the focal keyframe through radial, circle & squeeze vortex warps." },
    { id: "glitch_flash_cut", name: "Glitch Flash & Slice Zoom", summary: "Strobe keyframe zoom-ins into pixelize, split-slice & white exposure flash transitions." },
    { id: "smooth_cinema", name: "Smooth Cinema Drift", summary: "Gentle focal push-ins bridged by silky dissolves and smooth directional glides." },
  ];

  let _miniEditPresetsCache = [...DEFAULT_MINI_EDIT_PRESETS];
  let _transitionPresetsCache = [...DEFAULT_TRANSITION_PRESETS];
  let _miniEditSuggestedDrop = 4.0;
  let _miniEditClipDuration = 30.0;
  let _studioRenderSongDrop = null;
  let _studioRenderSuggestedDrop = 4.0;
  let _studioRenderMomentDuration = 30.0;
  let _audioIgTracks = [];
  let _audioIgSelected = null;
  let _meOpenToken = 0;
  let _srOpenToken = 0;
  let _audioOpenToken = 0;

  function isClipEditableState(clip) {
    return ["ready", "blocked", "manual_ready"].includes(String(clip?.state || ""));
  }

  function isNoisyTrack(t) {
    if (!t) return false;
    const cat = String(t.category || t.source || t.tag || "").toLowerCase();
    const title = String(t.title || t.name || t.filename || "").toLowerCase();
    return Boolean(t.noisy || t.campaign_id || cat.includes("noisy") || title.includes("[noisy]"));
  }

  function sortMusicTracksForEdit(tracks) {
    return [...(Array.isArray(tracks) ? tracks : [])].sort((a, b) => {
      const rank = (t) => (isNoisyTrack(t) ? 0 : (!t.builtin ? 1 : 2));
      const diff = rank(a) - rank(b);
      if (diff !== 0) return diff;
      const la = String(a.title || a.name || a.filename || a.id || "").toLowerCase();
      const lb = String(b.title || b.name || b.filename || b.id || "").toLowerCase();
      return la.localeCompare(lb);
    });
  }

  function formatMusicTrackLabel(t) {
    const base = t.title || t.name || t.filename || t.id || "Track";
    const prefix = isNoisyTrack(t) ? "★ Noisy · " : (t.builtin ? "Built-in · " : "My Upload · ");
    const dur = typeof t.duration === "number" && t.duration > 0 ? ` (${fmtDur(t.duration)})` : "";
    return `${prefix}${base}${dur}`;
  }

  function renderTrackSelectOptions(tracks, includeOriginalOnly = true) {
    const sorted = sortMusicTracksForEdit(tracks);
    const opts = [];
    if (includeOriginalOnly) {
      opts.push(`<option value="">Original Audio Only (No Song Drop)</option>`);
    }
    if (!sorted.length && !includeOriginalOnly) {
      opts.push(`<option value="">No music tracks — upload in Music Library first</option>`);
    }
    for (const t of sorted) {
      opts.push(`<option value="${esc(t.id)}">${esc(formatMusicTrackLabel(t))}</option>`);
    }
    return opts.join("");
  }

  function populateMiniEditStyleSelect(sel, presets, selectedId) {
    if (!sel) return;
    const list = Array.isArray(presets) && presets.length ? presets : _miniEditPresetsCache;
    sel.innerHTML = list.map((p) => {
      const id = p.id || p.key || p.name;
      const lbl = p.name || p.label || id;
      const badge = p.badge ? ` (${p.badge})` : "";
      return `<option value="${esc(id)}">${esc(lbl + badge)}</option>`;
    }).join("");
    if (selectedId && list.some((p) => (p.id || p.key) === selectedId)) {
      sel.value = selectedId;
    }
  }

  function populateTransitionPresetSelect(sel, presets, selectedId = "auto") {
    if (!sel) return;
    const list = Array.isArray(presets) && presets.length ? presets : _transitionPresetsCache;
    sel.innerHTML = list.map((p) => {
      const id = p.id || "auto";
      return `<option value="${esc(id)}">${esc(p.name || id)}</option>`;
    }).join("");
    if (selectedId && list.some((p) => p.id === selectedId)) {
      sel.value = selectedId;
    }
  }

  function syncMiniEditTransitionDesc() {
    const id = $("me-transition-preset")?.value || "auto";
    const meta = _transitionPresetsCache.find((p) => p.id === id) || _transitionPresetsCache[0];
    if ($("me-transition-desc")) $("me-transition-desc").textContent = meta?.summary || "";
  }

  async function ensureMusicTracksLoaded() {
    try {
      const res = await apiFetch("/api/music-library?builtin=1");
      state.musicTracks = Array.isArray(res.tracks) ? res.tracks : [];
    } catch {}
    return state.musicTracks || [];
  }

  async function ensureMiniEditPresets() {
    try {
      const res = await apiFetch("/api/mini-edit/presets");
      if (Array.isArray(res.presets) && res.presets.length) {
        _miniEditPresetsCache = res.presets;
      }
      if (Array.isArray(res.transition_presets) && res.transition_presets.length) {
        _transitionPresetsCache = res.transition_presets;
      }
    } catch {}
    return _miniEditPresetsCache;
  }

  function syncMiniEditStyleDesc(applyDefaultVols = false) {
    const id = $("me-style-select")?.value || "beat_drop";
    const meta = _miniEditPresetsCache.find((p) => p.id === id) || _miniEditPresetsCache[0];
    if ($("me-style-desc")) $("me-style-desc").textContent = meta?.summary || "";
    if (applyDefaultVols && meta) {
      if (typeof meta.default_hook_music_vol === "number" && $("me-hook-music-vol")) {
        $("me-hook-music-vol").value = String(meta.default_hook_music_vol);
        $("me-hook-music-vol-val").textContent = `${meta.default_hook_music_vol}%`;
      }
      if (typeof meta.default_music_vol === "number" && $("me-edit-music-vol")) {
        $("me-edit-music-vol").value = String(meta.default_music_vol);
        $("me-edit-music-vol-val").textContent = `${meta.default_music_vol}%`;
      }
      if (typeof meta.default_clip_vol === "number" && $("me-edit-clip-vol")) {
        $("me-edit-clip-vol").value = String(meta.default_clip_vol);
        $("me-edit-clip-vol-val").textContent = `${meta.default_clip_vol}%`;
      }
    }
  }

  function setMiniEditDropVal(sec) {
    const maxSec = Math.max(1.5, _miniEditClipDuration - 0.5);
    const num = Number(sec);
    const clamped = Math.max(1.0, Math.min(maxSec, Number.isFinite(num) ? num : 4.0));
    const rounded = Math.round(clamped * 10) / 10;
    if ($("me-drop-range")) $("me-drop-range").value = String(rounded);
    if ($("me-drop-time")) $("me-drop-time").value = rounded.toFixed(1);
    if ($("me-drop-val")) $("me-drop-val").textContent = `${rounded.toFixed(1)}s`;
  }

  async function refreshMiniEditSongInfo(trackId, preserveOffset = false) {
    const token = _meOpenToken;
    const box = $("me-song-controls");
    if (!trackId) {
      if (box) box.hidden = true;
      if ($("me-song-bpm")) $("me-song-bpm").textContent = "";
      return;
    }
    if (box) box.hidden = false;
    if ($("me-song-bpm")) $("me-song-bpm").textContent = "· detecting beat…";
    try {
      const res = await apiFetch(`/api/mini-edit/presets?track_id=${encodeURIComponent(trackId)}`);
      if (token !== _meOpenToken) return;
      if (res.song) {
        if (!preserveOffset && typeof res.song.song_drop_sec === "number") {
          $("me-song-drop").value = Number(res.song.song_drop_sec).toFixed(1);
        }
        const bpmStr = res.song.bpm ? `· ~${Math.round(res.song.bpm)} BPM` : "";
        if ($("me-song-bpm")) $("me-song-bpm").textContent = bpmStr;
      } else if ($("me-song-bpm")) {
        $("me-song-bpm").textContent = "";
      }
    } catch {
      if (token !== _meOpenToken) return;
      if ($("me-song-bpm")) $("me-song-bpm").textContent = "";
    }
  }

  async function openMiniEditModal(clipId) {
    const c = (state.appState?.clips || []).find((x) => x.id === clipId);
    if (!c) return;
    const token = ++_meOpenToken;
    const editable = isClipEditableState(c);
    $("me-clip-id").value = c.id;
    $("me-clip-title").textContent = c.metadata?.youtube_title || c.filename || "Clip";
    $("me-analyze-badge").textContent = editable ? "Analyzing hook…" : `Read-only (${c.state})`;
    $("me-analyze-badge").className = editable ? "tag-pill warn" : "tag-pill danger";
    $("me-drop-reason").textContent = "";
    $("me-status-text").hidden = true;
    $("me-error").hidden = editable;
    if (!editable) {
      $("me-error").textContent = `This clip is "${c.state}" — only unsubmitted Ready clips can have Mini-Edit applied or reverted.`;
    }
    $("me-revert-btn").hidden = true;
    $("me-apply-btn").disabled = !editable;

    const cur = c.mini_edit && typeof c.mini_edit === "object" ? c.mini_edit : null;
    populateMiniEditStyleSelect($("me-style-select"), _miniEditPresetsCache, cur?.style || "beat_drop");
    syncMiniEditStyleDesc(false);
    populateTransitionPresetSelect($("me-transition-preset"), _transitionPresetsCache, cur?.transition_preset || "auto");
    syncMiniEditTransitionDesc();

    const initDur = Math.max(3, Number(c.info?.duration || 20));
    _miniEditClipDuration = initDur;
    const initMax = Math.max(1.5, Math.round((initDur - 0.5) * 10) / 10);
    $("me-drop-range").max = String(initMax);
    $("me-drop-time").max = String(initMax);
    setMiniEditDropVal(typeof cur?.drop_time === "number" ? cur.drop_time : Math.min(4.0, initDur * 0.35));

    const hVol = typeof cur?.hook_music_volume === "number" ? cur.hook_music_volume : 14;
    const mVol = typeof cur?.edit_music_volume === "number" ? cur.edit_music_volume : 90;
    const cVol = typeof cur?.edit_clip_volume === "number" ? cur.edit_clip_volume : 35;
    $("me-hook-music-vol").value = String(hVol);
    $("me-hook-music-vol-val").textContent = `${hVol}%`;
    $("me-edit-music-vol").value = String(mVol);
    $("me-edit-music-vol-val").textContent = `${mVol}%`;
    $("me-edit-clip-vol").value = String(cVol);
    $("me-edit-clip-vol-val").textContent = `${cVol}%`;
    $("me-song-mode").value = cur?.song_mode === "drop_only" ? "drop_only" : "buildup";
    $("me-song-drop").value = typeof cur?.song_drop_sec === "number" ? Number(cur.song_drop_sec).toFixed(1) : "0";
    $("me-isolate-vocals").checked = cur?.isolate_vocals !== false;
    $("me-impact-text").value = cur?.impact_text || "";
    $("me-hook-caption").value = cur?.hook_caption || "";
    $("me-hook-caption-dur").value = typeof cur?.hook_caption_duration === "number" ? String(cur.hook_caption_duration) : "6";
    $("me-song-controls").hidden = !cur?.track_id;

    $("modal-miniedit").showModal();

    try {
      const [anRes, tracks] = await Promise.all([
        apiFetch(`/api/clips/${c.id}/mini-edit/analyze${cur?.track_id ? `?track_id=${encodeURIComponent(cur.track_id)}` : ""}`),
        ensureMusicTracksLoaded(),
      ]);
      if (token !== _meOpenToken || !$("modal-miniedit").open) return;
      if (Array.isArray(anRes.presets) && anRes.presets.length) {
        _miniEditPresetsCache = anRes.presets;
        populateMiniEditStyleSelect($("me-style-select"), _miniEditPresetsCache, (anRes.current?.style || cur?.style || "beat_drop"));
        syncMiniEditStyleDesc(false);
      }
      if (Array.isArray(anRes.transition_presets) && anRes.transition_presets.length) {
        _transitionPresetsCache = anRes.transition_presets;
        populateTransitionPresetSelect($("me-transition-preset"), _transitionPresetsCache, (anRes.current?.transition_preset || cur?.transition_preset || "auto"));
        syncMiniEditTransitionDesc();
      }
      if (typeof anRes.duration === "number" && anRes.duration > 2) {
        _miniEditClipDuration = anRes.duration;
        const maxDrop = Math.max(1.5, Math.round((anRes.duration - 0.5) * 10) / 10);
        $("me-drop-range").max = String(maxDrop);
        $("me-drop-time").max = String(maxDrop);
      }
      _miniEditSuggestedDrop = typeof anRes.suggested_drop_time === "number" ? anRes.suggested_drop_time : 4.0;
      $("me-drop-auto-val").textContent = `${_miniEditSuggestedDrop.toFixed(1)}s`;
      $("me-drop-reason").textContent = anRes.drop_reason || "";
      if (typeof anRes.current?.drop_time === "number") {
        setMiniEditDropVal(anRes.current.drop_time);
      } else {
        setMiniEditDropVal(_miniEditSuggestedDrop);
      }
      $("me-revert-btn").hidden = !(anRes.can_revert && editable);
      if (editable) {
        $("me-analyze-badge").textContent = anRes.can_revert ? "Mini-Edit Active · Revert Available" : `Hook Ready · ${fmtDur(_miniEditClipDuration)}`;
        $("me-analyze-badge").className = "tag-pill ready";
      }

      $("me-track-select").innerHTML = renderTrackSelectOptions(tracks, true);
      const activeTrack = anRes.current?.track_id || cur?.track_id || "";
      $("me-track-select").value = activeTrack;
      $("me-song-controls").hidden = !activeTrack;
      if (anRes.song) {
        if (typeof anRes.current?.song_drop_sec !== "number" && typeof anRes.song.song_drop_sec === "number") {
          $("me-song-drop").value = Number(anRes.song.song_drop_sec).toFixed(1);
        }
        $("me-song-bpm").textContent = anRes.song.bpm ? `· ~${Math.round(anRes.song.bpm)} BPM` : "";
      } else if (activeTrack) {
        refreshMiniEditSongInfo(activeTrack, typeof anRes.current?.song_drop_sec === "number");
      }
    } catch (err) {
      if (token !== _meOpenToken || !$("modal-miniedit").open) return;
      $("me-analyze-badge").textContent = "Analysis warning";
      $("me-analyze-badge").className = "tag-pill danger";
      $("me-error").textContent = err.message || "Could not analyze clip";
      $("me-error").hidden = false;
    }
  }

  async function refreshStudioRenderSongInfo(trackId) {
    const token = _srOpenToken;
    const infoEl = $("sr-me-song-info");
    if (!trackId) {
      _studioRenderSongDrop = null;
      if (infoEl) infoEl.textContent = "";
      return;
    }
    if (infoEl) infoEl.textContent = "· detecting drop…";
    try {
      const res = await apiFetch(`/api/mini-edit/presets?track_id=${encodeURIComponent(trackId)}`);
      if (token !== _srOpenToken) return;
      if (res.song && typeof res.song.song_drop_sec === "number") {
        _studioRenderSongDrop = Number(res.song.song_drop_sec);
        const bpmTxt = res.song.bpm ? ` · ~${Math.round(res.song.bpm)} BPM` : "";
        if (infoEl) infoEl.textContent = `· Drop @ ${_studioRenderSongDrop.toFixed(1)}s${bpmTxt}`;
      } else {
        _studioRenderSongDrop = null;
        if (infoEl) infoEl.textContent = "";
      }
    } catch {
      if (token !== _srOpenToken) return;
      _studioRenderSongDrop = null;
      if (infoEl) infoEl.textContent = "";
    }
  }

  async function analyzeStudioRenderDrop() {
    const token = _srOpenToken;
    const sid = $("sr-source-id").value;
    const mid = $("sr-moment-id").value;
    const tid = $("sr-me-track")?.value || "";
    if (!sid || !mid) return;
    $("sr-me-drop-reason").textContent = "· analyzing hook…";
    try {
      const q = new URLSearchParams({ moment_id: mid });
      if (tid) q.set("track_id", tid);
      const res = await apiFetch(`/api/studio/${sid}/mini-edit/analyze?${q.toString()}`);
      if (token !== _srOpenToken || !$("modal-studio-render").open) return;
      if (Array.isArray(res.presets) && res.presets.length) {
        _miniEditPresetsCache = res.presets;
        populateMiniEditStyleSelect($("sr-me-style"), _miniEditPresetsCache, $("sr-me-style").value || "beat_drop");
      }
      if (Array.isArray(res.transition_presets) && res.transition_presets.length) {
        _transitionPresetsCache = res.transition_presets;
        populateTransitionPresetSelect($("sr-me-transition-preset"), _transitionPresetsCache, $("sr-me-transition-preset")?.value || "auto");
      }
      if (typeof res.suggested_drop_time === "number") {
        _studioRenderSuggestedDrop = res.suggested_drop_time;
        $("sr-me-drop").value = _studioRenderSuggestedDrop.toFixed(1);
      }
      $("sr-me-drop-reason").textContent = res.drop_reason ? `· ${res.drop_reason}` : "";
      if (res.song && typeof res.song.song_drop_sec === "number") {
        _studioRenderSongDrop = Number(res.song.song_drop_sec);
        const bpmTxt = res.song.bpm ? ` · ~${Math.round(res.song.bpm)} BPM` : "";
        $("sr-me-song-info").textContent = `· Drop @ ${_studioRenderSongDrop.toFixed(1)}s${bpmTxt}`;
      }
    } catch (err) {
      if (token !== _srOpenToken) return;
      $("sr-me-drop-reason").textContent = err.message ? `· ${err.message}` : "";
    }
  }

  async function openStudioRenderModal(sourceId, momentId) {
    const src = (state.studioState?.sources || []).find((s) => s.id === sourceId);
    const m = (src?.moments || []).find((x) => x.id === momentId);
    if (!src || !m) return;
    const token = ++_srOpenToken;

    $("sr-source-id").value = src.id;
    $("sr-moment-id").value = m.id;
    const dur = Math.max(3, Number(m.end || 0) - Number(m.start || 0));
    _studioRenderMomentDuration = dur;
    $("sr-moment-summary").textContent = `${fmtDur(m.start)} – ${fmtDur(m.end)} (${dur.toFixed(1)}s) · ${m.on_screen_hook || m.hook || "Moment"}`;
    $("sr-error").hidden = true;
    $("sr-submit-btn").disabled = false;

    const chosenStyle = $("studio-caption-style")?.value || localStorage.getItem("cutvelo_studio_caption_style") || "highlight_reveal";
    const chosenDensity = $("studio-caption-density")?.value || localStorage.getItem("cutvelo_studio_caption_density") || "keywords";
    const rawFraming = $("studio-framing-mode")?.value || localStorage.getItem("cutvelo_studio_framing_mode") || "auto";
    const chosenFraming = rawFraming === "blended_full" ? "fit" : rawFraming;
    const chosenReframe = $("studio-auto-reframe") ? $("studio-auto-reframe").checked : (localStorage.getItem("cutvelo_studio_auto_reframe") !== "0");
    const chosenTrim = $("studio-trim-silence") ? $("studio-trim-silence").checked : (localStorage.getItem("cutvelo_studio_trim_silence") === "1");
    const hasTranscript = Boolean(src.transcript_count || src.cues?.length);
    const recipe = m.render_recipe && typeof m.render_recipe === "object" ? m.render_recipe : {};

    $("sr-fps").value = String(m.fps || 60);
    $("sr-framing").value = m.framing_mode || recipe.framing_mode || chosenFraming || "auto";
    $("sr-cap-style").value = m.caption_style || recipe.caption_style || chosenStyle;
    $("sr-cap-density").value = m.caption_density || recipe.caption_density || chosenDensity;
    $("sr-facecam").value = m.facecam_corner || "auto";
    $("sr-captions").checked = hasTranscript;
    $("sr-captions").disabled = !hasTranscript;
    $("sr-captions").title = hasTranscript ? "" : "Transcribe this source first to enable captions";
    $("sr-reframe").checked = chosenReframe;
    $("sr-trim").checked = chosenTrim && hasTranscript;
    $("sr-trim").disabled = !hasTranscript;
    $("sr-trim").title = hasTranscript ? "" : "Transcribe this source first to trim dead air";
    $("sr-zoom").checked = false;
    $("sr-autosend").checked = true;

    const preMe = m.mini_edit && typeof m.mini_edit === "object" ? m.mini_edit : null;
    $("sr-me-enabled").checked = Boolean(preMe?.enabled || recipe.mini_edit_enabled);
    $("sr-me-fields").hidden = !$("sr-me-enabled").checked;
    populateMiniEditStyleSelect($("sr-me-style"), _miniEditPresetsCache, preMe?.style || recipe.mini_edit_style || "beat_drop");
    populateTransitionPresetSelect($("sr-me-transition-preset"), _transitionPresetsCache, preMe?.transition_preset || "auto");
    $("sr-me-capmode").value = preMe?.pure_no_captions ? "none" : (preMe?.hide_captions_after_drop === false ? "all" : "hook_only");
    const maxDropSr = Math.max(1.5, Math.round((dur - 0.5) * 10) / 10);
    $("sr-me-drop").max = String(maxDropSr);
    $("sr-me-drop").value = typeof preMe?.drop_time === "number"
      ? Math.min(maxDropSr, Number(preMe.drop_time)).toFixed(1)
      : Math.min(maxDropSr, Math.min(4.0, Math.max(1.5, dur * 0.35))).toFixed(1);
    $("sr-me-drop-reason").textContent = "";
    $("sr-me-song-mode").value = preMe?.song_mode === "drop_only" ? "drop_only" : "buildup";
    $("sr-me-song-info").textContent = "";
    const srMVol = typeof preMe?.edit_music_volume === "number" ? preMe.edit_music_volume : 85;
    const srCVol = typeof preMe?.edit_clip_volume === "number" ? preMe.edit_clip_volume : 35;
    $("sr-me-mvol").value = String(srMVol);
    $("sr-me-mvol-val").textContent = `${srMVol}%`;
    $("sr-me-cvol").value = String(srCVol);
    $("sr-me-cvol-val").textContent = `${srCVol}%`;
    $("sr-me-impact").value = preMe?.impact_text || "";
    _studioRenderSongDrop = typeof preMe?.song_drop_sec === "number" ? preMe.song_drop_sec : null;

    $("modal-studio-render").showModal();

    const [presets, tracks] = await Promise.all([ensureMiniEditPresets(), ensureMusicTracksLoaded()]);
    if (token !== _srOpenToken || !$("modal-studio-render").open) return;
    populateMiniEditStyleSelect($("sr-me-style"), presets, preMe?.style || recipe.mini_edit_style || "beat_drop");
    populateTransitionPresetSelect($("sr-me-transition-preset"), _transitionPresetsCache, preMe?.transition_preset || "auto");
    $("sr-me-track").innerHTML = renderTrackSelectOptions(tracks, true);
    if (preMe?.track_id) $("sr-me-track").value = preMe.track_id;
    if ($("sr-me-enabled").checked) {
      analyzeStudioRenderDrop();
    }
  }

  function openManualCutModal(sourceId, momentObj = null) {
    const src = (state.studioState?.sources || []).find((s) => s.id === sourceId);
    if (!src) return;
    const srcDur = Math.max(3, Number(src.info?.duration || 60));
    const maxEnd = Math.floor(srcDur * 10) / 10;
    const maxStart = Math.max(0, Math.floor((srcDur - 3) * 10) / 10);
    $("mc-source-id").value = src.id;
    $("mc-moment-id").value = momentObj?.id || "";
    $("mc-heading").textContent = momentObj ? "✎ Edit Moment Cut" : "✂ Add Manual Cut";
    $("mc-start").max = String(maxStart);
    $("mc-end").max = String(maxEnd);
    $("mc-start").value = momentObj ? Number(momentObj.start || 0).toFixed(1) : "0.0";
    $("mc-end").value = momentObj
      ? Math.min(maxEnd, Number(momentObj.end || maxEnd)).toFixed(1)
      : Math.min(maxEnd, 25).toFixed(1);
    $("mc-hook").value = momentObj ? (momentObj.on_screen_hook || momentObj.hook || "") : "";
    $("mc-crop-x").value = String(Math.round(Number(momentObj?.crop_x ?? 50)));
    $("mc-error").hidden = true;
    $("mc-save-btn").disabled = false;
    $("modal-manual-cut").showModal();
  }

  function openEditModal(clipId) {
    const c = (state.appState?.clips || []).find((x) => x.id === clipId);
    if (!c) return;
    $("edit-clip-id").value = c.id;
    $("edit-cover-img").src = mediaUrl(`/api/clips/${c.id}/cover?v=${c.cover_version || 0}&thumb=1`);
    $("edit-cover-time").value = Number(c.cover_time || 1.5).toFixed(1);
    $("edit-plain-cover").checked = Boolean(c.thumbnail_selection?.plain);
    $("edit-cover-text").value = c.metadata?.cover_text || "";
    $("edit-yt-title").value = c.metadata?.youtube_title || "";
    $("edit-yt-desc").value = c.metadata?.youtube_description || "";
    $("edit-ig-title").value = c.metadata?.instagram_title || "";
    $("edit-tt-title").value = c.metadata?.tiktok_title || "";
    $("edit-error").hidden = true;
    renderEditThumbOptions(c);
    $("modal-edit").showModal();
  }

  function renderIgTrendingList() {
    const listEl = $("audio-ig-list");
    const noteEl = $("audio-ig-selected-note");
    if (!listEl) return;
    if (_audioIgSelected?.audio_id) {
      noteEl.textContent = `Selected: ${_audioIgSelected.title || _audioIgSelected.audio_id}${_audioIgSelected.display_artist ? ` — ${_audioIgSelected.display_artist}` : ""}`;
      noteEl.hidden = false;
    } else {
      noteEl.hidden = true;
    }
    if (!_audioIgTracks.length) {
      listEl.innerHTML = `<span class="muted" style="font-size:12px">Click "Browse Live" to load trending Meta Instagram Reels sounds.</span>`;
      return;
    }
    listEl.innerHTML = _audioIgTracks.map((t, idx) => {
      const sel = _audioIgSelected?.audio_id && String(_audioIgSelected.audio_id) === String(t.audio_id);
      return `<div class="account-row ${sel ? "active-acc" : ""}" style="padding:7px 10px">
        <div style="min-width:0">
          <div style="font-weight:700;font-size:12.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(t.title || t.audio_id || "Viral Sound")}</div>
          <div class="muted" style="font-size:11px">${esc(t.display_artist || (t.audio_type === "original_sound" ? "Original Sound" : "Trending Audio"))}</div>
        </div>
        <button type="button" class="btn ${sel ? "btn-live" : "btn-secondary"} btn-xs" data-pick-ig-sound="${idx}">${sel ? "✓ Selected" : "Select"}</button>
      </div>`;
    }).join("");
  }

  async function loadIgTrendingSounds() {
    const token = _audioOpenToken;
    const listEl = $("audio-ig-list");
    const audioType = $("audio-ig-type")?.value || "music";
    const q = ($("audio-ig-search")?.value || "").trim();
    if (listEl) listEl.innerHTML = `<span class="muted" style="font-size:12px">Fetching live Instagram sounds…</span>`;
    try {
      const qs = new URLSearchParams({ audio_type: audioType });
      if (q) qs.set("q", q);
      const res = await apiFetch(`/api/instagram/trending-audio?${qs.toString()}`);
      if (token !== _audioOpenToken) return;
      _audioIgTracks = Array.isArray(res.tracks) ? res.tracks : [];
      if (!_audioIgTracks.length) {
        listEl.innerHTML = `<span class="muted" style="font-size:12px">No matching Instagram sounds returned. Try a different search or Auto-Pick mode.</span>`;
      } else {
        renderIgTrendingList();
      }
    } catch (err) {
      if (token !== _audioOpenToken) return;
      if (listEl) listEl.innerHTML = `<span class="error-text" style="font-size:12px">${esc(err.message || "Could not load Instagram sounds")}</span>`;
    }
  }

  async function openAudioModal(clipId) {
    const c = (state.appState?.clips || []).find((x) => x.id === clipId);
    if (!c) return;
    const token = ++_audioOpenToken;
    const editable = isClipEditableState(c);
    $("audio-clip-id").value = c.id;
    $("audio-clip-title").textContent = c.metadata?.youtube_title || c.filename || "";
    $("audio-remove-mix-btn").hidden = !(c.background_music && editable);
    $("audio-apply-mix-btn").disabled = !editable;
    $("audio-save-ig-btn").disabled = !editable;
    $("audio-error").hidden = editable;
    if (!editable) {
      $("audio-error").textContent = `This clip is "${c.state}" — only unsubmitted Ready clips can change audio settings.`;
    }

    const bm = c.background_music && typeof c.background_music === "object" ? c.background_music : null;
    const cVol = typeof bm?.clip_volume === "number" ? bm.clip_volume : 100;
    const mVol = typeof bm?.music_volume === "number" ? bm.music_volume : 20;
    $("audio-clip-vol").value = String(cVol);
    $("audio-clip-vol-val").textContent = `${cVol}%`;
    $("audio-bg-vol").value = String(mVol);
    $("audio-bg-vol-val").textContent = `${mVol}%`;
    $("audio-duck").checked = bm ? bm.duck_under_speech !== false : true;

    const ig = c.instagram_audio && typeof c.instagram_audio === "object" ? c.instagram_audio : {};
    const igMode = ig.enabled ? (ig.mode === "selected" ? "selected" : "auto_trending") : "off";
    const igVol = typeof ig.audio_volume === "number" ? ig.audio_volume : 15;
    $("audio-ig-mode").value = igMode;
    $("audio-ig-vol").value = String(Math.max(5, Math.min(35, igVol)));
    $("audio-ig-vol-val").textContent = `${$("audio-ig-vol").value}%`;
    $("audio-ig-type").value = ig.audio_type === "original_sound" ? "original_sound" : "music";
    $("audio-ig-search").value = "";
    $("audio-ig-browser").hidden = igMode !== "selected";
    _audioIgTracks = [];
    _audioIgSelected = ig.audio_id ? {
      audio_id: ig.audio_id,
      title: ig.title || "",
      display_artist: ig.display_artist || "",
      preview_url: ig.preview_url || "",
      audio_type: ig.audio_type || "music",
    } : null;
    renderIgTrendingList();

    $("modal-audio").showModal();

    const tracks = await ensureMusicTracksLoaded();
    if (token !== _audioOpenToken || !$("modal-audio").open) return;
    $("audio-track-select").innerHTML = renderTrackSelectOptions(tracks, false);
    if (bm?.track_id) $("audio-track-select").value = bm.track_id;
    if (igMode === "selected") loadIgTrendingSounds();
  }

  function openScheduleModal(clipId) {
    const c = (state.appState?.clips || []).find((x) => x.id === clipId);
    if (!c) return;
    $("sched-clip-id").value = c.id;
    $("sched-clip-name").textContent = c.metadata?.youtube_title || c.filename || "";
    const existing = c.delivery?.slot_at || c.scheduled_at;
    $("sched-datetime").value = toSastDatetimeLocal(existing);
    $("sched-auto-ig").checked = c.delivery?.auto_ig !== false;
    $("sched-error").hidden = true;
    $("modal-schedule").showModal();
  }

  function openMarkModal(clipId, platform) {
    const c = (state.appState?.clips || []).find((x) => x.id === clipId);
    if (!c) return;
    $("mark-clip-id").value = c.id;
    $("mark-platform").value = platform;
    $("mark-posted-heading").textContent = `Mark Posted on ${platform.charAt(0).toUpperCase() + platform.slice(1)}`;
    $("mark-clip-name").textContent = c.metadata?.youtube_title || c.filename || "";
    $("mark-url").value = c.delivery?.[platform]?.url || "";
    $("mark-error").hidden = true;
    $("modal-mark-posted").showModal();
  }

  function openSwitcherModal() {
    const igs = getConnectedAccounts("instagram");
    const yts = getConnectedAccounts("youtube");
    const section = (title, plat, list) => `
      <div class="field-label">${title}</div>
      ${list.length ? list.map((a) => {
        const id = String(a.id || a.channel_id || "");
        const pal = getAccountPalette(plat, id, list);
        return `<div class="account-row ${a.active ? "active-acc" : ""}" style="${palStyle(pal)}">
          <div style="display:flex;align-items:center;gap:8px"><span class="channel-dot" style="background:${pal.fg}"></span><strong>${esc(formatAccountLabel(plat, a))}</strong></div>
          ${a.active ? `<span class="tag-pill ready">Active</span>` : `<button type="button" class="btn btn-primary btn-xs" data-quick-switch="${esc(plat)}" data-acc-id="${esc(id)}">Switch</button>`}
        </div>`;
      }).join("") : `<p class="muted" style="font-size:12px">None connected.</p>`}`;
    $("switcher-body").innerHTML = section("Instagram Reels", "instagram", igs) + section("YouTube Shorts", "youtube", yts);
    $("modal-switcher").showModal();
  }

  async function openMusicLibraryModal() {
    $("modal-music-lib").showModal();
    await loadMusicList();
  }

  async function loadMusicList() {
    const listEl = $("music-lib-list");
    listEl.innerHTML = `<p class="muted">Loading music tracks…</p>`;
    try {
      const res = await apiFetch("/api/music-library?builtin=1");
      state.musicTracks = res.tracks || [];
      if (!state.musicTracks.length) {
        listEl.innerHTML = `<p class="muted">No tracks uploaded yet. Drop MP3/WAV files above.</p>`;
        return;
      }
      listEl.innerHTML = sortMusicTracksForEdit(state.musicTracks).map((t) => {
        const metaParts = [];
        if (typeof t.duration === "number" && t.duration > 0) metaParts.push(fmtDur(t.duration));
        if (typeof t.bpm === "number" && t.bpm > 0) metaParts.push(`${Math.round(t.bpm)} BPM`);
        return `
        <div class="account-row">
          <div style="min-width:0;flex:1">
            <strong style="font-size:13px">${esc(t.title || t.name || t.filename || t.id)}</strong>
            ${isNoisyTrack(t) ? `<span class="tag-pill ready" style="margin-left:6px">★ Noisy</span>` : (t.builtin ? `<span class="tag-pill" style="margin-left:6px">Built-in</span>` : "")}
            ${metaParts.length ? `<span class="muted" style="font-size:11px;margin-left:6px">${esc(metaParts.join(" · "))}</span>` : ""}
            <audio controls preload="none" src="${esc(mediaUrl(`/api/music-library/${t.id}/audio`))}" style="width:100%;height:30px;margin-top:6px"></audio>
          </div>
          ${!t.builtin ? `<button type="button" class="btn btn-danger btn-xs" data-del-track="${esc(t.id)}">Delete</button>` : ""}
        </div>`;
      }).join("");
    } catch (err) {
      listEl.innerHTML = `<p class="error-text">${esc(err.message)}</p>`;
    }
  }

  async function loadCampaignAlerts(silent = false) {
    try {
      const st = await apiFetch("/api/campaigns/alerts");
      state.alertsState = st;
      renderTopbar();
      renderBadges();
      return st;
    } catch (err) {
      if (!silent) toast(err.message || "Could not load alerts", true);
      return null;
    }
  }

  async function openAlertsModal() {
    $("modal-alerts").showModal();
    const st = await loadCampaignAlerts();
    if (!st) return;
    renderAlertsModal(st);
    if (st.unread_count > 0) {
      apiFetch("/api/campaigns/alerts/read", { method: "POST", body: {} })
        .then((next) => { state.alertsState = next; renderTopbar(); renderBadges(); })
        .catch(() => {});
    }
  }

  function renderAlertsModal(st) {
    const c = st.config || {};
    const status = st.status || {};
    $("al-enabled").checked = Boolean(c.enabled);
    $("al-interval").value = String(c.interval_minutes || 15);
    $("al-min-rate").value = String(c.min_rate || 0);
    $("al-push").checked = c.push_enabled !== false;
    $("al-push-sub").textContent = `${status.push_device_count || 0} iPhone device(s) registered for Expo Push.`;
    $("al-email").checked = Boolean(c.email_enabled);
    $("al-email-to").value = c.email_to || "";
    $("al-skip-locked").checked = c.skip_locked_vyro !== false;
    $("alerts-status-meta").textContent = `Last scan: ${relTime(status.last_checked_at)} · Watching ${status.seen_count || 0} campaigns`;

    const drops = st.discoveries || [];
    $("alerts-drops-list").innerHTML = drops.length
      ? drops.slice(0, 30).map((d) => `
          <div class="account-row" style="align-items:flex-start">
            <div style="min-width:0;flex:1">
              <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin-bottom:3px">
                <span class="tag-pill ${d.source === "vyro" ? "vyro" : "ready"}">${d.source === "vyro" ? "Vyro" : "Content Rewards"}</span>
                ${d.rate ? `<strong style="font-size:12px;color:var(--accent)">${esc(d.rate)}</strong>` : ""}
                <span class="muted" style="font-size:11px">${esc(relTime(d.discovered_at))}</span>
              </div>
              <div style="font-weight:650;font-size:13px">${esc(d.title || "New campaign")}</div>
            </div>
            <button type="button" class="btn btn-secondary btn-xs" data-open-camp="${esc(d.campaign_id || d.id || "")}">Open</button>
          </div>`).join("")
      : `<p class="muted">No new campaign drops recorded yet. Click <strong>Check Now</strong> to scan live.</p>`;
  }

  // ---------- Event Wiring ----------
  function bindEvents() {
    // Cloud Auth Unlock
    $("auth-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const tok = $("auth-token-input").value.trim();
      if (!tok) return;
      const srvRaw = $("auth-server-input") ? $("auth-server-input").value : "";
      const srv = normalizeServerUrl(srvRaw) || normalizeServerUrl(window.location.origin);
      $("auth-submit-btn").disabled = true;
      state.serverBase = srv;
      state.token = tok;
      const ok = await refreshState(true);
      $("auth-submit-btn").disabled = false;
      if (ok) {
        try {
          localStorage.setItem(TOKEN_KEY, tok);
          localStorage.setItem(SERVER_URL_KEY, srv);
        } catch {}
        toast("Connected to CutVelo iOS Cloud ✓");
        loadCampaignAlerts(true);
      } else {
        state.token = "";
        showAuthGate("Invalid token — server returned 403.");
      }
    });

    // Sidebar tabs
    document.querySelectorAll(".nav-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });
    $("brand-home").addEventListener("click", (e) => { e.preventDefault(); switchTab("library"); });

    // Topbar actions
    $("topbar-channel-pill").addEventListener("click", openSwitcherModal);
    $("topbar-music-btn").addEventListener("click", openMusicLibraryModal);
    $("topbar-alerts-btn").addEventListener("click", openAlertsModal);
    $("topbar-refresh-btn").addEventListener("click", () => {
      refreshState();
      loadCampaignAlerts(true);
      toast("Synced live state");
    });
    $("topbar-upload-btn").addEventListener("click", () => {
      populateCampaignDropdowns();
      $("upload-error").hidden = true;
      $("upload-progress").hidden = true;
      $("modal-upload").showModal();
    });

    // Modal close buttons
    document.querySelectorAll("[data-close]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const dlg = $(btn.dataset.close);
        if (dlg) {
          if (dlg.id === "modal-preview") $("preview-video").pause();
          dlg.close();
        }
      });
    });
    $("modal-preview")?.addEventListener("close", () => {
      const pv = $("preview-video");
      if (pv) pv.pause();
    });

    // Library controls
    $("lib-empty-upload").addEventListener("click", () => $("topbar-upload-btn").click());
    $("lib-empty-studio").addEventListener("click", () => switchTab("studio"));
    $("lib-filter-pills").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-lib-filter]");
      if (!btn) return;
      state.libFilter = btn.dataset.libFilter;
      renderLibrary();
    });
    $("lib-search").addEventListener("input", (e) => {
      state.libSearch = e.target.value;
      renderLibrary();
    });
    $("lib-schedule-all").addEventListener("click", async () => {
      try {
        const r = await apiFetch("/api/clips/schedule-all-ready", { method: "POST", body: {} });
        toast(`Scheduled ${r.scheduled || 0} clip(s) across Tier-1 slots`);
        await refreshState();
      } catch (err) { toast(err.message, true); }
    });
    $("lib-clear-finished").addEventListener("click", async () => {
      if (!confirm("Remove all finished/published clips from Library?")) return;
      try {
        const r = await apiFetch("/api/clips/clear-finished", { method: "POST", body: {} });
        toast(`Cleared ${r.removed || 0} finished clip(s)`);
        await refreshState();
      } catch (err) { toast(err.message, true); }
    });
    $("lib-clear-all").addEventListener("click", async () => {
      if (!confirm("Clear ALL clips from your CutVelo Library?")) return;
      try {
        const r = await apiFetch("/api/clips/clear-all", { method: "POST", body: {} });
        toast(`Cleared ${r.removed || 0} clip(s)`);
        await refreshState();
      } catch (err) { toast(err.message, true); }
    });

    // Deliver controls
    $("deliver-toggle-controls").addEventListener("click", () => {
      const d = $("deliver-controls-drawer");
      d.hidden = !d.hidden;
      $("deliver-toggle-controls").textContent = d.hidden ? "Schedule Controls ▾" : "Schedule Controls ▴";
    });
    $("deliver-preset-select").addEventListener("change", (e) => {
      const p = SCHEDULE_PRESETS[e.target.value];
      if (!p) return;
      $("deliver-preset-note").textContent = p.note;
      $("deliver-slots-input").value = p.slots.join(", ");
    });
    $("deliver-save-slots-btn").addEventListener("click", async () => {
      const slots = $("deliver-slots-input").value.split(",").map((s) => s.trim()).filter(Boolean);
      try {
        await apiFetch("/api/settings", { method: "POST", body: { schedule_preset: $("deliver-preset-select").value, schedule_slots: slots } });
        toast("Saved 1st-world schedule slots");
        await refreshState();
      } catch (err) { toast(err.message, true); }
    });
    $("deliver-handsfree-btn").addEventListener("click", async () => {
      const currentlyArmed = Boolean(state.appState?.settings?.armed);
      const next = !currentlyArmed;
      try {
        await apiFetch("/api/settings", { method: "POST", body: { armed: next } });
        const clips = (state.appState?.clips || []).filter((c) => Boolean(c.delivery?.slot_at) && getIgStatus(c) === "idle");
        if (clips.length) {
          await apiFetch("/api/clips/delivery/batch", {
            method: "POST",
            body: { items: clips.map((c) => ({ id: c.id, auto_ig: next })) },
          });
        }
        toast(next ? "Hands-Free Instagram auto-posting ARMED" : "Hands-Free Instagram paused");
        await refreshState();
      } catch (err) { toast(err.message, true); }
    });
    $("deliver-autoqueue-btn").addEventListener("click", async () => {
      try {
        const r = await apiFetch("/api/clips/schedule-all-ready", { method: "POST", body: {} });
        // Also mirror slot_at + auto_ig onto delivery metadata for iOS Deliver sync
        const fresh = await refreshState();
        const items = (fresh?.clips || [])
          .filter((c) => c.scheduled_at && !c.delivery?.slot_at)
          .map((c) => ({ id: c.id, slot_at: c.scheduled_at, auto_ig: Boolean(fresh?.settings?.armed) }));
        if (items.length) {
          await apiFetch("/api/clips/delivery/batch", { method: "POST", body: { items } });
          await refreshState();
        }
        toast(`Auto-queued ${r.scheduled || items.length} clip(s) into Tier-1 SAST slots`);
      } catch (err) { toast(err.message, true); }
    });
    $("deliver-filter-pills").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-deliver-filter]");
      if (!btn) return;
      state.deliverFilter = btn.dataset.deliverFilter;
      renderDeliver();
    });

    // Studio import & controls
    $("studio-refresh-btn").addEventListener("click", () => loadAndRenderStudio());
    $("studio-upload-file-btn").addEventListener("click", () => $("studio-file-input").click());
    $("studio-file-input").addEventListener("change", async (e) => {
      const file = e.target.files?.[0];
      if (!file) return;
      const stEl = $("studio-import-status");
      const barWrap = $("studio-upload-bar-wrap");
      const barFill = $("studio-upload-fill");
      const barPct = $("studio-upload-pct");
      const barLabel = $("studio-upload-label");
      stEl.hidden = true;
      barWrap.hidden = false;
      barFill.style.width = "0%";
      barPct.textContent = "0%";
      barLabel.textContent = `Preparing ${file.name} (${fmtBytes(file.size)})…`;
      try {
        const campId = $("studio-campaign-select").value;
        const safeName = file.name.replace(/[^\x20-\x7E]/g, "") || "upload.mp4";
        const CHUNK_SIZE = 16 * 1024 * 1024;
        const initRes = await apiFetch("/api/studio/sources/chunked/init", {
          method: "POST",
          body: {
            filename: safeName,
            total_bytes: file.size,
            campaign_id: campId || "",
            auto_find: true,
          },
        });
        const uploadId = initRes.upload_id;
        let offset = 0;
        const total = Math.max(1, file.size);
        while (offset < file.size) {
          const end = Math.min(file.size, offset + CHUNK_SIZE);
          const slice = file.slice(offset, end);
          const pct = Math.min(99, Math.round((offset / total) * 100));
          barFill.style.width = `${pct}%`;
          barPct.textContent = `${pct}%`;
          barLabel.textContent = `Uploading ${safeName} (${fmtBytes(offset)} / ${fmtBytes(file.size)})…`;
          await apiFetch(`/api/studio/sources/chunked/${encodeURIComponent(uploadId)}/chunk`, {
            method: "PUT",
            body: slice,
            headers: {
              "Content-Type": "application/octet-stream",
              "X-Chunk-Offset": String(offset),
            },
          });
          offset = end;
        }
        barFill.style.width = "100%";
        barPct.textContent = "100%";
        barLabel.textContent = `Finalizing ${safeName}…`;
        const doneRes = await apiFetch(`/api/studio/sources/chunked/${encodeURIComponent(uploadId)}/complete`, {
          method: "POST",
          body: { auto_find: true },
        });
        state.selectedSourceId = doneRes.id;
        barWrap.hidden = true;
        stEl.textContent = `Uploaded ${file.name} — auto-preparing hooks…`;
        stEl.hidden = false;
        toast("Source uploaded to Clip Studio (chunked)");
        await loadAndRenderStudio();
      } catch (err) {
        barWrap.hidden = true;
        stEl.textContent = err.message;
        stEl.hidden = false;
        toast(err.message, true);
      } finally {
        e.target.value = "";
      }
    });
    $("studio-import-url-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const url = $("studio-url-input").value.trim();
      if (!url) return;
      $("studio-import-btn").disabled = true;
      const stEl = $("studio-import-status");
      stEl.textContent = "Importing source URL into Clip Studio…";
      stEl.hidden = false;
      try {
        const res = await apiFetch("/api/studio/sources/import-url", {
          method: "POST",
          body: {
            url,
            campaign_id: $("studio-campaign-select").value,
            auto_find: true,
            start_time: $("studio-start-trim").value.trim() || undefined,
            end_time: $("studio-end-trim").value.trim() || undefined,
          },
        });
        state.selectedSourceId = res.id;
        $("studio-url-input").value = "";
        stEl.textContent = "Source imported — transcribing & finding hooks…";
        toast("Imported source URL");
        await loadAndRenderStudio();
      } catch (err) {
        stEl.textContent = err.message;
        toast(err.message, true);
      } finally {
        $("studio-import-btn").disabled = false;
      }
    });
    $("studio-clear-sent-btn").addEventListener("click", async () => {
      try {
        await apiFetch("/api/studio/clear-sent", { method: "POST", body: {} });
        toast("Cleared sent Studio sources");
        await loadAndRenderStudio();
      } catch (err) { toast(err.message, true); }
    });

    // Campaigns controls
    $("camp-mode-pills").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-camp-mode]");
      if (!btn) return;
      state.campMode = btn.dataset.campMode;
      renderCampaignsUI();
    });
    $("camp-source-pills").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-camp-source]");
      if (!btn) return;
      state.campSource = btn.dataset.campSource;
      renderCampaignsUI();
    });
    $("camp-cat-pills").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-camp-cat]");
      if (!btn) return;
      state.campCategory = btn.dataset.campCat;
      renderCampaignsUI();
    });
    $("camp-status-filter").addEventListener("change", (e) => { state.campStatus = e.target.value; renderCampaignsUI(); });
    $("camp-sort-select").addEventListener("change", (e) => { state.campSort = e.target.value; renderCampaignsUI(); });
    $("camp-search").addEventListener("input", (e) => { state.campSearch = e.target.value; renderCampaignsUI(); });
    $("camp-refresh-btn").addEventListener("click", () => {
      if (state.campMode === "noisy") loadAndRenderNoisy(true);
      else loadAndRenderCampaigns(true);
    });
    $("camp-alerts-open-btn").addEventListener("click", openAlertsModal);
    $("scout-form").addEventListener("submit", (e) => {
      e.preventDefault();
      const q = $("scout-query").value.trim();
      if (q) runScout(q, $("scout-platform").value, $("scout-sort").value);
    });

    // Noisy Music controls
    $("noisy-status-pills").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-noisy-status]");
      if (!btn) return;
      state.noisyStatus = btn.dataset.noisyStatus;
      renderNoisyUI();
    });
    $("noisy-vtype-filter").addEventListener("change", (e) => { state.noisyVtype = e.target.value; renderNoisyUI(); });
    $("noisy-niche-filter").addEventListener("change", (e) => { state.noisyNiche = e.target.value; renderNoisyUI(); });
    $("noisy-sort-select").addEventListener("change", (e) => { state.noisySort = e.target.value; renderNoisyUI(); });
    $("noisy-search").addEventListener("input", (e) => { state.noisySearch = e.target.value; renderNoisyUI(); });
    $("noisy-refresh-btn").addEventListener("click", () => loadAndRenderNoisy(true));

    // Analytics controls
    document.querySelectorAll("[data-an-plat]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.analyticsPlat = btn.dataset.anPlat;
        state.analyticsAccountId = "";
        loadAndRenderAnalytics();
      });
    });
    $("an-channel-pills").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-an-acc]");
      if (!btn) return;
      state.analyticsAccountId = btn.dataset.anAcc;
      loadAndRenderAnalytics();
    });
    $("an-sort").addEventListener("change", renderAnalyticsUI);
    $("an-refresh-btn").addEventListener("click", () => loadAndRenderAnalytics(true));

    // Settings controls
    $("set-preset").addEventListener("change", (e) => {
      const p = SCHEDULE_PRESETS[e.target.value];
      if (!p) return;
      $("set-preset-note").textContent = p.note;
      $("set-slots").value = p.slots.join(", ");
    });
    $("set-save-pub").addEventListener("click", async () => {
      const slots = $("set-slots").value.split(",").map((s) => s.trim()).filter(Boolean);
      try {
        await apiFetch("/api/settings", {
          method: "POST",
          body: {
            schedule_preset: $("set-preset").value,
            schedule_slots: slots,
            armed: $("set-armed").checked,
            auto: $("set-auto").checked,
            youtube_unlisted_for_studio: $("set-yt-unlisted").checked,
            instagram_auto_trending_audio: $("set-ig-auto-audio").checked,
          },
        });
        toast("Saved publishing & schedule settings");
        await refreshState();
      } catch (err) { toast(err.message, true); }
    });
    $("set-connect-ig").addEventListener("click", () => startOAuth("instagram"));
    $("set-connect-yt").addEventListener("click", () => startOAuth("youtube"));
    $("set-toggle-ig-quick").addEventListener("click", () => { $("set-ig-quick-box").hidden = !$("set-ig-quick-box").hidden; });
    $("set-save-ig-quick").addEventListener("click", async () => {
      const tok = $("set-ig-token").value.trim();
      if (!tok) return;
      try {
        await apiFetch("/api/connections/instagram/quick-token", {
          method: "POST",
          body: { access_token: tok, account_id: $("set-ig-acc-id").value.trim() },
        });
        $("set-ig-token").value = "";
        $("set-ig-quick-box").hidden = true;
        toast("Instagram account connected");
        await refreshState();
      } catch (err) { toast(err.message, true); }
    });
    $("set-ai-provider").addEventListener("change", syncAiModelOptions);
    $("set-save-ai").addEventListener("click", async () => {
      const prov = $("set-ai-provider").value;
      const payload = {
        provider: prov,
        viral_baseline: $("set-ai-viral").checked,
        groq_whisper_enabled: $("set-ai-whisper").checked,
      };
      if (prov === "gemini") {
        payload.gemini_model = $("set-ai-model").value;
        if ($("set-ai-key").value.trim()) payload.gemini_api_key = $("set-ai-key").value.trim();
      } else {
        payload.groq_model = $("set-ai-model").value;
        if ($("set-ai-key").value.trim()) payload.groq_api_key = $("set-ai-key").value.trim();
      }
      try {
        await apiFetch("/api/ai/config", { method: "POST", body: payload });
        $("set-ai-key").value = "";
        toast("AI Brain settings saved");
        await refreshState();
      } catch (err) { toast(err.message, true); }
    });
    $("set-test-ai").addEventListener("click", async () => {
      try {
        const res = await apiFetch("/api/ai/test", { method: "POST", body: {} });
        toast(res.message || "AI connection OK!");
      } catch (err) { toast(err.message, true); }
    });
    $("set-drive-sync").addEventListener("click", async () => {
      try {
        const res = await apiFetch("/api/drive/sync", { method: "POST", body: {} });
        toast(`Google Drive synced (${res.total_clips ?? 0} clips)`);
        await refreshState();
      } catch (err) { toast(err.message, true); }
    });
    if ($("set-update-desktop-btn")) {
      $("set-update-desktop-btn").addEventListener("click", async () => {
        const btn = $("set-update-desktop-btn");
        const prev = btn.textContent;
        btn.disabled = true;
        btn.textContent = "Updating…";
        try {
          const res = await apiFetch("/api/desktop/update", { method: "POST", body: {} });
          toast(res.message || `Updated ${res.updated_files ?? 0} files! Reloading…`);
          setTimeout(() => window.location.reload(), 1600);
        } catch (err) {
          toast(err.message || "Update failed", true);
        } finally {
          btn.disabled = false;
          btn.textContent = prev;
        }
      });
    }
    if ($("set-use-local-pc")) {
      $("set-use-local-pc").addEventListener("click", async () => {
        const localOrigin = normalizeServerUrl(window.location.origin);
        if ($("set-server-url")) $("set-server-url").value = localOrigin;
        state.serverBase = localOrigin;
        try {
          localStorage.setItem(SERVER_URL_KEY, localOrigin);
          localStorage.removeItem(LOCAL_EXPLICIT_REMOTE_KEY);
        } catch {}
        toast("Switched to Local PC (Own RAM · 1080p/4K 60fps)");
        const ok = await refreshState();
        if (ok) {
          loadCampaignAlerts(true);
          loadGiftCodes(true);
        }
      });
    }
    if ($("set-save-server")) {
      $("set-save-server").addEventListener("click", async () => {
        const fallback = state.isLocal ? normalizeServerUrl(window.location.origin) : DEFAULT_CLOUD_URL;
        const srv = normalizeServerUrl($("set-server-url").value) || fallback;
        $("set-server-url").value = srv;
        state.serverBase = srv;
        try {
          localStorage.setItem(SERVER_URL_KEY, srv);
          if (state.isLocal) {
            if (isRemoteBase()) localStorage.setItem(LOCAL_EXPLICIT_REMOTE_KEY, "1");
            else localStorage.removeItem(LOCAL_EXPLICIT_REMOTE_KEY);
          }
        } catch {}
        toast(isRemoteBase()
          ? `Linked Desktop to ${srv.replace(/^https?:\/\//, "")}`
          : "Using Local PC (Own RAM · 1080p/4K 60fps)");
        const ok = await refreshState();
        if (ok) {
          loadCampaignAlerts(true);
          loadGiftCodes(true);
        }
      });
    }
    $("set-open-music").addEventListener("click", openMusicLibraryModal);
    $("set-open-alerts").addEventListener("click", openAlertsModal);
    $("set-signout").addEventListener("click", () => {
      localStorage.removeItem(TOKEN_KEY);
      state.token = "";
      showAuthGate("Signed out. Enter your token to unlock again.");
    });

    // Upload Clip Modal
    $("upload-file").addEventListener("change", (e) => {
      const f = e.target.files?.[0];
      $("upload-filename").textContent = f ? `${f.name} (${fmtBytes(f.size)})` : "Drop a vertical MP4 here or click to browse";
    });
    $("upload-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const file = $("upload-file").files?.[0];
      if (!file) return;
      $("upload-submit").disabled = true;
      $("upload-progress").textContent = `Uploading ${file.name} (${fmtBytes(file.size)})…`;
      $("upload-progress").hidden = false;
      $("upload-error").hidden = true;
      try {
        const desc = $("upload-desc").value.trim();
        const camp = $("upload-campaign").value;
        await apiFetch("/api/clips/stream", {
          method: "POST",
          body: file,
          headers: {
            "Content-Type": "video/mp4",
            "X-Filename": file.name.replace(/[^\x20-\x7E]/g, ""),
            ...(desc ? { "X-Description": desc.replace(/[^\x20-\x7E]/g, "") } : {}),
            ...(camp ? { "X-Campaign-Id": camp } : {}),
          },
        });
        $("upload-form").reset();
        $("upload-filename").textContent = "Drop a vertical MP4 here or click to browse";
        $("modal-upload").close();
        toast("Clip uploaded & ready in Library");
        await refreshState();
      } catch (err) {
        $("upload-error").textContent = err.message;
        $("upload-error").hidden = false;
      } finally {
        $("upload-submit").disabled = false;
      }
    });

    // Edit Clip Modal
    $("edit-ai-titles-btn").addEventListener("click", async () => {
      const id = $("edit-clip-id").value;
      if (!id) return;
      $("edit-ai-titles-btn").disabled = true;
      try {
        const res = await apiFetch(`/api/clips/${id}/ai-titles`, { method: "POST", body: {} });
        if (res.youtube_title) $("edit-yt-title").value = res.youtube_title;
        if (res.youtube_description) $("edit-yt-desc").value = res.youtube_description;
        if (res.instagram_title) $("edit-ig-title").value = res.instagram_title;
        if (res.tiktok_title) $("edit-tt-title").value = res.tiktok_title;
        if (res.cover_text) $("edit-cover-text").value = res.cover_text;
        toast("AI titles & captions generated");
      } catch (err) { toast(err.message, true); }
      finally { $("edit-ai-titles-btn").disabled = false; }
    });
    $("edit-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const id = $("edit-clip-id").value;
      $("edit-save-btn").disabled = true;
      $("edit-error").hidden = true;
      try {
        await apiFetch(`/api/clips/${id}/edit`, {
          method: "POST",
          body: {
            cover_text: $("edit-cover-text").value.trim(),
            plain_cover: $("edit-plain-cover").checked,
            cover_time: parseFloat($("edit-cover-time").value || "1.5"),
            youtube_title: $("edit-yt-title").value.trim(),
            youtube_description: $("edit-yt-desc").value.trim(),
            instagram_title: $("edit-ig-title").value.trim(),
            tiktok_title: $("edit-tt-title").value.trim(),
          },
        });
        $("modal-edit").close();
        toast("Post details saved");
        await refreshState();
      } catch (err) {
        $("edit-error").textContent = err.message;
        $("edit-error").hidden = false;
      } finally {
        $("edit-save-btn").disabled = false;
      }
    });

    // Audio Modal (1-to-1 iOS Parity: Native Mix Presets + Live Meta IG Viral Sounds Browser)
    $("audio-clip-vol").addEventListener("input", (e) => { $("audio-clip-vol-val").textContent = `${e.target.value}%`; });
    $("audio-bg-vol").addEventListener("input", (e) => { $("audio-bg-vol-val").textContent = `${e.target.value}%`; });
    $("audio-ig-vol").addEventListener("input", (e) => { $("audio-ig-vol-val").textContent = `${e.target.value}%`; });
    document.querySelectorAll("[data-audio-preset]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const p = btn.dataset.audioPreset;
        const map = {
          orig: [100, 0, true],
          subtle: [100, 20, true],
          balanced: [100, 50, true],
          full: [100, 85, false],
        };
        const [cv, mv, dk] = map[p] || [100, 20, true];
        $("audio-clip-vol").value = String(cv);
        $("audio-clip-vol-val").textContent = `${cv}%`;
        $("audio-bg-vol").value = String(mv);
        $("audio-bg-vol-val").textContent = `${mv}%`;
        $("audio-duck").checked = dk;
      });
    });
    $("audio-ig-mode").addEventListener("change", (e) => {
      const mode = e.target.value;
      $("audio-ig-browser").hidden = mode !== "selected";
      if (mode === "selected" && !_audioIgTracks.length) loadIgTrendingSounds();
    });
    $("audio-ig-type").addEventListener("change", () => loadIgTrendingSounds());
    $("audio-ig-search-btn").addEventListener("click", () => loadIgTrendingSounds());
    $("audio-ig-search").addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); loadIgTrendingSounds(); }
    });
    $("audio-ig-list").addEventListener("click", (e) => {
      const pick = e.target.closest("[data-pick-ig-sound]");
      if (!pick) return;
      const idx = Number(pick.dataset.pickIgSound);
      const t = _audioIgTracks[idx];
      if (!t) return;
      _audioIgSelected = {
        audio_id: t.audio_id,
        title: t.title || "",
        display_artist: t.display_artist || "",
        preview_url: t.preview_url || "",
        audio_type: t.audio_type || $("audio-ig-type").value || "music",
      };
      $("audio-ig-mode").value = "selected";
      renderIgTrendingList();
    });
    $("audio-apply-mix-btn").addEventListener("click", async () => {
      const id = $("audio-clip-id").value;
      const trackId = $("audio-track-select").value;
      const musicVol = Number($("audio-bg-vol").value);
      $("audio-error").hidden = true;
      if (musicVol <= 0) {
        $("audio-apply-mix-btn").disabled = true;
        try {
          await apiFetch(`/api/clips/${id}/music`, { method: "POST", body: { remove: true } });
          toast("Restored 100% original clip audio");
          $("modal-audio").close();
          await refreshState();
        } catch (err) {
          $("audio-error").textContent = err.message;
          $("audio-error").hidden = false;
        } finally { $("audio-apply-mix-btn").disabled = false; }
        return;
      }
      if (!trackId) return toast("Select a music track first", true);
      $("audio-apply-mix-btn").disabled = true;
      try {
        await apiFetch(`/api/clips/${id}/music`, {
          method: "POST",
          body: {
            track_id: trackId,
            clip_volume: Number($("audio-clip-vol").value),
            music_volume: musicVol,
            duck_under_speech: $("audio-duck").checked,
          },
        });
        toast("Applied native audio mix");
        $("modal-audio").close();
        await refreshState();
      } catch (err) {
        $("audio-error").textContent = err.message;
        $("audio-error").hidden = false;
      } finally { $("audio-apply-mix-btn").disabled = false; }
    });
    $("audio-remove-mix-btn").addEventListener("click", async () => {
      const id = $("audio-clip-id").value;
      try {
        await apiFetch(`/api/clips/${id}/music`, { method: "POST", body: { remove: true } });
        toast("Restored original clip audio");
        $("modal-audio").close();
        await refreshState();
      } catch (err) { toast(err.message, true); }
    });
    $("audio-save-ig-btn").addEventListener("click", async () => {
      const id = $("audio-clip-id").value;
      const mode = $("audio-ig-mode").value;
      $("audio-error").hidden = true;
      let payload;
      if (mode === "off") {
        payload = { enabled: false, mode: "off" };
      } else if (mode === "selected") {
        if (!_audioIgSelected?.audio_id) {
          $("audio-error").textContent = "Browse and select a live Instagram sound first, or switch mode to Auto-Pick.";
          $("audio-error").hidden = false;
          return;
        }
        payload = {
          enabled: true,
          mode: "selected",
          audio_type: _audioIgSelected.audio_type || $("audio-ig-type").value || "music",
          audio_id: _audioIgSelected.audio_id,
          title: _audioIgSelected.title || "",
          display_artist: _audioIgSelected.display_artist || "",
          preview_url: _audioIgSelected.preview_url || "",
          audio_volume: Number($("audio-ig-vol").value || 15),
          video_volume: 100,
        };
      } else {
        payload = {
          enabled: true,
          mode: "auto_trending",
          audio_type: $("audio-ig-type").value || "music",
          audio_volume: Number($("audio-ig-vol").value || 15),
          video_volume: 100,
        };
      }
      $("audio-save-ig-btn").disabled = true;
      try {
        await apiFetch(`/api/clips/${id}/instagram-audio`, { method: "POST", body: payload });
        toast("Saved Instagram audio setting");
        await refreshState();
      } catch (err) {
        $("audio-error").textContent = err.message;
        $("audio-error").hidden = false;
      } finally { $("audio-save-ig-btn").disabled = false; }
    });

    // Full iOS-Parity Mini-Edit Studio Modal (Library Clips)
    $("me-style-select")?.addEventListener("change", () => syncMiniEditStyleDesc(true));
    $("me-transition-preset")?.addEventListener("change", () => syncMiniEditTransitionDesc());
    $("me-drop-range")?.addEventListener("input", (e) => setMiniEditDropVal(e.target.value));
    $("me-drop-time")?.addEventListener("input", (e) => {
      const v = Number(e.target.value);
      if (Number.isFinite(v)) {
        if ($("me-drop-range")) $("me-drop-range").value = String(v);
        if ($("me-drop-val")) $("me-drop-val").textContent = `${v.toFixed(1)}s`;
      }
    });
    $("me-drop-auto-btn")?.addEventListener("click", () => setMiniEditDropVal(_miniEditSuggestedDrop));
    document.querySelectorAll("[data-me-nudge]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const cur = Number($("me-drop-time").value || _miniEditSuggestedDrop || 4.0);
        setMiniEditDropVal(cur + Number(btn.dataset.meNudge || 0));
      });
    });
    $("me-track-select")?.addEventListener("change", (e) => refreshMiniEditSongInfo(e.target.value, false));
    $("me-hook-music-vol")?.addEventListener("input", (e) => { $("me-hook-music-vol-val").textContent = `${e.target.value}%`; });
    $("me-edit-music-vol")?.addEventListener("input", (e) => { $("me-edit-music-vol-val").textContent = `${e.target.value}%`; });
    $("me-edit-clip-vol")?.addEventListener("input", (e) => { $("me-edit-clip-vol-val").textContent = `${e.target.value}%`; });
    document.querySelectorAll("[data-me-impact]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if ($("me-impact-text")) $("me-impact-text").value = btn.dataset.meImpact || "";
      });
    });
    $("me-revert-btn")?.addEventListener("click", async () => {
      const id = $("me-clip-id").value;
      if (!id) return;
      $("me-revert-btn").disabled = true;
      $("me-error").hidden = true;
      try {
        await apiFetch(`/api/clips/${id}/mini-edit`, { method: "POST", body: { remove: true } });
        toast("Reverted clip to original video!");
        $("modal-miniedit").close();
        await refreshState();
      } catch (err) {
        $("me-error").textContent = err.message || "Could not revert clip";
        $("me-error").hidden = false;
      } finally { $("me-revert-btn").disabled = false; }
    });
    $("miniedit-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const id = $("me-clip-id").value;
      if (!id) return;
      const trackId = $("me-track-select").value || null;
      const dropVal = Number($("me-drop-time").value);
      const songDropRaw = $("me-song-drop").value;
      const hookCap = ($("me-hook-caption").value || "").trim();
      const hookCapDur = Number($("me-hook-caption-dur").value || 6);
      const body = {
        style: $("me-style-select").value || "beat_drop",
        transition_preset: $("me-transition-preset")?.value || "auto",
        drop_time: Number.isFinite(dropVal) ? dropVal : undefined,
        track_id: trackId,
        song_drop_sec: trackId && songDropRaw !== "" && Number.isFinite(Number(songDropRaw)) ? Number(songDropRaw) : undefined,
        song_mode: $("me-song-mode").value === "drop_only" ? "drop_only" : "buildup",
        hook_music_volume: Number($("me-hook-music-vol").value),
        edit_music_volume: Number($("me-edit-music-vol").value),
        edit_clip_volume: Number($("me-edit-clip-vol").value),
        isolate_vocals: $("me-isolate-vocals").checked,
        impact_text: ($("me-impact-text").value || "").trim(),
        hook_caption: hookCap,
        hook_caption_duration: hookCap ? hookCapDur : undefined,
      };
      $("me-apply-btn").disabled = true;
      $("me-error").hidden = true;
      $("me-status-text").textContent = "Rendering Hook → Beat-Drop Mini-Edit on engine…";
      $("me-status-text").hidden = false;
      try {
        await apiFetch(`/api/clips/${id}/mini-edit`, { method: "POST", body });
        toast("⚡ Mini-Edit applied — clip updated in Library!");
        $("modal-miniedit").close();
        await refreshState();
      } catch (err) {
        $("me-error").textContent = err.message || "Mini-Edit failed";
        $("me-error").hidden = false;
        $("me-status-text").hidden = true;
      } finally { $("me-apply-btn").disabled = false; }
    });

    // Full iOS-Parity Studio Render Customizer Modal
    $("sr-me-enabled")?.addEventListener("change", (e) => {
      const on = e.target.checked;
      $("sr-me-fields").hidden = !on;
      if (on) analyzeStudioRenderDrop();
    });
    $("sr-me-style")?.addEventListener("change", (e) => {
      const meta = _miniEditPresetsCache.find((p) => p.id === e.target.value);
      if (meta) {
        if (typeof meta.default_music_vol === "number") {
          $("sr-me-mvol").value = String(meta.default_music_vol);
          $("sr-me-mvol-val").textContent = `${meta.default_music_vol}%`;
        }
        if (typeof meta.default_clip_vol === "number") {
          $("sr-me-cvol").value = String(meta.default_clip_vol);
          $("sr-me-cvol-val").textContent = `${meta.default_clip_vol}%`;
        }
      }
    });
    $("sr-me-auto-btn")?.addEventListener("click", () => analyzeStudioRenderDrop());
    document.querySelectorAll("[data-sr-nudge]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const curRaw = Number($("sr-me-drop").value);
        const cur = Number.isFinite(curRaw) ? curRaw : (_studioRenderSuggestedDrop || 4.0);
        const maxSr = Math.max(1.5, Math.round((_studioRenderMomentDuration - 0.5) * 10) / 10);
        const next = Math.max(1.0, Math.min(maxSr, Math.round((cur + Number(btn.dataset.srNudge || 0)) * 10) / 10));
        $("sr-me-drop").value = next.toFixed(1);
      });
    });
    $("sr-me-track")?.addEventListener("change", (e) => refreshStudioRenderSongInfo(e.target.value));
    $("sr-me-mvol")?.addEventListener("input", (e) => { $("sr-me-mvol-val").textContent = `${e.target.value}%`; });
    $("sr-me-cvol")?.addEventListener("input", (e) => { $("sr-me-cvol-val").textContent = `${e.target.value}%`; });
    $("studio-render-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const sid = $("sr-source-id").value;
      const mid = $("sr-moment-id").value;
      if (!sid || !mid) return;
      const src = (state.studioState?.sources || []).find((s) => s.id === sid);
      const m = (src?.moments || []).find((x) => x.id === mid);
      if (!src || !m) return;
      const hasTranscript = Boolean(src.transcript_count || src.cues?.length);

      const meOn = $("sr-me-enabled").checked;
      const capMode = $("sr-me-capmode").value || "hook_only";
      const payload = {
        moment_id: mid,
        editorial_review: true,
        captions: $("sr-captions").checked && hasTranscript,
        caption_style: $("sr-cap-style").value || "highlight_reveal",
        caption_density: $("sr-cap-density").value || "keywords",
        explicit_caption_style: true,
        framing_mode: $("sr-framing").value || "auto",
        fps: Number($("sr-fps").value || 60),
        zoom_cuts: $("sr-zoom").checked,
        auto_reframe: $("sr-reframe").checked,
        facecam_corner: $("sr-facecam").value || "auto",
        trim_silence: $("sr-trim").checked && hasTranscript,
        auto_send_to_library: $("sr-autosend").checked,
      };
      if (meOn) {
        const dropNum = Number($("sr-me-drop").value);
        const trackId = $("sr-me-track").value || null;
        const mVolNum = Number($("sr-me-mvol").value);
        const cVolNum = Number($("sr-me-cvol").value);
        payload.mini_edit = {
          enabled: true,
          style: $("sr-me-style").value || "beat_drop",
          transition_preset: $("sr-me-transition-preset")?.value || "auto",
          drop_time: Number.isFinite(dropNum) ? dropNum : undefined,
          track_id: trackId,
          song_drop_sec: trackId && typeof _studioRenderSongDrop === "number" ? _studioRenderSongDrop : undefined,
          song_mode: $("sr-me-song-mode").value === "drop_only" ? "drop_only" : "buildup",
          edit_music_volume: Number.isFinite(mVolNum) ? mVolNum : 85,
          edit_clip_volume: Number.isFinite(cVolNum) ? cVolNum : 35,
          hide_captions_after_drop: capMode === "hook_only",
          pure_no_captions: capMode === "none",
          impact_text: ($("sr-me-impact").value || "").trim(),
        };
      }

      $("sr-submit-btn").disabled = true;
      $("sr-error").hidden = true;
      try {
        if (m.feedback !== "keep") {
          await apiFetch(`/api/studio/${sid}/moments`, { method: "POST", body: { ...m, feedback: "keep" } });
        }
        await apiFetch(`/api/studio/${sid}/render`, { method: "POST", body: payload });
        toast(meOn ? "⚡ Custom Render + Mini-Edit started!" : "🎬 Custom Vertical Render started!");
        $("modal-studio-render").close();
        await loadAndRenderStudio();
      } catch (err) {
        $("sr-error").textContent = err.message || "Could not start render";
        $("sr-error").hidden = false;
      } finally { $("sr-submit-btn").disabled = false; }
    });

    // Add / Edit Manual Cut Modal (1-to-1 iOS Studio)
    $("manual-cut-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const sid = $("mc-source-id").value;
      const mid = $("mc-moment-id").value || "";
      const src = (state.studioState?.sources || []).find((s) => s.id === sid);
      const existing = mid ? (src?.moments || []).find((x) => x.id === mid) : null;
      const srcDur = Number(src?.info?.duration || 0);
      const start = Number($("mc-start").value);
      const end = Number($("mc-end").value);
      const hook = ($("mc-hook").value || "").trim();
      const rawCrop = $("mc-crop-x").value;
      const cropNum = rawCrop === "" ? 50 : Number(rawCrop);
      const cropX = Math.max(0, Math.min(100, Number.isFinite(cropNum) ? cropNum : 50));
      $("mc-error").hidden = true;
      if (!Number.isFinite(start) || !Number.isFinite(end) || start < 0 || (end - start) < 3 || (end - start) > 180) {
        $("mc-error").textContent = "Moment length must be between 3 and 180 seconds.";
        $("mc-error").hidden = false;
        return;
      }
      if (srcDur > 0 && end > srcDur + 0.05) {
        $("mc-error").textContent = `End time cannot exceed source length (${srcDur.toFixed(1)}s).`;
        $("mc-error").hidden = false;
        return;
      }
      if (!hook) {
        $("mc-error").textContent = "Enter a punchy hook / title for this cut.";
        $("mc-error").hidden = false;
        return;
      }
      const body = existing
        ? { ...existing, id: mid, start, end, hook, on_screen_hook: hook, crop_x: cropX, feedback: "keep" }
        : { start, end, hook, on_screen_hook: hook, crop_x: cropX, feedback: "keep" };
      $("mc-save-btn").disabled = true;
      try {
        await apiFetch(`/api/studio/${sid}/moments`, { method: "POST", body });
        toast(mid ? "Moment cut updated!" : "Manual cut added & kept!");
        $("modal-manual-cut").close();
        await loadAndRenderStudio(true);
      } catch (err) {
        $("mc-error").textContent = err.message || "Could not save cut";
        $("mc-error").hidden = false;
      } finally { $("mc-save-btn").disabled = false; }
    });

    // Schedule Modal
    document.querySelectorAll("[data-slot-time]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const t = btn.dataset.slotTime;
        const cur = $("sched-datetime").value || toSastDatetimeLocal();
        const datePart = cur.slice(0, 10);
        $("sched-datetime").value = `${datePart}T${t}`;
      });
    });
    $("schedule-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const id = $("sched-clip-id").value;
      const iso = sastLocalToUtcIso($("sched-datetime").value);
      if (!iso) return;
      try {
        await apiFetch(`/api/clips/${id}/schedule`, { method: "POST", body: { scheduled_at: iso } });
        await apiFetch(`/api/clips/${id}/delivery`, {
          method: "POST",
          body: { slot_at: iso, auto_ig: $("sched-auto-ig").checked },
        });
        $("modal-schedule").close();
        toast("Delivery slot saved");
        await refreshState();
      } catch (err) {
        $("sched-error").textContent = err.message;
        $("sched-error").hidden = false;
      }
    });
    $("sched-clear-btn").addEventListener("click", async () => {
      const id = $("sched-clip-id").value;
      try {
        await apiFetch(`/api/clips/${id}/delivery`, { method: "POST", body: { slot_at: null, auto_ig: false } });
        $("modal-schedule").close();
        toast("Slot cleared");
        await refreshState();
      } catch (err) { toast(err.message, true); }
    });

    // Mark Posted Modal
    $("mark-posted-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const id = $("mark-clip-id").value;
      const platform = $("mark-platform").value;
      const url = $("mark-url").value.trim();
      try {
        await apiFetch(`/api/clips/${id}/delivery`, {
          method: "POST",
          body: { platform, status: "posted", ...(url ? { url } : {}) },
        });
        $("modal-mark-posted").close();
        toast(`Marked posted on ${platform} ✓`);
        await refreshState();
      } catch (err) {
        $("mark-error").textContent = err.message;
        $("mark-error").hidden = false;
      }
    });

    // Switcher manage button
    $("switcher-manage-btn").addEventListener("click", () => {
      $("modal-switcher").close();
      switchTab("settings");
    });

    // Music Library Upload
    $("music-file-input").addEventListener("change", async (e) => {
      const files = Array.from(e.target.files || []);
      if (!files.length) return;
      $("music-upload-label").textContent = `Uploading ${files.length} track(s)…`;
      for (const f of files) {
        const fd = new FormData();
        fd.append("audio", f);
        try {
          await apiFetch("/api/music-library", { method: "POST", body: fd });
        } catch (err) { toast(err.message, true); }
      }
      $("music-upload-label").textContent = "Drop MP3 / WAV / M4A files here or click to offload";
      e.target.value = "";
      await loadMusicList();
      toast("Music library updated");
    });

    // Alerts Modal Tabs & Actions
    document.querySelectorAll("[data-alerts-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const t = btn.dataset.alertsTab;
        document.querySelectorAll("[data-alerts-tab]").forEach((b) => b.classList.toggle("active", b.dataset.alertsTab === t));
        $("alerts-pane-drops").hidden = t !== "drops";
        $("alerts-pane-setup").hidden = t !== "setup";
      });
    });
    $("alerts-check-now").addEventListener("click", async () => {
      $("alerts-check-now").disabled = true;
      try {
        const r = await apiFetch("/api/campaigns/alerts/check", { method: "POST", body: {} });
        if (r.state) { state.alertsState = r.state; renderAlertsModal(r.state); renderTopbar(); renderBadges(); }
        toast(r.new_count ? `Found ${r.new_count} new campaign(s)!` : "All caught up — no new campaigns right now.");
      } catch (err) { toast(err.message, true); }
      finally { $("alerts-check-now").disabled = false; }
    });
    $("alerts-test-ping").addEventListener("click", async () => {
      $("alerts-test-ping").disabled = true;
      try {
        const r = await apiFetch("/api/campaigns/alerts/test", { method: "POST", body: {} });
        toast(r.ok ? "Test alert sent!" : (r.error || "Check alert settings"), !r.ok);
      } catch (err) { toast(err.message, true); }
      finally { $("alerts-test-ping").disabled = false; }
    });
    $("alerts-pane-setup").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const st = await apiFetch("/api/campaigns/alerts", {
          method: "POST",
          body: {
            enabled: $("al-enabled").checked,
            interval_minutes: Number($("al-interval").value),
            min_rate: Number($("al-min-rate").value),
            push_enabled: $("al-push").checked,
            email_enabled: $("al-email").checked,
            email_to: $("al-email-to").value.trim(),
            skip_locked_vyro: $("al-skip-locked").checked,
          },
        });
        state.alertsState = st;
        renderAlertsModal(st);
        toast("Campaign alert settings saved");
      } catch (err) { toast(err.message, true); }
    });

    // Global delegated clicks (cards, buttons, studio, campaigns, analytics, modals)
    document.body.addEventListener("click", async (e) => {
      const rateBtn = e.target.closest("[data-rate-clip]");
      if (rateBtn) {
        e.stopPropagation();
        try {
          await apiFetch(`/api/clips/${rateBtn.dataset.rateClip}/rating`, {
            method: "POST",
            body: { rating: Number(rateBtn.dataset.rateVal) },
          });
          await refreshState(true);
        } catch (err) { toast(err.message, true); }
        return;
      }

      const prevEl = e.target.closest("[data-preview-clip]");
      if (prevEl) { openPreview(prevEl.dataset.previewClip); return; }

      const goDel = e.target.closest("[data-go-deliver]");
      if (goDel) { state.deliverFilter = "due"; switchTab("deliver"); return; }

      const editBtn = e.target.closest("[data-edit-clip]");
      if (editBtn) { openEditModal(editBtn.dataset.editClip); return; }

      const miniBtn = e.target.closest("[data-miniedit-clip]");
      if (miniBtn) { openMiniEditModal(miniBtn.dataset.minieditClip); return; }

      const audBtn = e.target.closest("[data-audio-clip]");
      if (audBtn) { openAudioModal(audBtn.dataset.audioClip); return; }

      const schedBtn = e.target.closest("[data-sched-clip]");
      if (schedBtn) { openScheduleModal(schedBtn.dataset.schedClip); return; }

      const markBtn = e.target.closest("[data-mark-open]");
      if (markBtn) { openMarkModal(markBtn.dataset.markOpen, markBtn.dataset.plat); return; }

      const copyCap = e.target.closest("[data-copy-caption]");
      if (copyCap) {
        const clip = (state.appState?.clips || []).find((c) => c.id === copyCap.dataset.copyCaption);
        if (!clip) return;
        const p = copyCap.dataset.plat;
        const txt = p === "instagram"
          ? clip.metadata?.instagram_title
          : p === "tiktok"
            ? clip.metadata?.tiktok_title
            : `${clip.metadata?.youtube_title || ""}\n\n${clip.metadata?.youtube_description || ""}`;
        copyText(txt || "", `${p.toUpperCase()} caption`);
        return;
      }

      const copyRaw = e.target.closest("[data-copy-raw]");
      if (copyRaw) { copyText(copyRaw.dataset.copyRaw, "Title"); return; }

      const postIg = e.target.closest("[data-post-ig]");
      if (postIg) {
        const id = postIg.dataset.postIg;
        if (!confirm("Publish this clip live to Instagram Reels right now?")) return;
        postIg.disabled = true;
        try {
          await apiFetch(`/api/clips/${id}/submit`, { method: "POST", body: { platforms: ["instagram"] } });
          toast("Instagram Reel upload started!");
          await refreshState();
        } catch (err) { toast(err.message, true); }
        finally { postIg.disabled = false; }
        return;
      }

      const postYt = e.target.closest("[data-post-yt]");
      if (postYt) {
        const id = postYt.dataset.postYt;
        if (!confirm("Upload this clip to YouTube Shorts right now?")) return;
        postYt.disabled = true;
        try {
          await apiFetch(`/api/clips/${id}/submit`, { method: "POST", body: { platforms: ["youtube"] } });
          toast("YouTube Shorts upload started!");
          await refreshState();
        } catch (err) { toast(err.message, true); }
        finally { postYt.disabled = false; }
        return;
      }

      const delClip = e.target.closest("[data-del-clip]");
      if (delClip) {
        if (!confirm("Remove this clip from CutVelo Library?")) return;
        try {
          await apiFetch(`/api/clips/${delClip.dataset.delClip}/remove`, { method: "POST", body: {} });
          toast("Clip removed");
          await refreshState();
        } catch (err) { toast(err.message, true); }
        return;
      }

      // Studio interactions
      const selSrc = e.target.closest("[data-select-source]");
      if (selSrc) { state.selectedSourceId = selSrc.dataset.selectSource; renderStudioUI(); return; }

      const autoPrep = e.target.closest("[data-studio-autoprep]");
      if (autoPrep) {
        try {
          await apiFetch(`/api/studio/${autoPrep.dataset.studioAutoprep}/auto-prepare`, { method: "POST", body: {} });
          toast("Auto-preparing viral hooks (AI + Scout)…");
          await loadAndRenderStudio();
        } catch (err) { toast(err.message, true); }
        return;
      }

      const sugAiBtn = e.target.closest("[data-studio-suggest-ai]");
      if (sugAiBtn) {
        sugAiBtn.disabled = true;
        try {
          const r = await apiFetch(`/api/studio/${sugAiBtn.dataset.studioSuggestAi}/suggest-ai`, { method: "POST", body: {} });
          toast(r.message || `Added ${r.added || 0} AI meaning-first picks`);
          await loadAndRenderStudio();
        } catch (err) { toast(err.message, true); }
        finally { sugAiBtn.disabled = false; }
        return;
      }

      const transBtn = e.target.closest("[data-studio-transcribe]");
      if (transBtn) {
        try {
          await apiFetch(`/api/studio/${transBtn.dataset.studioTranscribe}/transcribe`, { method: "POST", body: {} });
          toast("Transcription started…");
          await loadAndRenderStudio();
        } catch (err) { toast(err.message, true); }
        return;
      }

      const sugBtn = e.target.closest("[data-studio-suggest]");
      if (sugBtn) {
        try {
          const r = await apiFetch(`/api/studio/${sugBtn.dataset.studioSuggest}/suggest`, { method: "POST", body: { approach: "balanced" } });
          toast(r.message || `Added ${r.added || 0} story-arc hooks`);
          await loadAndRenderStudio();
        } catch (err) { toast(err.message, true); }
        return;
      }

      const delSrc = e.target.closest("[data-studio-del-src]");
      if (delSrc) {
        if (!confirm("Delete this Studio source?")) return;
        try {
          await apiFetch(`/api/studio/${delSrc.dataset.studioDelSrc}/delete`, { method: "POST", body: {} });
          state.selectedSourceId = null;
          toast("Source deleted");
          await loadAndRenderStudio();
        } catch (err) { toast(err.message, true); }
        return;
      }

      const hookAngleBtn = e.target.closest("[data-hook-angle]");
      if (hookAngleBtn && state.selectedSourceId) {
        const src = (state.studioState?.sources || []).find((s) => s.id === state.selectedSourceId);
        const m = (src?.moments || []).find((x) => x.id === hookAngleBtn.dataset.hookAngle);
        const angle = hookAngleBtn.dataset.angle;
        const opt = (m?.hook_options || []).find((o) => o.angle === angle);
        if (!m || !opt) return;
        try {
          const { cold_open: _dropStaleCo, ...restMoment } = m;
          await apiFetch(`/api/studio/${state.selectedSourceId}/moments`, {
            method: "POST",
            body: {
              ...restMoment,
              selected_hook_angle: opt.angle,
              on_screen_hook: opt.on_screen_hook,
              spoken_hook: opt.spoken_hook,
              hook: opt.on_screen_hook,
            },
          });
          await loadAndRenderStudio(true);
        } catch (err) { toast(err.message, true); }
        return;
      }

      const flashBtn = e.target.closest("[data-toggle-flash]");
      if (flashBtn && state.selectedSourceId) {
        const src = (state.studioState?.sources || []).find((s) => s.id === state.selectedSourceId);
        const m = (src?.moments || []).find((x) => x.id === flashBtn.dataset.toggleFlash);
        if (!m) return;
        const hookOpts = Array.isArray(m.hook_options) ? m.hook_options : [];
        const activeOpt = hookOpts.find((o) => o.angle === m.selected_hook_angle) || hookOpts[0] || null;
        const sp = m.splice_recommendation || activeOpt?.splice_recommendation || {};
        const curCo = m.cold_open && typeof m.cold_open === "object" ? m.cold_open : {};
        const nextOn = !Boolean(curCo.enabled);
        try {
          await apiFetch(`/api/studio/${state.selectedSourceId}/moments`, {
            method: "POST",
            body: {
              ...m,
              cold_open: {
                enabled: nextOn,
                cold_open_start: sp.clip_rel_start,
                cold_open_end: sp.clip_rel_end,
                teaser_text: m.on_screen_hook || activeOpt?.on_screen_hook || m.hook || "",
                sfx_style: curCo.sfx_style || "whoosh_snap",
              },
            },
          });
          toast(nextOn ? "Flash hook splice enabled" : "Flash hook splice disabled (clean cold open)");
          await loadAndRenderStudio(true);
        } catch (err) { toast(err.message, true); }
        return;
      }

      const reframeBtn = e.target.closest("[data-reframe-moment]");
      if (reframeBtn && state.selectedSourceId) {
        const src = (state.studioState?.sources || []).find((s) => s.id === state.selectedSourceId);
        const m = (src?.moments || []).find((x) => x.id === reframeBtn.dataset.reframeMoment);
        if (!m) return;
        reframeBtn.disabled = true;
        try {
          const r = await apiFetch(`/api/studio/${state.selectedSourceId}/auto-reframe`, {
            method: "POST",
            body: { start: m.start, end: m.end },
          });
          await apiFetch(`/api/studio/${state.selectedSourceId}/moments`, {
            method: "POST",
            body: { ...m, crop_x: Math.round(Number(r.crop_x ?? 50)) },
          });
          toast(`Active speaker centered at ${Math.round(Number(r.crop_x ?? 50))}%`);
          await loadAndRenderStudio(true);
        } catch (err) { toast(err.message, true); }
        finally { reframeBtn.disabled = false; }
        return;
      }

      const delMomBtn = e.target.closest("[data-delete-moment]");
      if (delMomBtn && state.selectedSourceId) {
        const sid = state.selectedSourceId;
        const mid = delMomBtn.dataset.deleteMoment;
        const src = (state.studioState?.sources || []).find((s) => s.id === sid);
        if (src && Array.isArray(src.moments)) {
          src.moments = src.moments.filter((x) => x.id !== mid);
          renderStudioUI();
        }
        try {
          await apiFetch(`/api/studio/${sid}/moments/${encodeURIComponent(mid)}/delete`, {
            method: "POST",
            body: {},
          });
          toast("Moment deleted");
          await loadAndRenderStudio(true);
        } catch (err) {
          toast(err.message, true);
          await loadAndRenderStudio(true);
        }
        return;
      }

      const prevMom = e.target.closest("[data-preview-moment]");
      if (prevMom && state.selectedSourceId) {
        const src = (state.studioState?.sources || []).find((s) => s.id === state.selectedSourceId);
        const m = (src?.moments || []).find((x) => x.id === prevMom.dataset.previewMoment);
        if (m) openMomentPreview(state.selectedSourceId, m);
        return;
      }

      const promptChip = e.target.closest("[data-prompt-preset]");
      if (promptChip) {
        const inp = $("studio-prompt-input");
        if (inp) {
          inp.value = promptChip.dataset.promptPreset || "";
          try { localStorage.setItem("cutvelo_studio_prompt", inp.value); } catch {}
        }
        return;
      }

      const runPromptBtn = e.target.closest("[data-run-prompt-clips]");
      if (runPromptBtn && state.selectedSourceId) {
        const prompt = ($("studio-prompt-input")?.value || "").trim();
        if (prompt.length < 3) {
          toast("Describe the clip you want (at least a few words).", true);
          return;
        }
        const clipCount = Number($("studio-prompt-count")?.value || 3);
        const autoRender = $("studio-prompt-autorender") ? $("studio-prompt-autorender").checked : true;
        const chosenFraming = $("studio-framing-mode")?.value || localStorage.getItem("cutvelo_studio_framing_mode") || "auto";
        const normFm = chosenFraming === "blended_full" ? "fit" : chosenFraming;
        try {
          localStorage.setItem("cutvelo_studio_prompt", prompt);
          localStorage.setItem("cutvelo_studio_prompt_count", String(clipCount));
          localStorage.setItem("cutvelo_studio_prompt_autorender", autoRender ? "1" : "0");
        } catch {}
        runPromptBtn.disabled = true;
        try {
          const payload = {
            prompt,
            clip_count: clipCount,
            auto_render: autoRender,
            auto_send_to_library: autoRender,
            captions: true,
            fps: 60,
          };
          if (normFm && normFm !== "auto") payload.framing_mode = normFm;
          await apiFetch(`/api/studio/${state.selectedSourceId}/prompt-clips`, { method: "POST", body: payload });
          toast(autoRender
            ? "✨ Gemini × Groq × Scout Co-Director started — finding clips & rendering on this PC!"
            : "✨ Gemini × Groq × Scout Co-Director started — building hooks for review!");
          await loadAndRenderStudio();
        } catch (err) {
          toast(err.message, true);
          runPromptBtn.disabled = false;
        }
        return;
      }

      const addMcBtn = e.target.closest("[data-add-manual-cut]");
      if (addMcBtn) {
        openManualCutModal(addMcBtn.dataset.addManualCut, null);
        return;
      }

      const custBtn = e.target.closest("[data-customize-moment]");
      if (custBtn && state.selectedSourceId) {
        openStudioRenderModal(state.selectedSourceId, custBtn.dataset.customizeMoment);
        return;
      }

      const editMomBtn = e.target.closest("[data-edit-moment]");
      if (editMomBtn && state.selectedSourceId) {
        const src = (state.studioState?.sources || []).find((s) => s.id === state.selectedSourceId);
        const m = (src?.moments || []).find((x) => x.id === editMomBtn.dataset.editMoment);
        if (m) openManualCutModal(state.selectedSourceId, m);
        return;
      }

      const rendBtn = e.target.closest("[data-render-moment]");
      if (rendBtn && state.selectedSourceId) {
        const src = (state.studioState?.sources || []).find((s) => s.id === state.selectedSourceId);
        const m = (src?.moments || []).find((x) => x.id === rendBtn.dataset.renderMoment);
        if (!m) return;
        const chosenStyle = $("studio-caption-style")?.value || localStorage.getItem("cutvelo_studio_caption_style") || "highlight_reveal";
        const chosenDensity = $("studio-caption-density")?.value || localStorage.getItem("cutvelo_studio_caption_density") || "keywords";
        const rawFraming = $("studio-framing-mode")?.value || localStorage.getItem("cutvelo_studio_framing_mode") || "auto";
        const chosenFraming = rawFraming === "blended_full" ? "fit" : rawFraming;
        const chosenReframe = $("studio-auto-reframe") ? $("studio-auto-reframe").checked : (localStorage.getItem("cutvelo_studio_auto_reframe") !== "0");
        const chosenTrim = $("studio-trim-silence") ? $("studio-trim-silence").checked : (localStorage.getItem("cutvelo_studio_trim_silence") === "1");
        try {
          // Auto-save moment as keep behind the scenes (no Keep button needed)
          if (m.feedback !== "keep") {
            await apiFetch(`/api/studio/${state.selectedSourceId}/moments`, { method: "POST", body: { ...m, feedback: "keep" } });
          }
          await apiFetch(`/api/studio/${state.selectedSourceId}/render`, {
            method: "POST",
            body: {
              moment_id: m.id,
              editorial_review: true,
              captions: Boolean(src?.transcript_count || src?.cues?.length),
              caption_style: chosenStyle,
              caption_density: chosenDensity,
              framing_mode: chosenFraming,
              explicit_caption_style: true,
              auto_reframe: chosenReframe,
              trim_silence: chosenTrim && Boolean(src?.transcript_count || src?.cues?.length),
              auto_send_to_library: true,
              fps: 60,
            },
          });
          toast("⚡ 1-Tap Render started — auto-sending straight to Library!");
          await loadAndRenderStudio();
        } catch (err) { toast(err.message, true); }
        return;
      }

      const sendEx = e.target.closest("[data-send-export]");
      if (sendEx && state.selectedSourceId) {
        try {
          const src = (state.studioState?.sources || []).find((s) => s.id === state.selectedSourceId);
          const ex = (src?.exports || []).find((x) => x.id === sendEx.dataset.sendExport);
          const prefVar = (ex?.variants && ex.variants[0]) || "crop";
          await apiFetch(`/api/studio/${state.selectedSourceId}/exports/${sendEx.dataset.sendExport}/${encodeURIComponent(prefVar)}/send`, { method: "POST", body: {} });
          toast("Sent vertical clip to Library!");
          await refreshState();
          await loadAndRenderStudio(true);
        } catch (err) { toast(err.message, true); }
        return;
      }

      const cancelEx = e.target.closest("[data-cancel-export]");
      if (cancelEx && state.selectedSourceId) {
        try {
          await apiFetch(`/api/studio/${state.selectedSourceId}/exports/${cancelEx.dataset.cancelExport}/cancel`, { method: "POST", body: {} });
          toast("Render cancelled");
          await loadAndRenderStudio(true);
        } catch (err) { toast(err.message, true); }
        return;
      }

      const retryEx = e.target.closest("[data-retry-export]");
      if (retryEx && state.selectedSourceId) {
        try {
          await apiFetch(`/api/studio/${state.selectedSourceId}/exports/${retryEx.dataset.retryExport}/retry`, { method: "POST", body: {} });
          toast("Retrying render…");
          await loadAndRenderStudio();
        } catch (err) { toast(err.message, true); }
        return;
      }

      const delEx = e.target.closest("[data-del-export]");
      if (delEx && state.selectedSourceId) {
        try {
          await apiFetch(`/api/studio/${state.selectedSourceId}/exports/${delEx.dataset.delExport}/delete`, { method: "POST", body: {} });
          toast("Export deleted");
          await loadAndRenderStudio(true);
        } catch (err) { toast(err.message, true); }
        return;
      }

      const goStudioBtn = e.target.closest("[data-go-studio]");
      if (goStudioBtn) {
        $("modal-campaign").close();
        switchTab("studio");
        loadAndRenderStudio();
        return;
      }

      const pullCampBtn = e.target.closest("[data-pull-camp-footage]");
      if (pullCampBtn) {
        pullCampaignFootage(pullCampBtn.dataset.pullCampFootage, pullCampBtn.dataset.campTitle || "", false);
        return;
      }

      const grabBriefBtn = e.target.closest("[data-grab-brief-url]");
      if (grabBriefBtn) {
        const cid = grabBriefBtn.dataset.grabBriefUrl;
        const inp = $(`camp-brief-url-${cid}`);
        const url = (inp?.value || "").trim();
        if (!url) { toast("Paste a Google Doc, Drive folder, Notion, or Frame.io link first.", true); return; }
        grabBriefBtn.disabled = true;
        const stEl = $(`camp-pull-status-${cid}`);
        if (stEl) { stEl.textContent = "Grabbing files & rules from link…"; stEl.style.color = "var(--accent)"; stEl.hidden = false; }
        try {
          const res = await apiFetch(`/api/campaigns/${encodeURIComponent(cid)}/import-brief`, {
            method: "POST",
            body: { url, replace: false },
          });
          const [detail, filesRes] = await Promise.all([
            apiFetch(`/api/campaigns/${encodeURIComponent(cid)}`),
            apiFetch(`/api/campaigns/${encodeURIComponent(cid)}/files`).catch(() => ({ files: res.files || [] })),
          ]);
          const merged = mergeCampaignFiles(res.files || [], filesRes?.files || []);
          if ($("modal-campaign")?.open) {
            $("camp-modal-body").innerHTML = renderCampaignDetailHtml(detail, merged);
          } else if (state.campMode === "pinned") {
            $("pinned-detail-box").innerHTML = `<div class="panel-card">${renderCampaignDetailHtml(detail, merged)}</div>`;
          }
          toast(`Grabbed ${merged.length} file(s) & rules!`);
        } catch (err) {
          if (stEl) { stEl.textContent = err.message || "Could not grab link"; stEl.style.color = "var(--danger)"; stEl.hidden = false; }
          toast(err.message || "Could not grab link", true);
        } finally {
          grabBriefBtn.disabled = false;
        }
        return;
      }

      // Campaigns interactions
      const openCamp = e.target.closest("[data-open-camp]");
      if (openCamp) {
        const cid = openCamp.dataset.openCamp;
        if (!cid) return;
        $("modal-alerts").close();
        $("camp-modal-title").textContent = "Loading brief…";
        $("camp-modal-body").innerHTML = `<p class="muted">Fetching campaign details &amp; files…</p>`;
        $("modal-campaign").showModal();
        try {
          const [detail, filesRes] = await Promise.all([
            apiFetch(`/api/campaigns/${encodeURIComponent(cid)}`),
            apiFetch(`/api/campaigns/${encodeURIComponent(cid)}/files`).catch(() => ({ files: [] })),
          ]);
          const title = detail.data?.title || "Campaign Details";
          $("camp-modal-title").textContent = title;
          $("camp-modal-body").innerHTML = renderCampaignDetailHtml(detail, filesRes?.files || []);
          if (localStorage.getItem("cutvelo_auto_dl_campaign") === "1") {
            pullCampaignFootage(cid, title, true);
          }
        } catch (err) {
          $("camp-modal-body").innerHTML = `<p class="error-text">${esc(err.message)}</p>`;
        }
        return;
      }

      const pinCamp = e.target.closest("[data-pin-camp]");
      if (pinCamp) {
        const id = pinCamp.dataset.pinCamp;
        const title = pinCamp.dataset.campTitle || id;
        state.pinnedCampaign = { id, title };
        try { localStorage.setItem(PINNED_KEY, JSON.stringify(state.pinnedCampaign)); } catch {}
        try {
          await apiFetch("/api/settings", { method: "POST", body: { active_campaign_id: id, active_campaign_title: title } });
        } catch {}
        syncPinnedFromServer();
        renderCampaignsUI();
        toast(`Pinned active campaign: ${title}`);
        return;
      }

      const scoutCamp = e.target.closest("[data-scout-camp]");
      if (scoutCamp) {
        $("modal-campaign").close();
        state.campMode = "scout";
        switchTab("campaigns");
        const title = scoutCamp.dataset.campTitle || "";
        $("scout-query").value = title;
        runScout(title);
        return;
      }

      const impFoot = e.target.closest("[data-import-footage]");
      if (impFoot) {
        const url = impFoot.dataset.importFootage;
        const campId = impFoot.dataset.campId || "";
        $("modal-campaign").close();
        switchTab("studio");
        $("studio-url-input").value = url;
        if (campId) $("studio-campaign-select").value = campId;
        toast("Importing campaign file into Studio automatically…");
        try {
          const imp = await apiFetch("/api/studio/sources/import-url", {
            method: "POST",
            body: { url, campaign_id: campId || undefined, auto_find: true },
          });
          if (imp.id || imp.source_id) state.selectedSourceId = imp.id || imp.source_id;
          await loadAndRenderStudio();
        } catch (err) {
          toast(err.message || "Could not auto-import campaign file", true);
        }
        return;
      }

      const scoutImp = e.target.closest("[data-scout-import]");
      if (scoutImp) {
        const url = scoutImp.dataset.scoutImport;
        scoutImp.disabled = true;
        try {
          const imp = await apiFetch("/api/studio/sources/import-url", {
            method: "POST",
            body: { url, auto_find: true },
          });
          if (imp.id || imp.source_id) state.selectedSourceId = imp.id || imp.source_id;
          switchTab("studio");
          toast("Imported Scout clip into Studio — transcribing & analyzing automatically!");
          await loadAndRenderStudio();
        } catch (err) {
          toast(err.message || "Could not import Scout clip", true);
        } finally {
          scoutImp.disabled = false;
        }
        return;
      }

      const noisyDet = e.target.closest("[data-noisy-detail]");
      if (noisyDet) {
        openNoisyModal(noisyDet.dataset.noisyDetail);
        return;
      }

      const noisyImp = e.target.closest("[data-noisy-import-song]");
      if (noisyImp) {
        await importNoisySong(noisyImp.dataset.noisyImportSong, noisyImp);
        return;
      }

      // Quick Switch / Settings Account actions
      const qsw = e.target.closest("[data-quick-switch], [data-select-acc]");
      if (qsw) {
        const plat = qsw.dataset.quickSwitch || qsw.dataset.selectAcc;
        const id = qsw.dataset.accId;
        try {
          await apiFetch(`/api/connections/${plat}/select`, { method: "POST", body: { id } });
          toast(`Switched active ${plat} channel`);
          $("modal-switcher").close();
          await refreshState();
        } catch (err) { toast(err.message, true); }
        return;
      }

      const disc = e.target.closest("[data-disc-acc]");
      if (disc) {
        const plat = disc.dataset.discAcc;
        const id = disc.dataset.accId;
        if (!confirm(`Disconnect this ${plat} account?`)) return;
        try {
          await apiFetch(`/api/connections/${plat}/disconnect`, { method: "POST", body: { id } });
          toast(`Disconnected ${plat} account`);
          await refreshState();
        } catch (err) { toast(err.message, true); }
        return;
      }

      const delTrack = e.target.closest("[data-del-track]");
      if (delTrack) {
        try {
          await apiFetch(`/api/music-library/${delTrack.dataset.delTrack}/delete`, { method: "POST", body: {} });
          await loadMusicList();
          toast("Track deleted");
        } catch (err) { toast(err.message, true); }
        return;
      }

      const anDel = e.target.closest("[data-an-del]");
      if (anDel) {
        if (!confirm("Remove this post from Analytics tracking?")) return;
        try {
          await apiFetch(`/api/analytics/${state.analyticsPlat}/delete`, {
            method: "POST",
            body: { clip_id: anDel.dataset.anDel || undefined, video_id: anDel.dataset.anVid || undefined },
          });
          toast("Removed from analytics");
          await loadAndRenderAnalytics();
        } catch (err) { toast(err.message, true); }
        return;
      }
    });

    // Delegated submit for Campaign Rules form inside modal/pinned view
    document.body.addEventListener("submit", async (e) => {
      const form = e.target.closest("[data-save-camp-rules]");
      if (!form) return;
      e.preventDefault();
      const cid = form.dataset.saveCampRules;
      const text = form.querySelector('[name="rules_text"]').value;
      const complete = form.querySelector('[name="complete"]').checked;
      try {
        await apiFetch(`/api/campaigns/${encodeURIComponent(cid)}/instructions`, {
          method: "POST",
          body: { text, complete },
        });
        toast("Campaign rules saved to CutVelo Cloud ✓");
      } catch (err) { toast(err.message, true); }
    });
  }

  async function startOAuth(platform) {
    try {
      const res = await apiFetch(`/api/connections/${platform}/start`, {
        method: "POST",
        body: { return_url: "/app" },
      });
      if (res.url) window.open(res.url, "_blank", "noopener,noreferrer");
      toast(`Opened ${platform} OAuth sign-in`);
    } catch (err) { toast(err.message, true); }
  }

  // ---------- Init ----------
  document.addEventListener("change", async (e) => {
    const docInp = e.target.closest("[data-upload-camp-doc]");
    if (!docInp || !docInp.files?.[0]) return;
    const cid = docInp.dataset.uploadCampDoc;
    const file = docInp.files[0];
    const stEl = $(`camp-pull-status-${cid}`);
    if (stEl) { stEl.textContent = `Extracting rules & files from ${file.name}…`; stEl.style.color = "var(--accent)"; stEl.hidden = false; }
    try {
      const fd = new FormData();
      fd.append("file", file);
      const res = await apiFetch(`/api/campaigns/${encodeURIComponent(cid)}/document`, { method: "POST", body: fd });
      const [detail, filesRes] = await Promise.all([
        apiFetch(`/api/campaigns/${encodeURIComponent(cid)}`),
        apiFetch(`/api/campaigns/${encodeURIComponent(cid)}/files`).catch(() => ({ files: res.files || [] })),
      ]);
      const merged = mergeCampaignFiles(res.files || [], filesRes?.files || []);
      if ($("modal-campaign")?.open) {
        $("camp-modal-body").innerHTML = renderCampaignDetailHtml(detail, merged);
      } else if (state.campMode === "pinned") {
        $("pinned-detail-box").innerHTML = `<div class="panel-card">${renderCampaignDetailHtml(detail, merged)}</div>`;
      }
      toast(`Extracted ${merged.length} file(s) & rules from ${file.name}!`);
    } catch (err) {
      if (stEl) { stEl.textContent = err.message || "Could not read file"; stEl.style.color = "var(--danger)"; stEl.hidden = false; }
      toast(err.message || "Could not read file", true);
    } finally {
      docInp.value = "";
    }
  });

  const _autoPulledCampaigns = new Set();
  async function pullCampaignFootage(campId, campTitle, isAuto = false) {
    if (!campId) return;
    if (isAuto && _autoPulledCampaigns.has(campId)) return;
    const stEl = $(`camp-pull-status-${campId}`);
    const showSt = (msg, isErr = false) => {
      if (stEl) {
        stEl.textContent = msg;
        stEl.style.color = isErr ? "var(--danger)" : "var(--accent)";
        stEl.hidden = false;
      }
    };
    showSt("Discovering Frame.io / Drive / YouTube campaign footage…");
    try {
      // Check live crawled /files first (matches iOS), then fall back to saved /sources
      const filesRes = await apiFetch(`/api/campaigns/${encodeURIComponent(campId)}/files`).catch(() => ({ files: [] }));
      const crawled = (filesRes.files || []).filter((f) => f && f.url && f.importable !== false);
      let bestUrl = "";
      let bestTitle = campTitle || "campaign footage";
      if (crawled.length) {
        const pick =
          crawled.find((f) => f.kind === "frameio") ||
          crawled.find((f) => f.kind === "drive") ||
          crawled.find((f) => f.kind === "youtube") ||
          crawled[0];
        bestUrl = pick.url;
        bestTitle = pick.label || bestTitle;
      } else {
        const res = await apiFetch(`/api/studio/campaigns/${encodeURIComponent(campId)}/sources`).catch(() => ({ sources: [] }));
        const list = (res.sources || []).filter((s) => s.downloadable && s.url);
        if (list.length) {
          const best = list.find((s) => s.kind === "frameio_share") || list[0];
          bestUrl = best.url;
          bestTitle = best.title || bestTitle;
        }
      }
      if (!bestUrl) {
        if (!isAuto) showSt("No direct footage link yet — paste the campaign's Drive/Doc/Frame.io link above and click Grab Files & Rules.", true);
        else if (stEl) stEl.hidden = true;
        return;
      }
      _autoPulledCampaigns.add(campId);
      showSt(`Downloading "${bestTitle}" into Studio…`);
      const imp = await apiFetch("/api/studio/sources/import-url", {
        method: "POST",
        body: { url: bestUrl, campaign_id: campId, auto_find: true },
      });
      state.selectedSourceId = imp.id || imp.source_id || state.selectedSourceId;
      showSt("✓ Grabbed into Studio! Transcribing & finding clips in the background.");
      toast(`Grabbed "${bestTitle}" into Studio!`);
      loadAndRenderStudio(true);
    } catch (err) {
      if (String(err.message || "").toLowerCase().includes("already in clip studio")) {
        showSt("✓ Footage is already loaded in Studio.");
      } else if (!isAuto) {
        showSt(err.message || "Could not grab campaign footage", true);
        toast(err.message || "Could not grab campaign footage", true);
      }
    }
  }

  const CONTENT_NICHES_FALLBACK = [
    { id: "anime_edits", key: "anime_edits", label: "Anime Edits", short: "Anime", color: "#A855F7" },
    { id: "movies_cinema", key: "movies_cinema", label: "Movies & Cinema", short: "Movies", color: "#38BDF8" },
    { id: "gaming_streamers", key: "gaming_streamers", label: "Gaming & Streamers", short: "Gaming", color: "#A3FF12" },
    { id: "podcasts_interviews", key: "podcasts_interviews", label: "Podcasts & Clips", short: "Podcasts", color: "#34D399" },
    { id: "campaigns_brands", key: "campaigns_brands", label: "Campaigns & Rewards", short: "Campaigns", color: "#F59E0B" },
    { id: "sports_fitness", key: "sports_fitness", label: "Sports & Fitness", short: "Sports", color: "#F43F5E" },
    { id: "comedy_memes", key: "comedy_memes", label: "Comedy & Memes", short: "Comedy", color: "#FB923C" },
    { id: "music_lifestyle", key: "music_lifestyle", label: "Music & Lifestyle", short: "Lifestyle", color: "#EC4899" },
    { id: "general", key: "general", label: "Mixed / General", short: "Mixed", color: "#94A3B8" },
  ];

  function nicheInfo(id, catalog) {
    const k = String(id || "general");
    const list = catalog && catalog.length ? catalog : CONTENT_NICHES_FALLBACK;
    const hit = list.find((n) => (n.id || n.key) === k);
    return hit ? { ...hit, id: hit.id || hit.key, key: hit.id || hit.key } : { id: k, key: k, label: k, short: k, color: "#94A3B8" };
  }

  function fmtClipCategory(key, clip) {
    if (clip && clip.content_short) return clip.content_short;
    return nicheInfo(key).short || nicheInfo(key).label;
  }

  function clipCatPillHtml(c) {
    const col = c.content_color || nicheInfo(c.content_category).color || "#94A3B8";
    return `<button type="button" class="clip-cat-pill" style="color:${esc(col)};border-color:${esc(col)}66;background:${esc(col)}1f" data-cat-clip="${esc(c.id)}" title="Content type: ${esc(c.content_label || "")} — click to change & auto-route">● ${esc(fmtClipCategory(c.content_category, c))}</button>`;
  }

  function initIosParityFeatures() {
    // 1. Preview modal end-time auto-pause + Replay Moment button
    const prevVid = $("preview-video");
    if (prevVid) {
      prevVid.addEventListener("timeupdate", () => {
        if (previewMomentBounds && prevVid.currentTime >= previewMomentBounds.end) {
          prevVid.pause();
        }
      });
    }
    const replayBtn = $("preview-replay-btn");
    if (replayBtn && prevVid) {
      replayBtn.addEventListener("click", () => {
        if (!previewMomentBounds) return;
        try { prevVid.currentTime = previewMomentBounds.start; } catch {}
        prevVid.play().catch(() => {});
      });
    }

    // 2. Persist Studio render settings & Auto-Download Campaign Footage toggle
    document.addEventListener("change", (e) => {
      if (e.target && e.target.id === "studio-caption-style") {
        try { localStorage.setItem("cutvelo_studio_caption_style", e.target.value); } catch {}
      }
      if (e.target && e.target.id === "studio-caption-density") {
        try { localStorage.setItem("cutvelo_studio_caption_density", e.target.value); } catch {}
      }
      if (e.target && e.target.id === "studio-framing-mode") {
        try { localStorage.setItem("cutvelo_studio_framing_mode", e.target.value); } catch {}
      }
      if (e.target && e.target.id === "studio-auto-reframe") {
        try { localStorage.setItem("cutvelo_studio_auto_reframe", e.target.checked ? "1" : "0"); } catch {}
      }
      if (e.target && e.target.id === "studio-trim-silence") {
        try { localStorage.setItem("cutvelo_studio_trim_silence", e.target.checked ? "1" : "0"); } catch {}
      }
      if (e.target && (e.target.id === "set-auto-dl-campaign" || e.target.matches("[data-toggle-auto-dl]"))) {
        const on = Boolean(e.target.checked);
        try { localStorage.setItem("cutvelo_auto_dl_campaign", on ? "1" : "0"); } catch {}
        if ($("set-auto-dl-campaign")) $("set-auto-dl-campaign").checked = on;
        document.querySelectorAll("[data-toggle-auto-dl]").forEach((cb) => { cb.checked = on; });
        toast(on ? "Auto-Download Campaign Footage enabled" : "Auto-Download Campaign Footage disabled");
      }
    });
    if ($("set-auto-dl-campaign")) {
      $("set-auto-dl-campaign").checked = localStorage.getItem("cutvelo_auto_dl_campaign") === "1";
    }

    // 3. Campaigns: CutVelo Exclusive dropdown + iOS-parity 3rd-Party Disclaimer Modal & Banner
    const CAMP_DISCLAIMER_KEY = "cutvelo_campaigns_disclaimer_ack_v1";
    function openCampaignDisclaimerModal() {
      const dlg = $("modal-campaign-disclaimer");
      if (dlg && !dlg.open) dlg.showModal();
    }
    function maybeShowCampaignDisclaimer() {
      try {
        if (localStorage.getItem(CAMP_DISCLAIMER_KEY) === "true") return;
      } catch {}
      const tour = $("cv-tour");
      const onboard = $("cv-onboard");
      const gate = $("auth-gate");
      if ((tour && !tour.hidden) || (onboard && !onboard.hidden) || (gate && !gate.hidden)) return;
      openCampaignDisclaimerModal();
    }
    window.CutVeloMaybeShowCampaignDisclaimer = maybeShowCampaignDisclaimer;
    if (state.tab === "campaigns") {
      setTimeout(maybeShowCampaignDisclaimer, 240);
    }
    $("camp-disclaimer-open")?.addEventListener("click", openCampaignDisclaimerModal);
    $("camp-disclaimer-toolbar-btn")?.addEventListener("click", openCampaignDisclaimerModal);
    $("camp-disclaimer-ack")?.addEventListener("click", () => {
      try { localStorage.setItem(CAMP_DISCLAIMER_KEY, "true"); } catch {}
      const dlg = $("modal-campaign-disclaimer");
      if (dlg && dlg.open) dlg.close();
    });
    $("camp-cutvelo-btn")?.addEventListener("click", () => {
      const dd = $("camp-cutvelo-dropdown");
      if (dd) dd.hidden = !dd.hidden;
    });
    $("camp-cutvelo-close")?.addEventListener("click", () => {
      const dd = $("camp-cutvelo-dropdown");
      if (dd) dd.hidden = true;
    });
    if ($("camp-disclaimer-banner")) {
      try {
        if (localStorage.getItem("cutvelo_camp_disclaimer_dismissed") === "1") {
          $("camp-disclaimer-banner").hidden = true;
        }
      } catch {}
    }
    $("camp-disclaimer-dismiss")?.addEventListener("click", () => {
      if ($("camp-disclaimer-banner")) $("camp-disclaimer-banner").hidden = true;
      try { localStorage.setItem("cutvelo_camp_disclaimer_dismissed", "1"); } catch {}
    });

    // 4. Analytics: RPM Earnings Estimator
    const rpmInput = $("an-rpm-input");
    if (rpmInput) {
      try {
        const savedRpm = localStorage.getItem("cutvelo_an_rpm");
        if (savedRpm !== null && savedRpm !== "") rpmInput.value = savedRpm;
      } catch {}
      const onRpmChange = () => {
        try { localStorage.setItem("cutvelo_an_rpm", rpmInput.value); } catch {}
        updateAnalyticsEarnings();
      };
      rpmInput.addEventListener("input", onRpmChange);
      rpmInput.addEventListener("change", onRpmChange);
    }

    // 5. Settings: TikTok Read-Only Connect / Disconnect
    $("set-connect-tiktok")?.addEventListener("click", async () => {
      const btn = $("set-connect-tiktok");
      btn.disabled = true;
      try {
        const res = await apiFetch("/api/connections/tiktok/start", {
          method: "POST",
          body: {},
        });
        if (res.url) {
          window.open(res.url, "_blank", "noopener");
          toast("Opened TikTok authorization in a new tab");
        } else {
          toast(res.error || "TikTok Login Kit is not configured on this server yet", true);
        }
      } catch (err) {
        toast(err.message || "Could not start TikTok connection", true);
      } finally {
        btn.disabled = false;
      }
    });
    $("set-disconnect-tiktok")?.addEventListener("click", async () => {
      try {
        await apiFetch("/api/connections/tiktok/disconnect", { method: "POST" });
        toast("Disconnected TikTok Read-Only Analytics");
        renderSettings();
      } catch (err) {
        toast(err.message || "Could not disconnect TikTok", true);
      }
    });

    // 6. Clip Content Type Quick Modal (#modal-content-category)
    let activeCatClipId = null;
    document.addEventListener("click", async (e) => {
      const catBtn = e.target.closest("[data-cat-clip]");
      if (catBtn) {
        const cid = catBtn.dataset.catClip;
        const clip = (state.appState?.clips || []).find((c) => c.id === cid);
        if (!clip) return;
        activeCatClipId = cid;
        const curCat = String(clip.content_category || "general").toLowerCase();
        $("cat-modal-clip-title").textContent = clip.metadata?.youtube_title || clip.metadata?.title || clip.filename || "Clip";
        $("cat-modal-grid").innerHTML = CONTENT_NICHES_FALLBACK.map((n) => `
          <button type="button" class="cat-niche-btn ${n.id === curCat ? "active" : ""}" data-pick-cat="${esc(n.id)}">
            <span style="width:8px;height:8px;border-radius:50%;background:${esc(n.color)}"></span><span>${esc(n.label)}</span>
          </button>`).join("");
        $("modal-content-category").showModal();
        return;
      }

      const pickBtn = e.target.closest("[data-pick-cat]");
      if (pickBtn && activeCatClipId) {
        const newCat = pickBtn.dataset.pickCat;
        pickBtn.disabled = true;
        try {
          await apiFetch(`/api/clips/${encodeURIComponent(activeCatClipId)}/content-category`, {
            method: "POST",
            body: { content_category: newCat, reroute: true },
          });
          $("modal-content-category").close();
          toast(`Updated clip content type to ${nicheInfo(newCat).label} & auto-routed`);
          await refreshState(true);
        } catch (err) {
          toast(err.message || "Could not update content category", true);
        } finally {
          pickBtn.disabled = false;
        }
        return;
      }

      const openProfAcc = e.target.closest("[data-open-profile-acc]");
      if (openProfAcc) {
        openProfileModal(openProfAcc.dataset.openProfileAcc || "");
      }
    });

    // 7. Creator Profile & Per-Handle Content Breakdown Modal (#modal-profile)
    const profileState = { data: null, platFilter: "all", editingKey: "" };

    function renderProfileModal() {
      const body = $("profile-modal-body");
      const d = profileState.data;
      if (!d) {
        body.innerHTML = `<div class="muted">No profile data available.</div>`;
        return;
      }
      const catalog = Array.isArray(d.niches_catalog) && d.niches_catalog.length ? d.niches_catalog : CONTENT_NICHES_FALLBACK;
      const nicheMeta = (k) => nicheInfo(k, catalog);
      const totals = d.totals || {};
      const accounts = (d.accounts || []).filter((a) => profileState.platFilter === "all" || a.platform === profileState.platFilter);
      const overall = Array.isArray(d.overall_breakdown) ? d.overall_breakdown : [];

      const kpiHtml = `
        <div class="profile-kpi-row">
          <div class="profile-kpi-box"><div class="profile-kpi-label">Connected Handles</div><div class="profile-kpi-val">${fmtNum(totals.connected_handles ?? 0)}</div></div>
          <div class="profile-kpi-box"><div class="profile-kpi-label">Total Clips</div><div class="profile-kpi-val">${fmtNum(totals.total_clips ?? 0)}</div></div>
          <div class="profile-kpi-box"><div class="profile-kpi-label">Posted Clips</div><div class="profile-kpi-val" style="color:var(--accent)">${fmtNum(totals.total_posted ?? 0)}</div></div>
          <div class="profile-kpi-box"><div class="profile-kpi-label">Content Types</div><div class="profile-kpi-val">${fmtNum(totals.content_types_count ?? 0)}</div></div>
        </div>`;

      const mixHtml = overall.length ? `
        <div class="panel-card" style="margin:0;background:var(--surface-alt)">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
            <strong style="font-size:13px">Overall Content Mix</strong>
            <span class="muted" style="font-size:11.5px">Across all connected handles &amp; library clips</span>
          </div>
          <div class="mix-bar">
            ${overall.map((b) => {
              const m = { label: b.label, color: b.color };
              const pct = Math.max(2, Number(b.pct || 0));
              return `<div class="mix-bar-seg" style="width:${pct}%;background:${esc(m.color || "#a3e635")}" title="${esc(m.label)}: ${pct}%"></div>`;
            }).join("")}
          </div>
          <div class="mix-legend">
            ${overall.map((b) => {
              const m = { label: b.label, color: b.color };
              return `<span class="mix-pill"><span style="width:8px;height:8px;border-radius:50%;background:${esc(m.color || "#a3e635")}"></span>${esc(m.label)} · ${b.pct || 0}% (${b.count || 0})</span>`;
            }).join("")}
          </div>
        </div>` : "";

      const filterHtml = `
        <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap">
          <div class="seg-group">
            <button type="button" class="seg-btn ${profileState.platFilter === "all" ? "active" : ""}" data-prof-plat="all">All Handles (${(d.accounts || []).length})</button>
            <button type="button" class="seg-btn ${profileState.platFilter === "youtube" ? "active" : ""}" data-prof-plat="youtube">▶ YouTube</button>
            <button type="button" class="seg-btn ${profileState.platFilter === "instagram" ? "active" : ""}" data-prof-plat="instagram">◎ Instagram</button>
          </div>
          <span class="muted" style="font-size:11.5px">Leave niches unpinned for automatic recency-weighted learning from each handle's posting history</span>
        </div>`;

      const accHtml = accounts.length ? accounts.map((a) => {
        const key = `${a.platform}:${a.id}`;
        const isEditing = profileState.editingKey === key;
        const manual = Array.isArray(a.content_niches) ? a.content_niches : [];
        const learned = Array.isArray(a.learned_niches) ? a.learned_niches : [];
        const learnedScores = a.learned_niche_weights || {};
        const learnedTopics = Array.isArray(a.learned_keywords) ? a.learned_keywords : [];
        const effective = manual.length ? manual : learned;
        const modeLabel = manual.length
          ? (a.auto_route !== false ? "Pinned · Auto-Route ON" : "Pinned · Manual")
          : "Auto-Select (History)";
        const platIcon = a.platform === "instagram" ? "◎" : a.platform === "tiktok" ? "♪" : "▶";
        const handleLabel = a.label || (a.username ? `@${a.username}` : (a.name || a.id));

        return `
          <div class="profile-account-card ${isEditing ? "editing" : ""}">
            <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:10px;flex-wrap:wrap">
              <div>
                <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
                  <strong style="font-size:14.5px">${platIcon} ${esc(handleLabel)}</strong>
                  <span class="tag-pill ${a.auto_route !== false ? "ready" : ""}" style="font-size:10.5px">${esc(modeLabel)}</span>
                  ${a.active ? `<span class="tag-pill live" style="font-size:10.5px">Default</span>` : ""}
                  ${a.connected === false ? `<span class="tag-pill" style="font-size:10.5px">Historical</span>` : ""}
                  ${a.read_only ? `<span class="tag-pill" style="font-size:10.5px">Read-only</span>` : ""}
                </div>
                <div class="muted" style="font-size:11.5px;margin-top:3px">
                  ${esc(String(a.platform || "").toUpperCase())} · ${fmtNum(a.posted_count || 0)} posted · ${fmtNum(a.queued_count || 0)} queued · ${fmtNum(a.total_clips || 0)} total
                </div>
              </div>
              ${a.read_only ? "" : `<button type="button" class="btn btn-secondary btn-xs" data-prof-edit="${esc(key)}">${isEditing ? "Close Editor" : "Edit Content Profile"}</button>`}
            </div>

            <div class="mix-legend" style="margin-top:0">
              ${effective.length ? effective.map((nk) => {
                const m = nicheMeta(nk);
                const share = Number(learnedScores[nk]) > 0 ? ` · ${Math.round(learnedScores[nk] * 100)}%` : "";
                return `<span class="mix-pill" style="border-color:${esc(m.color || "var(--border)")}">${esc(m.label)}${share}</span>`;
              }).join("") : `<span class="muted" style="font-size:12px">No history learned yet — post or assign clips to teach this handle.</span>`}
            </div>

            ${(a.learned_sample_count > 0 || learnedTopics.length) ? `
              <div class="profile-learned-bar">
                🧠 Auto-learned from <strong>${fmtNum(a.learned_sample_count || 0)}</strong> recent post(s)${learnedTopics.length ? ` · Topics: ${learnedTopics.slice(0, 6).map((t) => `#${esc(t)}`).join(" ")}` : ""}
              </div>` : ""}

            ${isEditing ? `
              <div style="border-top:1px solid var(--border);padding-top:12px;display:flex;flex-direction:column;gap:10px" data-prof-form="${esc(key)}">
                <div>
                  <label class="field-label" style="margin-top:0">Pin Specific Niches (leave all unchecked for Auto-Select from History)</label>
                  <div class="cat-niche-grid">
                    ${catalog.map((n) => `
                      <label class="cat-niche-btn ${manual.includes(n.id || n.key) ? "active" : ""}" style="user-select:none">
                        <input type="checkbox" data-prof-niche="${esc(n.id || n.key)}" ${manual.includes(n.id || n.key) ? "checked" : ""}>
                        <span>${esc(n.label)}</span>
                      </label>`).join("")}
                  </div>
                </div>
                <div class="two-col">
                  <div>
                    <label class="field-label">Custom Keywords (comma-separated)</label>
                    <input class="field-input" data-prof-keywords value="${esc((a.content_keywords || []).join(", "))}" placeholder="e.g. gojo, jjk, sukuna, amv">
                  </div>
                  <div>
                    <label class="field-label">Account Note</label>
                    <input class="field-input" data-prof-note value="${esc(a.content_note || "")}" placeholder="e.g. Main anime edits channel">
                  </div>
                </div>
                <label style="display:flex;align-items:center;gap:8px;font-size:12.5px;font-weight:600">
                  <input type="checkbox" data-prof-autoroute ${a.auto_route !== false ? "checked" : ""}> Enable automatic clip routing to this handle
                </label>
                <div style="display:flex;gap:8px;flex-wrap:wrap">
                  <button type="button" class="btn btn-primary btn-sm" data-prof-save="${esc(key)}">Save Content Profile</button>
                  <button type="button" class="btn btn-ghost btn-sm" data-prof-reset="${esc(key)}">Reset to Auto-Select (History)</button>
                </div>
              </div>` : ""}
          </div>`;
      }).join("") : `<div class="empty-box"><h3>No connected accounts</h3><p>Connect YouTube or Instagram in Settings to view per-handle content breakdowns.</p></div>`;

      body.innerHTML = kpiHtml + mixHtml + filterHtml + accHtml;
    }

    async function openProfileModal(focusKey = "") {
      profileState.editingKey = focusKey || "";
      $("profile-modal-body").innerHTML = `<div class="muted">Loading Creator Profile…</div>`;
      if (!$("modal-profile").open) $("modal-profile").showModal();
      try {
        profileState.data = await apiFetch("/api/profile/overview");
        renderProfileModal();
      } catch (err) {
        $("profile-modal-body").innerHTML = `<p class="error-text">${esc(err.message || "Could not load Creator Profile")}</p>`;
      }
    }

    $("topbar-profile-btn")?.addEventListener("click", () => openProfileModal(""));
    $("set-open-profile-btn")?.addEventListener("click", () => openProfileModal(""));
    $("profile-refresh-btn")?.addEventListener("click", () => openProfileModal(profileState.editingKey));

    $("profile-modal-body")?.addEventListener("click", async (e) => {
      const platBtn = e.target.closest("[data-prof-plat]");
      if (platBtn) {
        profileState.platFilter = platBtn.dataset.profPlat;
        renderProfileModal();
        return;
      }
      const editBtn = e.target.closest("[data-prof-edit]");
      if (editBtn) {
        const key = editBtn.dataset.profEdit;
        profileState.editingKey = profileState.editingKey === key ? "" : key;
        renderProfileModal();
        return;
      }
      const saveBtn = e.target.closest("[data-prof-save]");
      if (saveBtn) {
        const key = saveBtn.dataset.profSave;
        const [plat, ...rest] = key.split(":");
        const accId = rest.join(":");
        const form = saveBtn.closest("[data-prof-form]");
        const niches = Array.from(form.querySelectorAll("[data-prof-niche]:checked")).map((cb) => cb.dataset.profNiche);
        const kwStr = form.querySelector("[data-prof-keywords]")?.value || "";
        const keywords = kwStr.split(",").map((s) => s.trim()).filter(Boolean);
        const note = form.querySelector("[data-prof-note]")?.value?.trim() || "";
        const autoRoute = Boolean(form.querySelector("[data-prof-autoroute]")?.checked);
        saveBtn.disabled = true;
        try {
          await apiFetch(`/api/accounts/${encodeURIComponent(plat)}/${encodeURIComponent(accId)}/content-profile`, {
            method: "POST",
            body: { content_niches: niches, content_keywords: keywords, content_note: note, auto_route: autoRoute },
          });
          toast("Saved account content profile & re-routed unposted clips!");
          profileState.editingKey = "";
          await Promise.all([openProfileModal(""), refreshState(true)]);
        } catch (err) {
          toast(err.message || "Could not save content profile", true);
        } finally {
          saveBtn.disabled = false;
        }
        return;
      }
      const resetBtn = e.target.closest("[data-prof-reset]");
      if (resetBtn) {
        const key = resetBtn.dataset.profReset;
        const [plat, ...rest] = key.split(":");
        const accId = rest.join(":");
        resetBtn.disabled = true;
        try {
          await apiFetch(`/api/accounts/${encodeURIComponent(plat)}/${encodeURIComponent(accId)}/content-profile`, {
            method: "POST",
            body: { content_niches: [], content_keywords: [], content_note: "", auto_route: true },
          });
          toast("Reset handle to Auto-Select (learns from posting history)");
          profileState.editingKey = "";
          await Promise.all([openProfileModal(""), refreshState(true)]);
        } catch (err) {
          toast(err.message || "Could not reset content profile", true);
        } finally {
          resetBtn.disabled = false;
        }
      }
    });

    // 8. CutVelo Top 1,000 Leaderboard Modal (#modal-leaderboard)
    let _lbPollTimer = null;
    async function openLeaderboardModal(forceRefresh = false, silent = false) {
      const body = $("leaderboard-modal-body");
      if (_lbPollTimer) { clearTimeout(_lbPollTimer); _lbPollTimer = null; }
      if (!silent) body.innerHTML = `<div class="muted">Loading Top 1,000 Leaderboard…</div>`;
      if (!$("modal-leaderboard").open) $("modal-leaderboard").showModal();
      try {
        const d = await apiFetch(forceRefresh ? "/api/leaderboard?refresh=1" : "/api/leaderboard");
        const me = d.me || {};
        const entries = Array.isArray(d.entries) ? d.entries : [];
        const myRank = me.opted_in ? (me.rank ? `#${me.rank}` : "1,000+") : "Hidden (Opt-in OFF)";
        if (d.refreshing && $("modal-leaderboard").open) {
          _lbPollTimer = setTimeout(() => {
            if ($("modal-leaderboard").open) openLeaderboardModal(false, true);
          }, 2500);
        }

        body.innerHTML = `
          <div class="lb-card">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:10px">
              <div>
                <strong style="font-size:14px">Your Leaderboard Profile</strong>
                <div class="muted" style="font-size:11.5px;margin-top:2px">Rank: <strong style="color:var(--accent)">${esc(myRank)}</strong> · Total Views: <strong>${fmtNum(me.total_views || 0)}</strong> (YT ${fmtNum(me.youtube_views || 0)} · IG ${fmtNum(me.instagram_views || 0)} · TT ${fmtNum(me.tiktok_views || 0)})${d.refreshing ? ` · <span style="color:var(--accent)">Syncing live views…</span>` : ""}</div>
              </div>
              <label style="display:flex;align-items:center;gap:7px;font-size:12.5px;font-weight:650;cursor:pointer">
                <input type="checkbox" id="lb-show-views" ${me.opted_in ? "checked" : ""}> Show my views on Top 1,000
              </label>
            </div>
            <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
              <input id="lb-handle-input" class="field-input" style="flex:1;min-width:200px" value="${esc(me.display_handle || "")}" placeholder="Custom leaderboard handle (cannot match your email)…">
              <button type="button" id="lb-save-handle" class="btn btn-primary btn-sm">Save Handle</button>
              <button type="button" id="lb-random-handle" class="btn btn-secondary btn-sm">🎲 Randomize</button>
              <button type="button" id="lb-toggle-flex" class="btn btn-secondary btn-sm">🔥 Share Rank Flex Card</button>
            </div>
            <div id="lb-flex-wrap" class="lb-flex-card" hidden>
              <div class="lb-flex-top">
                <span class="lb-flex-pill">✦ CUTVELO VERIFIED</span>
                <span class="lb-flex-rank">${esc(me.opted_in && me.rank ? `#${me.rank}` : "CREATOR")}</span>
              </div>
              <div class="lb-flex-handle">${esc(me.display_handle || "@CutVeloCreator")}</div>
              <div class="lb-flex-big">${fmtNum(me.total_views || 0)}</div>
              <div class="lb-flex-sub">VERIFIED VIEWS</div>
              <div class="lb-flex-splits">
                <div class="lb-flex-split">▶ YT ${fmtNum(me.youtube_views || 0)}</div>
                <div class="lb-flex-split">◎ IG ${fmtNum(me.instagram_views || 0)}</div>
                ${Number(me.tiktok_views || 0) > 0 ? `<div class="lb-flex-split">♪ TT ${fmtNum(me.tiktok_views || 0)}</div>` : ""}
                <div class="lb-flex-split">♥ ${fmtNum(me.total_likes || 0)}</div>
              </div>
              <button type="button" id="lb-copy-flex" class="btn btn-primary btn-sm" data-flex-rank="${esc(me.opted_in && me.rank ? `#${me.rank}` : "Top Creator")}" data-flex-handle="${esc(me.display_handle || "@CutVeloCreator")}" data-flex-total="${fmtNum(me.total_views || 0)}" data-flex-yt="${fmtNum(me.youtube_views || 0)}" data-flex-ig="${fmtNum(me.instagram_views || 0)}" data-flex-tt="${Number(me.tiktok_views || 0) > 0 ? fmtNum(me.tiktok_views) : ""}">📋 Copy Flex Text</button>
            </div>
            <p id="lb-error" class="error-text" hidden></p>
          </div>

          <div class="table-wrap">
            <table class="data-table">
              <thead>
                <tr>
                  <th style="width:70px">Rank</th>
                  <th>Creator Handle</th>
                  <th>Total Views</th>
                  <th>YouTube</th>
                  <th>Instagram</th>
                  <th>TikTok</th>
                </tr>
              </thead>
              <tbody>
                ${entries.length ? entries.map((e, i) => {
                  const rank = e.rank || (i + 1);
                  return `
                    <tr class="${e.is_me ? "lb-me-row" : ""}">
                      <td><span class="lb-rank-badge ${rank <= 3 ? "top3" : ""}">#${rank}</span></td>
                      <td><strong>${esc(e.display_handle || "Creator")}</strong>${e.is_me ? ` <span class="tag-pill ready" style="font-size:10px">You</span>` : ""}</td>
                      <td class="num-cell" style="color:var(--accent)">${fmtNum(e.total_views || 0)}</td>
                      <td class="num-cell">${fmtNum(e.youtube_views || 0)}</td>
                      <td class="num-cell">${fmtNum(e.instagram_views || 0)}</td>
                      <td class="num-cell">${fmtNum(e.tiktok_views || 0)}</td>
                    </tr>`;
                }).join("") : `<tr><td colspan="6" class="muted" style="text-align:center;padding:24px">No creators opted in yet — toggle "Show my views on Top 1,000" above to claim #1!</td></tr>`}
              </tbody>
            </table>
          </div>`;
      } catch (err) {
        if (!silent) body.innerHTML = `<p class="error-text">${esc(err.message || "Could not load Leaderboard")}</p>`;
      }
    }

    $("an-leaderboard-btn")?.addEventListener("click", () => openLeaderboardModal(false));
    $("leaderboard-refresh-btn")?.addEventListener("click", () => openLeaderboardModal(true));
    $("leaderboard-modal-body")?.addEventListener("click", async (e) => {
      if (e.target.id === "lb-save-handle") {
        const handle = ($("lb-handle-input")?.value || "").trim();
        const errEl = $("lb-error");
        if (errEl) errEl.hidden = true;
        try {
          await apiFetch("/api/leaderboard/profile", { method: "POST", body: { display_handle: handle } });
          toast("Leaderboard handle updated!");
          openLeaderboardModal();
        } catch (err) {
          if (errEl) { errEl.textContent = err.message || "Invalid handle"; errEl.hidden = false; }
        }
      } else if (e.target.id === "lb-random-handle") {
        try {
          await apiFetch("/api/leaderboard/profile", { method: "POST", body: { randomize: true } });
          toast("Assigned new randomized handle!");
          openLeaderboardModal();
        } catch (err) {
          toast(err.message || "Could not randomize handle", true);
        }
      } else if (e.target.id === "lb-toggle-flex") {
        const fw = $("lb-flex-wrap");
        if (fw) fw.hidden = !fw.hidden;
      } else if (e.target.id === "lb-copy-flex") {
        const d = e.target.dataset;
        const ttPart = d.flexTt ? ` · TT ${d.flexTt}` : "";
        const msg = `🔥 ${d.flexRank} on CutVelo Leaderboard\n${d.flexHandle} · ${d.flexTotal} Verified Views (YT ${d.flexYt} · IG ${d.flexIg}${ttPart})\n\nBuilt & clipped with CutVelo ⚡`;
        try {
          await navigator.clipboard.writeText(msg);
          toast("Rank Flex text copied!");
        } catch {
          toast("Screenshot the card above to share!");
        }
      }
    });
    $("leaderboard-modal-body")?.addEventListener("change", async (e) => {
      if (e.target.id === "lb-show-views") {
        try {
          await apiFetch("/api/leaderboard/profile", { method: "POST", body: { opted_in: Boolean(e.target.checked) } });
          toast(e.target.checked ? "Your views are now visible on Top 1,000!" : "Your views are now hidden from Leaderboard");
          openLeaderboardModal();
        } catch (err) {
          toast(err.message || "Could not update visibility", true);
        }
      }
    });

    // 8B. iOS-Parity Power Actions (Analytics Auto Collect, Edit AI Thumb / Post Pack / Mini-Edit / Schedule Next, Studio Transcript / Beat-Sync, Settings Delete Account)
    $("an-auto-collect-btn")?.addEventListener("click", async () => {
      const btn = $("an-auto-collect-btn");
      btn.disabled = true;
      try {
        await apiFetch("/api/automatic-analytics/collect", { method: "POST", body: {} });
        toast("Automatic clip metrics collection triggered!");
        await loadAndRenderAnalytics();
      } catch (err) {
        toast(err.message || "Could not trigger auto collect", true);
      } finally {
        btn.disabled = false;
      }
    });

    $("edit-auto-thumb-btn")?.addEventListener("click", async () => {
      const id = $("edit-clip-id")?.value;
      if (!id) return;
      const btn = $("edit-auto-thumb-btn");
      btn.disabled = true;
      try {
        const res = await apiFetch(`/api/clips/${id}/auto-thumbnail`, { method: "POST", body: {} });
        if (typeof res.cover_time === "number") $("edit-cover-time").value = res.cover_time.toFixed(1);
        $("edit-cover-img").src = mediaUrl(`/api/clips/${id}/cover?v=${Date.now()}&thumb=1`);
        await refreshState(true);
        const updated = (state.appState?.clips || []).find((x) => x.id === id);
        if (updated) renderEditThumbOptions(updated);
        toast("AI Auto-Thumbnail generated!");
      } catch (err) {
        toast(err.message || "Auto-thumbnail failed", true);
      } finally {
        btn.disabled = false;
      }
    });

    $("edit-thumb-options")?.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-thumb-time]");
      if (!btn) return;
      const t = btn.dataset.thumbTime;
      if (t) $("edit-cover-time").value = t;
      const img = btn.querySelector("img");
      if (img && img.src) $("edit-cover-img").src = img.src;
      $("edit-thumb-options").querySelectorAll(".thumb-opt-btn").forEach((b) => b.classList.toggle("active", b === btn));
      toast(`Selected cover frame at ${t}s — click Save Changes to apply.`);
    });

    $("edit-copy-pack-btn")?.addEventListener("click", async () => {
      const id = $("edit-clip-id")?.value;
      if (!id) return;
      try {
        const pack = await apiFetch(`/api/clips/${id}/post-pack`);
        const text = pack.copy_all || `${pack.title || ""}\n\n${pack.tags_line || ""}`.trim();
        await navigator.clipboard.writeText(text);
        toast("Post Pack (title + hashtags) copied!");
      } catch (err) {
        toast(err.message || "Could not copy Post Pack", true);
      }
    });

    $("edit-schedule-next-btn")?.addEventListener("click", async () => {
      const id = $("edit-clip-id")?.value;
      if (!id) return;
      const btn = $("edit-schedule-next-btn");
      btn.disabled = true;
      try {
        const res = await apiFetch(`/api/clips/${id}/schedule-next`, { method: "POST", body: {} });
        toast(res.slot_at ? `Scheduled for next slot (${res.slot_at})` : "Scheduled for next optimal slot!");
        await refreshState(true);
      } catch (err) {
        toast(err.message || "Could not schedule next slot", true);
      } finally {
        btn.disabled = false;
      }
    });

    $("edit-open-miniedit-btn")?.addEventListener("click", () => {
      const id = $("edit-clip-id")?.value;
      if (!id) return;
      $("modal-edit")?.close();
      openMiniEditModal(id);
    });

    $("studio-detail-body")?.addEventListener("click", async (e) => {
      const trBtn = e.target.closest("[data-studio-transcript]");
      if (trBtn) {
        const sid = trBtn.dataset.studioTranscript;
        const box = $("studio-transcript-drawer");
        if (!box) return;
        if (!box.hidden && box.dataset.sid === sid) {
          box.hidden = true;
          return;
        }
        box.dataset.sid = sid;
        box.hidden = false;
        box.innerHTML = `<span class="muted">Loading transcript…</span>`;
        try {
          const res = await apiFetch(`/api/studio/${sid}/transcript`);
          const cues = Array.isArray(res.cues) ? res.cues : (Array.isArray(res.segments) ? res.segments : []);
          if (!cues.length) {
            box.innerHTML = `<span class="muted">No transcript yet — click <strong>Transcribe</strong> first.</span>`;
          } else {
            box.innerHTML = cues.map((c) => `<div><strong style="color:var(--accent)">[${fmtDur(c.start || 0)}]</strong> ${esc(c.text || "")}</div>`).join("");
          }
        } catch (err) {
          box.innerHTML = `<span class="error-text">${esc(err.message || "Could not load transcript")}</span>`;
        }
        return;
      }
      const bsBtn = e.target.closest("[data-studio-beatsync]");
      if (bsBtn) {
        const sid = bsBtn.dataset.studioBeatsync;
        bsBtn.disabled = true;
        try {
          await apiFetch(`/api/studio/${sid}/beat-sync`, { method: "POST", body: {} });
          toast("Beat-Sync triggered — syncing cuts to audio beats!");
          await loadAndRenderStudio();
        } catch (err) {
          toast(err.message || "Beat-Sync failed", true);
        } finally {
          bsBtn.disabled = false;
        }
      }
    });

    $("set-delete-account-btn")?.addEventListener("click", async () => {
      if (!confirm("Delete your CutVelo account, connected social tokens, and saved clips? This cannot be undone.")) return;
      if (!confirm("Final confirmation: permanently erase your account and all CutVelo data?")) return;
      const btn = $("set-delete-account-btn");
      btn.disabled = true;
      try {
        try { await apiFetch("/api/auth/account", { method: "DELETE" }); } catch {}
        await apiFetch("/api/account/delete", { method: "POST", body: { delete_clips: true } });
        try { localStorage.clear(); sessionStorage.clear(); } catch {}
        toast("Account & data deleted.");
        setTimeout(() => window.location.reload(), 900);
      } catch (err) {
        toast(err.message || "Could not delete account", true);
        btn.disabled = false;
      }
    });

    // 9. Montage Builder + AI Director + Scout-First HD Scene Pack Helper + AI Frame Analyst
    const montageState = {
      sources: [],
      influences: [],
      aiPlan: null,
      shots: [],
      alternates: [],
      hookPick: null,
      selectedShotIdx: -1,
      pollTimer: null,
      _lastScout: [],
    };

    function getSelectedMontageSource() {
      const key = $("montage-source-select")?.value || "";
      return montageState.sources.find((s) => s.key === key) || null;
    }

    function updateDialogueHint() {
      const src = getSelectedMontageSource();
      const hint = $("montage-dialogue-hint");
      const qNote = $("montage-source-quality-note");
      if (qNote) {
        if (src && src.quality_warning) {
          qNote.textContent = `⚠️ ${src.quality_warning}`;
          qNote.style.color = "var(--warn)";
          qNote.hidden = false;
        } else if (src && src.quality_label) {
          qNote.textContent = `✓ Source quality: ${src.quality_label}`;
          qNote.style.color = "var(--accent)";
          qNote.hidden = false;
        } else {
          qNote.hidden = true;
        }
      }
      if (!hint) return;
      if (src && typeof src.speech_end === "number" && src.speech_end > 0) {
        hint.textContent = `Detected dialogue: ${fmtDur(src.speech_start || 0)} → ${fmtDur(src.speech_end)} (click "Snap to End of Dialogue" to drop the edit right when they finish speaking).`;
      } else {
        hint.textContent = "Transcribe the source in Studio to enable automatic speech-end detection.";
      }
    }

    function renderStoryboard() {
      const wrap = $("montage-storyboard-wrap");
      const tray = $("montage-swap-tray");
      if (!wrap || !tray) return;
      if (!montageState.shots.length) {
        wrap.hidden = true;
        tray.hidden = true;
        return;
      }
      wrap.hidden = false;
      const hookHtml = montageState.hookPick ? `
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;padding:7px 10px;border-radius:8px;background:rgba(163,230,53,0.08);border:1px solid rgba(163,230,53,0.28);margin-bottom:8px;font-size:11.5px">
          <span>🎯 <strong>Recommended Intro Hook:</strong> ${fmtDur(montageState.hookPick.start || 0)} — ${esc(montageState.hookPick.reason || "High-impact opening")}</span>
          <button type="button" class="btn btn-primary btn-xs" id="montage-apply-hook-pick">Use Hook</button>
        </div>` : "";

      wrap.innerHTML = hookHtml + `
        <div class="muted" style="font-size:11px;margin-bottom:4px">Click any shot card below to swap it with a runner-up frame:</div>
        <div class="storyboard-grid">
          ${montageState.shots.map((sh, i) => `
            <div class="storyboard-card ${i === montageState.selectedShotIdx ? "active" : ""}" data-sb-shot="${i}">
              ${sh.thumb ? `<img src="${esc(sh.thumb)}" alt="Shot ${i + 1}">` : ""}
              <div style="padding:7px">
                <div style="display:flex;justify-content:space-between;font-size:10.5px;font-weight:700;color:var(--accent)">
                  <span>Shot #${i + 1}</span>
                  <span>${fmtDur(sh.start || 0)} · ${Number(sh.duration || 1.2).toFixed(1)}s</span>
                </div>
                <div class="muted" style="font-size:11px;margin-top:2px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(sh.label || sh.reason || sh.role || "Beat cut")}</div>
              </div>
            </div>`).join("")}
        </div>`;

      if (montageState.selectedShotIdx >= 0 && montageState.alternates.length) {
        tray.hidden = false;
        tray.innerHTML = `
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px">
            <strong style="font-size:12px">Swap Shot #${montageState.selectedShotIdx + 1} with a Runner-Up Frame</strong>
            <button type="button" class="btn btn-ghost btn-xs" id="montage-close-swap">Done</button>
          </div>
          <div class="sp-results-row" style="padding-top:4px">
            ${montageState.alternates.slice(0, 10).map((alt, ai) => `
              <div class="storyboard-card" style="min-width:140px;max-width:140px;flex-shrink:0" data-sb-alt="${ai}">
                ${alt.thumb ? `<img src="${esc(alt.thumb)}" alt="Alt ${ai + 1}">` : ""}
                <div style="padding:6px">
                  <div style="font-size:10.5px;font-weight:700">${fmtDur(alt.start || 0)}</div>
                  <div class="muted" style="font-size:10.5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(alt.label || alt.reason || "Runner-up")}</div>
                </div>
              </div>`).join("")}
          </div>`;
      } else {
        tray.hidden = true;
      }
    }

    async function loadTransitionLibrary() {
      const sumEl = $("montage-trans-summary");
      const listEl = $("montage-trans-list");
      if (!sumEl || !listEl) return;
      try {
        const res = await apiFetch("/api/transitions");
        const items = res.items || [];
        const activeCnt = items.filter((it) => it.enabled !== false).length;
        const shCnt = items.filter((it) => it.kind === "camera_shift" && it.enabled !== false).length;
        const trCnt = activeCnt - shCnt;
        sumEl.textContent = `${activeCnt} active (${trCnt} transitions · ${shCnt} camera shifts) — randomly placed on audio beats/energy`;
        listEl.innerHTML = items.map((it) => {
          const on = it.enabled !== false;
          const isCustom = !it.builtin;
          const badge = it.kind === "camera_shift" ? "🎥" : "⚡";
          return `
            <span class="trans-chip ${on ? "enabled" : ""}" data-trans-toggle="${esc(it.id)}" title="${esc(it.energy || "mid")} energy · click to toggle">
              <span>${badge} ${esc(it.name || it.id)}</span>
              <span class="muted" style="font-size:10px">${esc(String(it.energy || "mid").toUpperCase())}</span>
              ${isCustom ? `<span class="trans-del" data-trans-del="${esc(it.id)}" title="Delete custom item">×</span>` : ""}
            </span>`;
        }).join("");
      } catch (err) {
        sumEl.textContent = "Could not load transition library";
      }
    }

    $("montage-trans-toggle-form")?.addEventListener("click", () => {
      const w = $("montage-trans-add-wrap");
      if (w) w.hidden = !w.hidden;
    });

    $("montage-trans-pack-btn")?.addEventListener("click", async () => {
      const btn = $("montage-trans-pack-btn");
      btn.disabled = true;
      try {
        const res = await apiFetch("/api/transitions/download-pack", { method: "POST", body: {} });
        toast(`Built-in transition pack ready (${(res.items || []).length} total items)`);
        await loadTransitionLibrary();
      } catch (err) { toast(err.message || "Could not download pack", true); }
      finally { btn.disabled = false; }
    });

    $("montage-trans-import-btn")?.addEventListener("click", async () => {
      const url = ($("montage-trans-url")?.value || "").trim();
      if (!url) { toast("Paste a transition clip URL first", true); return; }
      const btn = $("montage-trans-import-btn");
      btn.disabled = true;
      try {
        await apiFetch("/api/transitions/import-url", {
          method: "POST",
          body: { url, energy: $("montage-trans-url-energy")?.value || "drop" },
        });
        $("montage-trans-url").value = "";
        toast("Transition overlay imported & added to adaptive library!");
        await loadTransitionLibrary();
      } catch (err) { toast(err.message || "Could not import transition URL", true); }
      finally { btn.disabled = false; }
    });

    $("montage-shift-record-btn")?.addEventListener("click", async () => {
      const name = ($("montage-shift-name")?.value || "").trim();
      if (!name) { toast("Give your camera shift a name first", true); return; }
      const btn = $("montage-shift-record-btn");
      btn.disabled = true;
      try {
        await apiFetch("/api/transitions/record", {
          method: "POST",
          body: {
            name,
            energy: $("montage-shift-energy")?.value || "drop",
            zoom_start: parseFloat($("montage-shift-z1")?.value) || 1.14,
            zoom_end: parseFloat($("montage-shift-z2")?.value) || 1.02,
            shake_px: parseFloat($("montage-shift-shake")?.value) || 14,
            flash: ($("montage-shift-energy")?.value || "drop") === "drop" ? 0.25 : 0.08,
          },
        });
        $("montage-shift-name").value = "";
        toast(`Recorded camera shift "${name}" into adaptive library!`);
        await loadTransitionLibrary();
      } catch (err) { toast(err.message || "Could not record camera shift", true); }
      finally { btn.disabled = false; }
    });

    $("montage-trans-list")?.addEventListener("click", async (e) => {
      const del = e.target.closest("[data-trans-del]");
      if (del) {
        e.stopPropagation();
        try {
          await apiFetch(`/api/transitions/${encodeURIComponent(del.dataset.transDel)}`, { method: "DELETE" });
          await loadTransitionLibrary();
        } catch (err) { toast(err.message || "Could not delete item", true); }
        return;
      }
      const tog = e.target.closest("[data-trans-toggle]");
      if (tog) {
        try {
          await apiFetch(`/api/transitions/${encodeURIComponent(tog.dataset.transToggle)}/toggle`, { method: "POST", body: {} });
          await loadTransitionLibrary();
        } catch (err) { toast(err.message || "Could not toggle item", true); }
      }
    });

    async function openMontageModal() {
      $("montage-error").hidden = true;
      $("montage-ai-status").hidden = true;
      $("montage-plan-summary").hidden = true;
      $("montage-progress-wrap").hidden = true;
      montageState.aiPlan = null;
      montageState.shots = [];
      montageState.alternates = [];
      montageState.hookPick = null;
      montageState.selectedShotIdx = -1;
      renderStoryboard();
      if (!$("modal-montage").open) $("modal-montage").showModal();
      loadTransitionLibrary();
      try {
        const [srcRes, musRes] = await Promise.all([
          apiFetch("/api/montage/sources"),
          apiFetch("/api/music-library?builtin=1").catch(() => ({ tracks: [] })),
        ]);
        const studioList = (srcRes.studio || []).map((s) => ({ ...s, type: "studio", key: `studio:${s.id}` }));
        const clipList = (srcRes.clips || []).map((s) => ({ ...s, type: "clip", key: `clip:${s.id}` }));
        const fallbackList = (!studioList.length && !clipList.length && Array.isArray(srcRes.sources))
          ? srcRes.sources.map((s) => ({ ...s, type: s.type || "studio", key: `${s.type || "studio"}:${s.id}` }))
          : [];
        montageState.sources = [...studioList, ...clipList, ...fallbackList];

        const srcSel = $("montage-source-select");
        srcSel.innerHTML = montageState.sources.length
          ? montageState.sources.map((s) => {
              const qTag = s.quality_label ? ` [${s.quality_label}]` : "";
              const kind = s.type === "clip" ? "Library · " : "";
              return `<option value="${esc(s.key)}">${esc(kind + (s.title || s.filename || s.id))} (${fmtDur(s.duration || 0)})${esc(qTag)}</option>`;
            }).join("")
          : `<option value="">No Studio sources yet — pull HD Scene Packs above</option>`;
        if (state.selectedSourceId) {
          const hit = montageState.sources.find((s) => s.id === state.selectedSourceId);
          if (hit) srcSel.value = hit.key;
        }
        updateDialogueHint();
        const tracks = musRes.tracks || [];
        $("montage-track-select").innerHTML = renderTrackSelectOptions(tracks, true);
      } catch (err) {
        $("montage-error").textContent = err.message || "Could not load Montage sources";
        $("montage-error").hidden = false;
      }
    }

    $("studio-open-montage-btn")?.addEventListener("click", openMontageModal);
    $("montage-source-select")?.addEventListener("change", updateDialogueHint);

    $("montage-snap-dialogue-btn")?.addEventListener("click", () => {
      const src = getSelectedMontageSource();
      if (!src || typeof src.speech_end !== "number" || src.speech_end <= 0) {
        toast("No detected dialogue end yet — transcribe this clip in Studio first", true);
        return;
      }
      $("montage-dialogue-on").checked = true;
      $("montage-hook-start").value = Number(src.speech_start || 0).toFixed(1);
      $("montage-hook-end").value = Number(src.speech_end).toFixed(1);
      toast(`Snapped intro end to ${Number(src.speech_end).toFixed(1)}s (end of dialogue)`);
    });

    // Scout-First HD Scene Pack Helper
    $("montage-scenepack-btn")?.addEventListener("click", async () => {
      const q = ($("montage-scenepack-query")?.value || "").trim();
      if (!q) { toast("Enter a character, anime, or topic first", true); return; }
      const btn = $("montage-scenepack-btn");
      btn.disabled = true;
      btn.textContent = "Scouting viral + HD packs…";
      try {
        const res = await apiFetch(`/api/montage/scene-packs?q=${encodeURIComponent(q)}&limit=10`);
        const scoutBox = $("montage-scenepack-scout");
        const resBox = $("montage-scenepack-results");
        const angles = res.scout_angles || [];
        const refs = res.scout_refs || [];
        if (angles.length || refs.length) {
          scoutBox.hidden = false;
          scoutBox.innerHTML = `
            <div>🔥 <strong>Scout Viral First:</strong> Found ${refs.length} viral reference(s) · Quality floor: <strong>${esc(res.min_quality || "720p+")}</strong></div>
            ${angles.length ? `<div class="sp-angle-row">${angles.map((a) => `<span class="sp-angle-pill">#${esc(a)}</span>`).join("")}</div>` : ""}`;
        } else {
          scoutBox.hidden = true;
        }

        const items = res.items || [];
        resBox.hidden = false;
        resBox.innerHTML = items.length ? items.map((it) => `
          <div class="sp-card">
            <div class="sp-thumb-wrap">
              ${it.thumbnail ? `<img src="${esc(it.thumbnail)}" alt="${esc(it.title || "")}" loading="lazy">` : ""}
              <span class="sp-quality-badge">${esc(it.quality_badge || (it.is_max_hd ? "1080p+ HD" : "720p+ HD"))}</span>
            </div>
            <div style="padding:8px;display:flex;flex-direction:column;gap:5px;flex:1">
              <div style="font-size:11.5px;font-weight:650;line-height:1.25;max-height:2.5em;overflow:hidden">${esc(it.title || "Scene Pack")}</div>
              ${it.scout_angle ? `<div class="muted" style="font-size:10.5px">Angle: #${esc(it.scout_angle)}</div>` : ""}
              <button type="button" class="btn btn-primary btn-xs" style="margin-top:auto" data-sp-pull="${esc(it.url)}">+ Pull HD to Studio</button>
            </div>
          </div>`).join("") : `<div class="muted" style="font-size:12px">No 720p+ HD scene packs found for "${esc(q)}". Try a broader character or series name.</div>`;
      } catch (err) {
        toast(err.message || "Scene Pack Helper failed", true);
      } finally {
        btn.disabled = false;
        btn.textContent = "🔍 Scout + Find HD Packs";
      }
    });

    $("montage-scenepack-results")?.addEventListener("click", async (e) => {
      const pullBtn = e.target.closest("[data-sp-pull]");
      if (!pullBtn) return;
      const url = pullBtn.dataset.spPull;
      pullBtn.disabled = true;
      pullBtn.textContent = "Pulling HD…";
      try {
        await apiFetch("/api/studio/sources/import-url", { method: "POST", body: { url, auto_find: false } });
        toast("Pulled HD Scene Pack into Studio! Refreshing sources…");
        setTimeout(() => { openMontageModal(); loadAndRenderStudio(true); }, 2200);
      } catch (err) {
        toast(err.message || "Could not pull scene pack (strict 720p+ HD gate)", true);
      } finally {
        pullBtn.disabled = false;
        pullBtn.textContent = "+ Pull HD to Studio";
      }
    });

    // AI Frame Analyst
    $("montage-analyze-btn")?.addEventListener("click", async () => {
      const src = getSelectedMontageSource();
      if (!src) { toast("Select a Studio footage source first", true); return; }
      const btn = $("montage-analyze-btn");
      const badge = $("montage-analyst-badge");
      btn.disabled = true;
      btn.textContent = "Analyzing frames…";
      if (badge) badge.textContent = "Scanning footage for sharpest, highest-impact moments…";
      $("montage-error").hidden = true;
      try {
        const scope = $("montage-analyst-scope")?.value || "focused";
        const montageSources = scope === "varied"
          ? montageState.sources.slice(0, 4).map((s) => ({ type: s.type, id: s.id }))
          : [{ type: src.type, id: src.id }];
        const res = await apiFetch("/api/montage/analyze-frames", {
          method: "POST",
          body: {
            hook_source_type: src.type,
            hook_source_id: src.id,
            montage_sources: montageSources,
            track_id: $("montage-track-select")?.value || "",
            style: $("montage-style-select")?.value || "viral_glow_loop",
            target_shots: 10,
            focus_prompt: ($("montage-analyst-focus")?.value || "").trim(),
            scope_mode: scope,
            pacing_mode: $("montage-pacing-mode")?.value || "auto",
          },
        });
        montageState.shots = Array.isArray(res.shots) ? res.shots : [];
        montageState.alternates = Array.isArray(res.alternates) ? res.alternates : [];
        montageState.hookPick = res.hook_pick || null;
        montageState.selectedShotIdx = -1;
        if (badge) {
          badge.textContent = `✓ ${montageState.shots.length} curated shots · ${res.analyst_model || res.analyst_mode || "Frame Analyst"}`;
        }
        renderStoryboard();
        toast(`AI Frame Analyst curated ${montageState.shots.length} shots!`);
      } catch (err) {
        if (badge) badge.textContent = "Frame analysis failed";
        $("montage-error").textContent = err.message || "AI Frame Analyst failed";
        $("montage-error").hidden = false;
      } finally {
        btn.disabled = false;
        btn.textContent = "👁 Analyze Frames";
      }
    });

    $("montage-storyboard-wrap")?.addEventListener("click", (e) => {
      if (e.target.id === "montage-apply-hook-pick" && montageState.hookPick) {
        $("montage-dialogue-on").checked = true;
        const hp = montageState.hookPick;
        const st = Number(hp.start || 0);
        const prevLen = Math.max(1, (parseFloat($("montage-hook-end").value) || 4) - (parseFloat($("montage-hook-start").value) || 0));
        const hit = montageState.sources.find((x) => x.type === hp.source_type && String(x.id) === String(hp.source_id));
        if (hit) { $("montage-source-select").value = hit.key; updateDialogueHint(); }
        $("montage-hook-start").value = st.toFixed(1);
        $("montage-hook-end").value = (st + prevLen).toFixed(1);
        toast("Applied AI Frame Analyst hook intro!");
        return;
      }
      const card = e.target.closest("[data-sb-shot]");
      if (card) {
        const idx = parseInt(card.dataset.sbShot, 10);
        montageState.selectedShotIdx = montageState.selectedShotIdx === idx ? -1 : idx;
        renderStoryboard();
      }
    });

    $("montage-swap-tray")?.addEventListener("click", (e) => {
      if (e.target.id === "montage-close-swap") {
        montageState.selectedShotIdx = -1;
        renderStoryboard();
        return;
      }
      const altCard = e.target.closest("[data-sb-alt]");
      if (altCard && montageState.selectedShotIdx >= 0) {
        const ai = parseInt(altCard.dataset.sbAlt, 10);
        const alt = montageState.alternates[ai];
        if (!alt) return;
        const prev = montageState.shots[montageState.selectedShotIdx];
        montageState.shots[montageState.selectedShotIdx] = { ...prev, ...alt, duration: prev.duration || alt.duration || 1.2 };
        montageState.alternates[ai] = prev;
        montageState.selectedShotIdx = -1;
        renderStoryboard();
        toast("Swapped shot with runner-up frame!");
      }
    });

    function renderScoutInfluenceStrip(items) {
      const box = $("montage-scout-results");
      if (!items.length) { box.hidden = true; return; }
      box.hidden = false;
      box.innerHTML = items.slice(0, 10).map((it) => {
        const picked = montageState.influences.some((x) => x.url === it.url);
        const isEx = it.source === "campaign_example" || Boolean(it.is_campaign_example);
        return `
          <div style="min-width:170px;max-width:170px;border:1px solid ${picked ? "var(--accent)" : "var(--border)"};border-radius:10px;overflow:hidden;background:var(--surface);flex-shrink:0;display:flex;flex-direction:column;position:relative">
            ${isEx ? `<span class="tag-pill example" style="position:absolute;top:6px;left:6px;z-index:2;font-size:9.5px;padding:1px 6px">EXAMPLE</span>` : ""}
            ${it.thumbnail ? `<img src="${esc(it.thumbnail)}" style="width:100%;height:96px;object-fit:cover">` : ""}
            <div style="padding:8px;display:flex;flex-direction:column;gap:6px;flex:1">
              <div style="font-size:11.5px;font-weight:600;line-height:1.25;max-height:2.5em;overflow:hidden">${esc(it.title || "Viral Edit")}</div>
              <div style="display:flex;gap:4px;margin-top:auto">
                <button type="button" class="btn ${picked ? "btn-primary" : "btn-secondary"} btn-xs" style="flex:1;font-size:10.5px" data-montage-inf="${esc(it.url)}" data-inf-title="${esc(it.title || "")}" data-inf-thumb="${esc(it.thumbnail || "")}">${picked ? "✓ Influence" : "Use Style"}</button>
                <button type="button" class="btn btn-ghost btn-xs" style="font-size:10.5px" data-montage-pull="${esc(it.url)}">+ Pull</button>
              </div>
            </div>
          </div>`;
      }).join("");
      $("montage-influence-count").textContent = montageState.influences.length
        ? `${montageState.influences.length} Scout influence(s) selected for AI Director`
        : "Select viral edits as pacing/visual influence";
    }

    $("montage-scout-btn")?.addEventListener("click", async () => {
      const q = $("montage-scout-query").value.trim();
      if (!q) return;
      $("montage-scout-btn").disabled = true;
      try {
        const qs = new URLSearchParams({ q, platform: "all", sort: "relevant", limit: "12", no_streamers: "1" });
        const res = await apiFetch(`/api/scout?${qs.toString()}`);
        montageState._lastScout = res.items || [];
        renderScoutInfluenceStrip(montageState._lastScout);
      } catch (err) {
        toast(err.message || "Scout failed", true);
      } finally {
        $("montage-scout-btn").disabled = false;
      }
    });

    $("montage-scout-results")?.addEventListener("click", async (e) => {
      const infBtn = e.target.closest("[data-montage-inf]");
      if (infBtn) {
        const url = infBtn.dataset.montageInf;
        const idx = montageState.influences.findIndex((x) => x.url === url);
        if (idx >= 0) montageState.influences.splice(idx, 1);
        else montageState.influences.push({ url, title: infBtn.dataset.infTitle || "", thumbnail: infBtn.dataset.infThumb || "" });
        renderScoutInfluenceStrip(montageState._lastScout || []);
        return;
      }
      const pullBtn = e.target.closest("[data-montage-pull]");
      if (pullBtn) {
        const url = pullBtn.dataset.montagePull;
        pullBtn.disabled = true;
        try {
          await apiFetch("/api/studio/sources/import-url", { method: "POST", body: { url, auto_find: true } });
          toast("Pulled Scout clip into Studio! Refreshing sources…");
          setTimeout(openMontageModal, 2500);
        } catch (err) {
          toast(err.message || "Could not pull clip", true);
        } finally {
          pullBtn.disabled = false;
        }
      }
    });

    $("montage-ai-direct-btn")?.addEventListener("click", async () => {
      const prompt = $("montage-ai-prompt").value.trim();
      if (!prompt) { toast("Describe the edit you want first", true); return; }
      const src = getSelectedMontageSource();
      const trackId = $("montage-track-select").value;
      const btn = $("montage-ai-direct-btn");
      const stEl = $("montage-ai-status");
      btn.disabled = true;
      stEl.textContent = "✨ AI Director (Groq + Gemini Vision) analyzing footage & planning beat-synced edit…";
      stEl.hidden = false;
      $("montage-error").hidden = true;
      try {
        const res = await apiFetch("/api/montage/ai-direct", {
          method: "POST",
          body: {
            prompt,
            source_ids: src ? [src.id] : [],
            track_id: trackId || null,
            influences: montageState.influences,
            channel_tag: $("montage-tag-text").value.trim(),
          },
        });
        const plan = res.plan || res;
        montageState.aiPlan = plan;
        if (Array.isArray(plan.shots) && plan.shots.length) {
          montageState.shots = plan.shots;
          renderStoryboard();
        }
        if (plan.style && $("montage-style-select").querySelector(`option[value="${plan.style}"]`)) {
          $("montage-style-select").value = plan.style;
        }
        if (plan.caption_style && $("montage-caption-select").querySelector(`option[value="${plan.caption_style}"]`)) {
          $("montage-caption-select").value = plan.caption_style;
        }
        if (plan.caption_density && $("montage-caption-density")?.querySelector(`option[value="${plan.caption_density}"]`)) {
          $("montage-caption-density").value = plan.caption_density;
        }
        if (plan.aspect_mode && $("montage-aspect-mode")?.querySelector(`option[value="${plan.aspect_mode}"]`)) {
          $("montage-aspect-mode").value = plan.aspect_mode;
        }
        if (plan.hook_caption && $("montage-hook-caption")) {
          $("montage-hook-caption").value = plan.hook_caption;
        }
        if (plan.dialogue_intro?.enabled) {
          $("montage-dialogue-on").checked = true;
          $("montage-hook-start").value = Number(plan.dialogue_intro.start || 0).toFixed(1);
          $("montage-hook-end").value = Number(plan.dialogue_intro.end || 4).toFixed(1);
        }
        if (plan.channel_tag) $("montage-tag-text").value = plan.channel_tag;
        stEl.textContent = `✓ AI Director planned ${(plan.shots || []).length} shot(s) · Style: ${plan.style || "adaptive_dynamic"}${res.vision_used ? " · 👁 Gemini Vision analyzed frames" : ""}`;
        const sum = $("montage-plan-summary");
        sum.innerHTML = `<strong style="font-size:12.5px">AI Director Plan</strong><div class="muted" style="font-size:12px;margin-top:4px">${esc(plan.reasoning || plan.title || "Ready to render beat-synced montage.")}</div>`;
        sum.hidden = false;
      } catch (err) {
        stEl.hidden = true;
        $("montage-error").textContent = err.message || "AI Director failed";
        $("montage-error").hidden = false;
      } finally {
        btn.disabled = false;
      }
    });

    $("montage-render-btn")?.addEventListener("click", async () => {
      const src = getSelectedMontageSource();
      if (!src && !montageState.shots.length) {
        toast("Import or select a Studio footage source first", true);
        return;
      }
      const btn = $("montage-render-btn");
      btn.disabled = true;
      $("montage-error").hidden = true;
      $("montage-progress-wrap").hidden = false;
      $("montage-progress-fill").style.width = "10%";
      $("montage-progress-pct").textContent = "10%";
      $("montage-progress-stage").textContent = "Planning beat-synced shots…";
      try {
        const style = $("montage-style-select").value;
        const trackId = $("montage-track-select").value || "";
        const useDlg = $("montage-dialogue-on").checked;
        const hookStart = Math.max(0, parseFloat($("montage-hook-start").value) || 0);
        const hookEnd = Math.max(hookStart + 0.5, parseFloat($("montage-hook-end").value) || (hookStart + 4));
        const hookDuration = useDlg ? Math.max(1.0, hookEnd - hookStart) : 0;

        let shots = montageState.shots;
        if (!shots.length && src) {
          const planRes = await apiFetch("/api/montage/plan", {
            method: "POST",
            body: {
              hook_source_type: src.type,
              hook_source_id: src.id,
              montage_sources: [{ type: src.type, id: src.id }],
              track_id: trackId,
              style,
              target_shots: 10,
              pacing_mode: $("montage-pacing-mode")?.value || "auto",
            },
          });
          shots = Array.isArray(planRes.shots) ? planRes.shots : [];
        }

        $("montage-progress-stage").textContent = "Starting Full-HD montage render…";
        const body = {
          style,
          hook_source_type: src ? src.type : "studio",
          hook_source_id: src ? src.id : "",
          hook_start: hookStart,
          hook_duration: hookDuration,
          shots,
          track_id: trackId,
          aspect_mode: $("montage-aspect-mode")?.value || "full_916",
          caption_density: $("montage-caption-density")?.value || "keywords",
          use_adaptive_transitions: $("montage-adaptive-on") ? $("montage-adaptive-on").checked : true,
          keep_hook_speech: useDlg,
          burn_hook_transcript: useDlg,
          snap_hook_to_dialogue: useDlg,
          hook_caption: ($("montage-hook-caption")?.value || "").trim(),
          hook_caption_style: $("montage-caption-select").value,
          channel_tag: $("montage-tag-text").value.trim(),
          channel_tag_mode: $("montage-tag-mode").value,
        };
        const res = await apiFetch("/api/montage/render", { method: "POST", body });
        const jobId = res.job_id || res.id;
        if (!jobId) {
          btn.disabled = false;
          toast("Montage rendered!");
          $("modal-montage").close();
          refreshState(true);
          return;
        }
        clearInterval(montageState.pollTimer);
        montageState.pollTimer = setInterval(async () => {
          try {
            const j = await apiFetch(`/api/montage/jobs/${encodeURIComponent(jobId)}`);
            const pct = Math.max(10, Math.min(100, Number(j.progress_pct || j.progress || 25)));
            $("montage-progress-fill").style.width = `${pct}%`;
            $("montage-progress-pct").textContent = `${pct}%`;
            $("montage-progress-stage").textContent = j.stage || j.status || "Rendering…";
            if (j.status === "ready" || j.status === "done" || j.state === "ready") {
              clearInterval(montageState.pollTimer);
              btn.disabled = false;
              toast("🎬 Montage ready & sent to Library!");
              $("modal-montage").close();
              refreshState(true);
            } else if (j.status === "error" || j.status === "failed" || j.state === "error") {
              clearInterval(montageState.pollTimer);
              btn.disabled = false;
              $("montage-error").textContent = j.error || "Montage render failed";
              $("montage-error").hidden = false;
            }
          } catch {}
        }, 3000);
      } catch (err) {
        btn.disabled = false;
        $("montage-progress-wrap").hidden = true;
        $("montage-error").textContent = err.message || "Could not start montage render";
        $("montage-error").hidden = false;
      }
    });
  }

  async function init() {
    bindEvents();
    initIosParityFeatures();

    // Support optional #token=... or #server=...&token=... bookmark links
    if (window.location.hash && (window.location.hash.includes("token=") || window.location.hash.includes("server="))) {
      const hp = new URLSearchParams(window.location.hash.slice(1));
      const t = (hp.get("token") || "").trim();
      const s = normalizeServerUrl(hp.get("server") || "");
      if (t) {
        state.token = t;
        try { localStorage.setItem(TOKEN_KEY, t); } catch {}
      }
      if (s) {
        state.serverBase = s;
        try { localStorage.setItem(SERVER_URL_KEY, s); } catch {}
      }
      history.replaceState(null, "", window.location.pathname);
    }
    if (!state.token) {
      try { state.token = localStorage.getItem(TOKEN_KEY) || ""; } catch {}
    }

    // When running Desktop locally (127.0.0.1 / localhost), always use the Local PC backend (own RAM, 1080p/4K 60fps)
    // instead of routing to Render's 512MB cloud tier, unless the user explicitly passed ?server= or opted in.
    const params = new URLSearchParams(window.location.search);
    const paramServer = normalizeServerUrl(params.get("server") || "");
    if (!state.serverBase) {
      let savedSrv = "";
      let explicitRemote = false;
      try {
        savedSrv = normalizeServerUrl(localStorage.getItem(SERVER_URL_KEY) || "");
        explicitRemote = localStorage.getItem(LOCAL_EXPLICIT_REMOTE_KEY) === "1";
      } catch {}
      if (paramServer) {
        state.serverBase = paramServer;
      } else if (state.isLocal) {
        state.serverBase = (explicitRemote && savedSrv) ? savedSrv : normalizeServerUrl(window.location.origin);
      } else if (savedSrv) {
        state.serverBase = savedSrv;
      } else {
        state.serverBase = normalizeServerUrl(window.location.origin);
      }
      try { localStorage.setItem(SERVER_URL_KEY, state.serverBase); } catch {}
    }

    const connectedPlat = params.get("connected");
    if (connectedPlat) {
      state.tab = "settings";
      history.replaceState(null, "", window.location.pathname);
    }

    switchTab(state.tab);
    const ok = await refreshState(true);
    if (ok) {
      if (connectedPlat) {
        toast(`${connectedPlat.charAt(0).toUpperCase() + connectedPlat.slice(1)} account connected!`);
      }
      loadCampaignAlerts(true);
      loadGiftCodes(true);
      // Light background sync every 45s to stay live with iOS & Hands-Free posts
      state.pollTimer = setInterval(() => {
        if (!document.hidden && (state.tab === "library" || state.tab === "deliver")) {
          refreshState(true);
        }
      }, 45000);
    }
  }

  async function loadGiftCodes(silent = false) {
    const list = $("gift-codes-list");
    if (!list) return;
    try {
      const res = await apiFetch("/api/gift-codes");
      const items = res.codes || [];
      if (!items.length) {
        list.innerHTML = `<span class="muted" style="font-size:12px">No gift codes yet. Pick a plan and click Generate Codes.</span>`;
        return;
      }
      list.innerHTML = items.slice(0, 30).map((c) => {
        const active = c.active !== false && Number(c.uses || 0) < Number(c.max_uses || 1);
        const dur = Number(c.duration_days || 0) > 0 ? `${c.duration_days}d` : "Lifetime";
        return `
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:7px 10px;border-radius:8px;background:var(--surface-alt);border:1px solid var(--border);font-size:12px">
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
              <strong style="font-family:monospace;letter-spacing:0.5px;color:${active ? "var(--accent)" : "var(--text-muted)"}">${esc(c.code)}</strong>
              <span class="tag-pill ${c.plan_id === "agency" ? "ready" : "warn"}">${esc(String(c.plan_id || "pro").toUpperCase())}</span>
              <span class="muted">${dur} · ${Number(c.uses || 0)}/${Number(c.max_uses || 1)} used${c.active === false ? " · revoked" : ""}</span>
            </div>
            <div style="display:flex;gap:6px">
              <button type="button" class="btn btn-ghost btn-xs" data-copy-gift="${esc(c.code)}">Copy</button>
              ${active ? `<button type="button" class="btn btn-danger btn-xs" data-revoke-gift="${esc(c.code)}">Revoke</button>` : ""}
            </div>
          </div>`;
      }).join("");
    } catch (err) {
      if (!silent) toast(err.message || "Could not load gift codes", true);
    }
  }

  document.addEventListener("click", async (e) => {
    if (e.target.closest("#gift-refresh-btn")) {
      loadGiftCodes(false);
      return;
    }
    if (e.target.closest("#gift-create-btn")) {
      const btn = $("gift-create-btn");
      if (!btn) return;
      btn.disabled = true;
      try {
        const res = await apiFetch("/api/gift-codes/create", {
          method: "POST",
          body: {
            plan_id: $("gift-plan-select")?.value || "pro",
            duration_days: Number($("gift-days-select")?.value || 30),
            count: Number($("gift-count-select")?.value || 1),
            max_uses: Number($("gift-uses-select")?.value || 1),
          },
        });
        const created = res.codes || [];
        if (created.length && navigator.clipboard) {
          navigator.clipboard.writeText(created.join("\n")).catch(() => {});
        }
        toast(`Generated ${created.length} code${created.length === 1 ? "" : "s"} (copied to clipboard)!`);
        await loadGiftCodes(true);
      } catch (err) {
        toast(err.message || "Could not generate codes", true);
      } finally {
        btn.disabled = false;
      }
      return;
    }
    const copyBtn = e.target.closest("[data-copy-gift]");
    if (copyBtn) {
      const code = copyBtn.dataset.copyGift || "";
      if (navigator.clipboard) navigator.clipboard.writeText(code).catch(() => {});
      toast(`Copied ${code}`);
      return;
    }
    const revBtn = e.target.closest("[data-revoke-gift]");
    if (revBtn) {
      try {
        await apiFetch("/api/gift-codes/revoke", { method: "POST", body: { code: revBtn.dataset.revokeGift } });
        toast(`Revoked ${revBtn.dataset.revokeGift}`);
        await loadGiftCodes(true);
      } catch (err) {
        toast(err.message || "Could not revoke code", true);
      }
    }
  });

  document.addEventListener("DOMContentLoaded", init);
})();
