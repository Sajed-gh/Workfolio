import { $, badge, input, select } from "../ui.js";
function pipeline() {
  const stages = [['discover', 'Search job boards and career sites'], ['enrich', 'Fetch full job descriptions'], ['score', 'Find the strongest matches'], ['tailor', 'Prepare a resume for each role'], ['cover', 'Write targeted cover letters'], ['pdf', 'Generate application PDFs']];
  $('#content').innerHTML = `<div class="intro">
<div>
<h2>From finding jobs to making your move.</h2>
<p>Run the whole workflow or choose the stages you need.</p>
</div>
<a href="#activity" class="button secondary">View live activity</a>
</div>
<div class="split">
<section class="panel">
<div class="panel-head">
<h2>Discover & prepare</h2>${badge('Stages 1–6', 'purple')}</div>
<div class="panel-body">
<form id="pipeline-form">
<div class="stage-list">${stages.map(([stage, desc]) => `<div class="stage-item">
<label class="check">
<input type="checkbox" name="stages" value="${stage}" checked>${stage[0].toUpperCase() + stage.slice(1)}</label>
<small>${desc}</small>
</div>`).join('')}</div>
<div class="form-grid">${input('Parallel workers', 'workers', 1, 'number', 'min="1" max="8"')}${input('Minimum fit score', 'min_score', 7, 'number', 'min="1" max="10"')}${select('Validation', 'validation', [['normal', 'Normal'], ['strict', 'Strict'], ['lenient', 'Lenient']], 'normal')}</div>
<label class="check">
<input type="checkbox" name="stream">Run stages concurrently</label>
<label class="check">
<input type="checkbox" name="dry_run">Preview pipeline without running</label>
<button class="button">Run selected stages</button>
</form>
</div>
</section>
<section class="panel">
<div class="panel-head">
<h2>Browser applications</h2>${badge('Approved resumes only', 'good')}</div>
<div class="panel-body">
<div class="notice">Preview fills forms without submitting. Real submissions require an approved resume and confirmation evidence.</div>
<form id="apply-form">
<div class="form-grid">${input('Application limit', 'limit', 1, 'number', 'min="1" max="100"')}${input('Browser workers', 'workers', 1, 'number', 'min="1" max="4"')}${input('Minimum fit score', 'min_score', 7, 'number', 'min="1" max="10"')}${select('Claude model', 'model', [['haiku', 'Haiku'], ['sonnet', 'Sonnet'], ['opus', 'Opus']], 'haiku')}</div>${input('Specific stored job URL (optional)', 'url', '', 'url', 'placeholder="Leave blank to use the queue"')}<label class="check">
<input type="checkbox" name="dry_run" checked>Preview only — do not submit</label>
<label class="check">
<input type="checkbox" name="headless">Run Chrome in the background</label>
<label class="check">
<input type="checkbox" name="continuous">Keep polling for new eligible jobs</label>
<label class="check">
<input type="checkbox" name="confirm_submission">Enable real submissions when preview is off</label>
<button class="button">Start browser workflow</button>
</form>
</div>
</section>
</div>`;
}
export { pipeline };
