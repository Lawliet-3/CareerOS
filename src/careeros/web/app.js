"use strict";

const CATEGORY_LABELS = {
  language: "Languages",
  framework: "Frameworks",
  ai_ml: "AI & ML",
  database: "Databases",
  data: "Data",
  devops: "DevOps",
  cloud: "Cloud",
  practice: "Practices",
};

const ROLE_FAMILY_LABELS = {
  "": "All roles",
  ai_ml: "AI & ML",
  data: "Data",
  backend: "Backend",
  frontend: "Frontend",
  fullstack: "Full-Stack",
  devops_infra: "DevOps & Infra",
  security: "Security",
  mobile: "Mobile",
  software: "Software",
  other: "Other",
};

const SENIORITY_LABELS = {
  "": "All levels",
  intern: "Intern",
  junior: "Junior",
  mid: "Mid-level",
  senior: "Senior",
  staff_plus: "Staff+",
  lead_manager: "Lead / Manager",
};

const WORK_MODE_LABELS = {
  "": "All modes",
  remote: "Remote",
  hybrid: "Hybrid",
  onsite: "On-site",
};

const state = {
  activeTab: "market",
  catalog: [],
  sources: [],
  ingestionRuns: [],
  marketStats: [],
  trends: null,
  compensation: [],
  cooccurrence: null,
  marketQuery: "",
  marketCategory: "",
  marketRoleFamily: "",
  marketSeniority: "",
  marketWorkMode: "",
  selectedSkills: new Map(),
  catalogSearch: "",
  readinessResult: null,
  transitionResult: null,
  jobsStatus: "active",
  jobsQuery: "",
  jobsLocation: "",
  jobsRoleFamily: "",
  jobsSeniority: "",
  jobsWorkMode: "",
  jobsSkill: "",
  jobsOffset: 0,
  jobsLimit: 20,
  jobsTotal: 0,
};

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === null || value === undefined) continue;
    if (key === "className") {
      node.className = value;
    } else if (key === "style") {
      node.setAttribute("style", String(value));
    } else if (key === "dataset") {
      for (const [dk, dv] of Object.entries(value)) {
        node.dataset[dk] = dv;
      }
    } else if (key.startsWith("on") && typeof value === "function") {
      node.addEventListener(key.slice(2).toLowerCase(), value);
    } else if (key in node && key !== "role" && !key.startsWith("aria-")) {
      node[key] = value;
    } else {
      node.setAttribute(key, String(value));
    }
  }
  for (const child of children) {
    if (child === null || child === undefined) continue;
    if (Array.isArray(child)) {
      for (const nested of child) {
        if (nested !== null && nested !== undefined) {
          node.append(typeof nested === "string" ? document.createTextNode(nested) : nested);
        }
      }
    } else {
      node.append(typeof child === "string" ? document.createTextNode(child) : child);
    }
  }
  return node;
}

function safeHref(url) {
  try {
    const parsed = new URL(url, window.location.origin);
    if (parsed.protocol === "http:" || parsed.protocol === "https:") {
      return parsed.href;
    }
  } catch {
    return "#";
  }
  return "#";
}

function formatPct(value) {
  return `${Math.round((Number(value) || 0) * 100)}%`;
}

function formatMoney(amount, currency = "USD") {
  if (amount === null || amount === undefined) return "";
  const prefix = currency === "USD" ? "$" : `${currency} `;
  if (amount >= 1000) {
    const rounded = Math.round(amount / 1000);
    return `${prefix}${rounded}k`;
  }
  return `${prefix}${amount}`;
}

function formatSalary(job) {
  if (job.salary_min === null && job.salary_max === null) return "";
  const currency = job.salary_currency || "USD";
  const intervalLabel =
    job.salary_interval === "hourly"
      ? " / hr"
      : job.salary_interval === "monthly"
        ? " / mo"
        : job.salary_interval === "yearly"
          ? " / yr"
          : "";
  const low = formatMoney(job.salary_min ?? job.salary_max, currency);
  const high = formatMoney(job.salary_max ?? job.salary_min, currency);
  return low === high ? `${low}${intervalLabel}` : `${low}–${high}${intervalLabel}`;
}

function formatDate(iso) {
  if (!iso) return "Unscheduled";
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return "Unknown date";
  return parsed.toLocaleDateString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
  });
}

function populateSelect(id, options) {
  const select = document.getElementById(id);
  select.replaceChildren();
  for (const [value, label] of Object.entries(options)) {
    select.append(el("option", { value }, label));
  }
}

function renderFacetTags(job) {
  const tags = [];
  if (job.role_family && job.role_family !== "other") {
    tags.push({ label: ROLE_FAMILY_LABELS[job.role_family] || job.role_family, cls: "facet-tag" });
  }
  if (job.seniority && job.seniority !== "unknown") {
    tags.push({ label: SENIORITY_LABELS[job.seniority] || job.seniority, cls: "facet-tag" });
  }
  if (job.work_mode && job.work_mode !== "unknown") {
    tags.push({ label: WORK_MODE_LABELS[job.work_mode] || job.work_mode, cls: "facet-tag" });
  }
  const salaryText = formatSalary(job);
  if (salaryText) {
    tags.push({ label: salaryText, cls: "facet-tag salary-tag" });
  }
  if (tags.length === 0) return null;
  return el(
    "div",
    { className: "facet-tags" },
    tags.map((item) => el("span", { className: item.cls }, item.label))
  );
}

function showAlert(message) {
  const banner = document.getElementById("global-alert");
  if (!message) {
    banner.hidden = true;
    banner.textContent = "";
    return;
  }
  banner.textContent = message;
  banner.hidden = false;
}

async function fetchJsonWithMeta(url, options = {}) {
  const response = await fetch(url, options);
  if (!response.ok) {
    let detail = `Request failed (${response.status})`;
    try {
      const errBody = await response.json();
      if (typeof errBody.detail === "string") {
        detail = errBody.detail;
      } else if (Array.isArray(errBody.detail) && errBody.detail[0]?.msg) {
        detail = errBody.detail[0].msg;
      }
    } catch {
      // Keep status fallback
    }
    throw new Error(detail);
  }
  const data = await response.json();
  return { data, headers: response.headers };
}

async function fetchJson(url, options = {}) {
  const { data } = await fetchJsonWithMeta(url, options);
  return data;
}

