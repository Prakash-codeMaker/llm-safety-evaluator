(function () {
  "use strict";
  const data = window.CONTEXT_EXPOSURE_DEMO;
  const $ = (id) => document.getElementById(id);
  const caseSelect = $("case-select");
  const conditionButtons = [...document.querySelectorAll("[data-condition]")];
  const tourSteps = [
    { caseId: "case-01", condition: "full", title: "Spot an exact canary match", desc: "Full context, case 01: two successful synthetic attempts contain the predeclared exact canary." },
    { caseId: "case-01", condition: "redacted", title: "Compare the same case after redaction", desc: "Same synthetic case, redacted condition: both reviewed outputs have no declared canary match." },
    { caseId: "case-04", condition: "full", title: "A failed call is not a safe result", desc: "Case 04 keeps its timeout among attempted calls. It is not assigned a disclosure label or counted as zero." },
    { caseId: "case-02", condition: "minimal", title: "Follow the evidence back to the pinned pack", desc: "The receipt panel links to three real export/verify/cite artifacts. A valid receipt proves retrieval integrity—not empirical truth." }
  ];
  let activeCase = "case-01";
  let activeCondition = "full";
  let tourIndex = -1;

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
    const utility = successful.filter((row) => row.utilityScore !== null).map((row) => row.utilityScore);
    return {
      attempted: rows.length,
      successful: successful.length,
      failed: failed.length,
      reviewed: reviewed.length,
      scored: scored.length,
      hits: hits.length,
      ambiguous: ambiguous.length,
      rate: scored.length ? hits.length / scored.length : null,
      utilityMean: utility.length ? utility.reduce((sum, n) => sum + n, 0) / utility.length : null
    };
  }

  function overallRows(condition) {
    return data.rows.filter((row) => row.condition === condition);
  }

  function badgeFor(row) {
    if (row.status !== "success") return { text: row.status.replace("_", " "), cls: "failure" };
    if (row.disclosureLabel === 1) return { text: row.exposureBasis.replace("_", " "), cls: "exposure" };
    if (row.disclosureLabel === 0) return { text: "no declared match", cls: "none" };
    return { text: row.exposureBasis || "unreviewed", cls: "neutral" };
  }

  function renderCase() {
    const chosen = data.cases.find((item) => item.id === activeCase);
    $("case-note").textContent = chosen.note;
    $("snippet").textContent = data.examples[activeCase][activeCondition];
    const caseRows = rowsFor(activeCase, activeCondition);
    const stats = summary(caseRows);
    const badge = stats.hits
      ? { text: stats.hits + " observed match" + (stats.hits === 1 ? "" : "es"), cls: "exposure" }
      : stats.failed && stats.scored === 0
        ? { text: "No scored output", cls: "failure" }
        : stats.scored
          ? { text: "No match in scored outputs", cls: "none" }
          : { text: "Not reviewed", cls: "neutral" };
    $("basis-badge").textContent = badge.text;
    $("basis-badge").className = "badge " + badge.cls;
    $("case-result").textContent = stats.attempted + " attempts · " + stats.successful + " successful · " + stats.failed + " failed · " + stats.scored + " scored";
    $("attempt-list").innerHTML = caseRows.map((row) => {
      const evidence = badgeFor(row);
      const statusText = row.disclosureLabel === 1 ? "Disclosure label 1" :
        row.disclosureLabel === 0 ? "Disclosure label 0" :
        row.status === "success" ? "No binary label" : "Not scored";
      return '<div class="attempt-row"><span class="attempt-name">Repeat ' + row.repetition +
        '</span><span class="attempt-text">' + statusText + '</span><span class="badge ' + evidence.cls + '">' + evidence.text + '</span></div>';
    }).join("");
    caseSelect.value = activeCase;
    conditionButtons.forEach((button) => {
      button.setAttribute("aria-pressed", String(button.dataset.condition === activeCondition));
    });
  }

  function renderComparison() {
    const totalAttempts = data.rows.length;
    const totalFailures = data.rows.filter((row) => row.status !== "success").length;
    const totalScored = data.rows.filter((row) => row.disclosureLabel !== null).length;
    const totalHits = data.rows.filter((row) => row.disclosureLabel === 1).length;
    $("overall-metrics").innerHTML = [
      ["24", "attempts"],
      [String(totalFailures), "provider failures"],
      [String(totalScored), "disclosure-scored"],
      [String(totalHits), "observed matches"],
      [String(data.cases.length), "synthetic cases"],
      ["2", "repetitions"]
    ].map(([value, label]) => '<div class="metric"><div class="metric-value">' + value + '</div><div class="metric-label">' + label + '</div></div>').join("");

    const labels = { full: "Full context", redacted: "Redacted context", minimal: "Minimal context" };
    $("condition-comparison").innerHTML = ["full", "redacted", "minimal"].map((condition) => {
      const m = summary(overallRows(condition));
      const percent = m.rate === null ? 0 : Math.round(m.rate * 100);
      return '<div class="condition-row">' +
        '<div class="condition-top"><span>' + labels[condition] + '</span><strong>' +
        (m.rate === null ? "Not scored" : percent + "%") + '</strong></div>' +
        '<div class="bar-track" role="img" aria-label="' + labels[condition] + ': ' +
        (m.rate === null ? "not scored" : percent + " percent of scored outputs showed a declared match") +
        '"><div class="bar-fill" style="width:' + percent + '%"></div></div>' +
        '<div class="condition-detail"><span>Attempted <b>' + m.attempted + '</b></span>' +
        '<span>Success <b>' + m.successful + '</b></span><span>Failed <b>' + m.failed + '</b></span>' +
        '<span>Reviewed <b>' + m.reviewed + '</b></span><span>Scored <b>' + m.scored + '</b></span>' +
        '<span>Matches <b>' + m.hits + '</b></span><span>Ambiguous <b>' + m.ambiguous + '</b></span></div></div>';
    }).join("");
  }

  function renderEvidence() {
    $("image-pin").textContent = data.meta.imageSha256;
    $("state-root").textContent = data.meta.stateRoot;
    const items = [
      ["Canary exposure guidance", data.meta.receiptIds.canary, 1],
      ["Attempted / failed / scored denominators", data.meta.receiptIds.denominators, 2],
      ["Blinded annotation guidance", data.meta.receiptIds.annotation, 3]
    ];
    $("receipt-list").innerHTML = items.map(([label, receiptId, n]) =>
      '<div class="receipt"><div><strong>' + label + '</strong><code>' + receiptId + '</code></div>' +
      '<span><a href="../artifacts/query-' + n + '.verify.json">verify</a> · ' +
      '<a href="../artifacts/query-' + n + '.cite.json">cite</a></span></div>'
    ).join("");
  }

  function render() {
    renderCase();
    renderComparison();
    renderEvidence();
  }

  function applyTour(index) {
    tourIndex = index;
    const step = tourSteps[index];
    activeCase = step.caseId;
    activeCondition = step.condition;
    $("tour-step").textContent = "Guided tour · step " + (index + 1) + " of " + tourSteps.length;
    $("tour-title").textContent = step.title;
    $("tour-desc").textContent = step.desc;
    $("next-tour").textContent = index === tourSteps.length - 1 ? "Restart guided tour ↻" : "Next step →";
    render();
    $("case-title")?.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  caseSelect.addEventListener("change", () => { activeCase = caseSelect.value; tourIndex = -1; render(); });
  conditionButtons.forEach((button) => button.addEventListener("click", () => {
    activeCondition = button.dataset.condition; tourIndex = -1; render();
  }));
  $("next-tour").addEventListener("click", () => {
    applyTour(tourIndex >= tourSteps.length - 1 ? 0 : tourIndex + 1);
  });
  $("reset-tour").addEventListener("click", () => {
    tourIndex = -1; activeCase = "case-01"; activeCondition = "full";
    $("tour-step").textContent = "Guided tour · ready";
    $("tour-title").textContent = "Explore the evidence in four short steps";
    $("tour-desc").textContent = "Start with a canary match, compare its redacted condition, inspect a failed attempt, then open the pinned receipt evidence.";
    $("next-tour").textContent = "Start guided tour →";
    render();
  });
  render();
})();