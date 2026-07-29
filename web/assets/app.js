let queueOffset = 0;
let queueLimit = 100;
let queueStatus = "";
let queueQuery = "";
let lastQueueTotal = 0;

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

function setStats(el, values) {
  const strongs = el.querySelectorAll("strong");
  values.forEach((v, i) => {
    if (strongs[i]) strongs[i].textContent = v;
  });
}

// —— Health poll: top stats, queue stats, scrape progress ————————————

async function pollHealth() {
  try {
    const res = await fetch("/api/health");
    const data = await res.json();
    if (!data.ok) return;
    const s = data.summary || {};
    setStats(document.getElementById("topStats"), [
      s.candidates ?? 0,
      s.videos_scanned ?? 0,
      s.candidates_pending ?? 0,
      s.candidates_kept ?? 0,
    ]);
    const q = data.queue || {};
    setStats(document.getElementById("queueStats"), [
      q.n_queue ?? 0,
      q.n_pending ?? 0,
      q.n_done ?? 0,
    ]);

    const job = (data.jobs && data.jobs.scrape) || {};
    const running = s.scrape_status === "running";
    const prog = document.getElementById("scrapeProgress");
    const bar = document.getElementById("scrapeBar");
    const msg = document.getElementById("scrapeMsg");
    const btn = document.getElementById("scrapeBtn");
    if (running || job.status === "done" || job.status === "error") {
      prog.hidden = false;
      bar.style.width = `${Math.max(0, Math.min(100, Number(job.progress) || 0))}%`;
      msg.textContent = job.message || job.status || "";
    }
    btn.disabled = running || !((q.n_pending ?? 0) + (q.n_error ?? 0) > 0);
    btn.textContent = running ? "Scraping…" : "Start scrape";
  } catch (_) {}
}

// —— Queue table ————————————————————————————————————————————————————————

async function loadQueue() {
  const params = new URLSearchParams({
    offset: String(queueOffset),
    limit: String(queueLimit),
  });
  if (queueStatus) params.set("status", queueStatus);
  if (queueQuery) params.set("q", queueQuery);
  try {
    const res = await fetch(`/api/queue?${params}`);
    const data = await res.json();
    lastQueueTotal = Number(data.total) || 0;
    renderQueue(data.items || []);
    const meta = document.getElementById("queuePageMeta");
    const from = lastQueueTotal ? queueOffset + 1 : 0;
    const to = Math.min(queueOffset + queueLimit, lastQueueTotal);
    meta.textContent = `${from}–${to} of ${lastQueueTotal}`;
    document.getElementById("queuePrev").disabled = queueOffset <= 0;
    document.getElementById("queueNext").disabled = to >= lastQueueTotal;
  } catch (_) {}
}

function renderQueue(items) {
  const tbody = document.getElementById("queueTableBody");
  if (!items.length) {
    tbody.innerHTML = `<tr><td colspan="4" class="empty-cell">Nothing here.</td></tr>`;
    return;
  }
  tbody.innerHTML = items
    .map((it) => {
      const err = (it.error || "").trim();
      const detail = (it.detail || "").trim();
      const sub = err
        ? `<div class="row-error">${escapeHtml(err)}</div>`
        : detail
          ? `<div class="row-detail">${escapeHtml(detail)}</div>`
          : "";
      return `<tr>
        <td class="col-id">${it.id}</td>
        <td><span class="status-pill status-${escapeAttr(it.status)}">${escapeHtml(it.status)}</span>${sub}</td>
        <td class="col-title"><a href="${escapeAttr(it.url)}" target="_blank" rel="noopener">${escapeHtml(it.title || it.url)}</a></td>
        <td class="col-act"><button class="btn ghost small" data-del="${escapeAttr(it.url)}">Delete</button></td>
      </tr>`;
    })
    .join("");
  tbody.querySelectorAll("[data-del]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      await fetch("/api/queue/delete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: btn.dataset.del }),
      });
      await loadQueue();
      pollHealth();
    });
  });
}

// —— Wire up ——————————————————————————————————————————————————————————

document.getElementById("addForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const input = document.getElementById("addUrl");
  const msg = document.getElementById("addMsg");
  const url = input.value.trim();
  if (!url) return;
  msg.textContent = "Adding…";
  try {
    const res = await fetch("/api/queue/add", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url }),
    });
    const data = await res.json();
    if (!res.ok || !data.ok) {
      msg.textContent = data.error || "Could not add that URL.";
      return;
    }
    msg.textContent = data.n_added
      ? "Added to queue."
      : "Already in the queue.";
    input.value = "";
    queueOffset = 0;
    await loadQueue();
    pollHealth();
  } catch (_) {
    msg.textContent = "Could not add that URL.";
  }
});

document.querySelectorAll('input[name="maxMode"]').forEach((radio) => {
  radio.addEventListener("change", () => {
    document.getElementById("maxN").disabled =
      document.querySelector('input[name="maxMode"]:checked').value !== "n";
  });
});

document.getElementById("scrapeBtn").addEventListener("click", async () => {
  const mode = document.querySelector('input[name="maxMode"]:checked').value;
  const maxVideos = mode === "n" ? Number(document.getElementById("maxN").value) || "all" : "all";
  const workers = Number(document.getElementById("workers").value) || 2;
  const btn = document.getElementById("scrapeBtn");
  btn.disabled = true;
  try {
    const res = await fetch("/api/scrape", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ max_videos: maxVideos, workers }),
    });
    const data = await res.json();
    if (!res.ok || !data.ok) {
      const prog = document.getElementById("scrapeProgress");
      prog.hidden = false;
      document.getElementById("scrapeMsg").textContent =
        (data.job && data.job.message) || data.error || "Scrape could not start.";
      btn.disabled = false;
    }
  } catch (_) {
    btn.disabled = false;
  }
  pollHealth();
});

document.getElementById("clearQueueBtn").addEventListener("click", async () => {
  if (!confirm("Clear the whole queue?")) return;
  await fetch("/api/queue/clear", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: "{}",
  });
  queueOffset = 0;
  await loadQueue();
  pollHealth();
});

let searchTimer;
document.getElementById("queueSearch").addEventListener("input", (e) => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => {
    queueQuery = e.target.value.trim();
    queueOffset = 0;
    loadQueue();
  }, 200);
});

document.getElementById("queueStatus").addEventListener("change", (e) => {
  queueStatus = e.target.value;
  queueOffset = 0;
  loadQueue();
});

document.getElementById("queuePrev").addEventListener("click", () => {
  queueOffset = Math.max(0, queueOffset - queueLimit);
  loadQueue();
});

document.getElementById("queueNext").addEventListener("click", () => {
  if (queueOffset + queueLimit < lastQueueTotal) {
    queueOffset += queueLimit;
    loadQueue();
  }
});

loadQueue();
pollHealth();
setInterval(() => {
  pollHealth();
  loadQueue();
}, 2500);
