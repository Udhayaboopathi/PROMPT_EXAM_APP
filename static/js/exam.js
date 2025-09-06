(() => {
  const submitted = !!window.APP?.submitted;
  const initialCanEdit = !!window.APP?.canEdit;
  const initialExamStarted = !!window.APP?.examStarted;
  const initialEndsAtTs = window.APP?.endsAtTs || null;
  const wsUrl = window.APP?.wsUrl;

  const $answer = document.getElementById("answer");
  const $submit = document.getElementById("submit-btn");
  const $autosave = document.getElementById("autosave-status");
  const $examState = document.getElementById("exam-state");
  const $timer = document.getElementById("exam-timer");
  const $fsOverlay = document.getElementById("fs-overlay");
  const $fsBtn = document.getElementById("fs-btn");
  const $wordCounter = document.getElementById("word-counter");
  const $charCounter = document.getElementById("char-counter");

  let ws, autosaveTimer, countdownTimer, pingHandle;
  let endsAtTs = initialEndsAtTs;
  let lastSavedText = $answer ? $answer.value : "";
  let locked = submitted || !initialCanEdit;
  let examStarted = initialExamStarted;
  let SUBMITTING = false;
  let triedAutoFS = false;
  let wsRetry = 0;
  let redirected = false;
  let finalized = submitted; // NEW: tracks if submission (manual or auto) is done
  let autoAlertShown = false; // NEW: avoid repeating policy alert

  function logErr(...a) {
    try {
      console.error("[exam]", ...a);
    } catch {}
  }

  // ---------------- Word / Char Counter ----------------
  function updateCounts() {
    if (!$answer) return;
    const txt = $answer.value;
    const words = txt.trim() ? txt.trim().split(/\s+/).length : 0;
    if ($wordCounter) $wordCounter.textContent = words;
    if ($charCounter) $charCounter.textContent = txt.length;
  }
  if ($answer) {
    $answer.addEventListener("input", updateCounts);
    updateCounts();
  }

  // ---------------- Fullscreen Helpers ----------------
  const isFullscreen = () =>
    !!(
      document.fullscreenElement ||
      document.webkitFullscreenElement ||
      document.mozFullScreenElement
    );

  async function requestFullscreen() {
    try {
      const el = document.documentElement;
      if (el.requestFullscreen) await el.requestFullscreen();
      else if (el.webkitRequestFullscreen) await el.webkitRequestFullscreen();
      else if (el.mozRequestFullScreen) await el.mozRequestFullScreen();
    } catch {}
  }
  function showFsOverlay() {
    $fsOverlay?.classList.remove("hidden");
  }
  function hideFsOverlay() {
    $fsOverlay?.classList.add("hidden");
  }

  async function ensureFullscreenSoon() {
    if (isFullscreen()) {
      hideFsOverlay();
      return;
    }
    if (!triedAutoFS) {
      triedAutoFS = true;
      await requestFullscreen();
      setTimeout(() => {
        if (!isFullscreen()) showFsOverlay();
        else hideFsOverlay();
      }, 200);
    } else if (!isFullscreen()) {
      showFsOverlay();
    }
  }
  function attachGestureFullscreen() {
    const handler = async () => {
      await requestFullscreen();
      if (isFullscreen()) {
        hideFsOverlay();
        remove();
      }
    };
    const remove = () =>
      ["click", "keydown", "touchstart", "pointerdown"].forEach((ev) =>
        document.removeEventListener(ev, handler, true)
      );
    ["click", "keydown", "touchstart", "pointerdown"].forEach((ev) =>
      document.addEventListener(ev, handler, true)
    );
  }
  function watchFullscreenChange() {
    const onChange = () => {
      if (isFullscreen()) hideFsOverlay();
      else showFsOverlay();
    };
    [
      "fullscreenchange",
      "webkitfullscreenchange",
      "mozfullscreenchange",
    ].forEach((ev) => document.addEventListener(ev, onChange));
  }

  function setExamStateText(s) {
    if ($examState) $examState.textContent = s;
  }

  // ---------------- UI Lock / Unlock ----------------
  function disableEditingUI() {
    locked = true;
    if ($answer) $answer.setAttribute("disabled", "true");
    if ($submit) {
      $submit.setAttribute("disabled", "true");
      $submit.classList.add("cursor-not-allowed", "bg-indigo-300");
      $submit.classList.remove("bg-indigo-600", "hover:bg-indigo-700");
    }
  }
  function enableEditingUI() {
    if (submitted || finalized) return;
    locked = false;
    if ($answer) $answer.removeAttribute("disabled");
    if ($submit) {
      $submit.removeAttribute("disabled");
      $submit.classList.remove("cursor-not-allowed", "bg-indigo-300");
      $submit.classList.add("bg-indigo-600");
    }
  }

  // ---------------- Autosave ----------------
  async function partialSave() {
    if (locked || finalized || !$answer) return;
    const text = $answer.value;
    if (text === lastSavedText) {
      $autosave && ($autosave.textContent = "Autosave: no changes");
      return;
    }
    try {
      const form = new FormData();
      form.append("answer", text);
      const res = await fetch("/exam/partial_save", {
        method: "POST",
        body: form,
      });
      if (res.ok) {
        const data = await res.json();
        if (data.status === "ok") {
          lastSavedText = text;
          $autosave &&
            ($autosave.textContent = "Autosave: " + data.autosaved_at);
        } else {
          $autosave &&
            ($autosave.textContent =
              "Autosave: " + (data.reason || data.status));
        }
      } else {
        $autosave && ($autosave.textContent = "Autosave failed");
      }
    } catch {
      $autosave && ($autosave.textContent = "Autosave error");
    }
  }

  function redirectSubmitted() {
    if (redirected) return;
    redirected = true;
    setTimeout(() => {
      window.location.replace("/exam/submitted");
    }, 200);
  }

  // ---------------- Final Submission ----------------
  async function finalSubmit(auto = false, action = "Auto-submit") {
    if (finalized && auto) {
      // Already done; just ensure redirect
      redirectSubmitted();
      return;
    }
    if (SUBMITTING) return;
    if (locked && !auto) return;

    // Mark as finalized immediately so subsequent triggers stop
    finalized = true;
    SUBMITTING = true;
    disableEditingUI();

    const text = $answer ? $answer.value : "";
    try {
      if (auto) {
        const form = new FormData();
        form.append("action", action);
        form.append("answer", text);
        await fetch("/exam/cheat_event", { method: "POST", body: form }).catch(
          () => {}
        );
        lockUI();
        redirectSubmitted();
      } else {
        const form = new FormData();
        form.append("answer", text);
        const res = await fetch("/exam/submit", { method: "POST", body: form });
        if (!res.ok) throw new Error("Submit failed " + res.status);
        const data = await res.json();
        if (data.status === "error") {
          alert("Error: " + data.reason);
          finalized = false; // allow retry
          enableEditingUI();
          SUBMITTING = false;
          return;
        }
        lockUI();
        redirectSubmitted();
      }
    } catch (e) {
      logErr(e);
      if (!auto) {
        finalized = false; // allow user to retry manual submit
        enableEditingUI();
      }
    } finally {
      SUBMITTING = false;
    }
  }

  function lockUI() {
    disableEditingUI();
    if ($autosave) $autosave.textContent = "Submitted";
    clearInterval(autosaveTimer);
    clearInterval(countdownTimer);
    if (pingHandle) {
      clearInterval(pingHandle);
      pingHandle = null;
    }
    detachCheatListeners(); // NEW: stop further policy triggers
  }

  // ---------------- Cheat Detection ----------------
  // Keep references so we can remove them
  const onContextMenu = (e) => e.preventDefault();
  const onClipboardBlock = (e) => e.preventDefault();
  const onKeyDown = (e) => {
    const key = e.key.toLowerCase();
    if (e.ctrlKey || e.metaKey || ["f11", "printscreen"].includes(key)) {
      e.preventDefault();
      e.stopPropagation();
    }
  };
  const onFullscreenChange = () => {
    if (!isFullscreen()) logAndAutoSubmit("Exited fullscreen");
  };
  const onVisibilityChange = () => {
    if (document.visibilityState !== "visible")
      logAndAutoSubmit("Tab hidden/minimized");
  };
  const onWindowBlur = () => logAndAutoSubmit("Window lost focus");

  function detachCheatListeners() {
    document.removeEventListener("contextmenu", onContextMenu);
    ["copy", "cut", "paste"].forEach((ev) =>
      document.removeEventListener(ev, onClipboardBlock)
    );
    document.removeEventListener("keydown", onKeyDown, true);
    document.removeEventListener("fullscreenchange", onFullscreenChange);
    document.removeEventListener("webkitfullscreenchange", onFullscreenChange);
    document.removeEventListener("mozfullscreenchange", onFullscreenChange);
    document.removeEventListener("visibilitychange", onVisibilityChange);
    window.removeEventListener("blur", onWindowBlur);
  }

  function setupCheatPrevention() {
    document.addEventListener("contextmenu", onContextMenu);
    ["copy", "cut", "paste"].forEach((ev) =>
      document.addEventListener(ev, onClipboardBlock)
    );
    document.addEventListener("keydown", onKeyDown, true);
    document.addEventListener("fullscreenchange", onFullscreenChange);
    document.addEventListener("webkitfullscreenchange", onFullscreenChange);
    document.addEventListener("mozfullscreenchange", onFullscreenChange);
    document.addEventListener("visibilitychange", onVisibilityChange);
    window.addEventListener("blur", onWindowBlur);
  }

  async function logAndAutoSubmit(action) {
    if (finalized) return; // NEW: ignore after finalization
    if (!examStarted) {
      redirectSubmitted();
      return;
    }
    await finalSubmit(true, action);
    if (!autoAlertShown) {
      autoAlertShown = true;
      // Corrected spelling “focus”
      alert(`Policy violation: ${action} (auto-submitted).`);
    }
  }

  // ---------------- Autosave Loop ----------------
  function setupAutosave(startNow = false) {
    if (autosaveTimer) clearInterval(autosaveTimer);
    autosaveTimer = setInterval(() => partialSave(), 10000);
    if (startNow) partialSave();
  }

  function setupSubmitButton() {
    if ($submit) {
      $submit.addEventListener("click", async () => {
        await requestFullscreen();
        if (finalized) {
          redirectSubmitted();
          return;
        }
        if (confirm("Submit now? You cannot edit afterwards.")) {
          await finalSubmit(false);
        }
      });
    }
  }

  // ---------------- Countdown ----------------
  function fmtLeft(ms) {
    const sec = Math.max(0, Math.floor(ms / 1000));
    const h = Math.floor(sec / 3600);
    const m = Math.floor((sec % 3600) / 60);
    const s = sec % 60;
    const pad = (n) => String(n).padStart(2, "0");
    return `${pad(h)}:${pad(m)}:${pad(s)}`;
  }
  function startCountdown(tsSeconds) {
    endsAtTs = tsSeconds || null;
    if (countdownTimer) clearInterval(countdownTimer);
    if (!endsAtTs) {
      $timer && ($timer.textContent = "--:--:--");
      return;
    }
    const tick = () => {
      const left = endsAtTs * 1000 - Date.now();
      if (left <= 0) {
        $timer && ($timer.textContent = "00:00:00");
        clearInterval(countdownTimer);
        finalSubmit(true, "Timer expired");
        return;
      }
      $timer && ($timer.textContent = fmtLeft(left));
    };
    tick();
    countdownTimer = setInterval(tick, 1000);
  }

  // ---------------- Exam State Transitions ----------------
  function onExamStarted(endsAtTsSec = null) {
    if (finalized) return;
    examStarted = true;
    setExamStateText("started");
    enableEditingUI();
    setupAutosave(true);
    ensureFullscreenSoon();
    attachGestureFullscreen();
    if (endsAtTsSec) startCountdown(endsAtTsSec);
  }
  function onExamEnded() {
    // Even if already finalized, ensure redirect
    finalSubmit(true, "Exam ended (End All)");
    setExamStateText("ended");
  }

  // ---------------- WebSocket ----------------
  function wsBackoff() {
    return Math.min(15000, 1000 * Math.pow(2, wsRetry));
  }
  function clearPing() {
    if (pingHandle) {
      clearInterval(pingHandle);
      pingHandle = null;
    }
  }

  function setupWS() {
    try {
      ws = new WebSocket(wsUrl);
      ws.onopen = () => {
        wsRetry = 0;
        clearPing();
        pingHandle = setInterval(() => {
          if (ws.readyState === WebSocket.OPEN) {
            ws.send(JSON.stringify({ type: "PING" }));
          }
        }, 15000);
      };
      ws.onmessage = (evt) => {
        let msg = {};
        try {
          msg = JSON.parse(evt.data || "{}");
        } catch {}
        const t = msg.type;
        if (t === "START_EXAM") {
          onExamStarted(msg.ends_at_ts || null);
        } else if (t === "END_EXAM") {
          onExamEnded();
        } else if (t === "FORCE_FULLSCREEN") {
          ensureFullscreenSoon();
        } else if (t === "exam_window") {
          if (msg.status === "ended") onExamEnded();
          else if (msg.status === "started")
            onExamStarted(msg.ends_at_ts || null);
        } else if (t === "exam_state") {
          if (msg.data?.status === "ended") onExamEnded();
          else if (msg.data?.status === "started")
            onExamStarted(msg.data.ends_at_ts || null);
        }
      };
      ws.onclose = () => {
        clearPing();
        wsRetry++;
        setTimeout(setupWS, wsBackoff());
      };
      ws.onerror = () => ws.close();
    } catch (e) {
      logErr("WS setup error", e);
      wsRetry++;
      setTimeout(setupWS, wsBackoff());
    }
  }

  // ---------------- Init ----------------
  async function init() {
    ensureFullscreenSoon();
    attachGestureFullscreen();
    watchFullscreenChange();
    $fsBtn?.addEventListener("click", async () => {
      await requestFullscreen();
      if (isFullscreen()) hideFsOverlay();
    });

    setupCheatPrevention();
    setupSubmitButton();
    setupWS();

    if (submitted) {
      finalized = true;
      lockUI();
      updateCounts();
      redirectSubmitted();
      return;
    }
    if (initialEndsAtTs) startCountdown(initialEndsAtTs);
    if (initialCanEdit) {
      enableEditingUI();
      setupAutosave();
    } else {
      disableEditingUI();
      $autosave &&
        ($autosave.textContent = "Waiting for invigilator to start...");
    }
    updateCounts();
  }

  document.addEventListener("DOMContentLoaded", init);
})();
