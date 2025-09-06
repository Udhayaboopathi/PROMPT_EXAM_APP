(() => {
  const wsUrl = window.WAIT?.wsUrl;
  const $pill = document.getElementById("status-pill");
  let ws;
  let retry = 0;
  let pingHandle = null;

  function setPill(text, kind = "gray") {
    const map = {
      gray: "bg-gray-200 text-gray-800",
      yellow: "bg-yellow-100 text-yellow-800",
      green: "bg-green-100 text-green-800",
      red: "bg-red-100 text-red-800",
    };
    $pill.textContent = text;
    $pill.className = "px-2 py-1 rounded text-sm " + (map[kind] || map.gray);
  }

  function backoffDelay() {
    return Math.min(15000, 1000 * Math.pow(2, retry));
  }

  function clearPing() {
    if (pingHandle) { clearInterval(pingHandle); pingHandle = null; }
  }

  function connect() {
    try {
      ws = new WebSocket(wsUrl);
      ws.onopen = () => {
        retry = 0;
        clearPing();
        pingHandle = setInterval(() => {
          if (ws.readyState === WebSocket.OPEN) {
            ws.send(JSON.stringify({ type: "PING" }));
          }
        }, 15000);
      };
      ws.onmessage = (evt) => {
        try {
          const msg = JSON.parse(evt.data || "{}");
          if (msg.type === "START_EXAM") {
            setPill("starting...", "yellow");
            window.location.replace("/exam");
          } else if (msg.type === "exam_window") {
            const st = msg.status || "waiting";
            if (st === "started") {
              setPill("starting...", "yellow");
              window.location.replace("/exam");
            } else if (st === "ended") {
              setPill("ended", "green");
            } else {
              setPill("waiting", "gray");
            }
          }
        } catch {}
      };
      ws.onclose = () => {
        clearPing();
        retry++;
        setTimeout(connect, backoffDelay());
      };
      ws.onerror = () => {
        ws.close();
      };
    } catch {
      retry++;
      setTimeout(connect, backoffDelay());
    }
  }

  document.addEventListener("DOMContentLoaded", connect);
})();