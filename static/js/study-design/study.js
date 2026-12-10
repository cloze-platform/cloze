// The study's settings (the top of the outline), a group, and a new group.
import { api, confirmChanges, count, get, h, help, note, reachItems, row, seg, toast } from './ui.js';
import { Draft, greetingFields, livePreview, needHelpEditor, pictureTools } from './form.js';
import { markdownHelp, pagesList, studyMarkdownOptions } from './pages.js';
import { hiddenNotice, visibilityRow } from './visibility.js';

// What participants get: the study's choices, within the admin's switches
// (services/study_features.py). A switch the admin decides shows the admin's
// choice and can't be changed here.
const FEATURES = [
  ['require_safety_plan', 'Safety plan',
    'Participants write a safety plan, and need it approved before their first chat. Off hides the Safety plan tab; plans already written are kept.',
    'Your admin requires a safety plan in every study.'],
  ['allow_patient_anti_patterns', 'Things to avoid',
    'Participants can add their own things to avoid to their safety plan.',
    'Your admin has turned this off on this Cloze.'],
  ['notebook_enabled', 'Notebook',
    'Participants can save lines from their chats, with their own thoughts. Off hides the Notebook; what’s saved is kept.',
    'Your admin has turned this off on this Cloze.'],
];

function featureSwitches(app, draft) {
  const states = app.flags.study_features || {};
  const inputs = {};
  const rows = FEATURES.map(([field, label, detail, lockedNote]) => {
    const state = states[field] || {};
    const control = draft.check(field, label, detail);
    const input = control.querySelector('input');
    inputs[field] = input;
    if (state.locked) {
      input.disabled = true;
      control.querySelector(':scope > span').append(h('span', { class: 'sd-locked' }, lockedNote));
    }
    return control;
  });
  // Things to avoid are part of the safety plan.
  const sync = () => {
    const avoid = inputs.allow_patient_anti_patterns;
    if (avoid && !(states.allow_patient_anti_patterns || {}).locked) avoid.disabled = !draft.value('require_safety_plan');
  };
  draft.onChange(sync);
  sync();
  return h('div', { style: 'display: flex; flex-direction: column; gap: 4px' }, ...rows);
}

const STUDY_NAMES = {
  study_instructions: 'Study instructions', greeting_text: 'Greeting', greeting_asset_id: 'Greeting image',
  need_help: 'Need help?', writing_indicator: 'While a reply is written', study_message: 'Home message',
  require_safety_plan: 'Safety plan', allow_patient_anti_patterns: 'Things to avoid', notebook_enabled: 'Notebook',
};

// The Home message: Markdown under Welcome on participants' Home, beside
// what they see (renderStudyMarkdown, static/js/shared.js).
function homeMessage(app, draft) {
  const text = draft.textarea('study_message', { rows: 8, class: 'sd-textarea sd-mono', 'aria-label': 'Home message',
    placeholder: 'For example: what the study is, and which exercise to start with.' });
  const preview = livePreview(draft, () => window.renderStudyMarkdown(`# Welcome\n\n${draft.value('study_message') || ''}`,
    studyMarkdownOptions(app)),
    { class: 'sd-phone-screen sd-guide-preview sd-study-preview' });
  return h('div', { class: 'sd-main', style: 'gap: 20px' },
    h('div', { style: 'flex: 1 1 300px; min-width: 0; display: flex; flex-direction: column; gap: 10px' },
      text, pictureTools(app, draft, 'study_message', text),
      help(`Shown under Welcome at the top of participants’ Home. Leave it empty for no message. ${markdownHelp(app)}`)),
    h('figure', { style: 'flex: 1 1 300px; margin: 0; display: flex; flex-direction: column; gap: 8px' },
      h('figcaption', { class: 'sd-help', style: 'margin: 0; font-weight: 600' }, 'What participants see'),
      h('div', { class: 'sd-phone' }, preview)));
}

// What participants see while a reply is written (static/participant/writing.js).
const WRITING = [
  ['dots', 'Bouncing dots'],
  ['pencil', 'A pencil drawing a line'],
  ['robot', 'A little robot writing'],
  ['scribble', 'Handwriting, with a pencil on the picture'],
];

