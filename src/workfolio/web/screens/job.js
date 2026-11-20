import { state } from "../state.js";
import { api } from "../api.js";
import { $, badge, button, esc, input, select, statusBadge } from "../ui.js";
async function showJob(url) {
  state.currentJob = await api('/api/job?url=' + encodeURIComponent(url));
  state.review = null;
  drawJob();
  if (!$('#detail').open) $('#detail').showModal();
}
function drawJob() {
  const j = state.currentJob;
  if (!j) return;
  $('#detail-content').innerHTML = `<div class="detail-top">
<div>
<div class="eyebrow">OPPORTUNITY DETAILS</div>
<h2>${esc(j.title || 'Untitled role')}</h2>
<p class="subtle">${esc(j.site || 'Unknown')} · ${esc(j.location || 'Location not listed')}</p>
<div class="pill-row">${j.fit_score ? badge('Fit ' + j.fit_score + '/10', 'good') : ''}${statusBadge(j.apply_status)}${j.tailored_resume_path ? badge(j.resume_approved ? 'Resume approved' : 'Resume review needed', j.resume_approved ? 'good' : 'warn') : ''}</div>
</div>${button('✕ Close', 'close-detail', '', 'secondary small')}</div>
<div class="notice"><strong>Next: ${esc(j.next_action.label)}</strong><br>${esc(j.next_action.reason)}</div>
<div class="actions">${/^https?:\/\//.test(j.url) ? `<a href="${esc(j.url)}" target="_blank" rel="noopener noreferrer" class="button secondary small">Open job</a>` : ''}${j.artifacts.map(a => `<a class="button secondary small" target="_blank" rel="noopener" href="${esc(a.url)}">${esc(a.label)}</a>`).join('')}${j.tailored_resume_path ? button('Compare & review resume', 'review', '', '') : ''}</div>${j.eligibility?.status !== 'eligible' ? `<section class="duplicate-panel">
<h3>Eligibility: ${esc(j.eligibility.status.replaceAll('_', ' '))}</h3>
<ul>${j.eligibility.reasons.map(reason => `<li>${esc(reason)}</li>`).join('')}</ul>${j.eligibility.status === 'needs_review' ? `<form id="eligibility-form">${input('Evidence confirming eligibility', 'reason', '', 'text', 'required placeholder="What did you verify with the employer?"')}<button class="button secondary">Record eligibility review</button>
</form>` : '<p class="subtle">This job conflicts with a hard rule. Correct your rules or job information before preparing or applying.</p>'}</section>` : ''}${j.duplicates?.length ? `<section class="duplicate-panel">
<h3>Duplicate application checks</h3>
<p class="subtle">Matching submitted, active, or uncertain attempts block another automatic submission. Different known posting identifiers remain separate unless a posting URL or identifier is shared.</p>${j.duplicates.map(m => `<div class="duplicate-match">
<div>${statusBadge(m.status)} ${badge(m.confidence, 'purple')} ${badge(m.dismissed ? 'Marked separate' : m.blocking ? 'Blocks application' : 'Flagged', m.blocking ? 'bad' : '')}<p>
<button class="job-name" data-action="job" data-url="${esc(m.url)}">${esc(m.title || m.url)}</button>
</p>
<p class="subtle">${esc(m.company || 'Employer not recorded')} · ${esc(m.location || 'Location not recorded')}<br>${esc(m.reason)}${m.dismissed ? `<br>Separate-opening reason: ${esc(m.decision_reason)}` : ''}</p>
</div>${m.dismissed ? button('Restore check', 'restore-duplicate', `data-other="${esc(m.url)}"`, 'secondary small') : ''}</div>`).join('')}${j.duplicates.some(m => m.confidence === 'likely' && !m.dismissed) ? `<details>
<summary>These are actually different openings</summary>
<form id="duplicate-form">${select('Matching listing', 'other_url', j.duplicates.filter(m => m.confidence === 'likely' && !m.dismissed).map(m => [m.url, m.title + ' — ' + m.url]), '')}${input('Why are these separate openings?', 'reason', '', 'text', 'required placeholder="e.g. distinct teams or confirmed requisition IDs"')}<button class="button secondary">Record separate openings</button>
</form>
</details>` : ''}</section>` : ''}<div id="job-review">${state.review ? `<div class="report-actions">
<p class="subtle">Check the text changes and PDF, then approve this exact version.</p>${button('Approve reviewed resume', 'approve', '', '')}</div>
<iframe title="Resume comparison" class="report-frame" src="${esc(state.review.report_url)}">
</iframe>` : ''}</div>
<details>
<summary>Review or correct extracted job facts</summary>
<form id="job-metadata-form">
<p class="subtle">Use facts from the actual posting. Saving changes clears this job's resume approval before submission.</p>
<div class="form-grid">${[['title', 'Title'], ['company', 'Employer'], ['requisition_id', 'Employer requisition ID'], ['location', 'Location'], ['country', 'Work country'], ['employment_type', 'Employment type']].map(([key, label]) => input(label, key, j[key] || '')).join('')}${select('Work arrangement', 'remote_type', [['', 'Unknown'], ['remote', 'Fully remote'], ['hybrid', 'Hybrid'], ['onsite', 'On-site']], j.remote_type || '')}${input('Salary currency', 'salary_currency', j.salary_currency || '')}${input('Salary minimum', 'salary_min', j.salary_min ?? '', 'number', 'min="0"')}${input('Salary maximum', 'salary_max', j.salary_max ?? '', 'number', 'min="0"')}${select('Salary interval', 'salary_interval', [['', 'Unknown'], ['YEAR', 'Annual'], ['HOUR', 'Hourly'], ['MONTH', 'Monthly']], String(j.salary_interval || '').toUpperCase())}</div>
<button class="button secondary">Save verified job facts</button>
</form>
</details>
<div class="section-label">Fit reasoning</div>
<p class="subtle">${esc(j.score_reasoning || 'Not scored yet.')}</p>
<details>
<summary>Full job description</summary>
<div class="description">${esc(j.full_description || j.description || 'Description not available. Run enrichment.')}</div>
</details>
<div class="split">
<section>
<h3>Outcome & follow-up</h3>
<form id="tracker-form">${select('Outcome stage', 'stage', [['', 'Leave unchanged'], ...['submitted', 'interview', 'offer', 'rejected', 'withdrawn'].map(s => [s, s])], '')}${input('Follow-up date', 'follow_up', j.follow_up_date || '', 'date')}<label class="check">
<input type="checkbox" name="clear_follow_up">Complete / clear follow-up</label>
<label>Append a note<textarea name="note" rows="3" placeholder="Recruiter notes, interview details, next steps…">
</textarea>
</label>
<button class="button">Save progress</button>
</form>
</section>
<section>
<h3>Application actions</h3>
<p class="subtle">Preview the application, or inspect evidence before changing a submission record.</p>
<div class="actions">${button('Preview application', 'preview-job', '', 'secondary')}${button('Generate agent prompt', 'prompt-job', '', 'secondary')}${button('Mark manually submitted', 'mark-applied', '', 'secondary')}${j.apply_status === 'needs_review' ? button('Checked: not submitted — retry', 'retry-job', '', 'secondary') : ''}${!j.applied_at && j.apply_status !== 'in_progress' ? button('Mark checked failure', 'mark-failed', '', 'secondary') : ''}</div>
<div class="section-label">History</div>
<div class="timeline">${j.applied_at ? `<div class="timeline-item">
<small>${esc(j.applied_at)}</small>Submission recorded</div>` : ''}${j.history.map(event => `<div class="timeline-item">
<small>${esc(new Date(event.created_at).toLocaleString())} · ${esc(event.kind)}</small>
<p>${esc(event.content)}</p>
</div>`).join('') || '<p class="subtle">No tracker notes yet.</p>'}</div>
</section>
</div>`;
}
export { showJob, drawJob };
