(function () {
  const cfg = window.JOURNAL_CONFIG || { apiBase: "", pollSeconds: 15 };
  const base = (cfg.apiBase || "").replace(/\/$/, "");
  const $ = (id) => document.getElementById(id);

  const modal = $("modal");
  modal.addEventListener("click", () => (modal.hidden = true));
  function showChart(src) {
    $("modal-img").src = src;
    modal.hidden = false;
  }

  function fmtTime(iso) {
    if (!iso) return "–";
    const d = new Date(iso);
    return d.toLocaleString(undefined, {
      month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
    });
  }
  function fmtPrice(v) {
    return v == null ? "?" : Number(v).toString();
  }

  function render(events) {
    const rows = $("rows");
    rows.innerHTML = "";
    $("empty").hidden = events.length > 0;

    let pnl = 0, wins = 0, counted = 0;
    for (const ev of events) {
      if (typeof ev.profit === "number") {
        pnl += ev.profit;
        counted++;
        if (ev.profit > 0) wins++;
      }
      const tr = document.createElement("tr");

      const charts = [];
      for (const tf of ["m5", "m15"]) {
        const rel = ev.charts && ev.charts[tf];
        if (rel) {
          const src = base + "/" + rel.replace(/^\//, "");
          charts.push(
            `<img class="thumb" src="${src}" title="${tf.toUpperCase()}" data-src="${src}" alt="${tf}">`
          );
        }
      }
      const dirCls = ev.direction === "sell" ? "sell" : "buy";
      const pnlCls = (ev.profit ?? 0) >= 0 ? "pos" : "neg";
      tr.innerHTML =
        `<td class="dim">${fmtTime(ev.exit_time)}</td>` +
        `<td>${ev.symbol ?? "?"}</td>` +
        `<td><span class="dir ${dirCls}">${ev.direction ?? "?"}</span></td>` +
        `<td>${ev.volume ?? "?"}</td>` +
        `<td class="dim">${fmtPrice(ev.entry_price)} → ${fmtPrice(ev.exit_price)}</td>` +
        `<td class="pnl ${pnlCls}">${ev.profit == null ? "?" : ev.profit.toFixed(2)}</td>` +
        `<td>${charts.join("") || '<span class="nochart">no chart</span>'}</td>`;
      rows.appendChild(tr);
    }
    rows.querySelectorAll(".thumb").forEach((img) =>
      img.addEventListener("click", () => showChart(img.dataset.src))
    );

    $("stat-trades").textContent = String(events.length);
    const pnlEl = $("stat-pnl");
    pnlEl.textContent = pnl.toFixed(2);
    pnlEl.className = "value " + (pnl >= 0 ? "pnl pos" : "pnl neg");
    $("stat-wr").textContent = counted ? Math.round((100 * wins) / counted) + "%" : "–";
    $("stat-last").textContent = events.length ? fmtTime(events[0].exit_time) : "–";
  }

  async function poll() {
    const conn = $("conn");
    try {
      const [evRes, hRes] = await Promise.all([
        fetch(base + "/api/events?limit=300"),
        fetch(base + "/health"),
      ]);
      const events = await evRes.json();
      const health = await hRes.json();
      render(events);
      const b = health.bridge;
      if (b === "disabled") {
        conn.textContent = "bridge disabled (no credentials)";
        conn.className = "conn err";
      } else {
        conn.textContent = `bridge: ${b.status}${b.connected ? " ● live" : ""}`;
        conn.className = "conn " + (b.synchronized ? "ok" : "");
      }
    } catch (err) {
      conn.textContent = "api unreachable";
      conn.className = "conn err";
    }
  }

  poll();
  setInterval(poll, (cfg.pollSeconds || 15) * 1000);
})();
