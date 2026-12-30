"use strict";

const state = {
  system: null,
  projects: [],
  currentProject: null,
  filter: "all",
  search: "",
  fsMode: "video",
  fsTargetInput: null,
  fsCurrentPath: null,
  lightboxShotIndex: -1,
  filteredShots: [],
};

const $ = (id) => document.getElementById(id);

function formatTc(seconds) {
  const total = Math.max(0, Math.round(Number(seconds) || 0));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const pad = (n) => String(n).padStart(2, "0");
  return h > 0 ? `${pad(h)}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
}

function parseTimeInput(val) {
  const trimmed = String(val || "").trim();
  if (!trimmed) return NaN;
  if (trimmed.includes(":")) {
    const parts = trimmed.split(":").map(Number);
    if (parts.some(Number.isNaN)) return NaN;
    if (parts.length === 2) return parts[0] * 60 + parts[1];
    if (parts.length === 3) return parts[0] * 3600 + parts[1] * 60 + parts[2];
    return NaN;
  }
  return Number(trimmed.replace(",", "."));
}

function showBusy(message, withProgress = false) {
  $("busyMessage").textContent = message;
  $("busyProgressWrap").classList.toggle("hidden", !withProgress);
  if (withProgress) {
    $("busyProgressBar").style.width = "0%";
    $("busyDetail").textContent = "";
    $("busyPct").textContent = "0 % · 0 s";
  }
  $("busyOverlay").classList.remove("hidden");
}

function hideBusy() {
  $("busyOverlay").classList.add("hidden");
  $("busyProgressWrap").classList.add("hidden");
}

let activeJobId = null;

async function pollJob(jobId) {
  activeJobId = jobId;
  $("btnCancelJob").disabled = false;
  try {
    while (true) {
      const job = await apiFetch(`/api/jobs/${encodeURIComponent(jobId)}`);
      $("busyMessage").textContent = job.phase || "Zpracovávám…";
      $("busyProgressBar").style.width = `${job.progress_pct}%`;
      $("busyDetail").textContent = job.detail || "";
      $("busyPct").textContent = `${Math.round(job.progress_pct)} % · ${Math.round(job.elapsed_sec)} s`;

      if (job.status === "completed") {
        return job.result;
      }
      if (job.status === "cancelled") {
        throw new Error("Zpracování bylo zrušeno.");
      }
      if (job.status === "failed") {
        throw new Error(job.error || "Zpracování selhalo.");
      }
      await new Promise((r) => setTimeout(r, 500));
    }
  } finally {
    activeJobId = null;
  }
}

let toastTimer = null;
function showToast(message) {
  const el = $("toast");
  el.textContent = message;
  el.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add("hidden"), 3200);
}

async function apiFetch(url, options = {}) {
  const resp = await fetch(url, options);
  if (!resp.ok) {
    let detail = `Chyba ${resp.status}`;
    try {
      const data = await resp.json();
      if (data.detail) detail = data.detail;
    } catch (_) {}
    throw new Error(detail);
  }
  return resp.json();
}

/* ---------- Systém & seznam projektů ---------- */

async function loadSystemStatus() {
  try {
    state.system = await apiFetch("/api/system/status");
    const el = $("systemStatus");
    const ff = state.system.ffmpeg_available ? "ffmpeg OK" : "CHYBÍ ffmpeg";
    const lw = state.system.local_whisper_available
      ? "lokální Whisper připraven"
      : "lokální Whisper volitelný";
    el.innerHTML = `
      <div>${ff} · max ${state.system.ffmpeg_threads} vlákna</div>
      <div>${lw}</div>
    `;
  } catch (err) {
    $("systemStatus").textContent = `Chyba stavu: ${err.message}`;
  }
}

async function loadProjects(selectId = null) {
  state.projects = await apiFetch("/api/projects");
  renderProjectList();
  if (selectId) {
    await openProject(selectId);
  } else if (state.currentProject) {
    const stillExists = state.projects.some((p) => p.id === state.currentProject.id);
    if (!stillExists) {
      state.currentProject = null;
      renderWorkspace();
    }
  }
}

function renderProjectList() {
  const container = $("projectList");
  container.innerHTML = "";

  if (!state.projects.length) {
    container.innerHTML = `<div class="muted-text">Zatím žádný projekt.</div>`;
    return;
  }

  for (const proj of state.projects) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "project-item" + (state.currentProject?.id === proj.id ? " active" : "");
    btn.disabled = !proj.available;

    const nameDiv = document.createElement("div");
    nameDiv.className = "project-item-name";
    nameDiv.textContent = proj.name;

    const metaDiv = document.createElement("div");
    metaDiv.className = "project-item-meta";
    metaDiv.innerHTML = `
      <span>${formatTc(proj.duration_sec)} · ${proj.included_count}/${proj.shot_count}</span>
      <span>${proj.has_transcript ? "text ✓" : ""}</span>
    `;

    btn.append(nameDiv, metaDiv);
    btn.addEventListener("click", () => openProject(proj.id));
    container.appendChild(btn);
  }
}

async function openProject(projectId) {
  try {
    state.currentProject = await apiFetch(`/api/projects/${encodeURIComponent(projectId)}`);
    state.filter = "all";
    state.search = "";
    $("searchInput").value = "";
    document.querySelectorAll(".chip").forEach((c) => {
      c.classList.toggle("active", c.dataset.filter === "all");
    });
    renderProjectList();
    renderWorkspace();
  } catch (err) {
    showToast(err.message);
  }
}

/* ---------- Vykreslení pracovní plochy ---------- */

function renderWorkspace() {
  const proj = state.currentProject;
  if (!proj) {
    $("emptyState").classList.remove("hidden");
    $("projectWorkspace").classList.add("hidden");
    return;
  }

  $("emptyState").classList.add("hidden");
  $("projectWorkspace").classList.remove("hidden");

  $("projName").textContent = proj.name;
  const v = proj.video;
  $("projMeta").innerHTML = `
    <span class="meta-pill">${v.filename}</span>
    <span class="meta-pill">${formatTc(v.duration_sec)}</span>
    <span class="meta-pill">${v.width}×${v.height} (${v.aspect_ratio})</span>
    <span class="meta-pill">${v.fps} fps</span>
    <span class="meta-pill">${proj.transcript_source ? `přepis: ${proj.transcript_source}` : "bez přepisu"}</span>
  `;

  // Audio player
  const audioWrap = $("audioPlayerWrap");
  const audioEl = $("audioPlayer");
  if (proj.audio_file) {
    const audioUrl = `/api/projects/${encodeURIComponent(proj.id)}/files/${proj.audio_file}`;
    if (audioEl.dataset.src !== audioUrl) {
      audioEl.src = audioUrl;
      audioEl.dataset.src = audioUrl;
    }
    audioWrap.classList.remove("hidden");
  } else {
    audioWrap.classList.add("hidden");
  }

  $("generalNotesInput").value = proj.general_notes || "";
  $("generalNotesStatus").textContent = "";

  renderStats();
  renderShotsGrid();
}

function renderStats() {
  const proj = state.currentProject;
  const st = proj.stats;
  const includedCount = proj.shots.filter((s) => s.included).length;
  const keyframeCount = proj.shots.filter((s) => s.included && s.keyframe).length;

  const cards = [
    {
      label: "Vybráno pro AI",
      value: `${includedCount} / ${proj.shots.length}`,
      sub: `${keyframeCount} klíčových ★`,
    },
    {
      label: "Detekované záběry",
      value: st ? `${st.total_shots}` : "—",
      sub: st ? `${st.cuts_per_minute.toFixed(1)} střihů/min` : "",
    },
    {
      label: "ASL (průměr)",
      value: st ? `${st.asl.toFixed(1)} s` : "—",
      sub: st ? `medián MSL ${st.msl.toFixed(1)} s` : "",
    },
    {
      label: "Rozpětí záběrů",
      value: st ? `${st.min_shot.toFixed(1)}–${st.max_shot.toFixed(1)} s` : "—",
      sub: "nejkratší – nejdelší",
    },
    {
      label: "Pasáže ticha",
      value: st ? `${st.silence_ratio_pct.toFixed(1)} %` : "—",
      sub: st ? `${st.silence_count} úseků (${st.total_silence_sec.toFixed(0)} s)` : "",
    },
  ];

  $("statsBar").innerHTML = cards
    .map(
      (c) => `
      <div class="stat-card">
        <div class="stat-label">${c.label}</div>
        <div class="stat-value">${c.value}</div>
        <div class="stat-sub">${c.sub}</div>
      </div>`
    )
    .join("");
}

function getFilteredShots() {
  const proj = state.currentProject;
  if (!proj) return [];
  const q = state.search.trim().toLowerCase();

  return proj.shots.filter((shot) => {
    if (state.filter === "included" && !shot.included) return false;
    if (state.filter === "excluded" && shot.included) return false;
    if (state.filter === "keyframes" && !shot.keyframe) return false;
    if (state.filter === "dense" && shot.kind !== "dense") return false;
    if (state.filter === "transcript" && !shot.transcript_text.trim()) return false;

    if (q) {
      const hay = `${shot.note} ${shot.transcript_text} ${(shot.tags || []).join(" ")} #${shot.index}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

function renderShotsGrid() {
  const proj = state.currentProject;
  const grid = $("shotsGrid");
  grid.innerHTML = "";

  const shots = getFilteredShots();
  state.filteredShots = shots;

  if (!shots.length) {
    grid.innerHTML = `<div class="muted-text">Žádné záběry neodpovídají aktuálnímu filtru.</div>`;
    return;
  }

  const kindLabels = {
    shot: "záběr",
    long_take_sub: "dlouhý záběr",
    interval: "interval",
    dense: "dohuštěný detail",
  };

  for (let idx = 0; idx < shots.length; idx++) {
    const shot = shots[idx];
    const card = document.createElement("article");
    card.className =
      "shot-card" +
      (shot.included ? "" : " excluded") +
      (shot.keyframe ? " keyframe" : "");

    const imgUrl = `/api/projects/${encodeURIComponent(proj.id)}/files/${shot.frame_file}`;

    const thumbWrap = document.createElement("div");
    thumbWrap.className = "shot-thumb-wrap";
    thumbWrap.innerHTML = `
      <img src="${imgUrl}" alt="Záběr #${shot.index}" loading="lazy">
      <div class="shot-badge-tl">#${String(shot.index).padStart(3, "0")} · ${formatTc(shot.timestamp)} · ${shot.duration.toFixed(1)}s</div>
      <div class="shot-kind-tag">${kindLabels[shot.kind] || shot.kind}</div>
    `;

    thumbWrap.addEventListener("click", (e) => {
      if (e.target.closest(".shot-actions-tr")) return;
      openLightbox(idx);
    });

    const actionsTr = document.createElement("div");
    actionsTr.className = "shot-actions-tr";

    const starBtn = document.createElement("button");
    starBtn.type = "button";
    starBtn.className = "pill-toggle" + (shot.keyframe ? " on-star" : "");
    starBtn.textContent = "★";
    starBtn.title = "Označit jako klíčový snímek (HD export)";
    starBtn.addEventListener("click", () => updateShot(shot.id, { keyframe: !shot.keyframe }));

    const incBtn = document.createElement("button");
    incBtn.type = "button";
    incBtn.className = "pill-toggle" + (shot.included ? " on-include" : "");
    incBtn.textContent = shot.included ? "✓" : "✕";
    incBtn.title = shot.included ? "Zahrnuto v exportu (kliknutím vyřadíš)" : "Vyřazeno z exportu";
    incBtn.addEventListener("click", () => updateShot(shot.id, { included: !shot.included }));

    actionsTr.append(starBtn, incBtn);
    thumbWrap.appendChild(actionsTr);

    const body = document.createElement("div");
    body.className = "shot-body";

    const miniBar = document.createElement("div");
    miniBar.className = "shot-mini-bar";
    miniBar.innerHTML = `<span>${formatTc(shot.start)} – ${formatTc(shot.end)}</span>`;

    const miniActions = document.createElement("div");
    miniActions.className = "shot-mini-actions";

    if (proj.audio_file) {
      const playBtn = document.createElement("button");
      playBtn.type = "button";
      playBtn.className = "link-btn";
      playBtn.textContent = "▶ Poslech";
      playBtn.addEventListener("click", () => {
        const audio = $("audioPlayer");
        audio.currentTime = shot.start;
        audio.play().catch(() => {});
      });
      miniActions.appendChild(playBtn);
    }

    const denseBtn = document.createElement("button");
    denseBtn.type = "button";
    denseBtn.className = "link-btn";
    denseBtn.textContent = "+ Dohustit";
    denseBtn.addEventListener("click", () => {
      $("denseStart").value = formatTc(shot.start);
      $("denseEnd").value = formatTc(Math.max(shot.end, shot.start + 3));
      $("denseDialog").showModal();
    });
    miniActions.appendChild(denseBtn);
    miniBar.appendChild(miniActions);

    // Přepis / titulky (editovatelné pro pseudonymizaci nebo opravy)
    const transInput = document.createElement("textarea");
    transInput.className = "shot-textarea shot-textarea-transcript";
    transInput.placeholder = "Řeč / titulky (lze upravit či anonymizovat)…";
    transInput.value = shot.transcript_text || "";
    transInput.rows = shot.transcript_text ? 2 : 1;
    transInput.addEventListener("change", () => {
      updateShot(shot.id, { transcript_text: transInput.value }, false);
    });

    // Poznámka pro analýzu
    const noteInput = document.createElement("textarea");
    noteInput.className = "shot-textarea";
    noteInput.placeholder = "Poznámka k mizanscéně, světlu, motivu…";
    noteInput.value = shot.note || "";
    noteInput.rows = shot.note ? 2 : 1;
    noteInput.addEventListener("change", () => {
      updateShot(shot.id, { note: noteInput.value }, false);
    });

    // Štítky oddělené čárkou
    const tagsInput = document.createElement("input");
    tagsInput.type = "text";
    tagsInput.className = "shot-tags-input";
    tagsInput.placeholder = "Štítky (oddělené čárkou, např. detail, ticho, voda)";
    tagsInput.value = (shot.tags || []).join(", ");
    tagsInput.addEventListener("change", () => {
      const tags = tagsInput.value
        .split(",")
        .map((t) => t.trim())
        .filter(Boolean);
      updateShot(shot.id, { tags }, false);
    });

    body.append(miniBar, transInput, noteInput, tagsInput);
    card.append(thumbWrap, body);
    grid.appendChild(card);
  }
}

async function updateShot(shotId, patch, rerender = true) {
  const proj = state.currentProject;
  if (!proj) return;
  try {
    state.currentProject = await apiFetch(
      `/api/projects/${encodeURIComponent(proj.id)}/shots/${encodeURIComponent(shotId)}`,
      {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(patch),
      }
    );
    renderStats();
    if (rerender) {
      renderShotsGrid();
      loadProjects();
    } else {
      showToast("Uloženo");
    }
  } catch (err) {
    showToast(err.message);
  }
}

/* ---------- Lightbox ---------- */

function openLightbox(filteredIdx) {
  if (filteredIdx < 0 || filteredIdx >= state.filteredShots.length) return;
  state.lightboxShotIndex = filteredIdx;
  const shot = state.filteredShots[filteredIdx];
  const proj = state.currentProject;

  $("lbTitle").textContent = `#${String(shot.index).padStart(3, "0")} · ${formatTc(shot.timestamp)} (${formatTc(shot.start)}–${formatTc(shot.end)}, ${shot.duration.toFixed(1)}s)${shot.keyframe ? " ★" : ""}`;
  $("lbImage").src = `/api/projects/${encodeURIComponent(proj.id)}/files/${shot.frame_file}`;

  const parts = [];
  if (shot.transcript_text) parts.push(`Řeč: „${shot.transcript_text}“`);
  if (shot.note) parts.push(`Poznámka: ${shot.note}`);
  if (shot.tags?.length) parts.push(`Štítky: ${shot.tags.join(", ")}`);
  $("lbCaption").textContent = parts.join(" | ") || "Bez poznámek.";

  const dlg = $("lightboxDialog");
  if (!dlg.open) dlg.showModal();
}

/* ---------- Prohlížeč lokálních souborů ---------- */

async function openFsBrowser(mode, targetInputId, title) {
  state.fsMode = mode;
  state.fsTargetInput = $(targetInputId);
  $("fsTitle").textContent = title;
  $("fsBtnSelectDir").classList.toggle("hidden", mode !== "dir");
  const initialPath = state.fsTargetInput.value.trim() || state.system?.home_dir || "";
  await loadFsDirectory(initialPath);
  $("fsBrowserDialog").showModal();
}

async function loadFsDirectory(path) {
  try {
    const params = new URLSearchParams({ mode: state.fsMode });
    if (path) params.set("path", path);
    const data = await apiFetch(`/api/fs/browse?${params.toString()}`);
    state.fsCurrentPath = data.current_path;
    $("fsCurrentPath").textContent = data.current_path;
    $("fsBtnUp").disabled = !data.parent_path;
    $("fsBtnUp").onclick = () => data.parent_path && loadFsDirectory(data.parent_path);

    const list = $("fsEntries");
    list.innerHTML = "";
    if (!data.entries.length) {
      list.innerHTML = `<div class="muted-text">V této složce nejsou žádné podsložky ani podporovaná videa.</div>`;
      return;
    }
    for (const entry of data.entries) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "fs-entry";
      btn.innerHTML = `
        <span>${entry.is_dir ? "📁" : "🎞️"} ${entry.name}</span>
        <span class="muted-text">${entry.size_mb != null ? `${entry.size_mb} MB` : ""}</span>
      `;
      btn.addEventListener("click", () => {
        if (entry.is_dir) {
          loadFsDirectory(entry.path);
        } else {
          state.fsTargetInput.value = entry.path;
          if (state.fsTargetInput.id === "npVideoPath" && !$("npName").value.trim()) {
            $("npName").value = entry.name.replace(/\.[^.]+$/, "");
          }
          $("fsBrowserDialog").close();
        }
      });
      list.appendChild(btn);
    }
  } catch (err) {
    showToast(err.message);
  }
}

