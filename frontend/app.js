(function () {
  const cfg = window.JOURNAL_CONFIG || { apiBase: "", pollSeconds: 15 };
  const base = (cfg.apiBase || "").replace(/\/$/, "");
  const $ = (id) => document.getElementById(id);

  const modal = $("modal");
  const modalImg = $("modal-img");
  modal.addEventListener("click", () => {
    modal.hidden = true;
    modalImg.removeAttribute("src");
  });
  function showChart(src) {
    modalImg.src = src;
    modal.hidden = false;
  }

  function fmtTime(iso) {
    if (!iso) return "–";
    const d = new Date(iso);
    return d.toLocaleString(undefined, {
      month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
    });
  }
  const fmtPrice = (v) => (v == null ? "?" : String(v));
  const el = (tag, cls, html) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (html != null) n.innerHTML = html;
    return n;
  };

  function card(ev) {
    const c = el("div", "card");

    const top = el("div", "card-top");
    top.appendChild(el("span", "card-sym", ev.symbol ?? "?"));
    top.appendChild(el("span", "dir " + (ev.direction === "sell" ? "sell" : "buy"), ev.direction ?? "?"));
    top.appendChild(el("span", "dim", fmtTime(ev.exit_time)));
    const pnlCls = (ev.profit ?? 0) >= 0 ? "pos" : "neg";
    top.appendChild(el("span", "card-pnl pnl " + pnlCls, ev.profit == null ? "?" : ev.profit.toFixed(2)));
    c.appendChild(top);

    const meta = el("div", "card-meta");
    meta.appendChild(el("span", null, `vol <b>${ev.volume ?? "?"}</b>`));
    meta.appendChild(el("span", null, `entry <b>${fmtPrice(ev.entry_price)}</b> → exit <b>${fmtPrice(ev.exit_price)}</b>`));
    if (ev.stop_loss != null || ev.take_profit != null) {
      meta.appendChild(el("span", null, `SL <b>${fmtPrice(ev.stop_loss)}</b> · TP <b>${fmtPrice(ev.take_profit)}</b>`));
    }
    c.appendChild(meta);

    const thumbs = el("div", "thumbs");
    let hasChart = false;
    for (const tf of ["m5", "m15"]) {
      const rel = ev.charts && ev.charts[tf];
      if (!rel) continue;
      hasChart = true;
      const src = base + "/" + rel.replace(/^\//, "");
      const img = el("img", "thumb");
      img.src = src;
      img.alt = tf.toUpperCase();
      img.loading = "lazy";
      img.addEventListener("click", () => showChart(src));
      thumbs.appendChild(img);
    }
    if (!hasChart) thumbs.appendChild(el("span", "nochart", "no chart"));
    c.appendChild(thumbs);
    return c;
  }

  function render(events) {
    const cards = $("cards");
    cards.innerHTML = "";
    $("empty").hidden = events.length > 0;

    let pnl = 0, wins = 0, counted = 0;
    for (const ev of events) {
      if (typeof ev.profit === "number") {
        pnl += ev.profit;
        counted++;
        if (ev.profit > 0) wins++;
      }
      cards.appendChild(card(ev));
    }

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
      render(await evRes.json());
      const b = (await hRes.json()).bridge;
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
