(() => {
  const $ = (id) => document.getElementById(id);

  const state = {
    user: null,
    page: "dashboard",
    gridCount: 1,
    historyPage: 1,
    lastAlertId: null,
    webNotify: { popup: true, sound: false, duration_sec: 4 },
    lockTimer: null,
    pollTimer: null,
  };

  const PAGE_TITLES = {
    dashboard: "แดชบอร์ดภาพรวม",
    live: "กล้องสด & วิเคราะห์ภาพ/วิดีโอ",
    history: "ประวัติการตรวจจับ",
    model: "ประสิทธิภาพโมเดล",
    reports: "รายงานสรุป (A4 / CSV)",
    system: "สถานะระบบ",
    users: "จัดการผู้ใช้ & Audit Log",
    settings: "ตั้งค่าระบบ",
  };

  // ---------------- HELPERS ----------------
  function showToast(msg, durationSec = 3.5) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(showToast._t);
    showToast._t = setTimeout(() => el.classList.add("hidden"), durationSec * 1000);
  }

  function playBeep() {
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return;
      const ctx = new AC();
      const osc = ctx.createOscillator();
      const g = ctx.createGain();
      osc.frequency.setValueAtTime(880, ctx.currentTime);
      g.gain.setValueAtTime(0.1, ctx.currentTime);
      g.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.2);
      osc.connect(g);
      g.connect(ctx.destination);
      osc.start();
      osc.stop(ctx.currentTime + 0.22);
    } catch { /* ignore */ }
  }

  async function api(url, opts = {}) {
    const res = await fetch(url, opts);
    if (res.status === 401) {
      handleLoggedOut();
      throw new Error("UNAUTHORIZED");
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    return data;
  }

  function confirmDialog(title, body) {
    return new Promise((resolve) => {
      $("confirmTitle").textContent = title;
      $("confirmBody").textContent = body;
      $("confirmModal").classList.remove("hidden");
      const cleanup = (val) => {
        $("confirmModal").classList.add("hidden");
        $("confirmOkBtn").onclick = null;
        $("confirmCancelBtn").onclick = null;
        resolve(val);
      };
      $("confirmOkBtn").onclick = () => cleanup(true);
      $("confirmCancelBtn").onclick = () => cleanup(false);
    });
  }

  function openImageModal(title, src, meta = "", downloadUrl = "") {
    $("modalTitle").textContent = title;
    $("modalImg").src = src;
    $("modalMeta").textContent = meta;
    const dl = $("modalDlBtn");
    if (downloadUrl) {
      dl.href = downloadUrl;
      dl.classList.remove("hidden");
    } else {
      dl.classList.add("hidden");
    }
    $("imageModal").classList.remove("hidden");
  }
  $("modalCloseBtn").onclick = () => $("imageModal").classList.add("hidden");
  $("imageModal").onclick = (e) => {
    if (e.target === $("imageModal")) $("imageModal").classList.add("hidden");
  };

  // Theme
  const savedTheme = localStorage.getItem("st_theme") || "dark";
  document.documentElement.setAttribute("data-theme", savedTheme);
  $("themeBtn").textContent = savedTheme === "dark" ? "มืด" : "สว่าง";
  $("themeBtn").onclick = () => {
    const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    localStorage.setItem("st_theme", next);
    $("themeBtn").textContent = next === "dark" ? "มืด" : "สว่าง";
  };

  // ---------------- 1. AUTH & LOCKOUT ----------------
  $("toggleLoginPw").onclick = () => {
    const inp = $("loginPass");
    inp.type = inp.type === "password" ? "text" : "password";
  };

  function startLockCountdown(sec) {
    clearInterval(state.lockTimer);
    let rem = Math.max(1, Number(sec) || 60);
    $("lockSeconds").textContent = rem;
    $("lockCountdownBox").classList.remove("hidden");
    $("loginBtn").disabled = true;
    state.lockTimer = setInterval(() => {
      rem -= 1;
      if (rem <= 0) {
        clearInterval(state.lockTimer);
        $("lockCountdownBox").classList.add("hidden");
        $("loginBtn").disabled = false;
      } else {
        $("lockSeconds").textContent = rem;
      }
    }, 1000);
  }

  $("loginForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("loginError").classList.add("hidden");
    const res = await fetch("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        username: $("loginUser").value.trim(),
        password: $("loginPass").value,
      }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.ok) {
      $("loginError").textContent = data.error || "เข้าสู่ระบบไม่สำเร็จ";
      $("loginError").classList.remove("hidden");
      if (data.locked && data.lock_remaining_sec) {
        startLockCountdown(data.lock_remaining_sec);
      }
      return;
    }
    clearInterval(state.lockTimer);
    $("lockCountdownBox").classList.add("hidden");
    $("loginBtn").disabled = false;
    await initSession();
  });

  function handleLoggedOut() {
    stopBrowserCamera();
    state.user = null;
    clearInterval(state.pollTimer);
    $("appShell").classList.add("hidden");
    $("loginView").classList.remove("hidden");
  }

  $("logoutBtn").onclick = async () => {
    await fetch("/api/auth/logout", { method: "POST" }).catch(() => {});
    handleLoggedOut();
  };

  async function initSession() {
    const res = await fetch("/api/auth/me", { cache: "no-store" });
    const data = await res.json().catch(() => ({}));
    if (!data.authenticated) {
      handleLoggedOut();
      return;
    }
    state.user = data.user;
    state.webNotify = data.web_notify || state.webNotify;
    $("loginView").classList.add("hidden");
    $("appShell").classList.remove("hidden");
    $("userDisplayName").textContent = state.user.display_name;
    $("userRoleBadge").textContent = state.user.role;
    $("userRoleBadge").className = `role-badge ${state.user.role === "admin" ? "admin" : ""}`;

    const isAdmin = state.user.role === "admin";
    document.querySelectorAll(".admin-only").forEach((el) => {
      el.classList.toggle("hidden", !isAdmin);
    });

    navigate("dashboard");
    clearInterval(state.pollTimer);
    state.pollTimer = setInterval(() => {
      if (state.page === "dashboard") loadDashboard();
      if (state.page === "live") refreshCamerasMeta();
      if (state.page === "system") loadSystemStatus();
    }, 3000);
  }

  // Navigation
  $("mobileMenuBtn").onclick = () => $("sidebar").classList.toggle("open");

  function navigate(page) {
    if (["reports", "system", "users", "settings"].includes(page) && state.user?.role !== "admin") {
      page = "dashboard";
    }
    state.page = page;
    $("pageTitle").textContent = PAGE_TITLES[page] || page;
    $("sidebar").classList.remove("open");

    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.page === page);
    });
    document.querySelectorAll(".page").forEach((sec) => {
      sec.classList.toggle("hidden", sec.id !== `page-${page}`);
    });

    if (page === "dashboard") loadDashboard();
    if (page === "live") loadLiveCameras();
    if (page === "history") loadHistory();
    if (page === "model") loadModelPerformance();
    if (page === "reports") loadReport();
    if (page === "system") loadSystemStatus();
    if (page === "users") loadUsersAndAudit();
    if (page === "settings") loadSettings();
  }

  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => navigate(btn.dataset.page));
  });

  // ---------------- 2. DASHBOARD & SVG CHARTS ----------------
  function renderGroupedBarSvg(containerId, items) {
    const el = $(containerId);
    if (!items || !items.length) {
      el.innerHTML = `<div class="muted" style="padding:3rem 0;text-align:center">ยังไม่มีข้อมูล</div>`;
      return;
    }
    const W = 420, H = 200, padL = 28, padB = 26, padT = 12;
    const plotW = W - padL - 10;
    const plotH = H - padT - padB;
    const maxVal = Math.max(1, ...items.map((i) => Math.max(Number(i.no_helmet || 0), Number(i.helmet || 0))));
    const step = plotW / items.length;
    const bw = Math.max(5, Math.min(18, step * 0.32));

    let bars = "";
    items.forEach((it, idx) => {
      const x0 = padL + idx * step + step * 0.15;
      const vNo = Number(it.no_helmet || 0);
      const vOk = Number(it.helmet || 0);
      const hNo = (vNo / maxVal) * plotH;
      const hOk = (vOk / maxVal) * plotH;
      bars += `<rect x="${x0}" y="${padT + plotH - hNo}" width="${bw}" height="${hNo}" rx="2" fill="#ef4444"><title>${it.label}: ไม่สวม ${vNo}</title></rect>`;
      bars += `<rect x="${x0 + bw + 2}" y="${padT + plotH - hOk}" width="${bw}" height="${hOk}" rx="2" fill="#22c55e"><title>${it.label}: สวม ${vOk}</title></rect>`;
      const shortLbl = String(it.label).slice(-5);
      bars += `<text x="${x0 + bw}" y="${H - 7}" text-anchor="middle" fill="#94a3b8" font-size="9">${shortLbl}</text>`;
    });

    el.innerHTML = `
      <svg viewBox="0 0 ${W} ${H}">
        <line x1="${padL}" y1="${padT}" x2="${padL}" y2="${padT + plotH}" stroke="#334155" />
        <line x1="${padL}" y1="${padT + plotH}" x2="${W - 6}" y2="${padT + plotH}" stroke="#334155" />
        <text x="4" y="${padT + 8}" fill="#94a3b8" font-size="9">${maxVal}</text>
        <text x="4" y="${padT + plotH}" fill="#94a3b8" font-size="9">0</text>
        ${bars}
      </svg>`;
  }

  async function loadDashboard() {
    try {
      const d = await api("/api/dashboard");
      const s = d.summary || {};
      $("dTodayTotal").textContent = s.today_total ?? 0;
      $("dNoHelmet").textContent = s.no_helmet ?? 0;
      $("dHelmet").textContent = s.helmet ?? 0;
      $("dBikes").textContent = s.bikes ?? 0;
      $("dNoPct").textContent = `${s.no_helmet_pct ?? 0}%`;

      renderGroupedBarSvg("chartHourly", d.hourly || []);
      renderGroupedBarSvg("chartDaily", d.daily || []);
      renderGroupedBarSvg("chartCamera", d.by_camera || []);

      // Recent events
      const recEl = $("dashRecentList");
      recEl.innerHTML = "";
      if (!(d.recent || []).length) {
        recEl.innerHTML = `<div class="muted">ยังไม่มีเหตุการณ์ล่าสุด</div>`;
      } else {
        d.recent.forEach((r) => {
          const row = document.createElement("div");
          row.className = "list-row";
          const left = document.createElement("div");
          left.style.display = "flex";
          left.style.alignItems = "center";
          left.style.gap = "0.6rem";
          if (r.snapshot_url) {
            const img = document.createElement("img");
            img.className = "thumb-sm";
            img.src = r.snapshot_url;
            img.onclick = () => openImageModal(`${r.label} (${r.confidence}%)`, r.snapshot_url, `${r.camera_name} · ${r.date_str} ${r.time_str}`, r.snapshot_url);
            left.appendChild(img);
          }
          const txt = document.createElement("div");
          txt.innerHTML = `<strong>${r.camera_name}</strong><div class="muted">${r.date_str} ${r.time_str}</div>`;
          left.appendChild(txt);

          const badge = document.createElement("span");
          badge.className = `pill ${r.cls === "no_helmet" ? "pill-red" : "pill-green"}`;
          badge.textContent = `${r.cls === "no_helmet" ? "ไม่สวม" : "สวม"} ${r.confidence}%`;
          row.append(left, badge);
          recEl.appendChild(row);
        });
      }

      // Camera summary
      const camEl = $("dashCamSummary");
      camEl.innerHTML = "";
      (d.cameras || []).forEach((c) => {
        const row = document.createElement("div");
        row.className = "list-row";
        const pillCls = c.online ? "pill-green" : (c.enabled ? "pill-red" : "pill-gray");
        const stTxt = c.online ? `ออนไลน์ · ${c.fps} FPS` : c.status_text;
        row.innerHTML = `<div><strong>${c.name}</strong><div class="muted">${c.location || "-"}</div></div>`;
        const p = document.createElement("span");
        p.className = `pill ${pillCls}`;
        p.textContent = stTxt;
        row.appendChild(p);
        camEl.appendChild(row);
      });

      // Web popup & sound notification on new violation
      if (d.latest_alert && d.latest_alert.id !== state.lastAlertId) {
        if (state.lastAlertId !== null) {
          if (state.webNotify.popup) {
            showToast(`${d.latest_alert.camera_name}: ไม่สวมหมวก (${d.latest_alert.confidence}%)`, state.webNotify.duration_sec);
          }
          if (state.webNotify.sound) playBeep();
        }
        state.lastAlertId = d.latest_alert.id;
      }
    } catch { /* handled */ }
  }

  // ---------------- 3. LIVE CAMERAS & UPLOAD ----------------
  document.querySelectorAll(".grid-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.gridCount = Number(btn.dataset.grid);
      document.querySelectorAll(".grid-btn").forEach((b) => {
        b.classList.toggle("btn-primary", b === btn);
        b.classList.toggle("btn-ghost", b !== btn);
      });
      $("cameraGrid").className = `cam-grid grid-${state.gridCount}`;
      loadLiveCameras();
    });
  });

  async function loadLiveCameras() {
    try {
      const data = await api("/api/cameras");
      const cams = (data.cameras || []).slice(0, state.gridCount);
      const grid = $("cameraGrid");
      grid.innerHTML = "";
      const isAdmin = state.user?.role === "admin";

      cams.forEach((c) => {
        const tile = document.createElement("div");
        tile.className = "cam-tile";

        const head = document.createElement("div");
        head.className = "cam-head";
        head.innerHTML = `<div><strong>${c.name}</strong> <span class="muted">(${c.location || "-"})</span></div>`;
        const stBadge = document.createElement("span");
        stBadge.className = `pill ${c.online ? "pill-green" : (c.enabled ? "pill-red" : "pill-gray")}`;
        stBadge.id = `camStatus-${c.id}`;
        stBadge.textContent = c.status_text;
        head.appendChild(stBadge);

        const box = document.createElement("div");
        box.className = "cam-feed-box";
        if (c.enabled && c.source) {
          const img = document.createElement("img");
          img.src = `/video_feed/${c.id}?t=${Date.now()}`;
          img.alt = c.name;
          img.onclick = () => openImageModal(`${c.name} (${c.location || "-"})`, `/video_feed/${c.id}?t=${Date.now()}`, `สถานะ: ${c.status_text}`);
          box.appendChild(img);
        } else {
          box.innerHTML = `<div class="cam-placeholder">กล้องปิดใช้งานหรือยังไม่ระบุแหล่งสัญญาณ</div>`;
        }

        const foot = document.createElement("div");
        foot.className = "cam-foot";
        const fpsSpan = document.createElement("span");
        fpsSpan.className = "mono";
        fpsSpan.id = `camFps-${c.id}`;
        fpsSpan.textContent = `${c.fps} FPS · ล่าสุด ${c.last_frame_at}`;
        foot.appendChild(fpsSpan);

        if (isAdmin && c.enabled) {
          const recBtn = document.createElement("button");
          recBtn.className = "btn btn-sm btn-ghost";
          recBtn.type = "button";
          recBtn.textContent = "เชื่อมต่อใหม่";
          recBtn.onclick = async () => {
            await api(`/api/cameras/${c.id}/reconnect`, { method: "POST" });
            showToast(`สั่งเชื่อมต่อ ${c.name} ใหม่แล้ว`);
            setTimeout(loadLiveCameras, 800);
          };
          foot.appendChild(recBtn);
        }

        tile.append(head, box, foot);
        grid.appendChild(tile);
      });
    } catch { /* handled */ }
  }

  async function refreshCamerasMeta() {
    try {
      const data = await api("/api/cameras");
      (data.cameras || []).forEach((c) => {
        const st = $(`camStatus-${c.id}`);
        const fp = $(`camFps-${c.id}`);
        if (st) {
          st.className = `pill ${c.online ? "pill-green" : (c.enabled ? "pill-red" : "pill-gray")}`;
          st.textContent = c.status_text;
        }
        if (fp) fp.textContent = `${c.fps} FPS · ล่าสุด ${c.last_frame_at}`;
      });
      const vs = data.video_state;
      if (vs) {
        $("uploadStatusText").textContent = vs.running
          ? `${vs.label} (${vs.frame_current}/${vs.frame_total} เฟรม · ${vs.fps} FPS)`
          : vs.label;
        $("stopUploadVideoBtn").classList.toggle("hidden", !vs.running);
      }
    } catch { /* ignore */ }
  }

  $("liveImgInput").addEventListener("change", async () => {
    const f = $("liveImgInput").files[0];
    $("liveImgInput").value = "";
    if (!f) return;
    const fd = new FormData();
    fd.append("file", f);
    try {
      const res = await api("/api/detect_image", { method: "POST", body: fd });
      $("uploadResultWrap").classList.remove("hidden");
      $("uploadResultImg").src = res.image;
      $("uploadResultMeta").textContent = `${f.name} · พบ ${res.detections.length} รายการ (${res.inference_ms} ms)`;
      $("stopUploadVideoBtn").classList.add("hidden");
    } catch (err) {
      showToast(err.message);
    }
  });

  $("liveVidInput").addEventListener("change", async () => {
    const f = $("liveVidInput").files[0];
    $("liveVidInput").value = "";
    if (!f) return;
    const fd = new FormData();
    fd.append("file", f);
    try {
      await api("/api/upload_video", { method: "POST", body: fd });
      $("uploadResultWrap").classList.remove("hidden");
      $("uploadResultImg").src = `/video_feed?t=${Date.now()}`;
      $("uploadResultMeta").textContent = `กำลังวิเคราะห์วิดีโอ: ${f.name}`;
      $("stopUploadVideoBtn").classList.remove("hidden");
    } catch (err) {
      showToast(err.message);
    }
  });

  $("stopUploadVideoBtn").onclick = async () => {
    await api("/api/video/stop", { method: "POST" });
    $("stopUploadVideoBtn").classList.add("hidden");
    showToast("หยุดวิเคราะห์วิดีโอแล้ว");
  };

  // ---------------- 3B. BROWSER CAMERA (VISITOR WEBCAM / PHONE) ----------------
  const bCam = {
    stream: null,
    timer: null,
    inFlight: false,
    capCanvas: document.createElement("canvas"),
  };

  function drawBrowserBoxes(detections, frameW, frameH) {
    const video = $("browserVideo");
    const overlay = $("browserOverlay");
    if (!video.videoWidth || !video.videoHeight) return;
    if (overlay.width !== video.videoWidth || overlay.height !== video.videoHeight) {
      overlay.width = video.videoWidth;
      overlay.height = video.videoHeight;
    }
    const ctx = overlay.getContext("2d");
    ctx.clearRect(0, 0, overlay.width, overlay.height);

    const sx = overlay.width / Math.max(1, frameW);
    const sy = overlay.height / Math.max(1, frameH);
    const colorMap = {
      no_helmet: "#ef4444",
      helmet: "#22c55e",
      rider: "#3b82f6",
      bike: "#f97316",
    };

    (detections || []).forEach((d) => {
      const [bx1, by1, bx2, by2] = d.bbox || [0, 0, 0, 0];
      const x = bx1 * sx;
      const y = by1 * sy;
      const w = (bx2 - bx1) * sx;
      const h = (by2 - by1) * sy;
      const col = colorMap[d.class] || "#94a3b8";

      ctx.strokeStyle = col;
      ctx.lineWidth = 3;
      ctx.strokeRect(x, y, w, h);

      const text = d.class === "no_helmet"
        ? `NO HELMET ${d.confidence}%`
        : d.class === "helmet"
        ? `WITH HELMET ${d.confidence}%`
        : d.label;

      ctx.font = "bold 14px 'Noto Sans Thai', sans-serif";
      const tw = ctx.measureText(text).width + 12;
      const ty = Math.max(22, y);
      ctx.fillStyle = col;
      ctx.fillRect(x, ty - 22, tw, 22);
      ctx.fillStyle = "#ffffff";
      ctx.fillText(text, x + 6, ty - 6);
    });
  }

  function stopBrowserCamera() {
    clearInterval(bCam.timer);
    bCam.timer = null;
    bCam.inFlight = false;
    if (bCam.stream) {
      bCam.stream.getTracks().forEach((t) => t.stop());
      bCam.stream = null;
    }
    const video = $("browserVideo");
    if (video) video.srcObject = null;
    if ($("browserCamStage")) $("browserCamStage").classList.add("hidden");
    if ($("browserCamPlaceholder")) $("browserCamPlaceholder").classList.remove("hidden");
    if ($("stopBrowserCamBtn")) $("stopBrowserCamBtn").classList.add("hidden");
    if ($("startBrowserCamBtn")) $("startBrowserCamBtn").classList.remove("hidden");
    if ($("browserCamStats")) $("browserCamStats").textContent = "ปิดกล้องแล้ว";
  }

  async function captureAndDetectBrowserFrame() {
    if (bCam.inFlight || !bCam.stream) return;
    const video = $("browserVideo");
    if (!video.videoWidth || !video.videoHeight) return;

    bCam.inFlight = true;
    try {
      const targetW = Math.min(640, video.videoWidth);
      const targetH = Math.round((video.videoHeight * targetW) / video.videoWidth);
      bCam.capCanvas.width = targetW;
      bCam.capCanvas.height = targetH;
      bCam.capCanvas.getContext("2d").drawImage(video, 0, 0, targetW, targetH);

      const blob = await new Promise((res) => bCam.capCanvas.toBlob(res, "image/jpeg", 0.78));
      if (!blob) return;

      const fd = new FormData();
      fd.append("file", blob, "frame.jpg");
      fd.append("camera_label", `กล้องผู้ชม (${state.user?.username || "visitor"})`);
      const res = await api("/api/detect_frame", { method: "POST", body: fd });
      drawBrowserBoxes(res.detections, res.frame_w, res.frame_h);
      $("browserCamStats").textContent = `กำลังตรวจจับ · ${res.inference_ms} ms · สวมหมวก ${res.counts.helmet} | ไม่สวม ${res.counts.no_helmet}`;
    } catch {
      /* ignore transient frame errors */
    } finally {
      bCam.inFlight = false;
    }
  }

  async function startBrowserCamera() {
    if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
      $("browserHttpsWarn").classList.remove("hidden");
      showToast("เบราว์เซอร์บล็อกการเข้าถึงกล้อง (ต้องเปิดผ่าน https:// หรือ localhost)");
      return;
    }
    $("browserHttpsWarn").classList.add("hidden");
    stopBrowserCamera();

    const facing = $("browserFacingSelect").value;
    try {
      bCam.stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: { ideal: facing }, width: { ideal: 1280 }, height: { ideal: 720 } },
        audio: false,
      });
      $("browserVideo").srcObject = bCam.stream;
      $("browserCamPlaceholder").classList.add("hidden");
      $("browserCamStage").classList.remove("hidden");
      $("startBrowserCamBtn").classList.add("hidden");
      $("stopBrowserCamBtn").classList.remove("hidden");
      $("browserCamStats").textContent = "กำลังเริ่มตรวจจับ...";

      bCam.timer = setInterval(captureAndDetectBrowserFrame, 200);
      showToast("เปิดกล้องเครื่องนี้แล้ว");
    } catch (err) {
      showToast(`ไม่สามารถเปิดกล้องได้: ${err.message || "กรุณาอนุญาตสิทธิ์กล้อง"}`);
    }
  }

  $("startBrowserCamBtn").onclick = startBrowserCamera;
  $("stopBrowserCamBtn").onclick = stopBrowserCamera;
  $("browserFacingSelect").onchange = () => {
    if (bCam.stream) startBrowserCamera();
  };

  // ---------------- 4. DETECTION HISTORY ----------------
  async function populateCamDropdown(selectId) {
    try {
      const data = await api("/api/cameras");
      const sel = $(selectId);
      const cur = sel.value;
      sel.innerHTML = `<option value="">ทุกกล้อง</option>`;
      (data.cameras || []).forEach((c) => {
        const opt = document.createElement("option");
        opt.value = c.id;
        opt.textContent = c.name;
        sel.appendChild(opt);
      });
      ["image-upload", "video-upload"].forEach((k) => {
        const opt = document.createElement("option");
        opt.value = k;
        opt.textContent = k === "image-upload" ? "อัปโหลดภาพ" : "ไฟล์วิดีโอ";
        sel.appendChild(opt);
      });
      sel.value = cur;
    } catch { /* ignore */ }
  }

  async function loadHistory(page = state.historyPage) {
    state.historyPage = page;
    await populateCamDropdown("hCam");
    const qs = new URLSearchParams({
      page: String(page),
      page_size: "10",
      search: $("hSearch").value.trim(),
      start_dt: $("hStart").value,
      end_dt: $("hEnd").value,
      camera_id: $("hCam").value,
      cls: $("hCls").value,
      min_conf: $("hMinConf").value || "0",
    });

    try {
      const data = await api(`/api/detections?${qs.toString()}`);
      const tb = $("historyTbody");
      tb.innerHTML = "";
      const isAdmin = state.user?.role === "admin";

      if (!data.items.length) {
        tb.innerHTML = `<tr><td colspan="6" class="muted" style="text-align:center;padding:1.5rem">ไม่พบข้อมูลที่ตรงกับเงื่อนไข</td></tr>`;
      } else {
        data.items.forEach((it) => {
          const tr = document.createElement("tr");
          const thumbHtml = it.snapshot_url
            ? `<img class="thumb-sm" src="${it.snapshot_url}" alt="thumb" />`
            : `<span class="muted">-</span>`;
          tr.innerHTML = `
            <td>${thumbHtml}</td>
            <td class="mono">${it.date_str} ${it.time_str}</td>
            <td><strong>${it.camera_name}</strong><div class="muted">${it.camera_location || "-"}</div></td>
            <td><span class="pill ${it.cls === "no_helmet" ? "pill-red" : "pill-green"}">${it.cls}</span></td>
            <td class="mono">${it.confidence}%</td>
            <td class="actions-cell"></td>
          `;
          const thumbEl = tr.querySelector("img");
          if (thumbEl) {
            thumbEl.onclick = () => openImageModal(
              `${it.label} (${it.confidence}%)`,
              it.snapshot_url,
              `จุดกล้อง: ${it.camera_name} (${it.camera_location}) · ${it.date_str} ${it.time_str}`,
              it.snapshot_url
            );
          }
          const act = tr.querySelector(".actions-cell");
          if (it.snapshot_url) {
            const dl = document.createElement("a");
            dl.className = "btn btn-sm btn-ghost";
            dl.href = it.snapshot_url;
            dl.download = it.snapshot_file || "evidence.jpg";
            dl.textContent = "⬇";
            dl.title = "ดาวน์โหลดรูป";
            act.appendChild(dl);
          }
          if (isAdmin) {
            const del = document.createElement("button");
            del.className = "btn btn-sm btn-danger";
            del.type = "button";
            del.textContent = "ลบ";
            del.style.marginLeft = "4px";
            del.onclick = async () => {
              const ok = await confirmDialog("ยืนยันการลบรายการ", `ต้องการลบรายการ #${it.id} (${it.camera_name}) หรือไม่?`);
              if (!ok) return;
              await api(`/api/detections/${it.id}`, { method: "DELETE" });
              showToast("ลบรายการและบันทึก Audit Log แล้ว");
              loadHistory(state.historyPage);
            };
            act.appendChild(del);
          }
          tb.appendChild(tr);
        });
      }

      $("hPageInfo").textContent = `หน้า ${data.page} / ${data.total_pages} (ทั้งหมด ${data.total} รายการ)`;
      $("hPrevBtn").disabled = data.page <= 1;
      $("hNextBtn").disabled = data.page >= data.total_pages;
    } catch { /* handled */ }
  }

  $("hFilterBtn").onclick = () => loadHistory(1);
  $("hResetBtn").onclick = () => {
    $("hSearch").value = "";
    $("hStart").value = "";
    $("hEnd").value = "";
    $("hCam").value = "";
    $("hCls").value = "";
    $("hMinConf").value = "";
    loadHistory(1);
  };
  $("hPrevBtn").onclick = () => loadHistory(Math.max(1, state.historyPage - 1));
  $("hNextBtn").onclick = () => loadHistory(state.historyPage + 1);

  // ---------------- 5. MODEL PERFORMANCE ----------------
  function renderLineSvg(containerId, epochs, seriesDefs) {
    const el = $(containerId);
    if (!epochs || !epochs.length) {
      el.innerHTML = `<div class="muted" style="padding:3rem 0;text-align:center">ยังไม่มีไฟล์ results.csv — อัปโหลดจาก YOLOv8 เพื่อดูกราฟราย Epoch</div>`;
      return;
    }
    const W = 460, H = 210, padL = 34, padR = 12, padT = 14, padB = 26;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const allVals = seriesDefs.flatMap((s) => epochs.map((e) => Number(e[s.key] || 0)));
    const maxV = Math.max(0.01, ...allVals);

    let paths = "";
    seriesDefs.forEach((s) => {
      const pts = epochs.map((e, i) => {
        const x = padL + (epochs.length === 1 ? plotW / 2 : (i / (epochs.length - 1)) * plotW);
        const y = padT + plotH - (Number(e[s.key] || 0) / maxV) * plotH;
        return `${x.toFixed(1)},${y.toFixed(1)}`;
      });
      paths += `<polyline fill="none" stroke="${s.color}" stroke-width="2.2" points="${pts.join(" ")}" />`;
    });

    el.innerHTML = `
      <svg viewBox="0 0 ${W} ${H}">
        <line x1="${padL}" y1="${padT}" x2="${padL}" y2="${padT + plotH}" stroke="#334155" />
        <line x1="${padL}" y1="${padT + plotH}" x2="${W - padR}" y2="${padT + plotH}" stroke="#334155" />
        <text x="4" y="${padT + 8}" fill="#94a3b8" font-size="9">${maxV.toFixed(2)}</text>
        <text x="4" y="${padT + plotH}" fill="#94a3b8" font-size="9">0</text>
        <text x="${padL}" y="${H - 6}" fill="#94a3b8" font-size="9">Epoch ${epochs[0].epoch}</text>
        <text x="${W - padR}" y="${H - 6}" text-anchor="end" fill="#94a3b8" font-size="9">Epoch ${epochs[epochs.length - 1].epoch}</text>
        ${paths}
      </svg>`;
  }

  async function loadModelPerformance() {
    try {
      const [perf, modelsRes] = await Promise.all([api("/api/model/performance"), api("/api/models")]);
      const mi = perf.model_info || {};
      $("mHeaderInfo").textContent = `โมเดลที่ใช้งาน: ${mi.filename} (${mi.size_mb} MB · ${mi.framework})`;
      $("mSourceNote").textContent = perf.has_csv
        ? `อ่านค่าจาก data/model/${perf.csv_filename} (${perf.summary.total_epochs} epochs, ดีที่สุด Epoch ${perf.summary.best_epoch})`
        : perf.source_note;

      const sel = $("mModelSelect");
      sel.innerHTML = "";
      (modelsRes.models || []).forEach((m) => {
        const opt = document.createElement("option");
        opt.value = m;
        opt.textContent = m;
        if (m === modelsRes.active) opt.selected = true;
        sel.appendChild(opt);
      });

      const s = perf.summary || {};
      $("mPrec").textContent = `${(Number(s.precision || 0) * 100).toFixed(1)}%`;
      $("mRec").textContent = `${(Number(s.recall || 0) * 100).toFixed(1)}%`;
      $("mF1").textContent = `${(Number(s.f1 || 0) * 100).toFixed(1)}%`;
      $("mMap50").textContent = `${(Number(s.map50 || 0) * 100).toFixed(1)}%`;
      $("mMap95").textContent = `${(Number(s.map50_95 || 0) * 100).toFixed(1)}%`;

      renderLineSvg("chartLoss", perf.epochs, [
        { key: "train_loss", color: "#3b82f6" },
        { key: "val_loss", color: "#ef4444" },
      ]);
      renderLineSvg("chartMetrics", perf.epochs, [
        { key: "precision", color: "#3b82f6" },
        { key: "recall", color: "#22c55e" },
        { key: "map50", color: "#f97316" },
      ]);

      // Confusion Matrix
      const cm = perf.confusion_matrix || {};
      const labels = cm.labels || [];
      const mat = cm.matrix || [];
      let cmHtml = `<table><thead><tr><th>Actual \\ Pred</th>${labels.map((l) => `<th>${l}</th>`).join("")}</tr></thead><tbody>`;
      mat.forEach((row, rIdx) => {
        cmHtml += `<tr><th>${labels[rIdx] || rIdx}</th>${row.map((v, cIdx) => `<td class="mono" style="${rIdx === cIdx ? "font-weight:700;color:#4ade80" : ""}">${v}</td>`).join("")}</tr>`;
      });
      cmHtml += `</tbody></table>`;
      $("confusionBox").innerHTML = cmHtml;

      // Per-class
      $("perClassTbody").innerHTML = (perf.per_class || []).map((c) => `
        <tr>
          <td><strong>${c.class}</strong></td>
          <td class="mono">${(c.precision * 100).toFixed(1)}%</td>
          <td class="mono">${(c.recall * 100).toFixed(1)}%</td>
          <td class="mono">${(c.f1 * 100).toFixed(1)}%</td>
          <td class="mono">${(c.map50 * 100).toFixed(1)}%</td>
          <td class="mono">${(c.map50_95 * 100).toFixed(1)}%</td>
        </tr>`).join("");

      // Lighting table
      $("lightingTbody").innerHTML = (perf.lighting_tests || []).map((l) => `
        <tr>
          <td><strong>${l.condition}</strong></td>
          <td class="mono">${l.samples}</td>
          <td class="mono">${(l.precision * 100).toFixed(1)}%</td>
          <td class="mono">${(l.recall * 100).toFixed(1)}%</td>
          <td class="mono">${(l.map50 * 100).toFixed(1)}%</td>
          <td>${l.note}</td>
        </tr>`).join("");
    } catch { /* handled */ }
  }

  $("mModelSelect").onchange = async () => {
    await api("/api/models/select", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ filename: $("mModelSelect").value }),
    });
    showToast(`สลับโมเดลเป็น ${$("mModelSelect").value} แล้ว`);
    loadModelPerformance();
  };

  $("resultsCsvInput").onchange = async () => {
    const f = $("resultsCsvInput").files[0];
    $("resultsCsvInput").value = "";
    if (!f) return;
    const fd = new FormData();
    fd.append("file", f);
    try {
      const res = await api("/api/model/upload_results", { method: "POST", body: fd });
      showToast(`อัปโหลด results.csv สำเร็จ (${res.epochs_count} epochs)`);
      loadModelPerformance();
    } catch (err) {
      showToast(err.message);
    }
  };

  // ---------------- 6. REPORTS (ADMIN) ----------------
  async function loadReport() {
    await populateCamDropdown("rCam");
    const qs = new URLSearchParams({
      start_dt: $("rStart").value,
      end_dt: $("rEnd").value,
      camera_id: $("rCam").value,
      cls: $("rCls").value,
    });
    try {
      const data = await api(`/api/reports/summary?${qs.toString()}`);
      const s = data.summary || {};
      $("rTotal").textContent = s.total ?? 0;
      $("rNoHelmet").textContent = s.no_helmet ?? 0;
      $("rHelmet").textContent = s.helmet ?? 0;
      $("rPct").textContent = `${s.no_helmet_pct ?? 0}%`;
      $("rAvgConf").textContent = `${s.avg_conf ?? 0}%`;
      $("rPrinter").textContent = state.user?.display_name || "Admin";
      $("rPrintDate").textContent = new Date().toLocaleString("th-TH");
      $("rScopeText").textContent = `ช่วงวันที่: ${$("rStart").value || "เริ่มต้น"} ถึง ${$("rEnd").value || "ปัจจุบัน"}`;

      $("reportTbody").innerHTML = (data.rows || []).map((r, i) => `
        <tr>
          <td class="mono">${i + 1}</td>
          <td class="mono">${r.date_str}</td>
          <td class="mono">${r.time_str}</td>
          <td>${r.camera_name} (${r.camera_location || "-"})</td>
          <td>${r.cls === "no_helmet" ? "ไม่สวมหมวก" : "สวมหมวก"}</td>
          <td class="mono">${r.confidence}%</td>
        </tr>`).join("") || `<tr><td colspan="6" style="text-align:center">ไม่มีข้อมูลในช่วงที่เลือก</td></tr>`;
    } catch { /* handled */ }
  }

  $("rLoadBtn").onclick = loadReport;
  $("rExportBtn").onclick = () => {
    const qs = new URLSearchParams({
      start_dt: $("rStart").value,
      end_dt: $("rEnd").value,
      camera_id: $("rCam").value,
      cls: $("rCls").value,
    });
    window.location.href = `/api/reports/export?${qs.toString()}`;
  };
  $("rPrintBtn").onclick = () => {
    $("rPrintDate").textContent = new Date().toLocaleString("th-TH");
    window.print();
  };

  // ---------------- 7. SYSTEM STATUS (ADMIN) ----------------
  function fmtUptime(sec) {
    const h = Math.floor(sec / 3600);
    const m = Math.floor((sec % 3600) / 60);
    const s = sec % 60;
    return `${h}h ${m}m ${s}s`;
  }

  async function loadSystemStatus() {
    try {
      const d = await api("/api/system/status");
      $("sysCpu").textContent = `${d.cpu_percent}%`;
      $("sysRam").textContent = `${d.ram.percent}% (${d.ram.used_gb}/${d.ram.total_gb} GB)`;
      $("sysGpu").textContent = d.gpu.available ? `${d.gpu.name} (${d.gpu.memory_used_mb} MB)` : "CPU Mode";
      $("sysDisk").textContent = `Evidence ${d.evidence.used_mb} MB · DB ${d.database.size_kb} KB (เหลือ ${d.evidence.disk_free_gb} GB)`;
      $("sysUptime").textContent = `${fmtUptime(d.uptime_sec)} · ${d.model_version}`;

      $("sysCamTbody").innerHTML = (d.cameras || []).map((c) => `
        <tr>
          <td class="mono">${c.id}</td>
          <td>${c.name}</td>
          <td><span class="pill ${c.online ? "pill-green" : (c.enabled ? "pill-red" : "pill-gray")}">${c.status_text}</span></td>
          <td class="mono">${c.fps}</td>
          <td class="mono">${c.last_frame_at}</td>
          <td class="mono">${c.reconnect_count}</td>
        </tr>`).join("");

      const errBox = $("sysErrorList");
      errBox.innerHTML = !(d.recent_errors || []).length
        ? `<div class="muted">ไม่พบข้อผิดพลาดล่าสุด</div>`
        : d.recent_errors.map((e) => `<div class="list-row"><span class="mono">${e.time} [${e.level}]</span><span>${e.message}</span></div>`).join("");
    } catch { /* handled */ }
  }

  // ---------------- 8. USERS & AUDIT (ADMIN) ----------------
  async function loadUsersAndAudit() {
    try {
      const [uRes, aRes] = await Promise.all([
        api("/api/users"),
        api(`/api/audit?search=${encodeURIComponent($("auditSearch").value.trim())}&status=${encodeURIComponent($("auditStatus").value)}`),
      ]);

      const uList = $("usersList");
      uList.innerHTML = "";
      (uRes.users || []).forEach((u) => {
        const row = document.createElement("div");
        row.className = "list-row";
        row.innerHTML = `<div><strong>${u.username}</strong> (${u.display_name})<div class="muted">อัปเดตล่าสุด: ${u.updated_at}</div></div>`;
        const right = document.createElement("div");
        right.className = "btn-group";
        const lockSpan = document.createElement("span");
        lockSpan.className = `pill ${u.is_locked ? "pill-red" : "pill-green"}`;
        lockSpan.textContent = u.is_locked ? `ล็อก (${u.lock_remaining_sec}s)` : "ปกติ";
        right.appendChild(lockSpan);
        if (u.is_locked) {
          const ul = document.createElement("button");
          ul.className = "btn btn-sm btn-ghost";
          ul.textContent = "ปลดล็อก";
          ul.onclick = async () => {
            await api("/api/users/unlock", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ username: u.username }),
            });
            showToast(`ปลดล็อก ${u.username} แล้ว`);
            loadUsersAndAudit();
          };
          right.appendChild(ul);
        }
        row.appendChild(right);
        uList.appendChild(row);
      });

      $("auditTbody").innerHTML = (aRes.logs || []).map((l) => `
        <tr>
          <td class="mono">${l.created_at}</td>
          <td><strong>${l.username}</strong></td>
          <td class="mono">${l.action}</td>
          <td>${l.target}</td>
          <td>${l.detail}</td>
          <td><span class="pill ${l.status === "failed" ? "pill-red" : (l.status === "success" ? "pill-green" : "pill-gray")}">${l.status}</span></td>
          <td class="mono">${l.ip}</td>
        </tr>`).join("") || `<tr><td colspan="7" class="muted" style="text-align:center">ไม่มีประวัติ Audit</td></tr>`;
    } catch { /* handled */ }
  }

  $("changePwForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/users/password", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          username: $("pwAccount").value,
          new_password: $("pwNew").value,
        }),
      });
      $("pwNew").value = "";
      showToast("เปลี่ยนรหัสผ่านสำเร็จ");
      loadUsersAndAudit();
    } catch (err) {
      showToast(err.message);
    }
  });

  $("auditSearchBtn").onclick = loadUsersAndAudit;
  $("auditClearBtn").onclick = async () => {
    const ok = await confirmDialog("ยืนยันล้างประวัติ Audit Log", "ต้องการล้างประวัติการเข้าสู่ระบบและการใช้งานทั้งหมดหรือไม่?");
    if (!ok) return;
    await api("/api/audit/clear", { method: "POST" });
    showToast("ล้างประวัติ Audit Log แล้ว");
    loadUsersAndAudit();
  };

  // ---------------- 9. SETTINGS (ADMIN) ----------------
  document.querySelectorAll(".token-eye").forEach((btn) => {
    btn.addEventListener("click", () => {
      const inp = $(btn.dataset.target);
      inp.type = inp.type === "password" ? "text" : "password";
    });
  });

  function fillSettingsForm(s) {
    $("setConf").value = s.conf_threshold;
    $("setImgsz").value = String(s.imgsz);
    $("setFrameSkip").value = s.frame_skip;
    $("setCooldown").value = s.cooldown_sec;
    $("setEvidenceDir").value = s.evidence_dir;
    $("setRetention").value = s.retention_days;
    $("setTimeout").value = s.session_timeout_min;
    $("setDual").checked = !!s.dual_model;

    $("setWebPopup").checked = !!s.web_notify_popup;
    $("setWebSound").checked = !!s.web_notify_sound;
    $("setWebDur").value = s.web_notify_duration_sec;

    $("setLineOn").checked = !!s.line_enabled;
    $("setLineToken").value = s.line_token || "";
    $("setTgOn").checked = !!s.telegram_enabled;
    $("setTgToken").value = s.telegram_bot_token || "";
    $("setTgChat").value = s.telegram_chat_id || "";

    const camWrap = $("camConfigList");
    camWrap.innerHTML = "";
    (s.cameras || []).forEach((c, idx) => {
      const row = document.createElement("div");
      row.className = "cam-cfg-row";
      row.dataset.camId = c.id;
      row.innerHTML = `
        <input class="cfg-name" type="text" value="${c.name}" placeholder="ชื่อกล้อง #${idx + 1}" required />
        <input class="cfg-loc" type="text" value="${c.location || ""}" placeholder="จุดติดตั้ง" />
        <input class="cfg-src" type="text" value="${c.source || ""}" placeholder="0 หรือ rtsp://..." />
        <label style="display:inline-flex;align-items:center;gap:0.4rem;margin:0;color:var(--text)">
          <input class="cfg-en" type="checkbox" ${c.enabled ? "checked" : ""} /> เปิด
        </label>
      `;
      camWrap.appendChild(row);
    });
  }

  async function loadSettings() {
    try {
      const data = await api("/api/settings");
      fillSettingsForm(data.settings);
    } catch { /* handled */ }
  }

  $("settingsForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const cams = [...document.querySelectorAll(".cam-cfg-row")].map((row) => ({
      id: row.dataset.camId,
      name: row.querySelector(".cfg-name").value.trim(),
      location: row.querySelector(".cfg-loc").value.trim(),
      source: row.querySelector(".cfg-src").value.trim(),
      enabled: row.querySelector(".cfg-en").checked,
    }));

    const payload = {
      conf_threshold: Number($("setConf").value),
      imgsz: Number($("setImgsz").value),
      frame_skip: Number($("setFrameSkip").value),
      cooldown_sec: Number($("setCooldown").value),
      evidence_dir: $("setEvidenceDir").value.trim(),
      retention_days: Number($("setRetention").value),
      session_timeout_min: Number($("setTimeout").value),
      dual_model: $("setDual").checked,
      web_notify_popup: $("setWebPopup").checked,
      web_notify_sound: $("setWebSound").checked,
      web_notify_duration_sec: Number($("setWebDur").value),
      line_enabled: $("setLineOn").checked,
      line_token: $("setLineToken").value.trim(),
      telegram_enabled: $("setTgOn").checked,
      telegram_bot_token: $("setTgToken").value.trim(),
      telegram_chat_id: $("setTgChat").value.trim(),
      cameras: cams,
    };

    try {
      const res = await api("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      state.webNotify = {
        popup: res.settings.web_notify_popup,
        sound: res.settings.web_notify_sound,
        duration_sec: res.settings.web_notify_duration_sec,
      };
      showToast("บันทึกและใช้งานการตั้งค่าใหม่ทันทีแล้ว");
    } catch (err) {
      showToast(err.message);
    }
  });

  $("resetSettingsBtn").onclick = async () => {
    const ok = await confirmDialog("คืนค่าเริ่มต้น", "ต้องการคืนค่าการตั้งค่าระบบทั้งหมดเป็นค่าเริ่มต้นหรือไม่?");
    if (!ok) return;
    const res = await api("/api/settings/reset", { method: "POST" });
    fillSettingsForm(res.settings);
    showToast("คืนค่าเริ่มต้นเรียบร้อยแล้ว");
  };

  $("testNotifyBtn").onclick = async () => {
    try {
      const res = await api("/api/notify/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          line_enabled: $("setLineOn").checked,
          line_token: $("setLineToken").value.trim(),
          telegram_enabled: $("setTgOn").checked,
          telegram_bot_token: $("setTgToken").value.trim(),
          telegram_chat_id: $("setTgChat").value.trim(),
        }),
      });
      showToast(`ผลการทดสอบ: ${JSON.stringify(res.results)}`);
    } catch (err) {
      showToast(err.message);
    }
  };

  // Boot
  initSession();
})();
