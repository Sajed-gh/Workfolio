const state = {
  page: 'dashboard',
  jobsPage: 1,
  jobsQ: '',
  jobsScore: 0,
  appStage: '',
  due: false,
  tasks: [],
  setup: null,
  setupTab: 'profile',
  currentJob: null,
  review: null,
  selectedTask: null
};
const titles = {
  dashboard: 'Overview',
  jobs: 'Job explorer',
  pipeline: 'Pipeline & apply',
  applications: 'Applications',
  analysis: 'Resume analysis',
  activity: 'Activity',
  setup: 'Profile & setup',
  controls: 'Answers & limits',
  insights: 'Search analytics',
  data: 'Data & recovery'
};
export { state, titles };
