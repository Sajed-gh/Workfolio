import { state } from "./state.js";
import { $, button, empty, esc, statusBadge, toast } from "./ui.js";
import { api } from "./api.js";
async function activity() {
  await pollTasks();
  if (state.page !== 'activity') return;
  drawActivity();
}
function drawActivity() {
  const selected = state.tasks.find(t => t.id === state.selectedTask) || state.tasks[0];
  $('#content').innerHTML = `<div class="intro">
<div>
<h2>See what your agent is doing.</h2>
<p>Recent tasks and live output for this web session.</p>
</div>${state.tasks.some(t => ['running', 'stopping'].includes(t.status)) ? button('■ Stop active task', 'stop', '', 'danger') : ''}</div>
<section class="panel">${state.tasks.length ? state.tasks.map(t => `<div class="task-row">
<div>
<strong>${esc(t.action[0].toUpperCase() + t.action.slice(1))}</strong> ${statusBadge(t.status)}<div class="subtle">${esc(new Date(t.started_at).toLocaleString())}${t.exit_code !== null ? ' · Exit ' + t.exit_code : ''}</div>
</div>
<div class="actions">${t.download_url ? `<a class="button secondary small" href="${esc(t.download_url)}" download>Download ↓</a>` : ''}${(t.artifacts || []).map(a => `<a class="button secondary small" href="${esc(a.url)}" target="_blank" rel="noopener">${esc(a.label)}</a>`).join('')}${t.report_url ? `<a class="button secondary small" href="${esc(t.report_url)}" target="_blank" rel="noopener">Report</a>` : ''}${button('View output', 'task-output', `data-id="${t.id}"`, 'secondary small')}</div>
</div>`).join('') : empty('Nothing running yet', 'Start a pipeline, analysis, setup check, or browser workflow.')}</section>${selected?.restored_directory ? `<div class="notice">Backup restored to a separate workspace: <code>${esc(selected.restored_directory)}</code>. Your current workspace was not replaced. Select the new directory with WORKFOLIO_DIR when starting Workfolio.</div>` : ''}${selected ? `<section class="panel">
<div class="panel-head">
<h2>${esc(selected.action)} output</h2>${statusBadge(selected.status)}</div>
<pre class="logs" id="task-log">${esc(selected.lines.join('\n') || 'Waiting for output…')}</pre>
</section>` : ''}`;
}
async function startTask(body) {
  const result = await api('/api/task', body);
  toast(result.message);
  $('#detail').close();
  location.hash = 'activity';
  if (state.page === 'activity') await activity();
  await pollTasks();
}
async function pollTasks() {
  const previous = state.tasks[0]?.status;
  const data = await api('/api/tasks');
  state.tasks = data.tasks;
  const active = state.tasks.find(t => ['running', 'stopping'].includes(t.status));
  $('#task-status').textContent = active ? `${active.action} · ${active.status}` : 'Ready';
  $('#task-status').className = 'badge ' + (active ? 'warn' : 'good');
  $('#task-dot').className = active ? 'task-light' : '';
  return previous;
}
export { pollTasks, activity, drawActivity, startTask };
