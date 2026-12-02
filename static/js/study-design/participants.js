// The study's participants: who's in it, the groups each one has, adding
// them to the study and withdrawing them, leaving an account out of the
// study's data, and the exports (the study's, and one participant's
// conversations). (Arms come later.)
import { api, count, get, h, help, modal, toast } from './ui.js';

const STATUS = { active: 'open', scheduled: 'opens later', generating_report: 'closed', report_ready: 'closed' };

export function renderParticipants(app) {
  const box = h('div', { class: 'sd-wide' },
    h('div', {}, h('h2', { class: 'sd-h' }, 'Participants'),
      h('p', { class: 'sd-sub' }, 'Adding someone to the study gives them every group, each from its own start.')),
    h('p', { class: 'sd-help' }, 'Loading…'));
  get('/api/provider/study/participants').then((data) => draw(app, box, data.participants))
    .catch((e) => box.replaceChildren(h('p', { class: 'sd-error' }, e.message)));
  return h('div', { class: 'sd-wide' }, box, renderTests());
}

// Test participants: the researcher's own accounts for trying the study as
// participants get it (services/test_participants.py). Each always has the
// study as it's saved, with every group open, and isn't counted in it.
function renderTests() {
  const box = h('section', { class: 'sd-wide sd-tests', 'aria-labelledby': 'sd-tests-title' },
    h('p', { class: 'sd-help' }, 'Loading…'));
  const load = () => get('/api/provider/study/test-participants')
    .then((data) => drawTests(box, data.test_participants, load))
    .catch((e) => box.replaceChildren(h('p', { class: 'sd-error' }, e.message)));
  load();
  return box;
}

function drawTests(box, tests, reload) {
  const rows = tests.map((t) => h('tr', {},
    h('td', {}, h('strong', {}, t.username)),
    h('td', { style: 'text-align: right' }, h('span', { class: 'sd-card-actions', style: 'justify-content: flex-end' },
      h('button', { type: 'button', class: 'sd-btn', onclick: () => newPassword(t) }, 'New password'),
      h('button', { type: 'button', class: 'sd-btn', onclick: () => removeTest(t, reload) }, 'Remove')))));
  box.replaceChildren(
    h('div', {}, h('h3', { class: 'sd-tests-title', id: 'sd-tests-title' }, 'Test participants'),
      h('p', { class: 'sd-sub' }, 'Sign in as a test participant in a private window or on a phone to try the study as participants get it. It always has the study as you last saved it, with every group open, and what’s hidden from participants marked Hidden. It isn’t counted in your study or its reports, and it doesn’t need a safety plan.')),
    tests.length
      ? h('table', { class: 'sd-table' },
        h('thead', {}, h('tr', {}, h('th', {}, 'Test participant'), h('th', {}, h('span', { class: 'sr-only' }, 'Actions')))),
        h('tbody', {}, rows))
      : null,
    h('div', {}, h('button', { type: 'button', class: 'sd-btn', onclick: () => addTest(reload) }, 'Add a test participant')),
    help('Its exercises catch up with your changes when it next opens a page. An exercise it has already begun keeps the instructions it started with: use Start over there to try new ones.'));
}

function passwordField(id) {
  const input = h('input', { type: 'text', id, class: 'sd-input sd-mono', autocomplete: 'off', spellcheck: 'false',
    'aria-describedby': `${id}-help` });
  return [input, h('div', {},
    h('label', { for: id, class: 'sd-label' }, 'Password (optional)'), input,
    h('p', { class: 'sd-help', id: `${id}-help` }, 'At least 12 characters, with an upper case letter, a lower case letter and a number. Leave it empty to have one made for you.'))];
}

function showSignIn(title, made) {
  return modal(title, h('div', {},
    h('p', { class: 'sd-sub' }, 'Sign in with these at ', h('span', { class: 'sd-mono' }, `${location.origin}/login`),
      '. The password isn’t shown again.'),
    h('dl', { class: 'sd-signin' },
      h('dt', {}, 'Username'), h('dd', { class: 'sd-mono' }, made.username),
      h('dt', {}, 'Password'), h('dd', { class: 'sd-mono' }, made.password))),
  [{ label: 'Done', kind: 'primary', value: true }]);
}

async function addTest(reload) {
  const [input, field] = passwordField('sd-test-password');
  const ok = await modal('Add a test participant', field,
    [{ label: 'Cancel' }, { label: 'Add', kind: 'primary', value: true }]);
  if (!ok) return;
  try {
    const made = await api('POST', '/api/provider/study/test-participants', { password: input.value });
    reload();
    await showSignIn('Test participant added', made);
  } catch (e) { toast(e.message); }
}

async function newPassword(test) {
  const [input, field] = passwordField('sd-test-new-password');
  const ok = await modal(`New password for ${test.username}`, field,
    [{ label: 'Cancel' }, { label: 'Set password', kind: 'primary', value: true }]);
  if (!ok) return;
  try {
    const made = await api('POST', `/api/provider/patients/${test.id}/reset-password`, { password: input.value });
    await showSignIn('New password set', made);
  } catch (e) { toast(e.message); }
}

async function removeTest(test, reload) {
  const ok = await modal(`Remove ${test.username}?`, h('div', {},
    h('p', { class: 'sd-sub' }, 'It can’t sign in any more. What it wrote stays, out of your study’s data.')),
  [{ label: 'Cancel' }, { label: 'Remove', kind: 'danger', value: true }]);
  if (!ok) return;
  try {
    await api('DELETE', `/api/provider/study/test-participants/${test.id}`);
    toast('Removed');
    reload();
  } catch (e) { toast(e.message); }
}

