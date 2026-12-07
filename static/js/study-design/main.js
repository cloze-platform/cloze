// The Study Design screen: the study as one outline (groups and their
// exercises) beside a panel for whatever is selected. Addresses live in the
// page's #hash, so Back and a reload keep the place:
//   #study                      the study's settings
//   #group/<id>                 a group
//   #add-group                  a new group
//   #exercise/<id>/<tab>        an exercise (basics, characters, guide, ai, advanced)
//   #guide/<id or new>/<exercise id>   the guide editor, from an exercise
//   #page/<id or new>           a study page's editor, from Study settings
//   #preview/<exercise id>      what the participant sees and what the AI is told
//   #participants               the study's participants
import { get, h, toast } from './ui.js';
import { renderOutline } from './outline.js';
import { renderStudy, renderGroup, renderAddGroup } from './study.js';
import { renderExercise } from './exercise.js';
import { renderGuideEditor } from './guide.js';
import { renderPageEditor } from './pages.js';
import { renderPreview } from './preview.js';
import { renderParticipants } from './participants.js';

export const app = {
  study: null, flags: null, prompts: [], speakers: [], guides: [], pages: [], media: [],
  // Unsaved edits, by exercise and tab ("12:ai"), kept while moving around.
  drafts: {},
  route: { view: 'study' },

  go(hash) {
    if (location.hash === hash) this.render(); else location.hash = hash;
  },

  async reload(...what) {
    const all = what.length === 0;
    const jobs = [];
    if (all || what.includes('study')) jobs.push(get('/api/provider/study').then((d) => { this.study = d; }));
    if (all || what.includes('flags')) jobs.push(get('/api/provider/my-flags').then((d) => { this.flags = d; }));
    if (all || what.includes('prompts')) jobs.push(get('/api/system_prompts').then((d) => { this.prompts = d; }));
    if (all || what.includes('speakers')) jobs.push(get('/api/provider/speakers').then((d) => { this.speakers = d.speakers; }));
    if (all || what.includes('guides')) jobs.push(get('/api/provider/guides').then((d) => { this.guides = d.guides; }));
    if (all || what.includes('pages')) jobs.push(get('/api/provider/study-pages').then((d) => { this.pages = d.pages; }));
    if (all || what.includes('media')) {
      jobs.push(get('/api/provider/media').then((d) => { this.media = (d.assets || []).filter((a) => a.kind === 'image'); })
        .catch(() => { this.media = []; }));
    }
    await Promise.all(jobs);
  },

  exercise(id) {
    for (const group of this.study.groups) {
      const found = group.exercises.find((e) => e.id === id);
      if (found) return { exercise: found, group };
    }
    return null;
  },

  group(id) {
    return this.study.groups.find((g) => g.id === id) || null;
  },

  hasDrafts() {
    return Object.values(this.drafts).some((d) => d && Object.keys(d).length);
  },

  render() {
    this.route = parse(location.hash);
    const view = document.getElementById('sd-view');
    const actions = document.getElementById('sd-actions');
    actions.replaceChildren();
    for (const tab of document.querySelectorAll('.sd-tab[data-view]')) {
      const on = tab.dataset.view === (this.route.view === 'participants' ? 'participants' : 'outline');
      tab.setAttribute('aria-selected', String(on));
    }
    let panel;
    try {
      if (this.route.view === 'participants') { view.replaceChildren(renderParticipants(this)); return; }
      if (this.route.view === 'guide') { view.replaceChildren(renderGuideEditor(this, this.route)); return; }
      if (this.route.view === 'page') { view.replaceChildren(renderPageEditor(this, this.route)); return; }
      if (this.route.view === 'preview') { view.replaceChildren(renderPreview(this, this.route.id)); return; }
      if (this.route.view === 'exercise') {
        const found = this.exercise(this.route.id);
        if (!found) { this.go('#study'); return; }
        panel = renderExercise(this, found, this.route.tab);
        actions.append(h('a', { class: 'sd-btn', href: `#preview/${this.route.id}` }, 'Preview'));
      } else if (this.route.view === 'group') {
        const group = this.group(this.route.id);
        if (!group) { this.go('#study'); return; }
        panel = renderGroup(this, group);
      } else if (this.route.view === 'add-group') {
        panel = renderAddGroup(this);
      } else {
        panel = renderStudy(this);
      }
    } catch (e) {
      console.error(e);
      panel = h('p', { class: 'sd-error' }, 'This part of the page could not be shown. Reload to try again.');
    }
    view.replaceChildren(h('div', { class: 'sd-layout' }, renderOutline(this), h('article', { class: 'sd-panel' }, panel)));
  },
};

function parse(hash) {
  const parts = (hash || '').replace(/^#/, '').split('/');
  const id = Number(parts[1]);
  switch (parts[0]) {
    case 'participants': return { view: 'participants' };
    case 'group': return { view: 'group', id };
    case 'add-group': return { view: 'add-group' };
    case 'exercise': return { view: 'exercise', id, tab: parts[2] || 'basics' };
    case 'guide': return { view: 'guide', id: parts[1] === 'new' ? null : id, from: Number(parts[2]) || null };
    case 'page': return { view: 'page', id: parts[1] === 'new' ? null : id };
    case 'preview': return { view: 'preview', id };
    default: return { view: 'study' };
  }
}

let lastPlace = '';
window.addEventListener('hashchange', () => {
  if (!app.study) return;   // still loading: the first render uses the new address
  app.render();
  // A different exercise, group or view starts at the top; a tab of the same exercise keeps its place.
  const place = `${app.route.view}:${app.route.id || ''}`;
  if (place !== lastPlace) window.scrollTo(0, 0);
  lastPlace = place;
});
window.addEventListener('beforeunload', (e) => {
  if (app.hasDrafts()) { e.preventDefault(); e.returnValue = ''; }
});

app.reload().then(() => app.render()).catch((e) => {
  console.error(e);
  document.getElementById('sd-view').replaceChildren(
    h('p', { class: 'sd-error' }, 'Your study could not be loaded. Reload to try again.'));
});

// Notices from other modules.
export function saved(message) {
  toast(message || 'Saved');
}
