/* CutVelo Desktop — Customer Edition onboarding: sign-up/login → Terms → Tutorial.
   Mirrors the iOS flow (same storage keys, terms version, tutorial steps). */
(function () {
  "use strict";
  const K = {
    edition: "cutvelo_app_store_preview_v1",
    onboarded: "cutvelo_customer_onboarded_v1",
    session: "cutvelo_customer_session_v1",
    terms: "cutvelo_customer_terms_accepted_v1",
    tutorial: "cutvelo_customer_tutorial_seen_v1",
  };
  const TERMS_VERSION = "2026-12-26";
  const $ = (id) => document.getElementById(id);
  const ls = {
    get(k) { try { return localStorage.getItem(k); } catch { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch {} },
    del(k) { try { localStorage.removeItem(k); } catch {} },
  };
  const readJson = (k) => { try { return JSON.parse(ls.get(k) || "null"); } catch { return null; } };
  let session = readJson(K.session);
  let mode = "signup";
  let busy = false;
  let skipped = false;
  try { skipped = sessionStorage.getItem("cutvelo_onboarding_skipped") === "1"; } catch {}

  // Attach the customer session token to same-origin API calls.
  const origFetch = window.fetch.bind(window);
  window.fetch = function (input, init) {
    try {
      if (session && session.token) {
        const url = typeof input === "string" ? input : (input && input.url) || "";
        const u = new URL(url, window.location.origin);
        if (u.origin === window.location.origin && u.pathname.startsWith("/api/")) {
          init = init || {};
          const h = new Headers(init.headers || (typeof input !== "string" && input.headers) || {});
          if (!h.has("X-User-Token")) h.set("X-User-Token", session.token);
          init.headers = h;
        }
      }
    } catch {}
    return origFetch(input, init);
  };

  async function api(path, method, body, token) {
    const headers = { "Content-Type": "application/json" };
    if (token) headers["X-User-Token"] = token;
    const res = await origFetch(path, { method: method || "GET", headers, body: body ? JSON.stringify(body) : undefined });
    let data = {};
    try { data = await res.json(); } catch {}
    if (!res.ok || data.ok === false) {
      const e = new Error(data.error || data.message || `HTTP ${res.status}`);
      e.status = res.status;
      throw e;
    }
    return data;
  }

  const editionOn = () => ls.get(K.edition) === "1";
  const show = (id, on) => { const el = $(id); if (el) el.hidden = !on; };
  let showcasePromise = null;
  function loadShowcaseClips(forceFresh = false) {
    if (!showcasePromise || forceFresh) {
      showcasePromise = origFetch("/api/public/showcase-clips")
        .then((r) => (r.ok ? r.json() : { clips: [], refreshing: false }))
        .then((d) => ({
          clips: Array.isArray(d && d.clips) ? d.clips : [],
          refreshing: Boolean(d && d.refreshing),
        }))
        .catch(() => ({ clips: [], refreshing: false }));
    }
    return showcasePromise;
  }

  function pauseWall(wallEl) {
    if (!wallEl) return;
    wallEl.querySelectorAll("video").forEach((v) => { try { v.pause(); } catch {} });
  }
  function resumeWall(wallEl) {
    if (!wallEl) return;
    wallEl.querySelectorAll("video").forEach((v) => { try { v.play().catch(() => {}); } catch {} });
  }
  function fmtViews(n) {
    const v = Number(n || 0);
    if (v >= 1000000) return (v / 1000000).toFixed(1) + "M";
    if (v >= 1000) return (v / 1000).toFixed(1) + "K";
    return v > 0 ? String(v) : "";
  }

  function stage(name) {
    show("cv-onboard", !!name);
    ["cv-splash", "cv-auth", "cv-terms"].forEach((s) => show(s, s === "cv-" + name));
    document.body.style.overflow = name ? "hidden" : "";
    if (name === "splash" || name === "auth") {
      pauseWall($("auth-gate-wall"));
      populateWall($("cv-wall"));
      resumeWall($("cv-wall"));
    } else {
      pauseWall($("cv-wall"));
      if (!name && $("auth-gate") && !$("auth-gate").hidden) {
        populateWall($("auth-gate-wall"));
        resumeWall($("auth-gate-wall"));
      }
    }
    show("cv-skip", name === "auth" && !(session && session.token));
  }

  async function populateWall(wallEl, forceRebuild = false) {
    const wall = wallEl || $("cv-wall");
    if (!wall) return;
    if (wall.id === "auth-gate-wall" && $("cv-onboard") && !$("cv-onboard").hidden) {
      return;
    }
    if (wall.dataset.built === "1" && !forceRebuild) {
      resumeWall(wall);
      return;
    }
    wall.dataset.built = "1";
    const scRes = await loadShowcaseClips(forceRebuild);
    const showcase = scRes.clips || [];
    if (!showcase.length && scRes.refreshing && !wall.dataset.retried) {
      wall.dataset.retried = "1";
      setTimeout(() => {
        const hostHidden = wall.id === "auth-gate-wall"
          ? ($("auth-gate") && $("auth-gate").hidden)
          : ($("cv-onboard") && $("cv-onboard").hidden);
        if (!hostHidden) populateWall(wall, true);
      }, 3800);
    }
    const fallbacks = [1, 2, 3, 4, 5, 6].map((n) => ({
      type: "video",
      video_url: `/static/bgclips/clip${n}.mp4`,
      cover_url: "",
      posted: false,
      platform: "",
      views: 0,
      title: "",
    }));
    const videoClips = showcase.filter((x) => x.video_url);
    const cardClips = showcase.filter((x) => !x.video_url && x.cover_url);
    // Keep moving video clips interwoven with any posted iOS Shorts/Reels channel cards
    let pool = [];
    if (videoClips.length >= 4) {
      pool = [...videoClips, ...cardClips];
    } else if (videoClips.length > 0 || cardClips.length > 0) {
      const mixed = [...videoClips, ...cardClips];
      for (let i = 0; i < Math.max(mixed.length, fallbacks.length); i++) {
        if (mixed[i % mixed.length]) pool.push(mixed[i % mixed.length]);
        if (videoClips.length < 2) pool.push(fallbacks[i % fallbacks.length]);
      }
    } else {
      pool = fallbacks;
    }

    const COLS = window.innerWidth < 700 ? 2 : 4;
    wall.innerHTML = "";
    let videoSeq = 0;
    for (let c = 0; c < COLS; c++) {
      const col = document.createElement("div");
      col.className = "cv-col " + (c % 2 ? "down" : "up");
      col.style.animationDuration = 34 + c * 7 + "s";
      const track = [];
      for (let k = 0; k < 3; k++) {
        track.push(pool[(c * 3 + k) % pool.length]);
      }
      [...track, ...track].forEach((item, k) => {
        const tile = document.createElement("div");
        tile.className = "cv-wall-tile";
        if (item.video_url) {
          const v = document.createElement("video");
          if (item.cover_url) v.poster = item.cover_url;
          v.muted = true; v.loop = true; v.autoplay = true; v.playsInline = true; v.preload = "metadata";
          v.setAttribute("muted", ""); v.setAttribute("playsinline", "");
          const fallbackIdx = ((c * 2 + k) % 6) + 1;
          v.addEventListener("error", () => {
            if (!v.dataset.fb) {
              v.dataset.fb = "1";
              v.removeAttribute("poster");
              v.src = `/static/bgclips/clip${fallbackIdx}.mp4`;
              v.play().catch(() => {});
            }
          });
          v.addEventListener("loadedmetadata", () => {
            try {
              if (v.duration && isFinite(v.duration) && v.duration > 3) {
                v.currentTime = (k * 1.7 + c * 0.9) % Math.max(1, v.duration - 1);
              }
            } catch {}
            v.play().catch(() => {});
          }, { once: true });
          const delay = Math.min(1800, (videoSeq++) * 90);
          setTimeout(() => { v.src = item.video_url; }, delay);
          tile.appendChild(v);
        } else if (item.cover_url) {
          const img = document.createElement("img");
          img.src = item.cover_url;
          img.alt = item.title || "Posted CutVelo Clip";
          img.loading = "lazy";
          img.decoding = "async";
          img.className = "cv-wall-img";
          tile.appendChild(img);
        }
        if (item.posted) {
          const tag = document.createElement("span");
          tag.className = "cv-wall-pill";
          const vStr = fmtViews(item.views);
          const platLbl = item.platform === "youtube" ? "▶ Shorts" : item.platform === "instagram" ? "◎ Reels" : "⚡ CutVelo";
          tag.textContent = vStr ? `${platLbl} · ${vStr}` : platLbl;
          tile.appendChild(tag);
        }
        col.appendChild(tile);
      });
      wall.appendChild(col);
    }
  }
  function setErr(id, msg) { const el = $(id); if (!el) return; el.textContent = msg || ""; el.hidden = !msg; }

  function updateSettings() {
    const cb = $("set-customer-edition");
    if (cb) cb.checked = editionOn();
    const st = $("set-customer-status");
    if (st) st.textContent = session && session.user
      ? `Signed in as @${session.user.handle || session.user.email || "creator"}.` : "Not signed in.";
  }

  // ---------- Flow ----------
  function termsOk() {
    const t = readJson(K.terms);
    return !!(t && t.version === TERMS_VERSION);
  }
  function next() {
    if (!editionOn() || skipped) { stage(null); return; }
    if (!session || !session.token) return openAuth();
    if (!termsOk()) return openTerms(false);
    stage(null);
    if (!ls.get(K.tutorial)) startTour();
  }

  function openAuth(withSplash) {
    skipped = false;
    try { sessionStorage.removeItem("cutvelo_onboarding_skipped"); } catch {}
    resetAuthForms();
    if (withSplash) {
      stage("splash");
      setTimeout(() => { if (!session) stage("auth"); }, 1900);
    } else stage("auth");
  }

  function setMode(m) {
    mode = m;
    const su = m === "signup";
    $("cv-mode-signup").classList.toggle("active", su);
    $("cv-mode-login").classList.toggle("active", !su);
    $("cv-auth-title").textContent = su ? "Create your account" : "Welcome back";
    $("cv-auth-sub").textContent = su ? "Clip, caption, schedule and track — all in one place." : "Log in to pick up where you left off.";
    $("cv-auth-submit").textContent = su ? "Create account" : "Log in";
    show("cv-handle-wrap", su);
    show("cv-forgot-open", !su);
    $("cv-password").autocomplete = su ? "new-password" : "current-password";
    setErr("cv-auth-error", "");
  }
  function resetAuthForms() {
    show("cv-auth-main", true); show("cv-auth-reset", false); show("cv-auth-welcome", false);
    setMode(mode);
  }

  async function submitAuth() {
    if (busy) return;
    const handle = $("cv-handle").value.trim();
    const email = $("cv-email").value.trim();
    const password = $("cv-password").value;
    if (mode === "signup" && !/^[A-Za-z0-9._]{2,30}$/.test(handle)) return setErr("cv-auth-error", "Handle must be 2–30 characters (letters, numbers, . or _).");
    if (!/^\S+@\S+\.\S+$/.test(email)) return setErr("cv-auth-error", "Enter a valid email address.");
    if (password.length < 6) return setErr("cv-auth-error", "Password must be at least 6 characters.");
    busy = true; $("cv-auth-submit").disabled = true; setErr("cv-auth-error", "");
    try {
      const data = mode === "signup"
        ? await api("/api/auth/signup", "POST", { handle, email, password })
        : await api("/api/auth/login", "POST", { email, password });
      await onSignedIn(data.token, data.user, mode === "signup");
    } catch (e) {
      setErr("cv-auth-error", e.message || "Something went wrong. Try again.");
    } finally { busy = false; $("cv-auth-submit").disabled = false; }
  }

  async function onSignedIn(token, user, isNew) {
    session = { token, user: user || {} };
    ls.set(K.session, JSON.stringify(session));
    ls.set(K.onboarded, "1");
    ls.set(K.edition, "1");
    updateSettings();
    try { window.dispatchEvent(new CustomEvent("cutvelo:session-changed", { detail: session })); } catch {}
    const name = session.user.handle || "creator";
    $("cv-welcome-text").textContent = (isNew ? "Welcome, " : "Welcome back, ") + name;
    show("cv-auth-main", false); show("cv-auth-reset", false); show("cv-auth-welcome", true);
    stage("auth");
    await new Promise((r) => setTimeout(r, 1100));
    ["cv-password", "cv-reset-password", "cv-reset-code"].forEach((i) => { if ($(i)) $(i).value = ""; });
    next();
  }

  async function googleStart() {
    setErr("cv-auth-error", "");
    try {
      const data = await api("/api/auth/google/start", "POST", { return_url: window.location.origin + "/app" });
      if (data.url) window.location.href = data.url;
    } catch (e) {
      setErr("cv-auth-error", e.status === 501 ? "Google Sign-In isn't configured on this server yet." : (e.message || "Google sign-in failed."));
    }
  }

  async function handleGoogleReturn() {
    const p = new URLSearchParams(window.location.search);
    const token = p.get("token"), err = p.get("error");
    if (!token && !err) return false;
    p.delete("token"); p.delete("error");
    const qs = p.toString();
    history.replaceState(null, "", window.location.pathname + (qs ? "?" + qs : ""));
    ls.set(K.edition, "1");
    if (err) { openAuth(); setErr("cv-auth-error", err); return true; }
    try {
      const me = await api("/api/auth/me", "GET", null, token);
      await onSignedIn(token, me.user, false);
    } catch (e) { openAuth(); setErr("cv-auth-error", e.message || "Google sign-in failed."); }
    return true;
  }

  // Forgot / reset
  let resetStep = "request";
  function openReset() {
    show("cv-auth-main", false); show("cv-auth-reset", true);
    resetStep = "request"; show("cv-reset-verify", false);
    $("cv-reset-email").value = $("cv-email").value;
    $("cv-reset-submit").textContent = "Send code";
    $("cv-reset-sub").textContent = "Enter your email and we'll send a 6-digit code.";
    setErr("cv-reset-error", "");
  }
  async function submitReset() {
    if (busy) return;
    const email = $("cv-reset-email").value.trim();
    if (!/^\S+@\S+\.\S+$/.test(email)) return setErr("cv-reset-error", "Enter a valid email address.");
    busy = true; $("cv-reset-submit").disabled = true; setErr("cv-reset-error", "");
    try {
      if (resetStep === "request") {
        const d = await api("/api/auth/forgot-password", "POST", { email });
        resetStep = "verify"; show("cv-reset-verify", true);
        $("cv-reset-submit").textContent = "Reset password";
        $("cv-reset-sub").textContent = d.message || "If that email exists, a code has been sent.";
      } else {
        const code = $("cv-reset-code").value.trim(), password = $("cv-reset-password").value;
        if (!/^\d{6}$/.test(code)) throw new Error("Enter the 6-digit code.");
        if (password.length < 6) throw new Error("Password must be at least 6 characters.");
        const d = await api("/api/auth/reset-password", "POST", { email, code, password });
        await onSignedIn(d.token, d.user, false);
      }
    } catch (e) { setErr("cv-reset-error", e.message); }
    finally { busy = false; $("cv-reset-submit").disabled = false; }
  }

  async function signOut() {
    try { if (session && session.token) await api("/api/auth/logout", "POST", {}, session.token); } catch {}
    Object.values(K).forEach((k) => { if (k !== K.edition) ls.del(k); });
    session = null;
    $("cv-tour") && ($("cv-tour").hidden = true);
    updateSettings();
    if (editionOn()) openAuth(true);
  }

  // ---------- Terms ----------
  let termsReviewOnly = false;
  function openTerms(reviewOnly = false) {
    termsReviewOnly = !!reviewOnly;
    $("cv-terms-badge").textContent = "LEGAL AGREEMENT · V" + TERMS_VERSION;
    const box = $("cv-terms-sections");
    if (!box.childElementCount) {
      (window.CV_LEGAL_SECTIONS || []).forEach((s) => {
        const d = document.createElement("div"); d.className = "cv-sec";
        const h = document.createElement("h4"); h.textContent = `${s.num}. ${s.title}`;
        const p = document.createElement("p"); p.textContent = s.body;
        d.append(h, p); box.appendChild(d);
      });
    }
    const alreadyAccepted = termsOk();
    $("cv-agree-terms").checked = termsReviewOnly && alreadyAccepted;
    $("cv-agree-rights").checked = termsReviewOnly && alreadyAccepted;
    show("cv-terms-close", termsReviewOnly);
    show("cv-terms-decline", !termsReviewOnly);
    $("cv-terms-accept").textContent = termsReviewOnly ? "Done" : "Accept & Continue";
    syncAccept(); show("cv-terms-hint", false);
    stage("terms");
    const sc = document.querySelector(".cv-terms-scroll"); if (sc) sc.scrollTop = 0;
  }
  const canAccept = () => termsReviewOnly || ($("cv-agree-terms").checked && $("cv-agree-rights").checked);
  function syncAccept() { $("cv-terms-accept").classList.toggle("cv-muted-btn", !canAccept()); if (canAccept()) show("cv-terms-hint", false); }
  function acceptTerms() {
    if (!canAccept()) return show("cv-terms-hint", true);
    if (!termsReviewOnly || ($("cv-agree-terms").checked && $("cv-agree-rights").checked)) {
      ls.set(K.terms, JSON.stringify({ version: TERMS_VERSION, acceptedAt: new Date().toISOString() }));
    }
    if (termsReviewOnly) {
      stage(null);
      return;
    }
    next();
  }

  // ---------- iOS-Parity 6-Step Interactive Spotlight Tutorial ----------
  const STEPS = [
    {
      tab: "studio",
      targets: ["topbar-channel-pill", "nav-settings"],
      title: "1. Connect your socials",
      body: "Tap here to link the YouTube or Instagram accounts you want to post on, and switch channels anytime.",
    },
    {
      tab: "studio",
      targets: ["studio-import-url-form", "nav-studio"],
      title: "2. Bring in a video",
      body: "Drop in a local video, Drive asset, or paste a YouTube, TikTok, Twitch, or Kick URL to pull footage straight into Studio.",
    },
    {
      tab: "studio",
      targets: ["studio-open-montage-btn", "nav-studio"],
      title: "3. Let AI find the hooks",
      body: "Open AI Director & Montage Builder to auto-trim vertical 9:16 clips, pick viral cold opens, add captions, and sync beat drops.",
    },
    {
      tab: "campaigns",
      targets: ["nav-campaigns"],
      title: "4. Pick a paid campaign (optional)",
      body: "Open Campaigns to browse brand briefs and song edits that pay per 1K views. Payouts come from the third-party campaign platform, never CutVelo.",
    },
    {
      tab: "deliver",
      targets: ["nav-deliver"],
      title: "5. Queue & auto-post",
      body: "Head to Deliver to schedule your exports or turn on Auto-Queue for YouTube Shorts & Instagram Reels. TikTok is read-only analytics.",
    },
    {
      tab: "analytics",
      targets: ["nav-analytics"],
      title: "6. Track views & payouts",
      body: "Check Analytics anytime to track views, likes, estimated earnings, and flaunt your verified rank on the CutVelo Top 1,000 Leaderboard.",
    },
  ];
  let stepIdx = 0;
  function startTour() { stepIdx = 0; show("cv-tour", true); renderStep(); }
  function endTour(markSeen) {
    show("cv-tour", false);
    if (markSeen) ls.set(K.tutorial, "1");
    const nav = $("nav-studio") || $("nav-library");
    if (nav) nav.click();
  }
  function resolveTarget(step) {
    const list = Array.isArray(step.targets) ? step.targets : [step.target];
    for (const id of list) {
      const el = $(id);
      if (el && !el.hidden && el.offsetParent !== null) {
        const r = el.getBoundingClientRect();
        if (r.width > 0 && r.height > 0) return el;
      }
    }
    return null;
  }
  function renderStep() {
    const s = STEPS[stepIdx];
    const nav = $("nav-" + s.tab); if (nav) nav.click();
    $("cv-tour-count").textContent = `STEP ${stepIdx + 1} OF ${STEPS.length}`;
    $("cv-tour-title").textContent = s.title;
    $("cv-tour-body").textContent = s.body;
    $("cv-tour-back").style.visibility = stepIdx ? "visible" : "hidden";
    $("cv-tour-next").textContent = stepIdx === STEPS.length - 1 ? "Let's Go!" : "Next →";
    $("cv-tour-dots").innerHTML = STEPS.map((_, i) => `<i class="${i === stepIdx ? "on" : ""}"></i>`).join("");
    setTimeout(positionTour, 95);
  }
  function positionTour() {
    if ($("cv-tour").hidden) return;
    const s = STEPS[stepIdx], spot = $("cv-tour-spot"), ring = $("cv-tour-ring"), card = $("cv-tour-card");
    const t = resolveTarget(s);
    const cw = card.offsetWidth || 350, ch = card.offsetHeight || 220;
    const vw = window.innerWidth, vh = window.innerHeight;
    if (t) {
      t.scrollIntoView({ block: "center", behavior: "instant" });
      const r = t.getBoundingClientRect(), pad = 8;
      Object.assign(spot.style, { left: r.left - pad + "px", top: r.top - pad + "px", width: r.width + pad * 2 + "px", height: r.height + pad * 2 + "px" });
      if (ring) {
        ring.hidden = false;
        Object.assign(ring.style, { left: (r.left + r.width / 2 - 22) + "px", top: (r.top + r.height / 2 - 22) + "px" });
      }
      let left = r.right + 18, top = r.top;
      if (left + cw > vw - 16) { left = Math.min(Math.max(16, r.left), vw - cw - 16); top = r.bottom + 18; }
      if (top + ch > vh - 16) top = Math.max(16, r.top - ch - 18);
      card.style.left = Math.max(16, left) + "px"; card.style.top = Math.max(16, top) + "px";
    } else {
      Object.assign(spot.style, { left: vw / 2 + "px", top: vh / 2 + "px", width: "0px", height: "0px" });
      if (ring) ring.hidden = true;
      card.style.left = (vw - cw) / 2 + "px"; card.style.top = (vh - ch) / 2 + "px";
    }
  }

  // ---------- Wire up ----------
  function bind() {
    $("cv-mode-signup").onclick = () => setMode("signup");
    $("cv-mode-login").onclick = () => setMode("login");
    $("cv-auth-submit").onclick = submitAuth;
    ["cv-handle", "cv-email", "cv-password"].forEach((id) => $(id).addEventListener("keydown", (e) => { if (e.key === "Enter") submitAuth(); }));
    $("cv-pw-toggle").onclick = () => {
      const p = $("cv-password"), hide = p.type === "password";
      p.type = hide ? "text" : "password"; $("cv-pw-toggle").textContent = hide ? "Hide" : "Show";
    };
    $("cv-google").onclick = googleStart;
    $("cv-skip").onclick = () => {
      skipped = true;
      try { sessionStorage.setItem("cutvelo_onboarding_skipped", "1"); } catch {}
      if (!(session && session.token) && $("auth-gate") && !$("auth-gate").hidden) {
        ls.del(K.edition);
        updateSettings();
      }
      stage(null);
    };
    $("cv-forgot-open").onclick = openReset;
    $("cv-reset-back").onclick = () => { resetAuthForms(); setMode("login"); };
    $("cv-reset-submit").onclick = submitReset;
    $("cv-agree-terms").onchange = syncAccept; $("cv-agree-rights").onchange = syncAccept;
    $("cv-terms-accept").onclick = acceptTerms;
    $("cv-terms-decline").onclick = signOut;
    if ($("cv-terms-close")) $("cv-terms-close").onclick = () => stage(null);
    $("cv-tour-next").onclick = () => { if (stepIdx >= STEPS.length - 1) endTour(true); else { stepIdx++; renderStep(); } };
    $("cv-tour-back").onclick = () => { if (stepIdx > 0) { stepIdx--; renderStep(); } };
    $("cv-tour-skip").onclick = () => endTour(true);
    window.addEventListener("resize", positionTour);
    document.addEventListener("keydown", (e) => {
      if (e.key !== "Escape") return;
      if (!$("cv-tour").hidden) endTour(true);
      else if (termsReviewOnly && !$("cv-terms").hidden) stage(null);
    });

    if ($("topbar-tour-btn")) $("topbar-tour-btn").onclick = () => startTour();
    if ($("sidebar-tour-btn")) $("sidebar-tour-btn").onclick = () => startTour();
    if ($("sidebar-terms-btn")) $("sidebar-terms-btn").onclick = () => openTerms(true);
    if ($("auth-open-signup-btn")) $("auth-open-signup-btn").onclick = () => {
      openAuth(false);
    };

    if ($("set-customer-edition")) {
      $("set-customer-edition").onchange = (e) => {
        if (e.target.checked) { ls.set(K.edition, "1"); next(); }
        else { ls.del(K.edition); stage(null); show("cv-tour", false); }
      };
    }
    if ($("set-replay-intro")) $("set-replay-intro").onclick = () => { ls.set(K.edition, "1"); if (session) { signOut(); } else openAuth(true); updateSettings(); };
    if ($("set-replay-terms")) $("set-replay-terms").onclick = () => { openTerms(true); };
    if ($("set-replay-tutorial")) $("set-replay-tutorial").onclick = () => { ls.del(K.tutorial); startTour(); };
    if ($("set-customer-signout")) $("set-customer-signout").onclick = signOut;
  }

  window.CutVeloOnboarding = {
    startTour,
    openTermsReview: () => openTerms(true),
    openAuth: (withSplash = false) => openAuth(withSplash),
    populateWall,
    pauseWall,
  };

  async function boot() {
    bind();
    const params = new URLSearchParams(window.location.search);
    if (params.get("edition") === "customer") {
      ls.set(K.edition, "1");
      params.delete("edition");
      const qs = params.toString();
      history.replaceState(null, "", window.location.pathname + (qs ? "?" + qs : ""));
    }
    updateSettings();
    if (await handleGoogleReturn()) return;
    if (!editionOn() || (skipped && !(session && session.token))) return;
    if (session && session.token) {
      // Validate the stored session; drop it if the server says it's no longer valid.
      try {
        const me = await api("/api/auth/me", "GET", null, session.token);
        if (me.user) { session.user = me.user; ls.set(K.session, JSON.stringify(session)); updateSettings(); }
      } catch (e) {
        if (e.status === 401) { session = null; ls.del(K.session); updateSettings(); }
      }
      next();
    } else openAuth(!ls.get(K.onboarded));
  }
  document.addEventListener("DOMContentLoaded", boot);
})();