// The four, each as participants see it, in their colors. The sample writer
// is the researcher's first character; without one, as in a chat with no
// characters.
function writingChooser(app, draft) {
  const W = window.ClozeWriting;
  const sample = app.speakers[0];
  const writer = sample ? { name: sample.name, image: sample.picture ? sample.picture.thumb_url : null,
    initial: sample.name.slice(0, 1).toUpperCase() } : null;
  const current = draft.value('writing_indicator');
  return h('div', { class: 'sd-writing', role: 'radiogroup', 'aria-label': 'While a reply is written' },
    WRITING.map(([value, label]) => {
      const screen = h('div', { class: 'sd-writing-screen' });
      if (W) {
        const picture = W.picture(value, writer);
        const words = h('span', { class: 'sd-writing-words' }, writer ? [h('strong', {}, writer.name), ' is writing'] : 'Writing a reply');
        screen.append(picture
          ? h('div', { class: 'sd-writing-row' }, picture, h('div', { class: 'sd-writing-col' }, words, W.animation(value)))
          : h('div', { class: 'sd-writing-row sd-writing-inline' }, W.animation(value), words));
      }
      return h('label', { class: 'sd-writing-option' },
        h('input', { type: 'radio', name: 'writing_indicator', value, checked: value === current,
          onchange: () => draft.set('writing_indicator', value) }),
        screen,
        h('span', { class: 'sd-writing-label' }, label));
    }));
}

export function renderStudy(app) {
  const flags = app.flags;
  const draft = new Draft(app, 'study', {
    study_instructions: flags.system_context_override || '',
    greeting_text: flags.greeting_text || '',
    greeting_asset_id: flags.greeting_asset ? flags.greeting_asset.id : null,
    need_help: flags.need_help || null,
    writing_indicator: flags.writing_indicator || 'dots',
    study_message: flags.study_message || '',
    // A switch the admin decides starts at the admin's choice, so it isn't sent.
    ...Object.fromEntries(FEATURES.map(([field]) => {
      const state = (flags.study_features || {})[field] || { on: true, effective: true };
      return [field, state.locked ? state.effective : state.on];
    })),
  });

  async function save() {
    const fields = draft.fields;
    const report = await get(`/api/provider/study/reach?fields=${fields.join(',')}`);
    if (!await confirmChanges('Save study settings?', null, reachItems(report, STUDY_NAMES))) return;
    const body = {};
    if ('study_instructions' in draft.edits) body.system_context_override = draft.value('study_instructions');
    for (const f of ['greeting_text', 'greeting_asset_id', 'need_help', 'writing_indicator', 'study_message',
      ...FEATURES.map(([field]) => field)]) if (f in draft.edits) body[f] = draft.value(f);
    try {
      await api('PUT', '/api/provider/my-flags', body);
      draft.discard();
      await app.reload('flags', 'study');
      toast('Saved');
      app.render();
    } catch (e) { toast(e.message); }
  }

  const turns = flags.max_turns_per_conversation;
  return h('div', { class: 'sd-wide' },
    h('div', {}, h('p', { class: 'sd-kicker' }, 'Every exercise in this study'), h('h2', { class: 'sd-h' }, 'Study settings')),
    h('div', { class: 'sd-form' },
      row('Home message', homeMessage(app, draft)),
      row('Study pages', pagesList(app)),
      row('Study instructions',
        draft.textarea('study_instructions', { rows: 8, 'aria-label': 'Study instructions',
          placeholder: 'What the AI should know about this study, for every exercise. Leave empty to use Cloze’s default.' }),
        help('Added to what the AI is told in every exercise, after Cloze’s safety rules and your persona. Fixed when a conversation starts.')),
      row('Greeting', greetingFields(app, draft, 'Send a message to get started.', 'Cloze’s default icon')),
      row('Need help?', needHelpEditor(draft, 'need_help'),
        help('What each exercise shows unless it has its own.')),
      row('While a reply is written', writingChooser(app, draft),
        help('What participants see while a reply is being written, in every exercise. With characters, it’s next to the main character’s picture.')),
      row('Participants', featureSwitches(app, draft)),
      row('Length', h('p', { style: 'margin: 0; padding-top: 9px' },
        turns ? `${count(turns, 'turn')} per conversation, unless an exercise sets its own.` : 'No limit, unless an exercise sets its own.'),
      help('Your account’s limit is set by your admin.'))),
    draft.saveBar(save));
}

// ── A group ─────────────────────────────────────────────────────

const GROUP_NAMES = { name: 'Name', description: 'Description', start_day: 'First day', end_day: 'Last day',
  cadence_days: 'How often', cycle_count: 'How many times', delete: 'Delete this group' };