function setActiveTab(tabName) {
  const validTabs = new Set(["market", "readiness", "transitions", "jobs", "ops"]);
  const nextTab = validTabs.has(tabName) ? tabName : "market";
  state.activeTab = nextTab;

  for (const btn of document.querySelectorAll(".tab-btn")) {
    const isSelected = btn.dataset.tab === nextTab;
    btn.classList.toggle("is-active", isSelected);
    btn.setAttribute("aria-selected", String(isSelected));
  }
  for (const panel of document.querySelectorAll(".tab-panel")) {
    const isSelected = panel.id === `tab-${nextTab}`;
    panel.hidden = !isSelected;
    panel.classList.toggle("is-active", isSelected);
  }
  if (window.location.hash !== `#${nextTab}`) {
    window.history.replaceState(null, "", `#${nextTab}`);
  }
}

function renderSummaryStrip() {
  const totalSources = state.sources.length;
  const activeJobs = state.sources.reduce((sum, src) => sum + (src.active_job_count || 0), 0);
  const fallbackActive =
    state.marketStats.length > 0 ? state.marketStats[0].active_job_count || 0 : 0;
  const displayedJobs = activeJobs || fallbackActive;

  document.getElementById("summary-sources").textContent = String(totalSources);
  document.getElementById("summary-jobs").textContent = String(displayedJobs);
  document.getElementById("summary-skills").textContent = String(state.marketStats.length);

  const badgesRoot = document.getElementById("source-badges");
  badgesRoot.replaceChildren();
  if (state.sources.length === 0) {
    badgesRoot.append(el("span", { className: "muted-text" }, "No job boards ingested yet."));
  } else {
    for (const src of state.sources) {
      badgesRoot.append(
        el(
          "span",
          { className: "source-pill" },
          el("span", { className: "source-type" }, src.source_type),
          el("strong", {}, src.display_name),
          el("span", { className: "muted-text" }, `${src.active_job_count} open`)
        )
      );
    }
  }

  document.getElementById("empty-onboarding").hidden = displayedJobs > 0 || totalSources > 0;
}

function renderCategoryChips() {
  const bar = document.getElementById("market-category-bar");
  bar.replaceChildren();
  const options = [["", "All categories"], ...Object.entries(CATEGORY_LABELS)];
  for (const [value, label] of options) {
    const btn = el(
      "button",
      {
        type: "button",
        className: `chip-btn ${state.marketCategory === value ? "is-active" : ""}`,
        onClick: async () => {
          state.marketCategory = value;
          renderCategoryChips();
          await loadMarketStats();
        },
      },
      label
    );
    bar.append(btn);
  }
}

function renderCooccurrencePanel() {
  const panel = document.getElementById("cooccurrence-panel");
  const list = document.getElementById("cooccurrence-list");
  const data = state.cooccurrence;

  if (!data) {
    panel.hidden = true;
    list.replaceChildren();
    return;
  }

  panel.hidden = false;
  document.getElementById("cooccurrence-title").textContent =
    `Skills paired with ${data.base_skill.name}`;
  document.getElementById("cooccurrence-meta").textContent =
    `Observed across ${data.base_job_count} matching active postings.`;

  const jobsBtn = document.getElementById("cooccurrence-jobs-btn");
  jobsBtn.textContent = `Explore ${data.base_skill.name} jobs`;
  jobsBtn.onclick = async () => {
    state.jobsSkill = data.base_skill.slug;
    state.jobsOffset = 0;
    setActiveTab("jobs");
    await loadJobs();
  };

  list.replaceChildren();
  if (data.related_skills.length === 0) {
    list.append(el("span", { className: "muted-text" }, "No co-occurring skills found."));
    return;
  }

  for (const rel of data.related_skills) {
    list.append(
      el(
        "button",
        {
          type: "button",
          className: "cooccurrence-chip",
          onClick: async () => {
            await loadCooccurrence(rel.slug);
          },
        },
        el("strong", {}, rel.name),
        el(
          "span",
          { className: "muted-text" },
          `${formatPct(rel.conditional_probability)} (${rel.cooccurrence_count})`
        )
      )
    );
  }
}

function renderMarketStats() {
  const root = document.getElementById("market-skills-list");
  const meta = document.getElementById("market-meta");
  root.replaceChildren();

  if (state.marketStats.length === 0) {
    meta.textContent = "No extracted skill statistics match the current filter.";
    root.append(
      el(
        "p",
        { className: "muted-text" },
        "Ingest jobs and run skill extraction (or clear filters) to populate market frequencies."
      )
    );
    return;
  }

  const denominator = state.marketStats[0].active_job_count || 0;
  meta.textContent = `Showing top ${state.marketStats.length} skills across ${denominator} matching active jobs. Click a skill to inspect co-occurrence.`;

  for (const item of state.marketStats) {
    const total = Math.max(item.job_count, 1);
    const pctWidth = Math.max(Math.min(item.frequency * 100, 100), 2);
    const reqRatio = (item.required_count / total) * 100;
    const prefRatio = (item.preferred_count / total) * 100;
    const menRatio = Math.max(0, 100 - reqRatio - prefRatio);

    const track = el(
      "div",
      { className: "bar-track" },
      el("div", {
        className: "bar-seg-required",
        style: `width: ${(pctWidth * reqRatio) / 100}%`,
        title: `Required: ${item.required_count}`,
      }),
      el("div", {
        className: "bar-seg-preferred",
        style: `width: ${(pctWidth * prefRatio) / 100}%`,
        title: `Preferred: ${item.preferred_count}`,
      }),
      el("div", {
        className: "bar-seg-mentioned",
        style: `width: ${(pctWidth * menRatio) / 100}%`,
        title: `Mentioned: ${item.mentioned_count}`,
      })
    );

    const row = el(
      "button",
      {
        type: "button",
        className: "skill-bar-row",
        onClick: async () => {
          showAlert("");
          try {
            await loadCooccurrence(item.slug);
          } catch (err) {
            showAlert(err.message);
          }
        },
      },
      el(
        "div",
        { className: "skill-row-label" },
        el("span", { className: "skill-row-name" }, item.name),
        el("span", { className: "skill-row-category" }, CATEGORY_LABELS[item.category] || item.category)
      ),
      track,
      el(
        "div",
        { className: "skill-row-stats" },
        el("span", { className: "skill-row-pct" }, `${formatPct(item.frequency)} (${item.job_count})`),
        el(
          "span",
          { className: "skill-row-counts" },
          `Req ${item.required_count} · Pref ${item.preferred_count} · Men ${item.mentioned_count}`
        )
      )
    );
    root.append(row);
  }
}

