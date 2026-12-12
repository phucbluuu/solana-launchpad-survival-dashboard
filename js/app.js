// Solana Launchpad Survival Dashboard — renders data/survival.json
// Static only: all filtering is client-side over the cached snapshot.

const COLORS = ["#8dc63f", "#4da3ff", "#ffb84d", "#e05d8a", "#3fb68b", "#b48ce0", "#e0d35d"];
let DATA = null;

const fmtPct = (r) => (r === null || r === undefined) ? "—" : (r * 100).toFixed(1) + "%";
const fmtUsd = (v) => {
  if (v === null || v === undefined) return "—";
  if (v >= 1e6) return "$" + (v / 1e6).toFixed(2) + "M";
  if (v >= 1e3) return "$" + (v / 1e3).toFixed(1) + "k";
  return "$" + v.toFixed(0);
};
const fmtInt = (v) => (v === null || v === undefined) ? "—" : v.toLocaleString("en-US");
const rateClass = (r) => (r === null || r === undefined) ? "dim" : (r >= 0.25 ? "good" : (r <= 0.08 ? "bad" : ""));

function wilson(alive, n) {
  if (!n) return null;
  const z = 1.96, p = alive / n, den = 1 + z * z / n;
  const c = (p + z * z / (2 * n)) / den;
  const m = z * Math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den;
  return [Math.round(100 * (c - m)), Math.round(100 * (c + m))];
}
const median = (xs) => {
  if (!xs.length) return null;
  const s = [...xs].sort((a, b) => a - b), mid = Math.floor(s.length / 2);
  return s.length % 2 ? s[mid] : (s[mid - 1] + s[mid]) / 2;
};

function renderKpis() {
  const pools = DATA.pools;
  // Headline = age gradient inside the 7-day cohort (still indexed only).
  const c7 = pools.filter(p => p.cohort === "7d" && p.alive_7d !== null && p.alive_7d !== undefined);
  const tier = (lo, hi) => {
    const sub = c7.filter(p => p.age_days >= lo && p.age_days < hi);
    return { n: sub.length, alive: sub.filter(p => p.alive_7d).length };
  };
  const young = tier(7, 9), old = tier(15, Infinity);
  const withCohort = DATA.launchpads.filter(lp => {
    const s = DATA.summary[lp.id] || {};
    return ((s.survival_7d || {}).cohort_size || 0) + ((s.survival_30d || {}).cohort_size || 0) > 0;
  }).length;
  const kpis = [
    { big: fmtInt(pools.length), lbl: "pools in this snapshot (still indexed)" },
    { big: fmtInt(withCohort), lbl: "Solana launchpads with a cohort in this snapshot (Boop.fun: 0 pools in either cohort window)" },
    { big: fmtPct(young.n ? young.alive / young.n : null), lbl: `still trading at day 7, pools aged 7 to under 9 days (${young.alive} of ${young.n}, still indexed)` },
    { big: fmtPct(old.n ? old.alive / old.n : null), lbl: `still trading at day 7, pools aged 15 days or more (${old.alive} of ${old.n}, still indexed) — the index has almost forgotten the dead ones` },
  ];
  document.getElementById("kpis").innerHTML =
    kpis.map(k => `<div class="kpi"><div class="big">${k.big}</div><div class="lbl">${k.lbl}</div></div>`).join("");
}

function renderRanking() {
  const threshold = parseFloat(document.getElementById("liq-threshold").value);
  const tbody = document.querySelector("#ranking tbody");
  const rows = DATA.launchpads.map((lp, i) => {
    const s = DATA.summary[lp.id] || {};
    const sub = DATA.pools.filter(p => p.launchpad === lp.id);
    const aliveNow = sub.filter(p => p.reserve_usd_now >= threshold && p.reserve_usd_now > 0).length;
    const s7 = s.survival_7d || {}, s30 = s.survival_30d || {};
    const ages7 = sub.filter(p => p.cohort === "7d").map(p => p.age_days);
    return { name: lp.name, sampled: s.pools_sampled || 0, s7, s30, aliveNow,
             medianAge7: median(ages7),
             median: s.median_reserve_survivors_30d_usd, sort: (s7.rate ?? -1) };
  }).sort((a, b) => b.sort - a.sort);
  const rateCell = (s) => {
    if (!s.cohort_size || s.cohort_size < 10) return '<span class="dim">n too small</span>';
    const w = wilson(s.alive || 0, s.cohort_size);
    return `${fmtPct(s.rate)} <span class="dim">(${w[0]}–${w[1]}%)</span>`;
  };
  tbody.innerHTML = rows.map(r => `
    <tr>
      <td>${r.name}</td>
      <td>${fmtInt(r.sampled)}</td>
      <td>${fmtInt(r.s7.cohort_size || 0)}</td>
      <td>${fmtInt(r.s7.alive || 0)}</td>
      <td class="rate ${rateClass(r.s7.rate)}">${rateCell(r.s7)}</td>
      <td>${r.medianAge7 === null ? "—" : r.medianAge7.toFixed(1) + "d"}</td>
      <td>${fmtInt(r.s30.cohort_size || 0)}</td>
      <td>${fmtInt(r.s30.alive || 0)}</td>
      <td class="rate ${rateClass(r.s30.rate)}">${rateCell(r.s30)}</td>
      <td>${fmtInt(r.aliveNow)} / ${fmtInt(r.sampled)}</td>
      <td>${(r.s30.cohort_size || 0) < 10 ? '<span class="dim">n too small</span>' : fmtUsd(r.median)}</td>
    </tr>`).join("");
}