export function renderGroup(app, group) {
  const t = group.timing;
  const draft = new Draft(app, `group:${group.id}`, {
    name: group.name, description: group.description || '',
    start_day: t.start_day ?? null, end_day: t.end_day ?? null,
    cadence_days: t.cadence_days ?? null, cycle_count: t.cycle_count ?? null,
  });

  async function save() {
    const fields = draft.fields;
    const report = await get(`/api/provider/phases/${group.id}/reach?fields=${fields.join(',')}`);
    if (!await confirmChanges(`Save ${group.name}?`, null, reachItems(report, GROUP_NAMES))) return;
    try {
      const phase = {};
      for (const f of ['name', 'description', 'start_day', 'end_day']) {
        if (f in draft.edits) phase[f] = draft.value(f) === '' ? null : draft.value(f);
      }
      if (phase.name !== undefined && phase.name === null) throw new Error('Give the group a name.');
      if (Object.keys(phase).length) await api('PUT', `/api/provider/phases/${group.id}`, phase);
      const flow = {};
      for (const f of ['cadence_days', 'cycle_count']) if (f in draft.edits) flow[f] = draft.value(f);
      if (Object.keys(flow).length) await api('PUT', `/api/provider/flows/${group.flow_id}`, flow);
      draft.discard();
      await app.reload('study');
      toast('Saved');
      app.render();
    } catch (e) { toast(e.message); }
  }

  const number = (field, label, min) => h('input', { type: 'number', class: 'sd-input', style: 'width: 96px', min,
    value: draft.value(field) ?? '', 'aria-label': label,
    oninput: (e) => draft.set(field, e.target.value === '' ? null : Number(e.target.value)) });

  let timing;
  if (t.kind === 'days') {
    timing = h('div', {},
      h('span', { style: 'display: flex; flex-wrap: wrap; gap: 10px; align-items: center' },
        'From day', number('start_day', 'First day', 0), 'to day', number('end_day', 'Last day', 1)),
      help('Counted from the day each participant joins. Leave the last day empty for no end.'));
  } else if (t.kind === 'repeat') {
    timing = h('div', {},
      h('span', { style: 'display: flex; flex-wrap: wrap; gap: 10px; align-items: center' },
        'Every', number('cadence_days', 'How often, in days', 1), 'days,', number('cycle_count', 'How many times', 1), 'times'),
      help('Each time is a new copy of the group’s exercises, open until the next one.'));
  } else {
    timing = h('p', { style: 'margin: 0; padding-top: 9px' }, 'From the start: available as soon as a participant joins, and stays available.');
  }

  return h('div', { class: 'sd-wide' },
    h('div', {}, h('p', { class: 'sd-kicker' }, `Group · ${group.when}`),
      h('h2', { class: 'sd-h' }, group.name),
      h('p', { class: 'sd-sub' }, `${count(group.participants, 'participant')} ${group.participants === 1 ? 'has' : 'have'} this group · ${count(group.under_way, 'conversation')} under way`)),
    hiddenNotice(app, 'group', group),
    h('div', { class: 'sd-form' },
      row('Participants', ...visibilityRow(app, 'group', group)),
      row('Name', draft.input('name', { maxlength: 200, 'aria-label': 'Name' }),
        help('Participants see this name on their home page and menu.')),
      row('Description', draft.textarea('description', { rows: 2, maxlength: 300, 'aria-label': 'Description' }),
        help('The line under the name on the group’s card.')),
      row('When it’s available', timing,
        help('Changing this reaches participants who join after you save.')),
      row('Order', groupOrder(app, group)),
      row('Delete', h('button', { type: 'button', class: 'sd-btn sd-btn-danger', onclick: () => deleteGroup(app, group) },
        'Delete this group'), help('Participants who have it stop seeing it. Their conversations stay in your data.'))),
    draft.saveBar(save));
}