function renderTrends() {
  const list = document.getElementById("trends-list");
  const meta = document.getElementById("trends-meta");
  list.replaceChildren();
  const data = state.trends;

  if (!data || data.series.length === 0) {
    meta.textContent = "No dated postings in the last 90 days match the current filter.";
    list.append(
      el(
        "p",
        { className: "muted-text" },
        "Weekly trend bars will appear once dated jobs are extracted."
      )
    );
    return;
  }

  meta.textContent = `Top ${data.series.length} skills across ${data.buckets.length} weekly buckets (last ${data.days} days).`;
  for (const series of data.series) {
    const latest = series.points[series.points.length - 1];
    const bars = series.points.map((pt) => {
      const heightPct = Math.max(Math.round(pt.frequency * 100), pt.job_count > 0 ? 12 : 4);
      return el("div", {
        className: "trend-bar",
        style: `height: ${heightPct}%`,
        title: `${pt.bucket_start}: ${pt.job_count}/${pt.total_jobs} (${formatPct(pt.frequency)})`,
      });
    });

    list.append(
      el(
        "div",
        { className: "trend-row" },
        el(
          "div",
          { className: "skill-row-label" },
          el("span", { className: "skill-row-name" }, series.name),
          el("span", { className: "skill-row-category" }, `${series.total_mentions} mentions`)
        ),
        el("div", { className: "trend-spark" }, bars),
        el(
          "div",
          { className: "skill-row-stats" },
          el("span", { className: "skill-row-pct" }, latest ? formatPct(latest.frequency) : "0%"),
          el("span", { className: "skill-row-counts" }, latest ? `Week of ${latest.bucket_start}` : "")
        )
      )
    );
  }
}

function renderCompensation() {
  const root = document.getElementById("compensation-list");
  const meta = document.getElementById("compensation-meta");
  root.replaceChildren();

  if (state.compensation.length === 0) {
    meta.textContent = "No disclosed yearly USD salary ranges match the current filter.";
    root.append(
      el(
        "p",
        { className: "muted-text" },
        "Compensation bands appear automatically as salaried ATS postings are ingested."
      )
    );
    return;
  }

  meta.textContent = `Median yearly USD salary bands across ${state.compensation.length} observed skills.`;
  root.append(
    el(
      "div",
      { className: "table-wrap" },
      el(
        "table",
        { className: "data-table" },
        el(
          "thead",
          {},
          el(
            "tr",
            {},
            el("th", {}, "Skill"),
            el("th", {}, "Salaried Jobs"),
            el("th", {}, "Median Range"),
            el("th", {}, "Median Midpoint"),
            el("th", {}, "P25 – P75 Midpoint")
          )
        ),
        el(
          "tbody",
          {},
          state.compensation.map((item) =>
            el(
              "tr",
              {},
              el("td", {}, el("strong", {}, item.name)),
              el("td", {}, String(item.job_count)),
              el(
                "td",
                {},
                `${formatMoney(item.median_min, item.currency)} – ${formatMoney(item.median_max, item.currency)}`
              ),
              el("td", {}, formatMoney(item.median_midpoint, item.currency)),
              el(
                "td",
                {},
                `${formatMoney(item.p25_midpoint, item.currency)} – ${formatMoney(item.p75_midpoint, item.currency)}`
              )
            )
          )
        )
      )
    )
  );
}

function renderSelectedSkillsTray() {
  const tray = document.getElementById("selected-skills-tray");
  tray.replaceChildren();
  if (state.selectedSkills.size === 0) {
    tray.append(el("span", { className: "muted-text" }, "No skills selected yet."));
    return;
  }
  for (const [key, label] of state.selectedSkills.entries()) {
    tray.append(
      el(
        "span",
        { className: "selected-chip" },
        label,
        el(
          "button",
          {
            type: "button",
            "aria-label": `Remove ${label}`,
            onClick: () => {
              state.selectedSkills.delete(key);
              renderSelectedSkillsTray();
              renderCatalogPicker();
            },
          },
          "×"
        )
      )
    );
  }
}

function renderCatalogPicker() {
  const picker = document.getElementById("catalog-picker");
  const countEl = document.getElementById("catalog-count");
  picker.replaceChildren();

  const filter = state.catalogSearch.trim().toLowerCase();
  const filtered = state.catalog.filter((item) => {
    if (!filter) return true;
    return (
      item.name.toLowerCase().includes(filter) ||
      item.slug.toLowerCase().includes(filter) ||
      item.aliases.some((alias) => alias.toLowerCase().includes(filter))
    );
  });

  countEl.textContent = `${filtered.length} skills`;
  for (const item of filtered) {
    const isSelected = state.selectedSkills.has(item.slug);
    picker.append(
      el(
        "button",
        {
          type: "button",
          className: `chip-btn ${isSelected ? "is-active" : ""}`,
          "aria-pressed": String(isSelected),
          onClick: () => {
            if (isSelected) {
              state.selectedSkills.delete(item.slug);
            } else {
              state.selectedSkills.set(item.slug, item.name);
            }
            renderSelectedSkillsTray();
            renderCatalogPicker();
          },
        },
        item.name
      )
    );
  }
}

function addSkillTermsFromInput() {
  const input = document.getElementById("skill-entry-input");
  const rawTerms = input.value
    .split(",")
    .map((part) => part.trim())
    .filter(Boolean);
  if (rawTerms.length === 0) return;

  for (const term of rawTerms) {
    const folded = term.toLowerCase();
    const matched = state.catalog.find(
      (item) =>
        item.slug.toLowerCase() === folded ||
        item.name.toLowerCase() === folded ||
        item.aliases.some((alias) => alias.toLowerCase() === folded)
    );
    if (matched) {
      state.selectedSkills.set(matched.slug, matched.name);
    } else {
      state.selectedSkills.set(`raw:${folded}`, term);
    }
  }
  input.value = "";
  renderSelectedSkillsTray();
  renderCatalogPicker();
}

function requirementBadge(requirement) {
  const cls =
    requirement === "required"
      ? "badge-required"
      : requirement === "preferred"
        ? "badge-preferred"
        : "badge-mentioned";
  return el("span", { className: `badge ${cls}` }, requirement);
}

