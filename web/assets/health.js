let pollTimer = null;

function escapeHtml(s) {
  return String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function escapeAttr(s) {
  return escapeHtml(s).replaceAll("'", "&#39;");
}

function fmtTs(sec) {
  const n = Number(sec);
  if (!Number.isFinite(n) || n <= 0) return "—";
  try {
    return new Date(n * 1000).toLocaleTimeString();
  } catch {
    return "—";
  }
}

function fmtElapsed(sec) {
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${m}m${r ? ` ${r}s` : ""}`;
}

function statRow(label, value) {
  return `<div class="stat"><span>${escapeHtml(label)}</span><strong>${escapeHtml(String(value))}</strong></div>`;
}

function render(data) {
  const alertsEl = document.getElementById("healthAlerts");
  const alerts = data.alerts || [];
  alertsEl.innerHTML = alerts.length
    ? alerts
        .map(
          (a) =>
            `<div class="health-alert ${escapeHtml(a.level)}">${escapeHtml(a.message)}</div>`
        )
        .join("")
    : `<div class="health-alert ok">All clear</div>`;

  const s = data.summary || {};
  const job = (data.jobs && data.jobs.scrape) || {};
  const bits = [
    s.scrape_status || job.status || "idle",
    job.workers != null ? `${job.workers}w` : "",
    job.completed != null ? `${job.completed}${job.total != null ? "/" + job.total : ""} done` : "",
    job.hits != null ? `${job.hits} hits` : "",
  ].filter(Boolean);
  document.getElementById("healthJob").innerHTML = `
    <div class="health-job"><span>Scrape</span><strong>${escapeHtml(bits.join(" · "))}</strong>
    ${job.error ? `<em class="row-error">${escapeHtml(job.error)}</em>` : ""}
    </div>`;
  const prog = Math.max(0, Math.min(100, Number(job.progress) || 0));
  document.getElementById("healthJobBar").style.width = `${prog}%`;
  const msgEl = document.getElementById("healthJobMsg");
  const msg = (job.message || "").trim();
  msgEl.hidden = !msg;
  msgEl.textContent = msg;

  const q = data.queue || {};
  document.getElementById("healthQueue").innerHTML = [
    statRow("In queue", q.n_queue ?? 0),
    statRow("Pending", q.n_pending ?? 0),
    statRow("Active", q.n_active ?? 0),
    statRow("Done", q.n_done ?? 0),
    statRow("Errors", q.n_error ?? 0),
  ].join("");

  const c = data.candidates || {};
  document.getElementById("healthCandidates").innerHTML = [
    statRow("Moments", c.n_candidates ?? 0),
    statRow("Awaiting review", c.n_pending ?? 0),
    statRow("Kept", c.n_accepted ?? 0),
    statRow("Films scanned", c.videos_scanned ?? 0),
  ].join("");

  const tbody = document.getElementById("healthWorkers");
  const workers = data.workers || [];
  if (!workers.length) {
    tbody.innerHTML = `<tr><td colspan="5" class="empty-cell">No active workers</td></tr>`;
  } else {
    tbody.innerHTML = workers
      .map(
        (w) => `<tr class="row-busy">
          <td class="col-id">${w.id}</td>
          <td><span class="status-pill status-${escapeAttr(w.phase)}">${escapeHtml(w.phase || "—")}</span></td>
          <td class="col-title">${escapeHtml(w.title || "")}</td>
          <td class="col-title">${escapeHtml(w.detail || "")}</td>
          <td>${escapeHtml(fmtElapsed(w.elapsed_sec))}</td>
        </tr>`
      )
      .join("");
  }

  document.getElementById("healthMeta").textContent =
    `${fmtTs(data.ts)} · ${data.probe_ms ?? "—"}ms`;
}

async function loadHealth() {
  try {
    const res = await fetch("/api/health");
    const data = await res.json();
    if (!data.ok && data.error) {
      document.getElementById("healthAlerts").innerHTML =
        `<div class="health-alert red">${escapeHtml(data.error)}</div>`;
      return;
    }
    render(data);
  } catch (e) {
    document.getElementById("healthAlerts").innerHTML =
      `<div class="health-alert red">Failed to load health: ${escapeHtml(e.message || e)}</div>`;
  }
}

document.getElementById("refreshHealth")?.addEventListener("click", () => loadHealth());
loadHealth();
pollTimer = setInterval(loadHealth, 3000);
