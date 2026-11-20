import { api } from "../api.js";
import { state } from "../state.js";
import { $, applicationTable, badge, button, select } from "../ui.js";
async function applications() {
  const data = await api(`/api/applications?stage=${encodeURIComponent(state.appStage)}&due=${state.due}`);
  if (state.page !== 'applications') return;
  $('#content').innerHTML = `<div class="intro">
<div>
<h2>Every application has a next step.</h2>
<p>Track conversations, save notes, and follow up at the right time.</p>
</div>
<div class="actions">${badge(`${data.applications.length} applications`, 'purple')}${button('Reset failed attempts', 'reset-failed', '', 'secondary small')}</div>
</div>
<form id="application-filter" class="toolbar">${select('Outcome stage', 'stage', [['', 'All stages'], ...['submitted', 'interview', 'offer', 'rejected', 'withdrawn'].map(s => [s, s[0].toUpperCase() + s.slice(1)])], state.appStage)}<label class="check">
<input type="checkbox" name="due" ${state.due ? 'checked' : ''}>Only follow-ups due</label>
<button class="button secondary">Filter</button>
</form>
<section class="panel">${applicationTable(data.applications)}</section>`;
}
export { applications };
