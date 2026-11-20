import { api } from "../api.js";
import { state } from "../state.js";
import { $, button, empty, esc, jobLink } from "../ui.js";
async function dataPage() {
  const data = await api('/api/data');
  if (state.page !== 'data') return;
  $('#content').innerHTML = `<div class="intro">
<div>
<h2>Keep your search portable and recoverable.</h2>
<p>Export records, save a backup, or inspect interrupted work.</p>
</div>
</div>
<div class="grid">
<section class="panel">
<div class="panel-head">
<h2>Export application history</h2>
</div>
<div class="panel-body">
<p class="subtle">Includes outcomes, notes, follow-ups, and submission status. CSV exports protect spreadsheet cells from formula execution.</p>
<div class="actions">${button('Export CSV', 'export', 'data-format="csv"', '')}${button('Export JSON', 'export', 'data-format="json"', 'secondary')}</div>
</div>
</section>
<section class="panel">
<div class="panel-head">
<h2>Back up your workspace</h2>
</div>
<div class="panel-body">
<p class="subtle">Includes a consistent database snapshot, profile, documents, reports, and evidence. Worker/browser sessions are excluded.</p>
<label class="check">
<input type="checkbox" id="include-backup-secrets">Include API keys and saved passwords in this unencrypted backup</label>${button('Create backup ZIP', 'backup', '', '')}</div>
</section>
</div>
<section class="panel">
<div class="panel-head">
<div>
<h2>Interrupted applications</h2>
<p class="subtle">Dead local workers and legacy stale attempts. Active processes are never taken over.</p>
</div>${button('Hold interrupted work for review', 'recover', data.recoverable.length ? '' : 'disabled', 'secondary')}</div>${data.recoverable.length ? `<div class="table-wrap">
<table>
<thead>
<tr>
<th>Job</th>
<th>Last activity</th>
<th>Next step</th>
</tr>
</thead>
<tbody>${data.recoverable.map(j => `<tr>
<td>${jobLink(j)}</td>
<td>${esc(j.heartbeat_at || j.last_attempted_at || 'Unknown')}</td>
<td>Review submission evidence</td>
</tr>`).join('')}</tbody>
</table>
</div>` : empty('No recoverable dead workers', 'Recovery never automatically resubmits an uncertain application.')}</section>
<section class="panel">
<div class="panel-head">
<h2>Saved exports & backups</h2>
</div>${data.files.length ? `<div class="table-wrap">
<table>
<thead>
<tr>
<th>File</th>
<th>Size</th>
<th>Actions</th>
</tr>
</thead>
<tbody>${data.files.map(f => `<tr>
<td>${esc(f.name)}</td>
<td>${(f.size / 1024).toFixed(1)} KB</td>
<td>
<div class="actions">
<a class="button secondary small" href="${esc(f.url)}" download>Download ↓</a>${f.backup ? button('Restore into a separate workspace', 'restore-backup', `data-url="${esc(f.url)}"`, 'secondary small') : ''}</div>
</td>
</tr>`).join('')}</tbody>
</table>
</div>` : empty('No saved files yet', 'Create an export or backup to download it here.')}</section>
<section class="panel">
<div class="panel-head">
<h2>Restore an existing backup</h2>
</div>
<div class="panel-body">
<p class="subtle">Restore creates a separate directory and leaves your current workspace intact. Resume approvals are cleared and interrupted applications are held for review. Uploads up to 8 MB are supported here; use the CLI for larger archives.</p>
<form id="restore-upload-form">
<label>Workfolio backup ZIP<input type="file" name="archive" accept=".zip,application/zip" required>
</label>
<button class="button secondary">Validate & restore backup</button>
</form>
</div>
</section>`;
}
export { dataPage };
