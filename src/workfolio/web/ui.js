const $ = (s, root = document) => root.querySelector(s);
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({
  '&': '&amp;',
  '<': '&lt;',
  '>': '&gt;',
  '"': '&quot;',
  "'": '&#39;'
})[c]);
let toastTimer;
function toast(message, error = false) {
  const node = $('#toast');
  node.textContent = message;
  node.className = error ? 'error' : '';
  node.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => node.hidden = true, 6500);
}
const badge = (text, style = '') => `<span class="badge ${style}">${esc(text || 'Not started')}</span>`;
function statusBadge(value) {
  return badge((value || 'not started').replaceAll('_', ' '), ['applied', 'submitted', 'completed', 'offer', 'approved'].includes(value) ? 'good' : ['needs_review', 'screening_review', 'running', 'stopping', 'interview'].includes(value) ? 'warn' : ['failed', 'rejected'].includes(value) ? 'bad' : value === 'dry_run' ? 'purple' : '');
}
const empty = (title, text) => `<div class="empty">
<div class="empty-icon">↗</div>
<h3>${esc(title)}</h3>
<p>${esc(text)}</p>
</div>`;
const button = (label, action, attrs = '', style = 'secondary') => `<button class="button ${style}" data-action="${action}" ${attrs}>${label}</button>`;
function input(label, name, value = '', type = 'text', extra = '') {
  return `<label>${esc(label)}<input name="${esc(name)}" type="${type}" value="${esc(value)}" ${extra}>
</label>`;
}
function select(label, name, options, value) {
  return `<label>${esc(label)}<select name="${name}">${options.map(([v, l]) => `<option value="${esc(v)}" ${String(value) === String(v) ? 'selected' : ''}>${esc(l)}</option>`).join('')}</select>
</label>`;
}
function jobLink(job) {
  return `<button class="job-name" data-action="job" data-url="${esc(job.url)}">${esc(job.title || 'Untitled role')}</button>
<div class="job-meta">${esc(job.site || 'Unknown source')} · ${esc(job.location || 'Location not listed')}</div>`;
}
function applicationTable(rows) {
  return rows.length ? `<div class="table-wrap">
<table>
<thead>
<tr>
<th>Role / source</th>
<th>Outcome</th>
<th>Submission</th>
<th>Follow-up</th>
<th>
</th>
</tr>
</thead>
<tbody>${rows.map(j => `<tr>
<td>${jobLink(j)}</td>
<td>${statusBadge(j.outcome_stage)}</td>
<td>${statusBadge(j.apply_status)}</td>
<td>${j.follow_up_date ? `${esc(j.follow_up_date)} ${j.follow_up_due ? badge('Due', 'warn') : ''}` : '<span class="subtle">—</span>'}</td>
<td>${button('Manage', 'job', `data-url="${esc(j.url)}"`, 'secondary small')}</td>
</tr>`).join('')}</tbody>
</table>
</div>` : empty('Your next chapter starts here', 'Submitted applications, interviews, and follow-ups will appear here.');
}
export { $, esc, toast, badge, statusBadge, empty, button, input, select, jobLink, applicationTable };
