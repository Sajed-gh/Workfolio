import { $ } from './ui.js';
import { state } from './state.js';
import { render } from './router.js';
import { bindEvents } from './events.js';
import { pollTasks, drawActivity } from './tasks.js';
bindEvents();
const menu = $('#menu-toggle');
function closeMenu() {
  menu.setAttribute('aria-expanded', 'false');
  $('#sidebar').classList.remove('menu-open');
}
menu.addEventListener('click', () => {
  const open = menu.getAttribute('aria-expanded') !== 'true';
  menu.setAttribute('aria-expanded', String(open));
  $('#sidebar').classList.toggle('menu-open', open);
});
$('#main-nav').addEventListener('click', event => {
  if (event.target.closest('a')) closeMenu();
});
document.addEventListener('keydown', event => {
  if (event.key === 'Escape') closeMenu();
});
$('#refresh').addEventListener('click', render);
window.addEventListener('hashchange', render);
render();
pollTasks().catch(() => {});
setInterval(async () => {
  try {
    await pollTasks();
    if (state.page === 'activity') drawActivity();
  } catch {}
}, 2500);