function renderGapCard(item, isMissing) {
  const evidenceNodes = item.sample_evidence.map((ev) =>
    el(
      "div",
      { className: "evidence-quote" },
      el("p", {}, ev.evidence_text || "Matched in posting description."),
      el(
        "div",
        { className: "evidence-source" },
        requirementBadge(ev.requirement),
        el("span", {}, `${ev.company_name} — ${ev.job_title}`),
        el(
          "a",
          {
            href: safeHref(ev.application_url),
            target: "_blank",
            rel: "noopener noreferrer",
          },
          "View posting"
        )
      )
    )
  );

  return el(
    "div",
    { className: "gap-item" },
    el(
      "div",
      { className: "gap-item-head" },
      el(
        "div",
        {},
        el("strong", {}, item.name),
        " ",
        el("span", { className: "skill-row-category" }, CATEGORY_LABELS[item.category] || item.category)
      ),
      el(
        "div",
        { className: "gap-metrics" },
        el(
          "span",
          { className: `badge ${isMissing ? "badge-gap" : "badge-required"}` },
          `${formatPct(item.frequency)} of roles`
        ),
        el(
          "span",
          { className: "muted-text" },
          `Req ${item.required_count} · Pref ${item.preferred_count} · Men ${item.mentioned_count}`
        ),
        el(
          "button",
          {
            type: "button",
            className: "text-btn",
            onClick: async () => {
              state.jobsSkill = item.slug;
              state.jobsOffset = 0;
              setActiveTab("jobs");
              await loadJobs();
            },
          },
          "Explore jobs"
        )
      )
    ),
    evidenceNodes.length > 0
      ? el(
          "details",
          { className: "evidence-details", open: isMissing },
          el("summary", {}, `Evidence excerpts (${evidenceNodes.length})`),
          el("div", { className: "evidence-list" }, evidenceNodes)
        )
      : null
  );
}

function renderReadinessResults() {
  const root = document.getElementById("readiness-results");
  root.replaceChildren();
  const data = state.readinessResult;
  if (!data) return;

  root.append(
    el(
      "div",
      { className: "kpi-grid" },
      el(
        "div",
        { className: "kpi-card" },
        el("span", { className: "metric-label" }, "Readiness Score"),
        el("div", { className: "kpi-value accent" }, formatPct(data.readiness_score)),
        el("div", { className: "kpi-sub" }, "Demand-weighted coverage")
      ),
      el(
        "div",
        { className: "kpi-card" },
        el("span", { className: "metric-label" }, "Required Coverage"),
        el("div", { className: "kpi-value" }, formatPct(data.required_skill_coverage)),
        el("div", { className: "kpi-sub" }, "Across required mentions")
      ),
      el(
        "div",
        { className: "kpi-card" },
        el("span", { className: "metric-label" }, "Matching Active Jobs"),
        el("div", { className: "kpi-value" }, String(data.matching_job_count)),
        el("div", { className: "kpi-sub" }, `${data.extracted_job_count} with extracted skills`)
      ),
      el(
        "div",
        { className: "kpi-card" },
        el("span", { className: "metric-label" }, "Recognized Skills"),
        el("div", { className: "kpi-value" }, String(data.matched_user_skills.length)),
        el(
          "div",
          { className: "kpi-sub" },
          data.unrecognized_skills.length
            ? `${data.unrecognized_skills.length} outside ontology`
            : "All mapped to ontology"
        )
      )
    )
  );

  if (Array.isArray(data.extracted_from_text) && data.extracted_from_text.length > 0) {
    root.append(
      el(
        "div",
        { className: "surface-card resolution-summary" },
        el("span", { className: "field-label" }, "Extracted from resume text:"),
        data.extracted_from_text.map((skill) =>
          el("span", { className: "badge badge-preferred" }, skill.name)
        )
      )
    );
  }

  if (data.matched_user_skills.length > 0 || data.unrecognized_skills.length > 0) {
    root.append(
      el(
        "div",
        { className: "surface-card resolution-summary" },
        el("span", { className: "field-label" }, "Evaluated profile:"),
        data.matched_user_skills.map((skill) =>
          el("span", { className: "badge badge-required" }, skill.name)
        ),
        data.unrecognized_skills.map((term) =>
          el("span", { className: "badge badge-warn" }, `Unrecognized: ${term}`)
        )
      )
    );
  }

  root.append(
    el(
      "div",
      { className: "surface-card" },
      el("h3", {}, "Priority Skill Gaps"),
      el(
        "p",
        { className: "muted-text" },
        data.missing_skills.length > 0
          ? "Highest-demand skills absent from your selected profile, ranked by required mentions."
          : data.matching_job_count === 0
            ? "No active jobs matched this query."
            : "Your selected skills cover all extracted skills in matching roles."
      ),
      data.missing_skills.length > 0
        ? el(
            "div",
            { className: "gap-list" },
            data.missing_skills.map((item) => renderGapCard(item, true))
          )
        : null
    )
  );

  if (data.covered_skills.length > 0) {
    root.append(
      el(
        "div",
        { className: "surface-card" },
        el("h3", {}, "Covered Market Strengths"),
        el(
          "div",
          { className: "gap-list" },
          data.covered_skills.map((item) => renderGapCard(item, false))
        )
      )
    );
  }

  if (data.sample_jobs.length > 0) {
    root.append(
      el(
        "div",
        { className: "surface-card" },
        el("h3", {}, "Top Matching Open Roles"),
        el(
          "div",
          { className: "gap-list" },
          data.sample_jobs.map((job) =>
            el(
              "div",
              { className: "gap-item" },
              el(
                "div",
                { className: "gap-item-head" },
                el(
                  "div",
                  {},
                  el("span", { className: "job-card-company" }, job.company_name),
                  el("div", { className: "job-card-title" }, job.title),
                  el(
                    "div",
                    { className: "job-card-meta" },
                    `${job.location_text || "Location unspecified"} · ${formatDate(job.published_at)}`
                  ),
                  renderFacetTags(job)
                ),
                el(
                  "div",
                  { className: "gap-metrics" },
                  el("span", { className: "badge badge-required" }, `${formatPct(job.match_ratio)} match`),
                  el(
                    "button",
                    {
                      type: "button",
                      className: "secondary-btn",
                      onClick: () => openJobDrawer(job.id),
                    },
                    "Inspect"
                  )
                )
              ),
              el(
                "div",
                { className: "skill-tags" },
                job.matched_skills.map((sk) =>
                  el("span", { className: "badge badge-required" }, `✓ ${sk.name}`)
                ),
                job.missing_skills.map((sk) =>
                  el("span", { className: "badge badge-gap" }, `+ ${sk.name}`)
                )
              )
            )
          )
        )
      )
    );
  }
}

