import { api } from "../api.js";
import { state } from "../state.js";
import { $, empty, esc } from "../ui.js";
async function insights() {
  const data = await api('/api/analytics');
  if (state.page !== 'insights') return;
  $('#content').innerHTML = `<div class="intro">
<div>
<h2>Learn what moves your search forward.</h2>
<p>Outcomes by source, including interviews recorded before later rejections.</p>
</div>
</div>
<div class="stats">
<div class="stat">
<div class="label">Total budget usage</div>
<div class="value">$${data.total_spend_usd.toFixed(2)}</div>
<div class="hint">${data.has_estimates ? 'Includes cost estimates' : 'Reported costs'}</div>
</div>
<div class="stat">
<div class="label">General / unattributed AI spend</div>
<div class="value">$${data.unattributed_spend_usd.toFixed(2)}</div>
<div class="hint">Not assigned to an individual job source</div>
</div>
</div>
<div class="notice">Reported $${data.costs.reported_usd.toFixed(2)} · Estimated $${data.costs.estimated_usd.toFixed(2)} · Reserved $${data.costs.reserved_usd.toFixed(2)} · Uncertain $${data.costs.uncertain_usd.toFixed(2)}. These categories use the same ledger as daily limits.</div><section class="panel">
<div class="panel-head">
<h2>Application outcomes by source</h2>
</div>${data.sources.length ? `<div class="table-wrap">
<table>
<thead>
<tr>
<th>Source</th>
<th>Submitted</th>
<th>Verified</th>
<th>Interviews</th>
<th>Offers</th>
<th>Rejected</th>
<th>Interview rate</th>
<th>Agent cost / verified</th>
</tr>
</thead>
<tbody>${data.sources.map(s => `<tr>
<td>${esc(s.source)}</td>
<td>${s.submitted}</td>
<td>${s.verified}</td>
<td>${s.interviews}</td>
<td>${s.offers}</td>
<td>${s.rejected}</td>
<td>${(s.interview_rate * 100).toFixed(1)}%</td>
<td>${s.cost_per_verified === null ? '—' : '$' + s.cost_per_verified.toFixed(2)}</td>
</tr>`).join('')}</tbody>
</table>
</div>` : empty('Your results will tell the story', 'Track submissions and interview outcomes to see source performance.')}</section>
<div class="notice">Interview rate uses recorded submitted applications as its denominator. Browser-agent costs by source exclude general AI costs. Estimates are planning data, not invoices.</div>`;
}
export { insights };
