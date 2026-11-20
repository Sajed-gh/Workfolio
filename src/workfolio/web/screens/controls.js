import { api } from "../api.js";
import { state } from "../state.js";
import { $, button, esc, input, statusBadge } from "../ui.js";
async function controls() {
  const data = await api('/api/controls');
  if (state.page !== 'controls') return;
  state.controls = data;
  const bank = data.screening,
    p = data.policy,
    r = p.eligibility;
  const answerForm = (question, answer, source, jobUrl = '') => `<form data-form="answer" class="answer-row">
<input type="hidden" name="job_url" value="${esc(jobUrl)}">
<input type="hidden" name="question" value="${esc(question)}">
<label>${esc(question)} <span class="subtle">${esc(source)}</span>
<textarea name="answer" rows="2" required>${esc(answer)}</textarea>
</label>
<button class="button secondary small">Save answer</button>
</form>`;
  $('#content').innerHTML = `<div class="intro">
<div>
<h2>Set the boundaries. Review the facts.</h2>
<p>Control what your agent can answer, which jobs qualify, and how much work it starts.</p>
</div>${statusBadge(bank.approved ? 'approved' : 'needs_review')}</div>
 <section class="panel">
<div class="panel-head">
<div>
<h2>Screening answer bank</h2>
<p class="subtle">Real submissions require this version to be approved. Edits or relevant profile changes require another review.</p>
</div>${button('Approve reviewed answers', 'approve-answers', bank.missing.length || bank.pending.length ? 'disabled' : '', '')}</div>
<div class="panel-body">${bank.missing.length ? `<div class="notice warn">${bank.missing.length} required answer(s) still need information. Review each answer below.</div>` : ''}<div class="form-grid">${bank.answers.map(a => answerForm(a.question, a.answer, a.source + (a.required ? ' · required' : ''))).join('')}</div>${bank.job_answers.length ? `<h3>Reviewed job-specific answers</h3>
<div class="form-grid">${bank.job_answers.map(a => answerForm(a.question, a.answer, a.job_url, a.job_url)).join('')}</div>` : ''}${bank.pending.length ? `<h3>Questions encountered on application forms</h3>${bank.pending.map(a => answerForm(a.question, '', 'unanswered · ' + a.job_url, a.job_url)).join('')}` : ''}<details>
<summary>Add another factual answer</summary>
<p class="subtle">This answer will be shared across jobs. Use the encountered-question forms for employer-specific answers.</p>
<form data-form="answer">${input('Exact question', 'question', '', 'text', 'required')}<label>Your answer<textarea name="answer" required>
</textarea>
</label>
<button class="button secondary">Save answer</button>
</form>
</details>
</div>
</section>
 <section class="panel">
<div class="panel-head">
<h2>Daily limits & eligibility rules</h2>
<span class="subtle">Day boundary: UTC</span>
</div>
<div class="panel-body">
<div class="notice">Today: ${data.usage.attempts} application attempts · $${data.usage.spend_usd.toFixed(2)} budget usage. Reported: $${data.usage.reported_usd.toFixed(2)} · Estimated: $${data.usage.estimated_usd.toFixed(2)} · Reserved: $${data.usage.reserved_usd.toFixed(2)} · Uncertain: $${data.usage.uncertain_usd.toFixed(2)}. Reservations pause new work conservatively; a provider's final charge can exceed its estimate. This is not a provider billing cap.</div>
<form id="policy-form">
<div class="form-grid">${input('Daily application-attempt limit (0 = unlimited)', 'daily_application_limit', p.daily_application_limit, 'number', 'min="0" step="1"')}${input('Daily spending stop threshold, USD (0 = disabled)', 'daily_spend_limit_usd', p.daily_spend_limit_usd, 'number', 'min="0" step="0.01"')}${input('Reserve per browser attempt / preview, USD', 'application_reserve_usd', p.application_reserve_usd, 'number', 'min="0" step="0.01"')}${input('Reserve per AI request, USD', 'llm_reserve_usd', p.llm_reserve_usd, 'number', 'min="0" step="0.001"')}${input('Optional input price per million tokens, USD', 'input_per_million_usd', p.input_per_million_usd, 'number', 'min="0" step="0.001"')}${input('Optional output price per million tokens, USD', 'output_per_million_usd', p.output_per_million_usd, 'number', 'min="0" step="0.001"')}</div>
<p class="subtle">Without configured token prices, AI requests retain a per-request cost estimate. Failed or interrupted attempts still count toward the daily attempt limit. Previews use the spend budget but not the application-attempt quota.</p>
<div class="section-label">Hard eligibility filters</div>
<div class="form-grid">${[['allowed_locations', 'Allowed locations'], ['blocked_locations', 'Blocked locations'], ['authorized_countries', 'Authorized work countries'], ['employment_types', 'Allowed employment types']].map(([key, label]) => `<label>${label} (one per line; empty = no restriction)<textarea name="eligibility.${key}" rows="3">${esc(r[key].join('\n'))}</textarea>
</label>`).join('')}${input('Minimum annual salary', 'eligibility.minimum_salary', r.minimum_salary, 'number', 'min="0"')}${input('Salary currency', 'eligibility.salary_currency', r.salary_currency)}</div>
<label class="check">
<input type="checkbox" name="eligibility.remote_only" ${r.remote_only ? 'checked' : ''}>Fully remote roles only</label>
<p class="subtle">Missing required job facts pause preparation for review. Salary comparisons require the same currency and annual interval. Remote work does not imply work authorization in every country.</p>
<button class="button">Save limits & filters</button>
</form>
</div>
</section>`;
}
export { controls };