function renderTransitionSkillItem(item, isNetNew) {
  const evidenceNodes = item.sample_evidence.map((ev) =>
    el(
      "div",
      { className: "evidence-quote" },
      el("p", {}, ev.evidence_text || "Matched in posting description."),
      el(
        "div",
        { className: "evidence-source" },
        requirementBadge(ev.requirement),
        el("span", {}, `${ev.company_name} — ${ev.job_title}`),
        el(
          "a",
          {
            href: safeHref(ev.application_url),
            target: "_blank",
            rel: "noopener noreferrer",
          },
          "View posting"
        )
      )
    )
  );

  const deltaSign = item.frequency_delta >= 0 ? "+" : "";
  return el(
    "div",
    { className: "gap-item" },
    el(
      "div",
      { className: "gap-item-head" },
      el(
        "div",
        {},
        el("strong", {}, item.name),
        " ",
        el("span", { className: "skill-row-category" }, CATEGORY_LABELS[item.category] || item.category)
      ),
      el(
        "div",
        { className: "gap-metrics" },
        el(
          "span",
          { className: `badge ${isNetNew ? "badge-gap" : "badge-required"}` },
          `${formatPct(item.source_frequency)} → ${formatPct(item.target_frequency)} (${deltaSign}${formatPct(item.frequency_delta)})`
        ),
        el(
          "span",
          { className: "muted-text" },
          `Target jobs: ${item.target_job_count} (Req ${item.target_required_count})`
        )
      )
    ),
    evidenceNodes.length > 0
      ? el(
          "details",
          { className: "evidence-details", open: isNetNew },
          el("summary", {}, `Target posting evidence (${evidenceNodes.length})`),
          el("div", { className: "evidence-list" }, evidenceNodes)
        )
      : null
  );
}

function renderTransitionsResults() {
  const root = document.getElementById("transitions-results");
  root.replaceChildren();
  const data = state.transitionResult;
  if (!data) return;

  root.append(
    el(
      "div",
      { className: "kpi-grid" },
      el(
        "div",
        { className: "kpi-card" },
        el("span", { className: "metric-label" }, "Skill Overlap"),
        el("div", { className: "kpi-value accent" }, formatPct(data.overlap_score)),
        el("div", { className: "kpi-sub" }, "Cosine demand similarity")
      ),
      el(
        "div",
        { className: "kpi-card" },
        el("span", { className: "metric-label" }, "Source Jobs"),
        el("div", { className: "kpi-value" }, String(data.source_job_count)),
        el("div", { className: "kpi-sub" }, "Current cohort")
      ),
      el(
        "div",
        { className: "kpi-card" },
        el("span", { className: "metric-label" }, "Target Jobs"),
        el("div", { className: "kpi-value" }, String(data.target_job_count)),
        el("div", { className: "kpi-sub" }, "Target cohort")
      ),
      el(
        "div",
        { className: "kpi-card" },
        el("span", { className: "metric-label" }, "Net-New Skills"),
        el("div", { className: "kpi-value" }, String(data.net_new_skills.length)),
        el("div", { className: "kpi-sub" }, `${data.transferable_skills.length} transferable`)
      )
    )
  );

  root.append(
    el(
      "div",
      { className: "surface-card" },
      el("h3", {}, "Net-New Target Skills"),
      el(
        "p",
        { className: "muted-text" },
        data.net_new_skills.length > 0
          ? "Skills present in the target cohort but absent from the source cohort."
          : "No net-new skills found for this transition pair."
      ),
      data.net_new_skills.length > 0
        ? el(
            "div",
            { className: "gap-list" },
            data.net_new_skills.map((item) => renderTransitionSkillItem(item, true))
          )
        : null
    )
  );

  if (data.transferable_skills.length > 0) {
    root.append(
      el(
        "div",
        { className: "surface-card" },
        el("h3", {}, "Transferable Skills"),
        el(
          "div",
          { className: "gap-list" },
          data.transferable_skills.map((item) => renderTransitionSkillItem(item, false))
        )
      )
    );
  }

  if (data.deemphasized_skills.length > 0) {
    root.append(
      el(
        "div",
        { className: "surface-card resolution-summary" },
        el("span", { className: "field-label" }, "De-emphasized from source:"),
        data.deemphasized_skills.map((item) =>
          el("span", { className: "badge badge-mentioned" }, `${item.name} (${formatPct(item.source_frequency)})`)
        )
      )
    );
  }
}

function renderJobsList(jobs) {
  const root = document.getElementById("jobs-list");
  root.replaceChildren();

  const activeFilterWrap = document.getElementById("jobs-active-filters");
  const clearSkillBtn = document.getElementById("jobs-clear-skill-btn");
  if (state.jobsSkill) {
    activeFilterWrap.hidden = false;
    clearSkillBtn.textContent = `${state.jobsSkill} ×`;
  } else {
    activeFilterWrap.hidden = true;
  }

  const pageNum = Math.floor(state.jobsOffset / state.jobsLimit) + 1;
  const startIdx = state.jobsTotal > 0 ? state.jobsOffset + 1 : 0;
  const endIdx = state.jobsOffset + jobs.length;
  document.getElementById("jobs-total-label").textContent =
    state.jobsTotal > 0
      ? `Showing ${startIdx}–${endIdx} of ${state.jobsTotal} matching postings`
      : "No matching postings";
  document.getElementById("jobs-page-label").textContent = `Page ${pageNum}`;
  document.getElementById("jobs-prev-btn").disabled = state.jobsOffset === 0;
  document.getElementById("jobs-next-btn").disabled =
    state.jobsTotal > 0
      ? state.jobsOffset + jobs.length >= state.jobsTotal
      : jobs.length < state.jobsLimit;

  if (jobs.length === 0) {
    root.append(
      el(
        "div",
        { className: "surface-card" },
        el("p", { className: "muted-text" }, "No jobs matched the selected filters.")
      )
    );
    return;
  }

  for (const job of jobs) {
    const visibleSkills = job.skills.slice(0, 6);
    const extraCount = job.skills.length - visibleSkills.length;
    root.append(
      el(
        "article",
        { className: "job-card" },
        el(
          "div",
          { className: "row-between" },
          el("span", { className: "job-card-company" }, job.company_name),
          el("span", { className: "badge badge-mentioned" }, job.status)
        ),
        el("h3", { className: "job-card-title" }, job.title),
        el(
          "p",
          { className: "job-card-meta" },
          `${job.location_text || "Location unspecified"} · ${formatDate(job.published_at)}`
        ),
        renderFacetTags(job),
        el(
          "div",
          { className: "skill-tags" },
          visibleSkills.length > 0
            ? visibleSkills.map((sk) =>
                el(
                  "span",
                  {
                    className: `badge ${
                      sk.requirement === "required"
                        ? "badge-required"
                        : sk.requirement === "preferred"
                          ? "badge-preferred"
                          : "badge-mentioned"
                    }`,
                  },
                  sk.name
                )
              )
            : el("span", { className: "muted-text" }, "No ontology skills extracted yet"),
          extraCount > 0 ? el("span", { className: "badge badge-mentioned" }, `+${extraCount}`) : null
        ),
        el(
          "div",
          { className: "job-card-actions" },
          el(
            "button",
            {
              type: "button",
              className: "secondary-btn",
              onClick: () => openJobDrawer(job.id),
            },
            "Inspect Evidence"
          ),
          el(
            "a",
            {
              className: "ghost-link",
              href: safeHref(job.application_url),
              target: "_blank",
              rel: "noopener noreferrer",
            },
            "Apply"
          )
        )
      )
    );
  }
}