function renderChart() {
  const W = 1060, H = 340, PL = 46, PR = 32, PT = 14, PB = 30;
  const iw = W - PL - PR, ih = H - PT - PB;
  const x = (t) => PL + (t / 30) * iw;
  const y = (v) => PT + (1 - v) * ih;
  let parts = [];
  // gridlines at 0/25/50/75/100%
  for (const g of [0, 0.25, 0.5, 0.75, 1]) {
    parts.push(`<line x1="${PL}" y1="${y(g)}" x2="${W - PR}" y2="${y(g)}" stroke="#232a3a" stroke-width="1"/>`);
    parts.push(`<text x="${PL - 6}" y="${y(g) + 4}" fill="#9aa4b8" font-size="11" text-anchor="end">${g * 100}%</text>`);
  }
  for (const t of [0, 5, 10, 15, 20, 25, 30]) {
    parts.push(`<text x="${x(t)}" y="${H - 8}" fill="#9aa4b8" font-size="11" text-anchor="middle">day ${t}</text>`);
  }
  const legend = [];
  DATA.launchpads.forEach((lp, i) => {
    const s = DATA.summary[lp.id];
    if (!s || !s.curve_30d || s.curve_30d.every(v => v === null)) return;
    const pts = s.curve_30d.map((v, t) => v === null ? null : `${x(t).toFixed(1)},${y(v).toFixed(1)}`)
      .filter(Boolean).join(" ");
    if (!pts) return;
    const color = COLORS[i % COLORS.length];
    const small = s.curve_cohort_size < 30;
    parts.push(`<polyline points="${pts}" fill="none" stroke="${color}" stroke-width="2.2"${small ? ' stroke-dasharray="6 5" opacity="0.75"' : ""}/>`);
    legend.push(`<span><span class="sw" style="background:${color}"></span>${lp.name} (n=${s.curve_cohort_size}${small ? ", dashed: n &lt; 30" : ""})</span>`);
  });
  document.getElementById("chart").innerHTML =
    `<svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="Survival curves">${parts.join("")}</svg>`;
  document.getElementById("chart-legend").innerHTML = legend.join("");
}

function poolStatus(p) {
  if (p.last_active_day === null || p.last_active_day === undefined) return "unknown";
  // alive if it traded within the last 2 days of its observable life window
  return (p.age_days - p.last_active_day) <= 2 ? "alive" : "dead";
}

function renderPools() {
  const lp = document.getElementById("lp-filter").value;
  const st = document.getElementById("status-filter").value;
  const rows = DATA.pools.filter(p =>
    (!lp || p.launchpad === lp) && (!st || poolStatus(p) === st));
  const yn = (v) => v === null || v === undefined ? '<span class="dim">n/a</span>' : (v ? '<span class="good">yes</span>' : '<span class="bad">no</span>');
  document.querySelector("#pools tbody").innerHTML = rows.slice(0, 300).map(p => `
    <tr>
      <td>${p.token_name || ""}</td>
      <td>${p.launchpad_name}</td>
      <td>${(p.created_at || "").replace("T", " ").replace("Z", "")}</td>
      <td>${p.age_days}</td>
      <td>${fmtUsd(p.reserve_usd_now)}</td>
      <td>${fmtUsd(p.volume_24h_usd)}</td>
      <td>${p.last_active_day === null || p.last_active_day === undefined ? "—" : "day " + p.last_active_day}</td>
      <td>${yn(p.alive_7d)}</td>
      <td>${yn(p.alive_30d)}</td>
      <td><span class="tag ${poolStatus(p)}">${poolStatus(p)}</span></td>
    </tr>`).join("");
  document.getElementById("pool-count").textContent =
    `Showing ${Math.min(rows.length, 300)} of ${rows.length} pools matching the filters.`;
}

async function main() {
  const res = await fetch("data/survival.json");
  DATA = await res.json();
  document.getElementById("meta-line").textContent =
    `Snapshot generated ${DATA.generated_at} UTC · Source: ${DATA.source} · Network: Solana`;
  const sel = document.getElementById("lp-filter");
  DATA.launchpads.forEach(lp => {
    const o = document.createElement("option");
    o.value = lp.id; o.textContent = lp.name; sel.appendChild(o);
  });
  renderKpis(); renderRanking(); renderChart(); renderPools();
  document.getElementById("liq-threshold").addEventListener("change", renderRanking);
  sel.addEventListener("change", renderPools);
  document.getElementById("status-filter").addEventListener("change", renderPools);
}

main().catch(e => {
  document.getElementById("meta-line").textContent =
    "Could not load data/survival.json — run scripts/fetch_and_build.py first. (" + e.message + ")";
});
