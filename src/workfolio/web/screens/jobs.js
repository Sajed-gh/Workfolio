import { api } from "../api.js";
import { state } from "../state.js";
import { $, badge, button, empty, esc, input, jobLink, select, statusBadge } from "../ui.js";
async function jobs() {
  const data = await api(`/api/jobs?q=${encodeURIComponent(state.jobsQ)}&score=${state.jobsScore}&page=${state.jobsPage}`);
  if (state.page !== 'jobs') return;
  $('#content').innerHTML = `<div class="intro">
<div>
<h2>Find the opportunities worth your time.</h2>
<p>${data.total} matching jobs · Review the fit, materials, and next step.</p>
</div>
<a class="button" href="#pipeline">Discover jobs</a>
</div>
<form id="job-search" class="toolbar">
<label class="grow">Search roles, sources, or locations<input name="q" value="${esc(state.jobsQ)}" placeholder="e.g. Backend Engineer, remote…">
</label>${select('Minimum fit score', 'score', Array.from({
    length: 11
  }, (_, i) => [i, i ? `${i}+ score` : 'All jobs']), state.jobsScore)}<button class="button">Search</button>
</form>
<details class="panel import-panel">
<summary>Import a specific job URL</summary>
<form id="import-form" class="panel-body">${input('Public job posting URL', 'url', '', 'url', 'required placeholder="https://company.example/jobs/role"')}<div class="form-grid">${input('Title (optional)', 'title')}${input('Employer (optional)', 'company')}</div>
<label class="check">
<input type="checkbox" name="prepare">Also score and prepare materials for this job</label>
<button class="button">Import opportunity</button>
</form>
</details>
<section class="panel">${data.jobs.length ? `<div class="table-wrap">
<table>
<thead>
<tr>
<th>Role / source</th>
<th>Fit</th>
<th>Materials</th>
<th>Submission</th>
<th>
</th>
</tr>
</thead>
<tbody>${data.jobs.map(j => `<tr>
<td>${jobLink(j)}</td>
<td>${j.fit_score ? `<span class="score ${j.fit_score < 7 ? 'mid' : ''}">${j.fit_score}</span>` : '<span class="subtle">Unscored</span>'}</td>
<td>${j.tailored_resume_path ? badge(j.resume_approved ? 'Approved' : 'Review needed', j.resume_approved ? 'good' : 'warn') : badge('Not prepared')}${j.eligibility?.status !== 'eligible' ? `<div class="job-meta">${badge(j.eligibility?.status === 'excluded' ? 'Eligibility excluded' : 'Eligibility review', 'warn')}</div>` : ''}${j.duplicate_count ? `<div class="job-meta">${badge(j.duplicate_blocked ? 'Duplicate blocked' : j.duplicate_count + ' matching listing(s)', j.duplicate_blocked ? 'bad' : 'warn')}</div>` : ''}</td>
<td>${statusBadge(j.apply_status)}</td>
<td>${button(esc(j.next_action.label), 'next-step', `data-url="${esc(j.url)}" data-page="${esc(j.next_action.page)}"`, 'secondary small')}</td>
</tr>`).join('')}</tbody>
</table>
</div>` : empty('No jobs match yet', 'Try a broader search or run the discovery pipeline.')}<div class="pagination">
<span class="subtle">Page ${data.page} · ${data.total} jobs</span>
<div class="actions">${button('← Previous', 'jobs-prev', data.page === 1 ? 'disabled' : '', 'secondary small')}${button('Next', 'jobs-next', data.page * 40 >= data.total ? 'disabled' : '', 'secondary small')}</div>
</div>
</section>`;
}
export { jobs };
