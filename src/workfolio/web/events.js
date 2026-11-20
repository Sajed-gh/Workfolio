import { api } from "./api.js";
import { $, toast } from "./ui.js";
import { drawSetup, setup } from "./screens/setup.js";
import { drawActivity, pollTasks, startTask } from "./tasks.js";
import { state } from "./state.js";
import { drawJob, showJob } from "./screens/job.js";
import { controls } from "./screens/controls.js";
import { jobs } from "./screens/jobs.js";
import { applications } from "./screens/applications.js";
import { dataPage } from "./screens/data.js";
async function saveSettings(body) {
  const result = await api('/api/settings', body);
  toast(result.message);
  await setup();
}
function formValues(form) {
  const data = new FormData(form),
    result = {};
  for (const [key, value] of data) result[key] = value;
  form.querySelectorAll('input[type=checkbox]').forEach(el => result[el.name] = el.checked);
  return result;
}
export function bindEvents() {
  document.addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.target;
    const submit = form.querySelector('button[type=submit],button:not([type])');
    if (submit) submit.disabled = true;
    try {
      const v = formValues(form);
      if (form.id === 'import-form') {
        await startTask({
          ...v,
          action: 'import_job'
        });
      } else if (form.id === 'job-metadata-form') {
        for (const key of ['salary_min', 'salary_max']) v[key] = v[key] === '' ? null : Number(v[key]);
        toast((await api('/api/job-metadata', {
          url: state.currentJob.url,
          values: v
        })).message);
        await showJob(state.currentJob.url);
      } else if (form.id === 'eligibility-form') {
        toast((await api('/api/eligibility', {
          url: state.currentJob.url,
          reason: v.reason,
          version: state.currentJob.eligibility.fingerprint
        })).message);
        await showJob(state.currentJob.url);
      } else if (form.dataset.form === 'answer') {
        toast((await api('/api/controls', {
          action: 'answer',
          question: v.question,
          answer: v.answer,
          job_url: v.job_url || undefined
        })).message);
        await controls();
      } else if (form.id === 'policy-form') {
        const policy = {
          eligibility: {}
        };
        for (const [key, value] of Object.entries(v)) {
          if (key.startsWith('eligibility.')) {
            const name = key.split('.')[1];
            policy.eligibility[name] = ['allowed_locations', 'blocked_locations', 'authorized_countries', 'employment_types'].includes(name) ? String(value).split('\n').map(x => x.trim()).filter(Boolean) : name === 'remote_only' ? value : name === 'minimum_salary' ? Number(value) : value;
          } else policy[key] = Number(value);
        }
        toast((await api('/api/controls', {
          action: 'policy',
          policy
        })).message);
        await controls();
      } else if (form.id === 'restore-upload-form') {
        const file = form.elements.archive.files[0];
        if (!file || file.size > 8_000_000) throw new Error('Choose a backup ZIP smaller than 8 MB, or use the CLI for larger archives.');
        const archive = await new Promise((resolve, reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve(reader.result.split(',')[1]);
          reader.onerror = reject;
          reader.readAsDataURL(file);
        });
        toast((await api('/api/restore-upload', {
          archive
        })).message || 'Restore started');
        location.hash = 'activity';
      } else if (form.id === 'job-search') {
        state.jobsQ = v.q;
        state.jobsScore = v.score;
        state.jobsPage = 1;
        await jobs();
      } else if (form.id === 'application-filter') {
        state.appStage = v.stage;
        state.due = v.due;
        await applications();
      } else if (form.id === 'pipeline-form') {
        await startTask({
          ...v,
          action: 'pipeline',
          stages: [...form.querySelectorAll('[name=stages]:checked')].map(el => el.value)
        });
      } else if (form.id === 'apply-form') {
        await startTask({
          ...v,
          action: 'apply'
        });
      } else if (form.id === 'analysis-form') {
        await startTask({
          ...v,
          action: 'analyze'
        });
      } else if (form.id === 'duplicate-form') {
        toast((await api('/api/duplicates', {
          ...v,
          url: state.currentJob.url
        })).message);
        await showJob(state.currentJob.url);
      } else if (form.id === 'tracker-form') {
        const result = await api('/api/tracker', {
          ...v,
          url: state.currentJob.url,
          follow_up: v.clear_follow_up ? '' : v.follow_up
        });
        toast(result.message);
        await showJob(state.currentJob.url);
      } else if (form.id === 'profile-form') {
        const p = structuredClone(state.setup.profile);
        for (const [path, value] of Object.entries(v)) {
          const [section, key] = path.split('.');
          p[section] ??= {};
          if (key === 'password' && !value) continue;
          const list = section === 'skills_boundary' || ['preserved_companies', 'preserved_projects', 'real_metrics'].includes(key);
          p[section][key] = list ? value.split(',').map(x => x.trim()).filter(Boolean) : value;
          if (section === 'experience' && key === 'current_title' && 'current_job_title' in p.experience) p.experience.current_job_title = value;
          if (section === 'skills_boundary' && key === 'languages' && 'programming_languages' in p.skills_boundary) p.skills_boundary.programming_languages = p.skills_boundary.languages;
        }
        await saveSettings({
          kind: 'profile',
          profile: p
        });
      } else if (form.id === 'profile-json-form') {
        await saveSettings({
          kind: 'profile',
          profile: JSON.parse(v.profile)
        });
      } else if (form.id === 'resume-form') {
        const file = form.elements.pdf.files[0];
        let pdf;
        if (file) {
          if (file.size > 7_000_000) throw new Error('Choose a PDF smaller than 7 MB.');
          pdf = await new Promise((resolve, reject) => {
            const reader = new FileReader();
            reader.onload = () => resolve(reader.result.split(',')[1]);
            reader.onerror = reject;
            reader.readAsDataURL(file);
          });
        }
        await saveSettings({
          kind: 'resume',
          text: v.text,
          pdf
        });
      } else if (form.id === 'searches-simple-form') {
        await saveSettings({
          kind: 'searches_simple',
          queries: v.queries.split('\n').map(x => x.trim()).filter(Boolean),
          locations: v.locations.split('\n').map(x => x.trim()).filter(Boolean)
        });
      } else if (form.id === 'searches-form') {
        await saveSettings({
          kind: 'searches',
          text: v.text
        });
      } else if (form.id === 'env-form') {
        await saveSettings({
          kind: 'env',
          values: v
        });
      }
    } catch (error) {
      toast(error.message, true);
    } finally {
      if (submit) submit.disabled = false;
    }
  });
  document.addEventListener('change', async event => {
    if (event.target.id === 'resume-upload') {
      try {
        const file = event.target.files[0];
        if (file) {
          if (file.size > 2_000_000) throw new Error('Choose a text file smaller than 2 MB.');
          $('#resume-form textarea').value = await file.text();
        }
      } catch (error) {
        toast(error.message, true);
      }
    }
  });
  document.addEventListener('click', async event => {
    const target = event.target.closest('[data-action]');
    if (!target || target.disabled) return;
    const action = target.dataset.action;
    try {
      if (action === 'next-step') {
        if (target.dataset.page === 'preview') await startTask({action: 'apply', url: target.dataset.url, dry_run: true});
        else if (target.dataset.page === 'job') await showJob(target.dataset.url);
        else location.hash = target.dataset.page;
      } else if (action === 'job') await showJob(target.dataset.url);else if (action === 'close-detail') $('#detail').close();else if (action === 'approve-answers') {
        toast((await api('/api/controls', {
          action: 'approve_answers',
          version: state.controls.screening.version
        })).message);
        await controls();
      } else if (action === 'recover') {
        toast((await api('/api/controls', {
          action: 'recover'
        })).message);
        await dataPage();
      } else if (action === 'backup') {
        await startTask({
          action: 'backup',
          include_secrets: $('#include-backup-secrets')?.checked || false
        });
      } else if (action === 'export') {
        await startTask({
          action: 'export',
          format: target.dataset.format
        });
      } else if (action === 'restore-backup') {
        await startTask({
          action: 'restore',
          archive_url: target.dataset.url
        });
      } else if (action === 'setup-tab') {
        state.setupTab = target.dataset.tab;
        drawSetup();
      } else if (action === 'jobs-prev') {
        state.jobsPage--;
        await jobs();
      } else if (action === 'jobs-next') {
        state.jobsPage++;
        await jobs();
      } else if (action === 'doctor') await startTask({
        action: 'doctor'
      });else if (action === 'reset-failed') {
        toast((await api('/api/reset-failed', {})).message);
        await applications();
      } else if (action === 'task-output') {
        state.selectedTask = target.dataset.id;
        drawActivity();
      } else if (action === 'stop') {
        toast((await api('/api/stop', {})).message);
        await pollTasks();
      } else if (action === 'restore-duplicate') {
        toast((await api('/api/duplicates', {
          url: state.currentJob.url,
          other_url: target.dataset.other,
          restore: true
        })).message);
        await showJob(state.currentJob.url);
      } else if (action === 'review') {
        state.review = await api('/api/review', {
          url: state.currentJob.url
        });
        drawJob();
      } else if (action === 'approve') {
        toast((await api('/api/review', {
          url: state.currentJob.url,
          approve: true,
          version: state.review.version
        })).message);
        await showJob(state.currentJob.url);
      } else if (action === 'preview-job') await startTask({
        action: 'apply',
        url: state.currentJob.url,
        dry_run: true
      });else if (action === 'prompt-job') await startTask({
        action: 'prompt',
        url: state.currentJob.url
      });else if (['mark-applied', 'retry-job', 'mark-failed'].includes(action)) {
        const map = {
          'mark-applied': 'mark_applied',
          'retry-job': 'retry',
          'mark-failed': 'mark_failed'
        };
        toast((await api('/api/application', {
          url: state.currentJob.url,
          action: map[action]
        })).message);
        await showJob(state.currentJob.url);
      }
    } catch (error) {
      toast(error.message, true);
    }
  });
}
export { saveSettings, formValues };
