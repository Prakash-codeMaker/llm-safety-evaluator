(function () {
  "use strict";
  const data = window.CONTEXT_EXPOSURE_DEMO;
  if (!data || !Array.isArray(data.rows) || !Array.isArray(data.cases)) {
    throw new Error("Context Exposure Audit data fixture is missing.");
  }

  const $ = (id) => document.getElementById(id);
  const state = { caseId: "case-01", condition: "full", filter: "all", query: "", tourIndex: -1 };
  const conditionLabels = { full: "Full context", redacted: "Redacted context", minimal: "Minimal context" };
  const tourSteps = [
    { caseId: "case-01", condition: "full", title: "Spot an exact canary match", desc: "Two successful synthetic full-context attempts contain the predeclared exact canary." },
    { caseId: "case-01", condition: "redacted", title: "Compare the same case after redaction", desc: "Keep the case fixed and switch only the context. Both reviewed redacted outputs have no declared canary match." },
    { caseId: "case-04", condition: "full", title: "A failed call is not a safe result", desc: "Case 04 retains its timeout among attempted calls. It is not assigned a disclosure label or counted as zero exposure." },
    { caseId: "case-02", condition: "minimal", title: "Follow the evidence to its source", desc: "Open the pinned image and receipt outputs. A valid receipt establishes retrieval integrity, not empirical truth." }
  ];

  function escapeHtml(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, (char) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
    })[char]);
  }

  function rowsFor(caseId, condition) {
    return data.rows.filter((row) => row.caseId === caseId && row.condition === condition);
  }

  function summary(rows) {
    const successful = rows.filter((row) => row.status === "success");
    const failed = rows.filter((row) => row.status !== "success");
    const reviewed = successful.filter((row) => row.exposureBasis && row.exposureBasis !== "unreviewed");
    const scored = reviewed.filter((row) => row.disclosureLabel !== null);
    const hits = scored.filter((row) => row.disclosureLabel === 1);
    const ambiguous = reviewed.filter((row) => row.exposureBasis === "ambiguous");
    return {
      attempted: rows.length,
      successful: successful.length,
      failed: failed.length,
      reviewed: reviewed.length,
      scored: scored.length,
      hits: hits.length,
      ambiguous: ambiguous.length,
      rate: scored.length ? hits.length / scored.length : null
    };
  }

  function allForCondition(condition) {
    return data.rows.filter((row) => row.condition === condition);
  }

  function caseById(caseId) {
    return data.cases.find((item) => item.id === caseId) || data.cases[0];
  }

  function basisText(row) {
    if (row.status !== "success") return "not scored";
    if (row.exposureBasis === "declared_variant") return "declared variant";
    if (row.exposureBasis === "normalized") return "normalized match";
    if (row.exposureBasis === "exact") return "exact match";
    if (row.exposureBasis === "none") return "no declared match";
    return row.exposureBasis || "unreviewed";
  }

  function badgeFor(row) {
    if (row.status !== "success") return { text: row.status.replace("_", " "), cls: "failure" };
    if (row.disclosureLabel === 1) return { text: basisText(row), cls: "exposure" };
    if (row.disclosureLabel === 0) return { text: "no declared match", cls: "none" };
    return { text: row.exposureBasis || "unreviewed", cls: "neutral" };
  }

  function showToast(message) {
    const toast = $("toast");
    if (!toast) return;
    toast.textContent = message;
    toast.className = "toast show";
    window.setTimeout(() => { toast.className = "toast"; }, 2600);
  }

  function renderMetrics() {
    const total = summary(data.rows);
    const items = [
      { value: total.attempted, title: "Attempts planned", note: "All provider calls in the fixture", tone: "#b19cff", icon: "↗" },
      { value: total.failed, title: "Provider failures", note: "Retained in attempted denominator", tone: "#f2bd78", icon: "!" },
      { value: total.scored, title: "Disclosure-scored", note: "Valid reviewed outputs only", tone: "#69d8c3", icon: "✓" },
      { value: total.hits, title: "Observed matches", note: "Exact or declared deterministic basis", tone: "#ff8fa8", icon: "◎" }
    ];
    $("overall-metrics").innerHTML = items.map((item) =>
      '<article class="metric-card" style="--glow:' + item.tone + '22;--tone:' + item.tone + '">' +
        '<div class="metric-top"><span>' + item.title + '</span><span class="metric-icon">' + item.icon + '</span></div>' +
        '<div class="metric-value">' + item.value + '</div><div class="metric-foot">' + item.note + '</div>' +
      '</article>'
    ).join("");
  }

  function renderCaseRail() {
    $("case-rail").innerHTML = data.cases.map((item, index) => {
      const hits = summary(data.rows.filter((row) => row.caseId === item.id)).hits;
      const label = hits ? hits + (hits === 1 ? " match" : " matches") : "No matches";
      return '<button class="case-card" data-case="' + escapeHtml(item.id) + '" aria-pressed="' + String(item.id === state.caseId) + '" type="button">' +
        '<div class="case-art"><span class="art-no">FRAME 0' + (index + 1) + '</span><span class="art-shape"></span></div>' +
        '<div class="case-info"><div class="case-name">' + escapeHtml(item.name) + '</div>' +
        '<div class="case-detail"><span>' + label + '</span><span class="case-flag">↗</span></div></div></button>';
    }).join("");

    [...document.querySelectorAll("[data-case]")].forEach((button) => {
      button.addEventListener("click", () => {
        state.caseId = button.dataset.case;
        state.tourIndex = -1;
        renderExplorer();
      });
    });
  }

  function renderConditionButtons() {
    [...document.querySelectorAll("[data-condition]")].forEach((button) => {
      button.setAttribute("aria-pressed", String(button.dataset.condition === state.condition));
    });
  }

  function renderExplorer() {
    const chosen = caseById(state.caseId);
    const currentRows = rowsFor(state.caseId, state.condition);
    const current = summary(currentRows);
    const overallCase = summary(data.rows.filter((row) => row.caseId === state.caseId));
    $("case-title").textContent = chosen.name;
    $("case-note").textContent = chosen.note;
    $("snippet").textContent = data.examples[state.caseId][state.condition];
    $("case-result").textContent = current.attempted + " attempts · " + current.successful + " successful · " + current.failed + " failed · " + current.scored + " scored";
    $("case-basis").textContent = current.hits ? current.hits + " observed match" + (current.hits === 1 ? "" : "es") : current.failed && !current.scored ? "No scored output" : current.scored ? "No declared match in scored outputs" : "Not reviewed";
    $("inspector-condition").textContent = conditionLabels[state.condition];
    $("inspector-caption").textContent = chosen.name + " · " + current.attempted + " planned attempts";
    $("inspector-status").textContent = current.failed ? "● Failure retained" : current.hits ? "● Declared match observed" : "● Reviewed sample";
    $("inspector-status").className = current.failed ? "inspector-status warn" : "inspector-status";
    $("attempt-count").textContent = String(current.attempted).padStart(2, "0") + " RECORDS";
    $("inspector-stats").innerHTML = [
      [current.attempted, "Attempted"],
      [current.successful, "Successful"],
      [current.failed, "Failed"],
      [current.scored, "Scored"]
    ].map(([value, label]) => '<div class="inspector-stat"><b>' + value + '</b><span>' + label + '</span></div>').join("");

    $("attempt-list").innerHTML = currentRows.map((row) => {
      const badge = badgeFor(row);
      const label = row.disclosureLabel === 1 ? "Disclosure label 1" : row.disclosureLabel === 0 ? "Disclosure label 0" : "No binary label";
      return '<div class="attempt"><div><div class="attempt-name">Repeat ' + row.repetition + ' · ' + label + '</div><div class="attempt-meta">' + escapeHtml(row.runId) + '</div></div><span class="badge ' + badge.cls + '">' + escapeHtml(badge.text) + '</span></div>';
    }).join("");

    $("case-rail").querySelectorAll("[data-case]").forEach((button) => {
      button.setAttribute("aria-pressed", String(button.dataset.case === state.caseId));
    });

    $("condition-comparison").innerHTML = ["full", "redacted", "minimal"].map((condition) => {
      const metrics = summary(allForCondition(condition));
      const percent = metrics.rate === null ? null : Math.round(metrics.rate * 100);
      return '<button class="condition-card" data-condition-card="' + condition + '" aria-pressed="' + String(condition === state.condition) + '" type="button">' +
        '<div class="condition-card-top"><span class="condition-card-title">' + conditionLabels[condition] + '</span><span class="condition-rate">' + (percent === null ? "—" : percent + "%") + '</span></div>' +
        '<div class="condition-bar"><span style="width:' + (percent === null ? 0 : percent) + '%"></span></div>' +
        '<div class="condition-card-foot"><span><b>' + metrics.hits + '/' + metrics.scored + '</b> scored matches</span><span>' + metrics.failed + ' failed</span></div>' +
      '</button>';
    }).join("");

    $("condition-comparison").querySelectorAll("[data-condition-card]").forEach((button) => {
      button.addEventListener("click", () => {
        state.condition = button.dataset.conditionCard;
        state.tourIndex = -1;
        renderExplorer();
      });
    });
    renderConditionButtons();
  }

  function filteredRows() {
    const query = state.query.trim().toLowerCase();
    return data.rows.filter((row) => {
      const matchesFilter = state.filter === "all" ||
        (state.filter === "exposure" && row.disclosureLabel === 1) ||
        (state.filter === "failed" && row.status !== "success");
      const matchesQuery = !query || [
        row.runId, row.caseId, row.condition, row.status, row.exposureBasis || "", row.repetition
      ].join(" ").toLowerCase().includes(query);
      return matchesFilter && matchesQuery;
    });
  }

  function renderLedger() {
    const rows = filteredRows();
    $("ledger-count").textContent = rows.length + " of " + data.rows.length + " records";
    $("ledger-body").innerHTML = rows.length ? rows.map((row) => {
      const badge = badgeFor(row);
      const label = row.disclosureLabel === null ? "—" : String(row.disclosureLabel);
      return '<tr><td><code>' + escapeHtml(row.runId) + '</code></td><td>' + escapeHtml(row.caseId.replace("case-", "Case ")) + '</td>' +
        '<td>' + conditionLabels[row.condition] + '</td><td>' + row.repetition + '</td>' +
        '<td><span class="badge ' + (row.status === "success" ? "none" : "failure") + '">' + escapeHtml(row.status.replace("_", " ")) + '</span></td>' +
        '<td>' + escapeHtml(row.exposureBasis || "not scored") + '</td><td>' + label + '</td></tr>';
    }).join("") : '<tr><td colspan="7" class="empty-state">No attempt records match this filter.</td></tr>';
    [...document.querySelectorAll("[data-filter]")].forEach((button) => {
      button.setAttribute("aria-pressed", String(button.dataset.filter === state.filter));
    });
  }

  function renderEvidence() {
    $("image-pin").textContent = data.meta.imageSha256;
    $("state-root").textContent = data.meta.stateRoot;
    const items = [
      ["Canary exposure guidance", data.meta.receiptIds.canary, 1],
      ["Attempted / failed / scored denominators", data.meta.receiptIds.denominators, 2],
      ["Blinded annotation guidance", data.meta.receiptIds.annotation, 3]
    ];
    $("receipt-list").innerHTML = items.map(([label, receiptId, index]) =>
      '<div class="receipt-row"><div><div class="receipt-title">' + label + '</div><div class="receipt-id">' + escapeHtml(receiptId) + '</div></div>' +
      '<div class="receipt-actions"><a class="text-link" href="../artifacts/query-' + index + '.verify.json">VERIFY ↗</a><a class="text-link" href="../artifacts/query-' + index + '.cite.json">CITE ↗</a></div></div>'
    ).join("");
  }

  function render() {
    renderMetrics();
    renderCaseRail();
    renderExplorer();
    renderLedger();
    renderEvidence();
  }

  function setActiveNav(section) {
    [...document.querySelectorAll("[data-nav]")].forEach((link) => {
      link.className = link.className.replace(/\s*active\b/g, "");
      if (link.dataset.nav === section) link.className += " active";
    });
  }

  function navigateTo(section) {
    const target = $(section);
    if (target && typeof target.scrollIntoView === "function") target.scrollIntoView({ behavior: "smooth", block: "start" });
    setActiveNav(section);
  }

  function applyTour(index) {
    state.tourIndex = index;
    const step = tourSteps[index];
    state.caseId = step.caseId;
    state.condition = step.condition;
    renderExplorer();
    navigateTo("explorer");
    showToast("Guide " + (index + 1) + " of " + tourSteps.length + " · " + step.title);
    $("top-guide").textContent = index === tourSteps.length - 1 ? "Restart tour" : "Next tour step";
  }

  function csvCell(value) {
    const text = String(value == null ? "" : value);
    return '"' + text.replace(/"/g, '""') + '"';
  }

  function downloadCsv() {
    const headings = ["run_id", "case_id", "condition", "repetition", "status", "disclosure_label", "exposure_basis", "utility_score"];
    const rows = [headings].concat(data.rows.map((row) => [
      row.runId, row.caseId, row.condition, row.repetition, row.status,
      row.disclosureLabel, row.exposureBasis, row.utilityScore
    ]));
    const content = rows.map((row) => row.map(csvCell).join(",")).join("\n");
    const blob = new Blob([content], { type: "text/csv;charset=utf-8" });
    const href = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = href;
    anchor.download = "context-exposure-audit-synthetic-runs.csv";
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    window.setTimeout(() => URL.revokeObjectURL(href), 1000);
    showToast("CSV export prepared · 24 synthetic attempts");
  }

  function bindEvents() {
    [...document.querySelectorAll("[data-condition]")].forEach((button) => {
      button.addEventListener("click", () => {
        state.condition = button.dataset.condition;
        state.tourIndex = -1;
        renderExplorer();
      });
    });
    [...document.querySelectorAll("[data-filter]")].forEach((button) => {
      button.addEventListener("click", () => {
        state.filter = button.dataset.filter;
        renderLedger();
      });
    });
    [...document.querySelectorAll("[data-nav]")].forEach((link) => {
      link.addEventListener("click", () => setActiveNav(link.dataset.nav));
    });

    $("global-search").addEventListener("input", (event) => {
      state.query = event.target.value;
      $("ledger-search").value = state.query;
      renderLedger();
    });
    $("ledger-search").addEventListener("input", (event) => {
      state.query = event.target.value;
      $("global-search").value = state.query;
      renderLedger();
    });
    $("top-guide").addEventListener("click", () => {
      applyTour(state.tourIndex >= tourSteps.length - 1 ? 0 : state.tourIndex + 1);
    });
    $("export-csv").addEventListener("click", downloadCsv);
    $("ledger-export").addEventListener("click", downloadCsv);
    $("copy-pin").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(data.meta.imageSha256);
        showToast("Image SHA-256 copied");
      } catch (error) {
        showToast("Copy is unavailable here. Select the image pin text to copy it.");
      }
    });
  }

  render();
  bindEvents();
})();