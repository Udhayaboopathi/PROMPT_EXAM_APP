(() => {
  const $start = document.getElementById("start-exam");
  const $end = document.getElementById("end-exam");
  const $minutes = document.getElementById("minutes-input");
  const $studentsBody = document.getElementById("students-body");
  const $logsBody = document.getElementById("logs-body");
  const $statePill = document.getElementById("state-pill");
  const $wsPill = document.getElementById("ws-pill");
  const $stateTimer = document.getElementById("state-timer");
  const $subsBody = document.getElementById("subs-body");
  const $subSearch = document.getElementById("sub-search");
  const $refreshSubs = document.getElementById("refresh-subs");
  const $modal = document.getElementById("answer-modal");
  const $modalTitle = document.getElementById("modal-title");
  const $modalAnswer = document.getElementById("modal-answer");
  const $modalClose = document.getElementById("modal-close");
  const $modalCloseBottom = document.getElementById("modal-close-bottom");
  const $modalCopy = document.getElementById("modal-copy");
  const $toast = document.getElementById("toast");
  const $toastMsg = document.getElementById("toast-msg");

  const state = {
    students: {},
    logs: [],
    submissions: {},
    ws: null,
    examState: "unknown",
    endsAtTs: null,
    timerHandle: null,
    pingHandle: null,
    reconnectDelay: 1000,
    currentModalEmail: null,
  };

  // ---------- Toast ----------
  let toastHideTimer = null;
  function showToast(msg, timeout = 2500) {
    if (!$toast) return;
    $toastMsg.textContent = msg;
    $toast.classList.remove("hidden", "opacity-0");
    $toast.classList.add("flex");
    if (toastHideTimer) clearTimeout(toastHideTimer);
    toastHideTimer = setTimeout(() => {
      $toast.classList.add("opacity-0");
      setTimeout(() => {
        $toast.classList.add("hidden");
        $toast.classList.remove("flex");
      }, 300);
    }, timeout);
  }

  // ---------- Modal ----------
  function openModal(email) {
    const sub = state.submissions[email];
    state.currentModalEmail = email;
    $modalTitle.textContent = `Answer: ${email}`;
    $modalAnswer.textContent = (sub?.answer || "").trim() || "(empty answer)";
    $modal.classList.remove("hidden");
    $modal.classList.add("flex");
  }
  function closeModal() {
    state.currentModalEmail = null;
    $modal.classList.add("hidden");
    $modal.classList.remove("flex");
  }
  [$modalClose, $modalCloseBottom].forEach((b) =>
    b.addEventListener("click", closeModal)
  );
  $modal.addEventListener("click", (e) => {
    if (e.target === $modal) closeModal();
  });

  async function copyCurrentAnswer() {
    if (!state.currentModalEmail) return;
    const sub = state.submissions[state.currentModalEmail];
    const text = sub?.answer || "";
    if (!text) {
      showToast("No answer to copy");
      return;
    }
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
      } else {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.style.position = "fixed";
        ta.style.top = "-2000px";
        document.body.appendChild(ta);
        ta.focus();
        ta.select();
        document.execCommand("copy");
        document.body.removeChild(ta);
      }
      const orig = $modalCopy.textContent;
      $modalCopy.textContent = "Copied!";
      showToast("Copied");
      setTimeout(() => {
        $modalCopy.textContent = orig;
      }, 1500);
    } catch {
      showToast("Copy failed");
    }
  }
  $modalCopy?.addEventListener("click", copyCurrentAnswer);

  // ---------- State Pills & Timer ----------
  function setWsPill(connected) {
    if (connected) {
      $wsPill.textContent = "WS: connected";
      $wsPill.className =
        "px-2 py-1 rounded bg-green-100 text-green-800 text-sm";
      $start.disabled = false;
      $end.disabled = false;
    } else {
      $wsPill.textContent = "WS: disconnected";
      $wsPill.className = "px-2 py-1 rounded bg-red-100 text-red-800 text-sm";
      $start.disabled = true; // keep start disabled without WS sync
      $end.disabled = false; // allow HTTP end fallback
    }
  }

  function setPill(status, endsAtTs = null) {
    state.examState = status;
    state.endsAtTs = endsAtTs;
    $statePill.textContent = `State: ${status}`;
    $statePill.className =
      "px-2 py-1 rounded text-sm " +
      (status === "started"
        ? "bg-yellow-100 text-yellow-800"
        : status === "ended"
        ? "bg-green-100 text-green-800"
        : "bg-gray-200 text-gray-800");
    setupGlobalTimer();
  }

  function safeStopExamUI() {
    // Force UI to ended state; used on ACK if broadcast not (yet) processed
    setPill("ended", null);
    if (state.timerHandle) {
      clearInterval(state.timerHandle);
      state.timerHandle = null;
    }
    $stateTimer.classList.add("hidden");
    $stateTimer.textContent = "00:00:00";
  }

  function fmtLeft(ms) {
    const sec = Math.max(0, Math.floor(ms / 1000));
    const h = Math.floor(sec / 3600);
    const m = Math.floor((sec % 3600) / 60);
    const s = sec % 60;
    const pad = (n) => String(n).padStart(2, "0");
    return `${pad(h)}:${pad(m)}:${pad(s)}`;
  }

  function setupGlobalTimer() {
    if (state.timerHandle) clearInterval(state.timerHandle);
    if (state.examState !== "started" || !state.endsAtTs) {
      $stateTimer.classList.add("hidden");
      $stateTimer.textContent = "--:--:--";
      return;
    }
    $stateTimer.classList.remove("hidden");
    const tick = () => {
      const left = state.endsAtTs * 1000 - Date.now();
      if (left <= 0) {
        $stateTimer.textContent = "00:00:00";
        clearInterval(state.timerHandle);
        state.timerHandle = null;
        return;
      }
      $stateTimer.textContent = fmtLeft(left);
    };
    tick();
    state.timerHandle = setInterval(tick, 1000);
  }

  // ---------- Rendering ----------
  function renderStudents() {
    const rows = Object.values(state.students)
      .sort((a, b) => (a.email || "").localeCompare(b.email || ""))
      .map((s) => {
        const status = s.status || "not_started";
        const cls =
          status === "submitted"
            ? "text-green-700"
            : status === "in_progress"
            ? "text-yellow-700"
            : status === "waiting"
            ? "text-gray-700"
            : status === "disconnected"
            ? "text-red-700"
            : "text-gray-700";
        return `
          <tr class="border-b">
            <td class="px-3 py-2">${s.email || ""}</td>
            <td class="px-3 py-2">${s.name || ""}</td>
            <td class="px-3 py-2">${s.pc_number || ""}</td>
            <td class="px-3 py-2">${s.ip || ""}</td>
            <td class="px-3 py-2 ${cls} font-semibold">${status}</td>
            <td class="px-3 py-2">${s.suspicious_count ?? 0}</td>
            <td class="px-3 py-2">
              <button class="start-one bg-indigo-600 hover:bg-indigo-700 text-white px-2 py-1 rounded mr-1" data-email="${
                s.email
              }">Start</button>
              <button class="end-one bg-red-600 hover:bg-red-700 text-white px-2 py-1 rounded" data-email="${
                s.email
              }">End</button>
            </td>
          </tr>
        `;
      })
      .join("");
    $studentsBody.innerHTML =
      rows ||
      `<tr><td colspan="7" class="px-3 py-4 text-gray-500">No students</td></tr>`;

    // Attach per-student actions
    $studentsBody.querySelectorAll(".start-one").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const email = btn.getAttribute("data-email");
        const minutes = parseInt($minutes.value || "60", 10);
        if (state.ws?.readyState === WebSocket.OPEN) {
          state.ws.send(
            JSON.stringify({
              cmd: "START_STUDENT",
              email,
              duration_sec: minutes * 60,
            })
          );
          showToast("Start (WS)");
        } else {
          const form = new FormData();
          form.append("email", email);
          form.append("duration_min", String(minutes));
          await fetch(window.ADMIN.api.startStudent, {
            method: "POST",
            body: form,
          });
          showToast("Start (HTTP)");
          refreshStudentsHTTP();
        }
      });
    });
    $studentsBody.querySelectorAll(".end-one").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const email = btn.getAttribute("data-email");
        if (state.ws?.readyState === WebSocket.OPEN) {
          state.ws.send(JSON.stringify({ cmd: "END_STUDENT", email }));
          showToast("End (WS)");
        } else {
          const form = new FormData();
          form.append("email", email);
          await fetch(window.ADMIN.api.endStudent, {
            method: "POST",
            body: form,
          });
          showToast("End (HTTP)");
          refreshStudentsHTTP();
        }
      });
    });
  }

  function renderLogs() {
    const rows = state.logs
      .slice(0, 400)
      .map(
        (l) => `
        <tr class="border-b">
          <td class="px-3 py-2">${l.timestamp || ""}</td>
          <td class="px-3 py-2">${l.email || ""}</td>
          <td class="px-3 py-2">${l.ip || ""}</td>
          <td class="px-3 py-2">${l.action || ""}</td>
        </tr>`
      )
      .join("");
    $logsBody.innerHTML =
      rows ||
      `<tr><td colspan="4" class="px-3 py-4 text-gray-500">No logs</td></tr>`;
  }

  function renderSubmissions() {
    const filter = ($subSearch.value || "").trim().toLowerCase();
    const subs = Object.values(state.submissions)
      .filter((s) => !filter || (s.email || "").toLowerCase().includes(filter))
      .sort((a, b) =>
        (b.submitted_at || "").localeCompare(a.submitted_at || "")
      );
    const rows = subs
      .map((s) => {
        const preview =
          (s.answer || "").replace(/\s+/g, " ").slice(0, 40) +
          ((s.answer || "").length > 40 ? "..." : "");
        return `
        <tr class="border-b">
          <td class="px-3 py-2">${s.email}</td>
          <td class="px-3 py-2">${s.submitted_at || ""}</td>
          <td class="px-3 py-2">${s.suspicious_count ?? 0}</td>
          <td class="px-3 py-2">${s.auto_submitted ? "Yes" : "No"}</td>
          <td class="px-3 py-2">${s.word_count ?? 0}</td>
          <td class="px-3 py-2">${s.char_count ?? 0}</td>
          <td class="px-3 py-2">
            <button class="view-answer bg-gray-700 hover:bg-gray-800 text-white px-2 py-1 rounded" data-email="${
              s.email
            }">View</button>
            <span class="ml-2 text-xs text-gray-500">${preview}</span>
          </td>
        </tr>`;
      })
      .join("");
    $subsBody.innerHTML =
      rows ||
      `<tr><td colspan="7" class="px-3 py-4 text-gray-500">No submissions</td></tr>`;
    $subsBody.querySelectorAll(".view-answer").forEach((btn) => {
      btn.addEventListener("click", () =>
        openModal(btn.getAttribute("data-email"))
      );
    });
  }

  async function fetchSubmissions() {
    try {
      const res = await fetch(window.ADMIN.api.submissions, {
        cache: "no-store",
      });
      if (!res.ok) return;
      const data = await res.json();
      state.submissions = {};
      data.forEach((s) => {
        state.submissions[s.email] = {
          email: s.email,
          submitted_at: s.submitted_at,
          suspicious_count: s.suspicious_count,
          auto_submitted: s.auto_submitted,
          finalized: s.finalized,
          answer: s.answer || "",
          word_count: s.word_count ?? 0,
          char_count: s.char_count ?? 0,
        };
      });
      renderSubmissions();
    } catch {
      showToast("Failed loading submissions");
    }
  }

  async function refreshStudentsHTTP() {
    try {
      const res = await fetch("/admin/students", { cache: "no-store" });
      if (!res.ok) return;
      const data = await res.json();
      state.students = {};
      data.forEach((s) => (state.students[s.email] = s));
      renderStudents();
    } catch {}
  }

  $subSearch.addEventListener("input", renderSubmissions);
  $refreshSubs.addEventListener("click", () => {
    fetchSubmissions();
    refreshStudentsHTTP();
  });

  // ---------- Actions ----------
  async function httpStart() {
    try {
      const minutes = parseInt($minutes.value || "60", 10);
      const form = new FormData();
      form.append("duration_min", String(minutes));
      const res = await fetch(window.ADMIN.api.start, {
        method: "POST",
        body: form,
      });
      if (res.ok) {
        const data = await res.json();
        setPill("started", Date.now() / 1000 + data.duration_sec);
        showToast("Started via HTTP");
      }
    } catch {
      alert("HTTP start failed");
    }
  }

  async function httpEnd(forceFinalize = true) {
    try {
      const form = new FormData();
      if (forceFinalize) form.append("force_finalize", "1");
      const res = await fetch(window.ADMIN.api.end, {
        method: "POST",
        body: form,
      });
      if (!res.ok) {
        alert("HTTP end failed: " + res.status);
        return;
      }
      const data = await res.json();
      safeStopExamUI();
      showToast(
        `Ended. Newly finalized: ${data.finalized_count} / total ${data.total_students}`
      );
      await Promise.all([refreshStudentsHTTP(), fetchSubmissions()]);
    } catch {
      alert("HTTP end failed");
    }
  }

  function attachActions() {
    $start.addEventListener("click", async () => {
      const minutes = parseInt($minutes.value || "60", 10);
      if (state.ws?.readyState === WebSocket.OPEN) {
        state.ws.send(
          JSON.stringify({ cmd: "START_EXAM", duration_sec: minutes * 60 })
        );
        showToast("Start (WS)");
      } else {
        await httpStart();
      }
    });

    $end.addEventListener("click", async () => {
      if (state.ws?.readyState === WebSocket.OPEN) {
        state.ws.send(
          JSON.stringify({ cmd: "END_EXAM", force_finalize: true })
        );
        showToast("Ending (WS)...");
      } else {
        await httpEnd(true);
      }
    });
  }

  // ---------- WS ----------
  function scheduleReconnect() {
    const delay = Math.min(state.reconnectDelay, 15000);
    setTimeout(connectWS, delay);
    state.reconnectDelay *= 2;
  }
  function clearPing() {
    if (state.pingHandle) {
      clearInterval(state.pingHandle);
      state.pingHandle = null;
    }
  }

  function connectWS() {
    try {
      if (state.ws) {
        try {
          state.ws.close();
        } catch {}
      }
      const ws = new WebSocket(window.ADMIN.wsUrlBase);
      state.ws = ws;
      ws.onopen = () => {
        setWsPill(true);
        state.reconnectDelay = 1000;
        clearPing();
        state.pingHandle = setInterval(() => {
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
        if (t === "exam_state") {
          setPill(msg.data?.status || "locked", msg.data?.ends_at_ts || null);
        } else if (t === "initial_students") {
          state.students = {};
          (msg.data || []).forEach((s) => (state.students[s.email] = s));
          renderStudents();
        } else if (t === "initial_logs") {
          state.logs = msg.data || [];
          renderLogs();
        } else if (t === "initial_submissions") {
          (msg.data || []).forEach((m) => (state.submissions[m.email] = m));
          renderSubmissions();
        } else if (t === "student_update") {
          const s = msg.data;
          state.students[s.email] = s;
          renderStudents();
        } else if (t === "log_event") {
          state.logs.unshift(msg.data);
          renderLogs();
        } else if (t === "submission_update") {
          const m = msg.data;
          state.submissions[m.email] = m;
          renderSubmissions();
        } else if (t === "answer_payload") {
          state.submissions[msg.data.email] = {
            ...(state.submissions[msg.data.email] || {}),
            answer: msg.data.answer,
            submitted_at: msg.data.submitted_at,
            suspicious_count: msg.data.suspicious_count,
            auto_submitted: msg.data.auto_submitted,
            word_count: msg.data.word_count ?? 0,
            char_count: msg.data.char_count ?? 0,
            finalized: true,
          };
          renderSubmissions();
          openModal(msg.data.email);
        } else if (t === "ack" && msg.cmd === "END_EXAM") {
          // Fail-safe: update UI immediately
          safeStopExamUI();
          const total =
            msg.total_students ?? Object.keys(state.students).length;
          showToast(
            `Exam ended (WS). Newly finalized: ${msg.finalized_count} / total ${total}`
          );
          // Refresh after short delay to pick up any missed updates
          setTimeout(() => {
            refreshStudentsHTTP();
            fetchSubmissions();
          }, 400);
        }
      };
      ws.onclose = () => {
        clearPing();
        setWsPill(false);
        scheduleReconnect();
      };
      ws.onerror = () => {};
    } catch {
      scheduleReconnect();
    }
  }

  // ---------- Init ----------
  function init() {
    setWsPill(false);
    setPill("unknown");
    attachActions();
    connectWS();
    fetchSubmissions();
    refreshStudentsHTTP();
  }

  document.addEventListener("DOMContentLoaded", init);
})();
