import { state, titles } from "./state.js";
import { $, empty, toast } from "./ui.js";
import { dashboard } from "./screens/overview.js";
import { jobs } from "./screens/jobs.js";
import { pipeline } from "./screens/pipeline.js";
import { applications } from "./screens/applications.js";
import { analysis } from "./screens/analysis.js";
import { activity } from "./tasks.js";
import { setup } from "./screens/setup.js";
import { controls } from "./screens/controls.js";
import { insights } from "./screens/insights.js";
import { dataPage } from "./screens/data.js";
async function render() {
  const page = location.hash.slice(1) || 'dashboard';
  state.page = page in titles ? page : 'dashboard';
  $('#page-title').textContent = titles[state.page];
  document.title = `${titles[state.page]} · Workfolio`;
  document.querySelectorAll('nav a').forEach(a => {
    const active = a.dataset.page === state.page;
    a.classList.toggle('active', active);
    if (active) a.setAttribute('aria-current', 'page');
    else a.removeAttribute('aria-current');
  });
  $('#content').innerHTML = empty('Loading workspace', 'Reading your local data…');
  try {
    await {
      dashboard: dashboard,
      jobs: jobs,
      pipeline: pipeline,
      applications: applications,
      analysis: analysis,
      activity: activity,
      setup: setup,
      controls: controls,
      insights: insights,
      data: dataPage
    }[state.page]();
  } catch (error) {
    $('#content').innerHTML = empty('Could not load this view', error.message);
    toast(error.message, true);
  }
}
export { render };
