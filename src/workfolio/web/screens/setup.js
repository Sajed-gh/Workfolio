import { state } from "../state.js";
import { api } from "../api.js";
import { $, badge, button, esc, input } from "../ui.js";
const profileFields = {
  personal: [['full_name', 'Full legal name'], ['preferred_name', 'Preferred name'], ['email', 'Email'], ['phone', 'Phone'], ['address', 'Street address'], ['city', 'City'], ['province_state', 'State / province'], ['country', 'Country'], ['postal_code', 'Postal code'], ['linkedin_url', 'LinkedIn URL'], ['github_url', 'GitHub URL'], ['portfolio_url', 'Portfolio URL'], ['website_url', 'Website URL'], ['password', 'Job-site password']],
  experience: [['current_title', 'Current / most recent title'], ['current_company', 'Current company'], ['target_role', 'Target role'], ['years_of_experience_total', 'Years of experience'], ['education_level', 'Education level']],
  work_authorization: [['legally_authorized_to_work', 'Authorized to work (Yes / No)'], ['require_sponsorship', 'Require sponsorship (Yes / No)'], ['work_permit_type', 'Work permit type']],
  compensation: [['salary_expectation', 'Expected annual salary'], ['salary_currency', 'Currency'], ['salary_range_min', 'Minimum salary'], ['salary_range_max', 'Maximum salary']],
  availability: [['earliest_start_date', 'Earliest start date'], ['available_for_full_time', 'Available full-time (Yes / No)'], ['available_for_contract', 'Available for contract (Yes / No)']],
  eeo_voluntary: [['gender', 'Gender response'], ['race_ethnicity', 'Race / ethnicity response'], ['veteran_status', 'Veteran response'], ['disability_status', 'Disability response']]
};
async function setup() {
  state.setup = await api('/api/settings');
  if (state.page !== 'setup') return;
  drawSetup();
}
function drawSetup() {
  const data = state.setup;
  const tabs = [['profile', 'Profile'], ['resume', 'Resume'], ['searches', 'Search preferences'], ['env', 'API keys & runtime']];
  let body = '';
  if (state.setupTab === 'profile') {
    body = `<form id="profile-form">${Object.entries(profileFields).map(([section, fields]) => `<div class="section-label">${esc(section.replaceAll('_', ' '))}</div>
<div class="form-grid">${fields.map(([key, label]) => {
      let value = data.profile[section]?.[key] ?? '';
      if (key === 'current_title') value = value || data.profile.experience?.current_job_title || '';
      if (typeof value === 'boolean') value = value ? 'Yes' : 'No';
      return input(label, `${section}.${key}`, value === '[saved — unchanged]' ? '' : value, key === 'password' ? 'password' : 'text', key === 'password' ? 'placeholder="Leave blank to keep a saved password"' : '');
    }).join('')}</div>`).join('')}<div class="section-label">Confirmed skills</div>
<div class="form-grid">${[['languages', 'Languages'], ['frameworks', 'Frameworks'], ['tools', 'Tools / platforms'], ['databases', 'Databases'], ['devops', 'DevOps']].map(([key, label]) => input(label + ' (comma separated)', `skills_boundary.${key}`, (data.profile.skills_boundary?.[key] || (key === 'languages' ? data.profile.skills_boundary?.programming_languages : []) || []).join(', '))).join('')}</div>
<div class="section-label">Resume facts to preserve</div>
<div class="form-grid">${[['preserved_companies', 'Companies'], ['preserved_projects', 'Projects'], ['real_metrics', 'Real metrics']].map(([key, label]) => input(label + ' (comma separated)', `resume_facts.${key}`, (data.profile.resume_facts?.[key] || []).join(', '))).join('')}${input('School', 'resume_facts.preserved_school', data.profile.resume_facts?.preserved_school || '')}</div>
<button class="button">Save profile</button>
</form>
<details>
<summary>Advanced: edit the complete profile</summary>
<form id="profile-json-form">
<textarea name="profile" class="code" rows="18">${esc(JSON.stringify(data.profile, null, 2))}</textarea>
<p class="subtle">Saved passwords are masked. Keep their saved marker to retain them.</p>
<button class="button secondary">Save complete profile</button>
</form>
</details>`;
  }
  if (state.setupTab === 'resume') {
    body = `<form id="resume-form">
<p class="subtle">Paste your master resume or import a text file. Add a PDF copy if you have one. Tailoring uses the text version.</p>
<label>Import resume text<input type="file" id="resume-upload" accept=".txt,text/plain">
</label>
<label>Master resume<textarea name="text" rows="20" placeholder="Paste your resume here…">${esc(data.resume)}</textarea>
</label>
<label>Optional PDF copy ${data.has_pdf ? '(a copy is already saved)' : ''}<input name="pdf" type="file" accept=".pdf,application/pdf">
</label>
<button class="button">Save resume</button>
</form>`;
  }
  if (state.setupTab === 'searches') {
    body = `<form id="searches-simple-form">
<p class="subtle">Add one target role or location per line. Use “Remote” for remote opportunities. Other existing filters are preserved.</p>
<div class="form-grid">
<label>Target roles<textarea name="queries" rows="8">${esc((data.search_config?.queries || []).map(q => q.query).join('\n'))}</textarea>
</label>
<label>Locations<textarea name="locations" rows="8">${esc((data.search_config?.locations || []).map(l => l.location).join('\n'))}</textarea>
</label>
</div>
<button class="button">Save search preferences</button>
</form>
<details>
<summary>Advanced: all search filters and job boards</summary>
<form id="searches-form">
<label>Search configuration (YAML)<textarea name="text" class="code" rows="25">${esc(data.searches)}</textarea>
</label>
<button class="button secondary">Save full search configuration</button>
</form>
</details>`;
  }
  if (state.setupTab === 'env') {
    body = `<p class="subtle">API keys are encrypted in your local workspace on this computer. Saved keys are never sent back to this page. Leave a key blank to keep it.</p>
<form id="env-form" autocomplete="off">
<div class="form-grid">${Object.entries(data.env).map(([key, item]) => input(key.replaceAll('_', ' '), key, key.endsWith('KEY') ? '' : item.value, key.endsWith('KEY') ? 'password' : 'text', `autocomplete="off" spellcheck="false" placeholder="${item.configured ? 'Configured — leave blank to keep' : 'Not configured'}"`)).join('')}</div>
<button class="button">Save runtime settings</button>
</form>
<div class="section-label">Runtime</div>
<div class="pill-row">${badge('Python ' + data.runtime.python, 'good')}${badge('Claude CLI ' + (data.runtime.claude ? 'found' : 'missing'), data.runtime.claude ? 'good' : 'warn')}${badge('Node / npx ' + (data.runtime.node ? 'found' : 'missing'), data.runtime.node ? 'good' : 'warn')}</div>
<p class="subtle">Data directory: ${esc(data.runtime.data_dir)}</p>${button('Run full setup check', 'doctor', '', 'secondary')}`;
  }
  $('#content').innerHTML = `<div class="intro">
<div>
<h2>A good search starts with you.</h2>
<p>Keep your experience, preferences, and application details up to date.</p>
</div>${button('Check setup', 'doctor', '', 'secondary')}</div>
<div class="setup-tabs">${tabs.map(([id, label]) => `<button data-action="setup-tab" data-tab="${id}" class="${state.setupTab === id ? 'active' : ''}">${label}</button>`).join('')}</div>
<section class="panel">
<div class="panel-body">${body}</div>
</section>`;
}
export { setup, drawSetup, profileFields };
