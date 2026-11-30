// The study's participants: who's in it, the groups each one has, adding
// them to the study and withdrawing them. (Arms come later.)
import { api, count, get, h, help, modal, toast } from './ui.js';

const STATUS = { active: 'open', scheduled: 'opens later', generating_report: 'closed', report_ready: 'closed' };

export function renderParticipants(app) {
  const box = h('div', { class: 'sd-wide' },
    h('div', {}, h('h2', { class: 'sd-h' }, 'Participants'),
      h('p', { class: 'sd-sub' }, 'Adding someone to the study gives them every group, each from its own start.')),
    h('p', { class: 'sd-help' }, 'Loading…'));
  get('/api/provider/study/participants').then((data) => draw(app, box, data.participants))
    .catch((e) => box.replaceChildren(h('p', { class: 'sd-error' }, e.message)));
  return box;
}

function draw(app, box, people) {
  const inStudy = people.filter((p) => p.in_study).length;
  const rows = people.map((p) => {
    const groups = p.groups.length ? p.groups.map((g) => h('span', { class: 'sd-chip', 'data-status': g.status },
      g.label && g.label !== g.name ? `${g.name} · ${g.label}` : g.name, ` · ${STATUS[g.status] || 'closed'}`)) : h('span', { class: 'sd-help' }, 'No groups');
    let action;
    if (!p.in_study) {
      action = h('button', { type: 'button', class: 'sd-btn', onclick: () => add(app, p) }, 'Add to study');
    } else {
      action = h('span', { class: 'sd-card-actions' },
        p.not_in.length ? h('button', { type: 'button', class: 'sd-btn', onclick: () => add(app, p) }, 'Add to new groups') : null,
        h('button', { type: 'button', class: 'sd-btn', onclick: () => withdraw(app, p) }, 'Withdraw'));
    }
    return h('tr', {},
      h('td', {}, h('strong', {}, p.username), h('div', { class: 'sd-help', style: 'margin: 2px 0 0' }, p.in_study ? 'In the study' : 'Not in the study')),
      h('td', {}, groups, p.in_study && p.not_in.length ? h('p', { class: 'sd-help' }, `Not in: ${p.not_in.join(', ')}`) : null),
      h('td', { style: 'text-align: right' }, action));
  });
  box.replaceChildren(
    h('div', {}, h('h2', { class: 'sd-h' }, 'Participants'),
      h('p', { class: 'sd-sub' }, `${count(inStudy, 'participant')} in the study, of ${count(people.length, 'participant')} on your account.`)),
    people.length
      ? h('table', { class: 'sd-table' },
        h('thead', {}, h('tr', {}, h('th', {}, 'Participant'), h('th', {}, 'Groups'), h('th', {}, h('span', { class: 'sr-only' }, 'Actions')))),
        h('tbody', {}, rows))
      : h('p', { class: 'sd-empty' }, 'No participants yet.'),
    help('To create participant accounts, use the Dashboard. Withdrawing hides the groups they haven’t finished; their conversations stay in your data.'));
}

async function add(app, person) {
  const ok = await modal(`Add ${person.username} to the study?`, h('div', {},
    h('p', { class: 'sd-sub' }, person.in_study
      ? `They join ${person.not_in.join(', ')}, from today.`
      : 'They get every group from today: groups from the start open now, dated groups count their days from today.')),
  [{ label: 'Cancel' }, { label: 'Add', kind: 'primary', value: true }]);
  if (!ok) return;
  try {
    await api('POST', '/api/provider/study/enroll', { patient_ids: [person.id] });
    toast('Added');
    await app.reload('study');
    app.render();
  } catch (e) { toast(e.message); }
}

async function withdraw(app, person) {
  const ok = await modal(`Withdraw ${person.username}?`, h('div', {},
    h('p', { class: 'sd-sub' }, 'The groups they haven’t finished are hidden from them at once, and they can’t send more messages in them. Everything they’ve written stays in your data, and you can add them again later.')),
  [{ label: 'Cancel' }, { label: 'Withdraw', kind: 'danger', value: true }]);
  if (!ok) return;
  try {
    await api('DELETE', `/api/provider/study/enroll/${person.id}`);
    toast('Withdrawn');
    await app.reload('study');
    app.render();
  } catch (e) { toast(e.message); }
}