/* ---------- Obsluha formulářů a událostí ---------- */

function wireEvents() {
  // Ukončení lokálního serveru
  $("btnShutdownServer").addEventListener("click", async () => {
    if (!window.confirm("Opravdu ukončit lokální server AI Video Rozbor? (Neuložené rozepsané texty v políčkách se ztratí.)")) {
      return;
    }
    $("btnShutdownServer").disabled = true;
    try {
      await apiFetch("/api/system/shutdown", { method: "POST" });
    } catch (_) {}
    document.body.innerHTML = `
      <main style="min-height:100vh;display:grid;place-items:center;padding:24px;text-align:center;">
        <div style="background:var(--surface);border:1px solid var(--border);border-radius:10px;padding:28px 34px;max-width:440px;">
          <h1 style="margin:0 0 10px;font-size:20px;">Server byl ukončen</h1>
          <p style="margin:0;color:var(--muted);">Tuto záložku můžeš zavřít. Aplikaci příště znovu spustíš přes <strong>drun</strong>.</p>
        </div>
      </main>
    `;
  });

  // Tlačítko Zrušit běžící úlohu
  $("btnCancelJob").addEventListener("click", async () => {
    if (!activeJobId) return;
    $("btnCancelJob").disabled = true;
    $("busyMessage").textContent = "Ruším zpracování…";
    try {
      await apiFetch(`/api/jobs/${encodeURIComponent(activeJobId)}/cancel`, {
        method: "POST",
      });
    } catch (_) {}
  });

  // Zavírání dialogů
  document.querySelectorAll("[data-close-dialog]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const dlg = $(btn.dataset.closeDialog);
      if (dlg) dlg.close();
    });
  });

  // Nový projekt
  const openNewDialog = () => {
    $("newProjectForm").reset();
    $("npThresholdWrap").classList.remove("hidden");
    $("npLongTakeWrap").classList.remove("hidden");
    $("npIntervalWrap").classList.add("hidden");
    $("newProjectDialog").showModal();
  };
  $("btnNewProject").addEventListener("click", openNewDialog);
  $("btnNewProjectHero").addEventListener("click", openNewDialog);

  $("npMode").addEventListener("change", () => {
    const isScenes = $("npMode").value === "scenes";
    $("npThresholdWrap").classList.toggle("hidden", !isScenes);
    $("npLongTakeWrap").classList.toggle("hidden", !isScenes);
    $("npIntervalWrap").classList.toggle("hidden", isScenes);
  });

  $("btnBrowseVideo").addEventListener("click", () =>
    openFsBrowser("video", "npVideoPath", "Vybrat video soubor")
  );
  $("btnBrowseStorage").addEventListener("click", () =>
    openFsBrowser("dir", "npStorageDir", "Vybrat pracovní složku")
  );
  $("fsBtnSelectDir").addEventListener("click", () => {
    if (state.fsTargetInput && state.fsCurrentPath) {
      state.fsTargetInput.value = state.fsCurrentPath;
    }
    $("fsBrowserDialog").close();
  });

  $("newProjectForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = {
      name: $("npName").value.trim(),
      video_path: $("npVideoPath").value.trim(),
      custom_storage_dir: $("npStorageDir").value.trim() || null,
      extract_audio: $("npExtractAudio").checked,
      settings: {
        mode: $("npMode").value,
        scene_threshold: Number($("npThreshold").value),
        long_take_threshold_sec: Number($("npLongTakeThreshold").value),
        long_take_step_sec: Number($("npLongTakeStep").value),
        interval_sec: Number($("npInterval").value),
      },
    };
    $("newProjectDialog").close();
    showBusy("Spouštím zpracování filmu…", true);
    try {
      const start = await apiFetch("/api/jobs/projects", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const created = await pollJob(start.job_id);
      await loadProjects(created.id);
      showToast(`Projekt „${created.name}“ připraven (${created.shots.length} snímků).`);
    } catch (err) {
      showToast(err.message);
    } finally {
      hideBusy();
    }
  });

  // Přegenerování snímků
  $("btnReextract").addEventListener("click", () => {
    const s = state.currentProject?.settings;
    if (s) {
      $("rxMode").value = s.mode;
      $("rxThreshold").value = s.scene_threshold;
      $("rxLongTakeThreshold").value = s.long_take_threshold_sec;
      $("rxLongTakeStep").value = s.long_take_step_sec;
      $("rxInterval").value = s.interval_sec;
    }
    $("reextractDialog").showModal();
  });

  $("reextractForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.currentProject) return;
    const settings = {
      mode: $("rxMode").value,
      scene_threshold: Number($("rxThreshold").value),
      long_take_threshold_sec: Number($("rxLongTakeThreshold").value),
      long_take_step_sec: Number($("rxLongTakeStep").value),
      interval_sec: Number($("rxInterval").value),
    };
    $("reextractDialog").close();
    showBusy("Spouštím přegenerování snímků…", true);
    try {
      const start = await apiFetch(
        `/api/jobs/projects/${encodeURIComponent(state.currentProject.id)}/reextract`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ settings }),
        }
      );
      state.currentProject = await pollJob(start.job_id);
      renderWorkspace();
      await loadProjects();
      showToast("Snímky přegenerovány.");
    } catch (err) {
      showToast(err.message);
    } finally {
      hideBusy();
    }
  });

  // Dohuštění úseku
  $("btnDense").addEventListener("click", () => {
    $("denseStart").value = "00:00";
    $("denseEnd").value = formatTc(Math.min(15, state.currentProject?.video.duration_sec || 15));
    $("denseDialog").showModal();
  });

  $("denseForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.currentProject) return;
    const startSec = parseTimeInput($("denseStart").value);
    const endSec = parseTimeInput($("denseEnd").value);
    const stepSec = Number($("denseStep").value);
    if (Number.isNaN(startSec) || Number.isNaN(endSec) || endSec <= startSec) {
      showToast("Zadej platný časový úsek (konec musí být větší než začátek).");
      return;
    }
    $("denseDialog").close();
    showBusy("Dohušťuji snímky ve vybraném úseku…");
    try {
      state.currentProject = await apiFetch(
        `/api/projects/${encodeURIComponent(state.currentProject.id)}/dense`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ start_sec: startSec, end_sec: endSec, step_sec: stepSec }),
        }
      );
      renderWorkspace();
      await loadProjects();
      showToast("Úsek dohuštěn.");
    } catch (err) {
      showToast(err.message);
    } finally {
      hideBusy();
    }
  });

  // Zvuk a přepis
  $("btnTranscript").addEventListener("click", () => {
    const avail = Boolean(state.system?.local_whisper_available);
    $("localWhisperNotice").innerHTML = avail
      ? "Balíček <code>faster-whisper</code> je nainstalován a připraven k offline běhu."
      : "Volitelný balíček <code>faster-whisper</code> zatím není nainstalován. Pro aktivaci spusť v terminálu: <code>uv sync --extra local-whisper</code>";
    $("btnLocalTranscribe").disabled = !avail;
    $("transcriptDialog").showModal();
  });

  $("subtitleUploadForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.currentProject) return;
    const file = $("subtitleFileInput").files[0];
    if (!file) return;
    const formData = new FormData();
    formData.append("file", file);
    $("transcriptDialog").close();
    showBusy("Načítám a páruji titulky na časovou osu…");
    try {
      state.currentProject = await apiFetch(
        `/api/projects/${encodeURIComponent(state.currentProject.id)}/subtitles/upload`,
        { method: "POST", body: formData }
      );
      renderWorkspace();
      await loadProjects();
      showToast(`Titulky nahrány (${state.currentProject.transcript.length} bloků).`);
    } catch (err) {
      showToast(err.message);
    } finally {
      hideBusy();
    }
  });

  $("apiTranscribeForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.currentProject) return;
    const payload = {
      api_base_url: $("apiBaseUrl").value.trim(),
      api_key: $("apiKey").value.trim(),
      model: $("apiModel").value.trim(),
      language: $("apiLang").value.trim() || null,
    };
    $("transcriptDialog").close();
    showBusy("Odesílám audio na Whisper API a čekám na přepis…");
    try {
      state.currentProject = await apiFetch(
        `/api/projects/${encodeURIComponent(state.currentProject.id)}/transcribe/api`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        }
      );
      $("apiKey").value = "";
      renderWorkspace();
      await loadProjects();
      showToast(`Přepis hotov (${state.currentProject.transcript.length} segmentů).`);
    } catch (err) {
      showToast(err.message);
    } finally {
      hideBusy();
    }
  });

  $("localTranscribeForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.currentProject) return;
    if (!$("localConfirmCpu").checked) {
      showToast("Nejdřív potvrď zaškrtávátko o zátěži CPU.");
      return;
    }
    const payload = {
      model_size: $("localModelSize").value,
      language: $("localLang").value.trim() || null,
      confirm_cpu_load: true,
    };
    $("transcriptDialog").close();
    showBusy("Probíhá lokální přepis přes faster-whisper (omezeno na 2 vlákna)…");
    try {
      state.currentProject = await apiFetch(
        `/api/projects/${encodeURIComponent(state.currentProject.id)}/transcribe/local`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        }
      );
      renderWorkspace();
      await loadProjects();
      showToast(`Lokální přepis hotov (${state.currentProject.transcript.length} segmentů).`);
    } catch (err) {
      showToast(err.message);
    } finally {
      hideBusy();
    }
  });

  // Export
  $("btnExport").addEventListener("click", () => {
    const proj = state.currentProject;
    if (!proj) return;
    const inc = proj.shots.filter((s) => s.included).length;
    const kf = proj.shots.filter((s) => s.included && s.keyframe).length;
    $("exportSummaryInfo").textContent = `Připraveno k exportu: ${inc} vybraných snímků (${kf} klíčových ★).`;
    $("exportResultBox").classList.add("hidden");
    $("exportDialog").showModal();
  });

  $("exportForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.currentProject) return;
    const [cols, rows] = $("expGrid").value.split("x").map(Number);
    const payload = {
      include_storyboards: $("expStoryboards").checked,
      storyboard_cols: cols,
      storyboard_rows: rows,
      storyboard_hq: $("expStoryboardHq").checked,
      export_storyboard_pdf: $("expStoryboardPdf").checked,
      export_audio: $("expAudio").checked,
      export_keyframes_hd: $("expKeyframesHd").checked,
      include_prompt_template: $("expPrompt").checked,
      include_full_transcript: $("expFullTranscript").checked,
      export_timeline_csv: $("expTimelineCsv").checked,
      analysis_focus: $("expFocus").value,
    };
    showBusy("Generuji storyboardy, klíčové snímky a Markdown pro AI…");
    try {
      const res = await apiFetch(
        `/api/projects/${encodeURIComponent(state.currentProject.id)}/export`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        }
      );
      const box = $("exportResultBox");
      const csvLine = res.csv_file ? `<div>Časová osa CSV (NotebookLM): <code>${res.csv_file}</code></div>` : "";
      const pdfLine = res.storyboard_pdf ? `<div>Storyboard PDF (NotebookLM): <code>${res.storyboard_pdf}</code></div>` : "";
      const audioLine = res.audio_file ? `<div>Audio stopa (MP3): <code>${res.audio_file}</code></div>` : "";
      box.innerHTML = `
        <strong>Export dokončen (${res.selected_shots_count} záběrů, ${res.storyboards.length} storyboardů, ${res.keyframes_count} HD klíčových snímků)</strong>
        <div>Složka: <code>${res.export_dir}</code></div>
        <div>Markdown pro AI: <code>${res.markdown_file}</code></div>
        ${pdfLine}
        ${audioLine}
        ${csvLine}
      `;
      box.classList.remove("hidden");
      showToast("Balíček pro AI vygenerován.");
    } catch (err) {
      showToast(err.message);
    } finally {
      hideBusy();
    }
  });

  // Smazání projektu
  $("btnDeleteProject").addEventListener("click", async () => {
    const proj = state.currentProject;
    if (!proj) return;
    if (!window.confirm(`Opravdu smazat projekt „${proj.name}“ včetně jeho pracovních snímků a audia? (Zdrojový film na disku zůstane nedotčen.)`)) {
      return;
    }
    try {
      await apiFetch(`/api/projects/${encodeURIComponent(proj.id)}?delete_files=true`, {
        method: "DELETE",
      });
      state.currentProject = null;
      await loadProjects();
      renderWorkspace();
      showToast("Projekt smazán.");
    } catch (err) {
      showToast(err.message);
    }
  });

  // Obecné poznámky
  $("btnSaveGeneralNotes").addEventListener("click", async () => {
    const proj = state.currentProject;
    if (!proj) return;
    try {
      state.currentProject = await apiFetch(
        `/api/projects/${encodeURIComponent(proj.id)}/notes`,
        {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ general_notes: $("generalNotesInput").value }),
        }
      );
      $("generalNotesStatus").textContent = "Uloženo";
    } catch (err) {
      showToast(err.message);
    }
  });

  // Filtry, vyhledávání, hromadná akce
  document.querySelectorAll(".chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      state.filter = chip.dataset.filter;
      document.querySelectorAll(".chip").forEach((c) => c.classList.toggle("active", c === chip));
      renderShotsGrid();
    });
  });

  $("searchInput").addEventListener("input", (e) => {
    state.search = e.target.value;
    renderShotsGrid();
  });

  $("bulkSelect").addEventListener("change", async (e) => {
    const action = e.target.value;
    e.target.value = "";
    if (!action || !state.currentProject) return;
    try {
      state.currentProject = await apiFetch(
        `/api/projects/${encodeURIComponent(state.currentProject.id)}/shots/bulk`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action }),
        }
      );
      renderWorkspace();
      await loadProjects();
    } catch (err) {
      showToast(err.message);
    }
  });

  // Lightbox navigace
  $("lbPrev").addEventListener("click", () => openLightbox(state.lightboxShotIndex - 1));
  $("lbNext").addEventListener("click", () => openLightbox(state.lightboxShotIndex + 1));
  document.addEventListener("keydown", (e) => {
    if (!$("lightboxDialog").open) return;
    if (e.key === "ArrowLeft") openLightbox(state.lightboxShotIndex - 1);
    if (e.key === "ArrowRight") openLightbox(state.lightboxShotIndex + 1);
  });
}

async function init() {
  wireEvents();
  await loadSystemStatus();
  await loadProjects();
}

init();