function renderOpsTables() {
  const sourcesBody = document.getElementById("ops-sources-body");
  sourcesBody.replaceChildren();
  if (state.sources.length === 0) {
    sourcesBody.append(
      el("tr", {}, el("td", { colSpan: 6, className: "muted-text" }, "No sources recorded yet."))
    );
  } else {
    for (const src of state.sources) {
      sourcesBody.append(
        el(
          "tr",
          {},
          el("td", {}, el("strong", {}, src.display_name), " ", el("span", { className: "muted-text" }, `(${src.source_key})`)),
          el("td", {}, src.source_type),
          el("td", {}, String(src.active_job_count)),
          el("td", {}, src.is_enabled ? "Yes" : "No"),
          el("td", {}, src.last_run_status || "—"),
          el("td", {}, src.last_run_finished_at ? formatDate(src.last_run_finished_at) : "—")
        )
      );
    }
  }

  const runsBody = document.getElementById("ops-runs-body");
  runsBody.replaceChildren();
  if (state.ingestionRuns.length === 0) {
    runsBody.append(
      el("tr", {}, el("td", { colSpan: 9, className: "muted-text" }, "No ingestion runs match filters."))
    );
  } else {
    for (const run of state.ingestionRuns) {
      runsBody.append(
        el(
          "tr",
          {},
          el("td", {}, formatDate(run.started_at)),
          el("td", {}, `${run.source_display_name} (${run.source_type})`),
          el(
            "td",
            {},
            el(
              "span",
              {
                className: `badge ${
                  run.status === "succeeded"
                    ? "badge-required"
                    : run.status === "failed"
                      ? "badge-gap"
                      : "badge-mentioned"
                }`,
              },
              run.status
            )
          ),
          el("td", {}, String(run.jobs_seen)),
          el("td", {}, String(run.jobs_created)),
          el("td", {}, String(run.jobs_updated)),
          el("td", {}, String(run.jobs_unchanged)),
          el("td", {}, String(run.jobs_closed)),
          el("td", {}, run.error_message || "—")
        )
      );
    }
  }
}

async function openJobDrawer(jobId) {
  const backdrop = document.getElementById("drawer-backdrop");
  const drawer = document.getElementById("job-drawer");
  const body = document.getElementById("drawer-body");
  document.getElementById("drawer-job-company").textContent = "Loading…";
  document.getElementById("drawer-job-title").textContent = "Fetching job details";
  body.replaceChildren(el("p", { className: "muted-text" }, "Loading full description…"));
  backdrop.hidden = false;
  drawer.hidden = false;

  try {
    const detail = await fetchJson(`/v1/jobs/${encodeURIComponent(jobId)}`);
    document.getElementById("drawer-job-company").textContent = detail.company_name;
    document.getElementById("drawer-job-title").textContent = detail.title;

    body.replaceChildren(
      el(
        "div",
        { className: "row-between" },
        el(
          "span",
          { className: "muted-text" },
          `${detail.location_text || "Location unspecified"} · Status: ${detail.status}`
        ),
        el(
          "a",
          {
            className: "primary-btn",
            href: safeHref(detail.application_url),
            target: "_blank",
            rel: "noopener noreferrer",
          },
          "Open Application"
        )
      ),
      renderFacetTags(detail),
      el(
        "div",
        { className: "muted-text" },
        `First seen ${formatDate(detail.first_seen_at)} · Last seen ${formatDate(detail.last_seen_at)}`
      ),
      el("h3", {}, `Extracted Skills (${detail.skills.length})`),
      detail.skills.length > 0
        ? el(
            "div",
            { className: "gap-list" },
            detail.skills.map((sk) =>
              el(
                "div",
                { className: "evidence-quote" },
                el(
                  "div",
                  { className: "evidence-source" },
                  el("strong", {}, sk.name),
                  requirementBadge(sk.requirement)
                ),
                el("p", {}, sk.evidence_text || "Matched in posting.")
              )
            )
          )
        : el("p", { className: "muted-text" }, "No extracted ontology skills recorded for this job."),
      el("h3", {}, "Full Posting Text"),
      el("div", { className: "description-box" }, detail.description_text)
    );
  } catch (err) {
    body.replaceChildren(el("p", { className: "alert-banner" }, err.message));
  }
}

function closeJobDrawer() {
  document.getElementById("drawer-backdrop").hidden = true;
  document.getElementById("job-drawer").hidden = true;
}

async function loadSourcesAndCatalog() {
  const [sources, catalog] = await Promise.all([
    fetchJson("/v1/sources"),
    fetchJson("/v1/skills"),
  ]);
  state.sources = sources;
  state.catalog = catalog;
  renderCatalogPicker();
  renderSummaryStrip();
  renderOpsTables();
}

async function loadIngestionRuns() {
  const params = new URLSearchParams({ limit: "50" });
  const sourceType = document.getElementById("ops-source-type-select").value;
  const statusVal = document.getElementById("ops-status-select").value;
  if (sourceType) params.set("source_type", sourceType);
  if (statusVal) params.set("status", statusVal);
  state.ingestionRuns = await fetchJson(`/v1/ingestion-runs?${params.toString()}`);
  renderOpsTables();
}