function draw(app, box, people) {
  const inStudy = people.filter((p) => p.in_study).length;
  const rows = people.map((p) => {
    const groups = p.groups.length ? p.groups.map((g) => h('span', { class: 'sd-chip', 'data-status': g.hidden ? 'hidden' : g.status },
      g.label && g.label !== g.name ? `${g.name} · ${g.label}` : g.name, ` · ${g.hidden ? 'hidden' : (STATUS[g.status] || 'closed')}`)) : h('span', { class: 'sd-help' }, 'No groups');
    let action;
    if (!p.in_study) {
      action = h('button', { type: 'button', class: 'sd-btn', onclick: () => add(app, p) }, 'Add to study');
    } else {
      action = h('span', { class: 'sd-card-actions' },
        p.not_in.length ? h('button', { type: 'button', class: 'sd-btn', onclick: () => add(app, p) }, 'Add to new groups') : null,
        h('button', { type: 'button', class: 'sd-btn', onclick: () => withdraw(app, p) }, 'Withdraw'));
    }
    const data = p.left_out
      ? h('button', { type: 'button', class: 'sd-btn', onclick: () => includeAgain(app, p) }, 'Include in the data')
      : h('button', { type: 'button', class: 'sd-btn', onclick: () => leaveOut(app, p) }, 'Leave out of the data');
    return h('tr', {},
      h('td', {}, h('strong', {}, p.username), h('div', { class: 'sd-help', style: 'margin: 2px 0 0' }, p.in_study ? 'In the study' : 'Not in the study'),
        p.left_out ? h('div', { class: 'sd-help', style: 'margin: 2px 0 0' }, `Left out of the study's data: ${p.left_out.reason}`) : null),
      h('td', {}, groups, p.in_study && p.not_in.length ? h('p', { class: 'sd-help' }, `Not in: ${p.not_in.join(', ')}`) : null),
      h('td', { style: 'text-align: right' }, h('span', { class: 'sd-card-actions', style: 'justify-content: flex-end' }, action, data,
        h('a', { class: 'sd-btn', href: `/api/provider/study/participants/${p.id}/transcripts`, download: '',
          title: 'Their conversations, without the AI’s instructions, for their own request' }, 'Their conversations'))));
  });
  box.replaceChildren(
    h('div', {}, h('h2', { class: 'sd-h' }, 'Participants'),
      h('p', { class: 'sd-sub' }, `${count(inStudy, 'participant')} in the study, of ${count(people.length, 'participant')} on your account.`)),
    h('div', {}, h('a', { class: 'sd-btn', href: '/api/provider/study/export', download: '' }, 'Export the study’s data'),
      help('A ZIP for analysis: every participant’s conversations, the record of each reply, and the changes made in Study Design. Participants appear by a random id, not their username. Test participants and anyone left out of the data are listed, but what they wrote isn’t included. Each export is logged.')),
    people.length
      ? h('table', { class: 'sd-table' },
        h('thead', {}, h('tr', {}, h('th', {}, 'Participant'), h('th', {}, 'Groups'), h('th', {}, h('span', { class: 'sr-only' }, 'Actions')))),
        h('tbody', {}, rows))
      : h('p', { class: 'sd-empty' }, 'No participants yet.'),
    help('Adding someone to the study gives them every group. Groups and exercises you’ve hidden stay hidden from them until you show them.'),
    help('Their conversations downloads one participant’s conversations as a file, for their own request: what they and the AI wrote, without the AI’s instructions. Each download is logged.'),
    help('To create participant accounts, use the Dashboard. Withdrawing hides the groups they haven’t finished; their conversations stay in your data.'));
}

async function leaveOut(app, person) {
  const reason = h('textarea', { id: 'sd-leave-out-reason', class: 'sd-input', rows: '3', maxlength: '300',
    'aria-describedby': 'sd-leave-out-help' });
  const ok = await modal(`Leave ${person.username} out of the study’s data?`, h('div', {},
    h('p', { class: 'sd-sub' }, 'For an account that isn’t a real participant, such as a demo. Nothing changes for them: they see and use the study as before. The study export lists them with your reason, without what they wrote.'),
    h('label', { for: 'sd-leave-out-reason', class: 'sd-label' }, 'Why'), reason,
    h('p', { class: 'sd-help', id: 'sd-leave-out-help' }, 'For example: a demo account for the study team. Up to 300 characters.')),
  [{ label: 'Cancel' }, { label: 'Leave out', kind: 'primary', value: true }]);
  if (!ok) return;
  try {
    await api('PUT', `/api/provider/study/participants/${person.id}/leave-out`, { reason: reason.value });
    toast('Left out of the study’s data');
    app.render();
  } catch (e) { toast(e.message); }
}

async function includeAgain(app, person) {
  const ok = await modal(`Include ${person.username} in the study’s data again?`, h('div', {},
    h('p', { class: 'sd-sub' }, 'What they’ve written is included in the next export.')),
  [{ label: 'Cancel' }, { label: 'Include', kind: 'primary', value: true }]);
  if (!ok) return;
  try {
    await api('DELETE', `/api/provider/study/participants/${person.id}/leave-out`);
    toast('Included in the study’s data');
    app.render();
  } catch (e) { toast(e.message); }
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