function groupOrder(app, group) {
  if (!group.can_move) return h('p', { class: 'sd-help', style: 'margin: 0; padding-top: 9px' }, 'This group is the only one of its kind, so it has no order to change.');
  const siblings = app.study.groups.filter((g) => g.flow_id === group.flow_id);
  const i = siblings.findIndex((g) => g.id === group.id);
  const move = async (by) => {
    const ids = siblings.map((g) => g.id);
    [ids[i], ids[i + by]] = [ids[i + by], ids[i]];
    try {
      await api('PUT', `/api/provider/flows/${group.flow_id}/phase-order`, { phase_ids: ids });
      await app.reload('study');
      toast('Moved. Participants’ menus follow at once.');
      app.render();
    } catch (e) { toast(e.message); }
  };
  return h('span', { style: 'display: flex; gap: 8px' },
    h('button', { type: 'button', class: 'sd-btn', disabled: i === 0, onclick: () => move(-1) }, 'Move up'),
    h('button', { type: 'button', class: 'sd-btn', disabled: i === siblings.length - 1, onclick: () => move(1) }, 'Move down'));
}

async function deleteGroup(app, group) {
  const report = await get(`/api/provider/phases/${group.id}/reach?fields=delete`);
  const items = reachItems(report, { delete: `Delete ${group.name} and its ${count(group.exercises.length, 'exercise')}` });
  if (!await confirmChanges('Delete this group?', null, items, 'Delete', true)) return;
  try {
    await api('DELETE', `/api/provider/phases/${group.id}`);
    delete app.drafts[`group:${group.id}`];
    await app.reload('study');
    toast('Deleted');
    app.go('#study');
  } catch (e) { toast(e.message); }
}

// ── A new group ─────────────────────────────────────────────────

export function renderAddGroup(app) {
  const state = { name: '', kind: 'start', start_day: 7, end_day: 14, cadence_days: 7, cycle_count: 4 };
  const errorBox = h('div', {});
  const timingBox = h('div', {});
  const number = (field, label, min) => h('input', { type: 'number', class: 'sd-input', style: 'width: 96px', min,
    value: state[field], 'aria-label': label, oninput: (e) => { state[field] = e.target.value === '' ? null : Number(e.target.value); } });

  function drawTiming() {
    const choose = (kind) => { state.kind = kind; drawTiming(); };
    let detail;
    if (state.kind === 'days') {
      detail = h('span', { style: 'display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin-top: 12px' },
        'From day', number('start_day', 'First day', 0), 'to day', number('end_day', 'Last day', 1));
    } else if (state.kind === 'repeat') {
      detail = h('span', { style: 'display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin-top: 12px' },
        'Every', number('cadence_days', 'How often, in days', 1), 'days,', number('cycle_count', 'How many times', 1), 'times');
    }
    timingBox.replaceChildren(
      seg([['start', 'From the start'], ['days', 'On certain days'], ['repeat', 'Repeating']], state.kind, choose, 'When it’s available'),
      detail || '',
      help(state.kind === 'start' ? 'Available as soon as a participant joins, and stays available.'
        : state.kind === 'days' ? 'Counted from the day each participant joins.'
          : 'A new copy of the group’s exercises each time, open until the next one.'),
      state.kind === 'start' ? note('Participants already in the study get it once it has an exercise and you show it.')
        : note('Only participants who join the study after you add it get this group.'));
  }
  drawTiming();

  async function create() {
    const timing = { kind: state.kind };
    if (state.kind === 'days') Object.assign(timing, { start_day: state.start_day, end_day: state.end_day });
    if (state.kind === 'repeat') Object.assign(timing, { cadence_days: state.cadence_days, cycle_count: state.cycle_count });
    try {
      // A new group starts hidden, so it can be tried with test participants first.
      const group = await api('POST', '/api/provider/study/groups', { name: state.name, timing, hidden: true });
      await app.reload('study');
      toast('Group added. It’s hidden from participants until you show it.');
      app.go(`#group/${group.id}`);
    } catch (e) {
      errorBox.replaceChildren(h('p', { class: 'sd-error', role: 'alert' }, e.message));
    }
  }

  return h('div', { class: 'sd-wide' },
    h('div', {}, h('p', { class: 'sd-kicker' }, 'New group'), h('h2', { class: 'sd-h' }, 'Add a group')),
    h('div', { class: 'sd-form' },
      row('Name', h('input', { type: 'text', class: 'sd-input', maxlength: 200, 'aria-label': 'Name',
        placeholder: 'For example: Getting started', oninput: (e) => { state.name = e.target.value; } })),
      row('When it’s available', timingBox),
      row('Participants', help('A new group starts hidden: only your test participants see it until you show it.'))),
    errorBox,
    h('div', { class: 'sd-savebar' },
      h('button', { type: 'button', class: 'sd-btn sd-btn-primary', onclick: create }, 'Add group'),
      h('a', { class: 'sd-link', href: '#study' }, 'Cancel')));
}