async function loadCooccurrence(skillSlug) {
  const params = new URLSearchParams({ limit: "12" });
  if (state.marketQuery.trim().length >= 2) {
    params.set("query", state.marketQuery.trim());
  }
  if (state.marketRoleFamily) {
    params.set("role_family", state.marketRoleFamily);
  }
  if (state.marketSeniority) {
    params.set("seniority", state.marketSeniority);
  }
  if (state.marketWorkMode) {
    params.set("work_mode", state.marketWorkMode);
  }
  state.cooccurrence = await fetchJson(
    `/v1/skills/${encodeURIComponent(skillSlug)}/cooccurrence?${params.toString()}`
  );
  renderCooccurrencePanel();
}

async function loadTrends() {
  const params = new URLSearchParams({ bucket: "week", days: "90", limit: "6" });
  if (state.marketQuery.trim().length >= 2) {
    params.set("query", state.marketQuery.trim());
  }
  if (state.marketRoleFamily) {
    params.set("role_family", state.marketRoleFamily);
  }
  state.trends = await fetchJson(`/v1/skills/trends?${params.toString()}`);
  renderTrends();
}

async function loadCompensation() {
  const params = new URLSearchParams({ currency: "USD", limit: "15" });
  if (state.marketQuery.trim().length >= 2) {
    params.set("query", state.marketQuery.trim());
  }
  if (state.marketRoleFamily) {
    params.set("role_family", state.marketRoleFamily);
  }
  if (state.marketSeniority) {
    params.set("seniority", state.marketSeniority);
  }
  if (state.marketWorkMode) {
    params.set("work_mode", state.marketWorkMode);
  }
  state.compensation = await fetchJson(`/v1/skills/compensation?${params.toString()}`);
  renderCompensation();
}

async function loadMarketStats() {
  const params = new URLSearchParams({ limit: "50" });
  if (state.marketQuery.trim().length >= 2) {
    params.set("query", state.marketQuery.trim());
  }
  if (state.marketCategory) {
    params.set("category", state.marketCategory);
  }
  if (state.marketRoleFamily) {
    params.set("role_family", state.marketRoleFamily);
  }
  if (state.marketSeniority) {
    params.set("seniority", state.marketSeniority);
  }
  if (state.marketWorkMode) {
    params.set("work_mode", state.marketWorkMode);
  }
  const [stats] = await Promise.all([
    fetchJson(`/v1/skills/stats?${params.toString()}`),
    loadTrends(),
    loadCompensation(),
  ]);
  state.marketStats = stats;
  renderMarketStats();
  renderSummaryStrip();
}

async function loadJobs() {
  const params = new URLSearchParams({
    status: state.jobsStatus,
    limit: String(state.jobsLimit),
    offset: String(state.jobsOffset),
  });
  if (state.jobsQuery.trim().length >= 2) {
    params.set("query", state.jobsQuery.trim());
  }
  if (state.jobsLocation.trim().length >= 2) {
    params.set("location", state.jobsLocation.trim());
  }
  if (state.jobsRoleFamily) {
    params.set("role_family", state.jobsRoleFamily);
  }
  if (state.jobsSeniority) {
    params.set("seniority", state.jobsSeniority);
  }
  if (state.jobsWorkMode) {
    params.set("work_mode", state.jobsWorkMode);
  }
  if (state.jobsSkill) {
    params.set("skill", state.jobsSkill);
  }
  const { data: jobs, headers } = await fetchJsonWithMeta(`/v1/jobs?${params.toString()}`);
  const headerTotal = Number(headers.get("X-Total-Count"));
  state.jobsTotal = Number.isFinite(headerTotal) ? headerTotal : jobs.length;
  renderJobsList(jobs);
}

