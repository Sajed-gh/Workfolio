import { pollTasks } from "../tasks.js";
import { state } from "../state.js";
import { api } from "../api.js";
import { $, badge, empty, esc, input } from "../ui.js";
async function analysis() {
  await pollTasks();
  if (state.page !== 'analysis') return;
  const {
    reports
  } = await api('/api/reports');
  $('#content').innerHTML = `<div class="intro">
<div>
<h2>Tell your story with more confidence.</h2>
<p>Find gaps, reconcile details, and make your real experience clearer.</p>
</div>${badge('Original documents stay unchanged', 'good')}</div>
<div class="grid">
<section class="panel">
<div class="panel-head">
<h2>Resume & profile assessment</h2>
</div>
<div class="panel-body">
<form id="analysis-form">${input('Target role (optional)', 'target_role', '', 'text', 'placeholder="e.g. Backend Engineer"')}<label class="check">
<input type="checkbox" name="ai">Include AI suggestions using my configured provider</label>
<p class="subtle">Local checks need no API key. Optional AI review sends redacted resume text and relevant profile context to your provider.</p>
<button class="button">Analyze my documents ✧</button>
</form>
</div>
</section>
<section class="panel">
<div class="panel-head">
<h2>What the report covers</h2>
</div>
<div class="panel-body">
<h3>Complete the picture</h3>
<p class="subtle">Missing contact information, example values, and incomplete profile details.</p>
<h3>Keep facts consistent</h3>
<p class="subtle">Resume and profile differences in roles, experience, skills, and dates.</p>
<h3>Make your contribution clear</h3>
<p class="subtle">Vague bullets, repeated wording, and questions to uncover supported achievements.</p>
</div>
</section>
</div>
<section class="panel">
<div class="panel-head">
<h2>Analysis reports</h2>
</div>${reports.length ? reports.map(t => `<div class="task-row">
<div>
<strong>${esc(new Date(t.created_at).toLocaleString())}</strong>
<span class="subtle"> ${esc(t.target_role || 'General review')} · ${t.findings} findings</span>
</div>${t.report_url ? `<a href="${esc(t.report_url)}" target="_blank" rel="noopener" class="button secondary small">Open report</a>` : '<a href="#activity" class="subtle">View activity</a>'}</div>`).join('') : empty('Your first insight is one click away', 'Run an assessment to generate your local report.')}</section>`;
}
export { analysis };
