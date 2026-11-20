import { api } from "../api.js";
import { state } from "../state.js";
import { $, applicationTable, empty, esc } from "../ui.js";
async function dashboard() {
  const data = await api('/api/overview');
  if (state.page !== 'dashboard') return;
  const s = data.stats;
  const stages = [['Discovered', s.total], ['Enriched', s.with_description], ['Scored', s.scored], ['Tailored', s.tailored], ['Applied', s.applied]];
  const max = Math.max(s.total, 1);
  $('#content').innerHTML = `<div class="intro overview-hero">
<div>
<h2>Make your next move.</h2>
<p>Find the right role. Prepare with confidence. Keep every application moving.</p>
</div>
<a class="button" href="#pipeline">Find opportunities</a>
</div>
<div class="stats">${[['Jobs discovered', s.total, '⌕', 'Across your configured sources'], ['Scored matches', s.scored, '✧', 'Ranked against your experience'], ['Ready to apply', s.ready_to_apply, '↗', 'Resume approved and prepared'], ['Interviews', data.tracker.by_stage.interview, '◷', 'Conversations in progress'], ['Follow-ups due', data.tracker.follow_ups_due, '◉', 'Today and overdue']].map(([label, n, icon, hint]) => `<div class="stat">
<span class="stat-icon">${icon}</span>
<div class="label">${label}</div>
<div class="value">${n}</div>
<div class="hint">${hint}</div>
</div>`).join('')}</div>
${!s.screening_approved ? `<div class="notice warn">Review your screening answer bank before real submissions. <a href="#controls">Open Answers & limits</a>
</div>` : ''}<div class="notice">Today (UTC): ${data.usage.attempts} application attempts · $${data.usage.spend_usd.toFixed(2)} recorded / reserved spend${data.usage.has_estimates ? ' (includes estimates)' : ''}. <a href="#controls">Manage limits</a>
</div>${s.duplicate_blocked ? `<div class="notice">${s.duplicate_blocked} listing(s) are held by duplicate-application checks. Matching attempts can be inspected in Job explorer.</div>` : ''}${s.needs_review ? `<div class="notice warn">${s.needs_review} application attempt(s) need a confirmation review. Check their evidence before retrying. <a href="#applications">Review applications</a>
</div>` : ''}
<div class="grid">
<section class="panel">
<div class="panel-head">
<div>
<h2>Your search pipeline</h2>
<span class="subtle">From opportunity to application</span>
</div>
<a href="#pipeline" class="subtle">Manage</a>
</div>
<div class="panel-body">
<div class="funnel">${stages.map(([label, n]) => `<div class="funnel-col">
<div class="funnel-number">${n}</div>
<div class="funnel-bar" style="height:${Math.max(4, n / max * 100)}px">
</div>
<div class="funnel-label">${label}</div>
</div>`).join('')}</div>
</div>
</section>
<section class="panel">
<div class="panel-head">
<div>
<h2>Where opportunities come from</h2>
<span class="subtle">Jobs by source</span>
</div>
</div>
<div class="panel-body">${data.sites.length ? data.sites.slice(0, 5).map(site => `<div class="source-row">
<div class="source-top">
<span>${esc(site.site || 'Unknown')}</span>
<strong>${site.count}</strong>
</div>
<div class="track">
<div class="fill" style="width:${site.count / Math.max(data.sites[0].count, 1) * 100}%">
</div>
</div>
</div>`).join('') : empty('No sources yet', 'Run discovery to find your first opportunities.')}</div>
</section>
</div>
<section class="panel">
<div class="panel-head">
<div>
<h2>Application activity</h2>
<span class="subtle">Keep every opportunity moving</span>
</div>
<a href="#applications" class="subtle">View all</a>
</div>
<div class="outcomes">${Object.entries(data.tracker.by_stage).map(([stage, n]) => `<div class="outcome-item">
<strong>${n}</strong>${esc(stage)}</div>`).join('')}</div>${applicationTable(data.recent)}</section>
<div class="notice">A stronger application starts with your story. <a href="#analysis">Analyze your resume and profile</a>
</div>`;
}
export { dashboard };