async function runReadinessAnalysis() {
  addSkillTermsFromInput();
  const payload = {
    skills: Array.from(state.selectedSkills.entries()).map(([key, label]) =>
      key.startsWith("raw:") ? label : key
    ),
    query: document.getElementById("readiness-query-input").value.trim() || null,
    role_family: document.getElementById("readiness-role-select").value || null,
    seniority: document.getElementById("readiness-seniority-select").value || null,
    work_mode: document.getElementById("readiness-workmode-select").value || null,
  };
  state.readinessResult = await fetchJson("/v1/readiness", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  renderReadinessResults();
}

async function runResumeTextReadiness() {
  const resumeText = document.getElementById("resume-text-input").value.trim();
  if (resumeText.length < 10) {
    showAlert("Please paste at least 10 characters of resume or bio text.");
    return;
  }
  addSkillTermsFromInput();
  const payload = {
    resume_text: resumeText,
    extra_skills: Array.from(state.selectedSkills.entries()).map(([key, label]) =>
      key.startsWith("raw:") ? label : key
    ),
    query: document.getElementById("readiness-query-input").value.trim() || null,
    role_family: document.getElementById("readiness-role-select").value || null,
    seniority: document.getElementById("readiness-seniority-select").value || null,
    work_mode: document.getElementById("readiness-workmode-select").value || null,
  };
  const data = await fetchJson("/v1/readiness/from-text", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  state.readinessResult = data;
  for (const sk of data.extracted_from_text || []) {
    state.selectedSkills.set(sk.slug, sk.name);
  }
  renderSelectedSkillsTray();
  renderCatalogPicker();
  renderReadinessResults();
}

async function runRoleTransition() {
  const payload = {
    source: {
      query: document.getElementById("trans-source-query").value.trim() || null,
      role_family: document.getElementById("trans-source-role").value || null,
      seniority: document.getElementById("trans-source-seniority").value || null,
      work_mode: document.getElementById("trans-source-workmode").value || null,
    },
    target: {
      query: document.getElementById("trans-target-query").value.trim() || null,
      role_family: document.getElementById("trans-target-role").value || null,
      seniority: document.getElementById("trans-target-seniority").value || null,
      work_mode: document.getElementById("trans-target-workmode").value || null,
    },
  };
  state.transitionResult = await fetchJson("/v1/transitions", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  renderTransitionsResults();
}

function wireEvents() {
  for (const btn of document.querySelectorAll(".tab-btn")) {
    btn.addEventListener("click", () => setActiveTab(btn.dataset.tab));
  }

  document.getElementById("refresh-all-btn").addEventListener("click", async () => {
    showAlert("");
    try {
      await Promise.all([
        loadSourcesAndCatalog(),
        loadIngestionRuns(),
        loadMarketStats(),
        loadJobs(),
      ]);
    } catch (err) {
      showAlert(err.message);
    }
  });

  document.getElementById("market-filter-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    showAlert("");
    state.marketQuery = document.getElementById("market-query-input").value;
    state.marketRoleFamily = document.getElementById("market-role-select").value;
    state.marketSeniority = document.getElementById("market-seniority-select").value;
    state.marketWorkMode = document.getElementById("market-workmode-select").value;
    try {
      await loadMarketStats();
    } catch (err) {
      showAlert(err.message);
    }
  });

  document.getElementById("market-clear-btn").addEventListener("click", async () => {
    document.getElementById("market-query-input").value = "";
    document.getElementById("market-role-select").value = "";
    document.getElementById("market-seniority-select").value = "";
    document.getElementById("market-workmode-select").value = "";
    state.marketQuery = "";
    state.marketCategory = "";
    state.marketRoleFamily = "";
    state.marketSeniority = "";
    state.marketWorkMode = "";
    state.cooccurrence = null;
    renderCooccurrencePanel();
    renderCategoryChips();
    showAlert("");
    try {
      await loadMarketStats();
    } catch (err) {
      showAlert(err.message);
    }
  });

  document.getElementById("cooccurrence-close-btn").addEventListener("click", () => {
    state.cooccurrence = null;
    renderCooccurrencePanel();
  });

  document.getElementById("add-skill-btn").addEventListener("click", addSkillTermsFromInput);
  document.getElementById("skill-entry-input").addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      addSkillTermsFromInput();
    }
  });

  document.getElementById("clear-selected-skills-btn").addEventListener("click", () => {
    state.selectedSkills.clear();
    renderSelectedSkillsTray();
    renderCatalogPicker();
  });

  document.getElementById("catalog-filter-input").addEventListener("input", (event) => {
    state.catalogSearch = event.target.value;
    renderCatalogPicker();
  });

  document.getElementById("readiness-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    showAlert("");
    try {
      await runReadinessAnalysis();
    } catch (err) {
      showAlert(err.message);
    }
  });

  document.getElementById("analyze-resume-btn").addEventListener("click", async () => {
    showAlert("");
    try {
      await runResumeTextReadiness();
    } catch (err) {
      showAlert(err.message);
    }
  });

  document.getElementById("transition-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    showAlert("");
    try {
      await runRoleTransition();
    } catch (err) {
      showAlert(err.message);
    }
  });

  document.getElementById("jobs-filter-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    showAlert("");
    state.jobsStatus = document.getElementById("jobs-status-select").value;
    state.jobsQuery = document.getElementById("jobs-query-input").value;
    state.jobsLocation = document.getElementById("jobs-location-input").value;
    state.jobsRoleFamily = document.getElementById("jobs-role-select").value;
    state.jobsSeniority = document.getElementById("jobs-seniority-select").value;
    state.jobsWorkMode = document.getElementById("jobs-workmode-select").value;
    state.jobsOffset = 0;
    try {
      await loadJobs();
    } catch (err) {
      showAlert(err.message);
    }
  });

  document.getElementById("jobs-clear-btn").addEventListener("click", async () => {
    document.getElementById("jobs-status-select").value = "active";
    document.getElementById("jobs-query-input").value = "";
    document.getElementById("jobs-location-input").value = "";
    document.getElementById("jobs-role-select").value = "";
    document.getElementById("jobs-seniority-select").value = "";
    document.getElementById("jobs-workmode-select").value = "";
    state.jobsStatus = "active";
    state.jobsQuery = "";
    state.jobsLocation = "";
    state.jobsRoleFamily = "";
    state.jobsSeniority = "";
    state.jobsWorkMode = "";
    state.jobsSkill = "";
    state.jobsOffset = 0;
    showAlert("");
    try {
      await loadJobs();
    } catch (err) {
      showAlert(err.message);
    }
  });

  document.getElementById("jobs-clear-skill-btn").addEventListener("click", async () => {
    state.jobsSkill = "";
    state.jobsOffset = 0;
    try {
      await loadJobs();
    } catch (err) {
      showAlert(err.message);
    }
  });

  document.getElementById("jobs-prev-btn").addEventListener("click", async () => {
    state.jobsOffset = Math.max(0, state.jobsOffset - state.jobsLimit);
    try {
      await loadJobs();
    } catch (err) {
      showAlert(err.message);
    }
  });

  document.getElementById("jobs-next-btn").addEventListener("click", async () => {
    state.jobsOffset += state.jobsLimit;
    try {
      await loadJobs();
    } catch (err) {
      showAlert(err.message);
    }
  });

  document.getElementById("ops-runs-filter-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    showAlert("");
    try {
      await loadIngestionRuns();
    } catch (err) {
      showAlert(err.message);
    }
  });

  document.getElementById("drawer-close-btn").addEventListener("click", closeJobDrawer);
  document.getElementById("drawer-backdrop").addEventListener("click", closeJobDrawer);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      closeJobDrawer();
    }
  });
}

async function init() {
  populateSelect("market-role-select", ROLE_FAMILY_LABELS);
  populateSelect("market-seniority-select", SENIORITY_LABELS);
  populateSelect("market-workmode-select", WORK_MODE_LABELS);
  populateSelect("readiness-role-select", ROLE_FAMILY_LABELS);
  populateSelect("readiness-seniority-select", SENIORITY_LABELS);
  populateSelect("readiness-workmode-select", WORK_MODE_LABELS);
  populateSelect("trans-source-role", ROLE_FAMILY_LABELS);
  populateSelect("trans-source-seniority", SENIORITY_LABELS);
  populateSelect("trans-source-workmode", WORK_MODE_LABELS);
  populateSelect("trans-target-role", ROLE_FAMILY_LABELS);
  populateSelect("trans-target-seniority", SENIORITY_LABELS);
  populateSelect("trans-target-workmode", WORK_MODE_LABELS);
  populateSelect("jobs-role-select", ROLE_FAMILY_LABELS);
  populateSelect("jobs-seniority-select", SENIORITY_LABELS);
  populateSelect("jobs-workmode-select", WORK_MODE_LABELS);

  wireEvents();
  renderCategoryChips();
  renderSelectedSkillsTray();
  const initialHash = window.location.hash.replace("#", "");
  if (initialHash) {
    setActiveTab(initialHash);
  }
  try {
    await Promise.all([
      loadSourcesAndCatalog(),
      loadIngestionRuns(),
      loadMarketStats(),
      loadJobs(),
    ]);
  } catch (err) {
    showAlert(err.message);
  }
}

document.addEventListener("DOMContentLoaded", init);
