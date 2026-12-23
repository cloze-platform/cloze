// An exercise's panel: Basics, Characters, Guide and help, AI, Advanced.
// Each tab keeps its own unsaved edits and has its own Save, which shows who
// each change reaches before anything is saved.
import { api, confirmChanges, count, get, h, help, note, reachItems, row, seg, toast } from './ui.js';
import { Draft, greetingFields } from './form.js';
import { charactersTab } from './characters.js';
import { guideTab } from './guide.js';
import { hiddenNotice, visibilityRow } from './visibility.js';

export const TABS = [['basics', 'Basics'], ['characters', 'Characters'], ['guide', 'Guide and help'], ['ai', 'AI'],
  ['advanced', 'Advanced']];

export const FIELD_NAMES = {
  title: 'Title', purpose: 'Purpose', greeting_text: 'Greeting', greeting_asset_id: 'Greeting image',
  speaker_ids: 'Characters', main_speaker_id: 'Unnamed lines', guide_id: 'Guide', guide_opens_on_start: 'Open the guide when the chat starts',
  guide_to_model: 'Let the AI read the guide', guide_text: 'The guide’s text', need_help_mode: 'Need help?', need_help: 'Need help?',
  model_id: 'Model', system_prompt_id: 'Exercise instructions', custom_system_prompt: 'Exercise instructions',
  max_messages: 'Length', final_phrase: 'Final message', order_index: 'Order', delete: 'Delete this exercise',
};

// What a tab's draft starts from: the exercise's saved values, as the API takes them.
function original(exercise) {
  return {
    title: exercise.title, purpose: exercise.purpose || '',
    greeting_text: exercise.greeting_text || '', greeting_asset_id: exercise.greeting_asset ? exercise.greeting_asset.id : null,
    speaker_ids: exercise.speaker_ids, main_speaker_id: exercise.main_speaker_id,
    guide_id: exercise.guide_id, guide_opens_on_start: exercise.guide_opens_on_start, guide_to_model: exercise.guide_to_model,
    need_help_mode: exercise.need_help_mode, need_help: exercise.need_help,
    model_id: exercise.model_id, system_prompt_id: exercise.system_prompt_id,
    custom_system_prompt: exercise.custom_system_prompt || '', max_messages: exercise.max_messages,
    final_phrase: exercise.final_phrase || '',
  };
}

export function renderExercise(app, found, tab) {
  const { exercise, group } = found;
  if (!TABS.some(([key]) => key === tab)) tab = 'basics';
  const draft = new Draft(app, `${exercise.id}:${tab}`, original(exercise));

  // Save the draft's exercise fields (and anything extra the tab adds),
  // after confirming who each change reaches.
  async function saveChat(extraItems, before) {
    const fields = draft.fields.filter((f) => !f.startsWith('_'));
    const items = [];
    if (fields.length) {
      const path = `/api/provider/chats/${exercise.id}/reach?fields=${fields.join(',')}`;
      // A new final message is sent too: the report counts the conversations that already have it.
      try {
        const report = fields.includes('final_phrase')
          ? await api('POST', path, { final_phrase: draft.value('final_phrase') }) : await get(path);
        items.push(...reachItems(report, FIELD_NAMES));
      } catch (e) {
        toast(e.message);
        return false;
      }
    }
    items.push(...(extraItems || []));
    const intro = `${count(exercise.participants, 'participant')} ${exercise.participants === 1 ? 'has' : 'have'} this exercise · ${count(exercise.under_way, 'conversation')} under way.`;
    if (!await confirmChanges(`Save ${exercise.title}?`, intro, items)) return false;
    try {
      const body = {};
      for (const f of fields) body[f] = draft.value(f);
      // Values the tab works out while saving (new characters' ids) win.
      if (before) Object.assign(body, await before());
      if ('purpose' in body && body.purpose === '') body.purpose = null;
      if (Object.keys(body).length) await api('PUT', `/api/provider/chats/${exercise.id}`, body);
      draft.discard();
      await app.reload('study', 'speakers', 'guides');
      toast('Saved');
      app.render();
      return true;
    } catch (e) {
      toast(e.message);
      return false;
    }
  }

  const ctx = { app, exercise, group, draft, saveChat };
  const blocking = exercise.problems.filter((p) => p.blocking);
  const warnings = exercise.problems.filter((p) => !p.blocking);
  let body;
  if (tab === 'characters') body = charactersTab(ctx);
  else if (tab === 'guide') body = guideTab(ctx);
  else if (tab === 'ai') body = aiTab(ctx);
  else if (tab === 'advanced') body = advancedTab(ctx);
  else body = basicsTab(ctx);

  return h('div', { class: 'sd-wide', style: 'gap: 18px' },
    h('div', { style: 'display: flex; flex-direction: column; gap: 6px' },
      h('p', { class: 'sd-kicker' }, `${group.name} · ${group.when}`),
      h('h2', { class: 'sd-h' }, exercise.title),
      h('p', { class: 'sd-sub' }, `${count(exercise.participants, 'participant')} ${exercise.participants === 1 ? 'has' : 'have'} this exercise · ${count(exercise.under_way, 'conversation')} under way`)),
    hiddenNotice(app, 'exercise', exercise, group),
    blocking.length ? note(`Not ready, so participants who haven’t started it don’t see it. ${blocking.map((p) => p.message).join(' ')}`, true) : null,
    warnings.length ? note(warnings.map((p) => p.message).join(' '), true) : null,
    h('div', { class: 'sd-tabs', role: 'tablist', 'aria-label': 'Exercise settings', style: 'border-bottom: 1px solid var(--sd-rule); gap: 18px' },
      TABS.map(([key, label]) => {
        const unsaved = Object.keys(app.drafts[`${exercise.id}:${key}`] || {}).length > 0;
        return h('a', { class: 'sd-tab', role: 'tab', href: `#exercise/${exercise.id}/${key}`, 'aria-selected': String(key === tab) },
          label + (unsaved ? ' •' : ''));
      })),
    body);
}

// ── Basics ──────────────────────────────────────────────────────

function basicsTab({ app, exercise, group, draft, saveChat }) {
  return h('div', {},
    h('div', { class: 'sd-form' },
      row('Title', draft.input('title', { maxlength: 200, 'aria-label': 'Title' })),
      row('Purpose', draft.textarea('purpose', { rows: 2, maxlength: 2000, 'aria-label': 'Purpose' }),
        help('Shown to participants under the title.')),
      row('Greeting', greetingFields(app, draft, app.flags.greeting_text || 'Your study’s greeting', 'The study’s greeting image'),
        help('Leave empty to use the study’s greeting.')),
      row('Participants', ...visibilityRow(app, 'exercise', exercise, group)),
      row('Who has it', h('p', { style: 'margin: 0; padding-top: 9px' },
        `Everyone in ${group.name}: ${count(exercise.participants, 'participant')} now.`))),
    draft.saveBar(() => saveChat()));
}

// ── AI ──────────────────────────────────────────────────────────

function aiTab(ctx) {
  const { app, exercise, draft, saveChat } = ctx;
  const models = app.study.models.slice();
  if (!models.some((m) => m.id === exercise.model_id)) models.push({ id: exercise.model_id, name: `${exercise.model_name} (not available)` });
  const modelSelect = h('select', { class: 'sd-select sd-narrow', 'aria-label': 'Model',
    onchange: (e) => draft.set('model_id', Number(e.target.value)) },
  models.map((m) => h('option', { value: m.id, selected: m.id === draft.value('model_id') }, m.name)));

  // Exercise instructions: written here, or one of the saved prompts (with
  // any text written here added after it).
  const instructions = h('div', {});
  let current = draft.value('system_prompt_id') ? 'saved' : 'write';
  function drawInstructions() {
    const parts = [seg([['write', 'Write them here'], ['saved', 'Use a saved prompt']], current, (m) => {
      current = m;
      if (m === 'write') draft.set('system_prompt_id', null);
      drawInstructions();
    }, 'Exercise instructions')];
    if (current === 'saved') {
      const prompts = app.prompts.slice();
      const chosen = draft.value('system_prompt_id');
      if (chosen && !prompts.some((p) => p.id === chosen)) prompts.push({ id: chosen, name: exercise.system_prompt_name || 'Your current prompt' });
      parts.push(h('div', { style: 'margin-top: 12px' }, h('select', { class: 'sd-select', 'aria-label': 'Saved prompt',
        onchange: (e) => draft.set('system_prompt_id', e.target.value ? Number(e.target.value) : null) },
      h('option', { value: '' }, 'Choose a saved prompt'),
      prompts.map((p) => h('option', { value: p.id, selected: p.id === chosen }, p.name)))));
      parts.push(h('div', { style: 'margin-top: 12px' },
        h('label', { class: 'sd-help', style: 'display: block; margin-bottom: 6px' }, 'Text added after it (optional)'),
        draft.textarea('custom_system_prompt', { rows: 4, class: 'sd-textarea sd-mono', 'aria-label': 'Text added after the saved prompt' })));
      parts.push(help('Saved prompts are kept in Settings, so one prompt can serve several exercises.'));
    } else {
      parts.push(h('div', { style: 'margin-top: 12px' },
        draft.textarea('custom_system_prompt', { rows: 12, class: 'sd-textarea sd-mono', 'aria-label': 'Exercise instructions',
          placeholder: 'What the AI should do in this exercise. If it has characters, name them and say how to write each line.' })));
    }
    instructions.replaceChildren(...parts);
  }
  drawInstructions();

  const turns = app.flags.max_turns_per_conversation;
  const length = h('span', { style: 'display: flex; flex-wrap: wrap; gap: 10px; align-items: center' },
    h('input', { type: 'number', class: 'sd-input', style: 'width: 96px', min: 1, max: 1000, 'aria-label': 'Length in turns',
      value: draft.value('max_messages') ?? '', oninput: (e) => draft.set('max_messages', e.target.value === '' ? null : Number(e.target.value)) }),
    'turns');

  const missing = note('These words aren’t in the exercise’s instructions, so the AI may never send them and chats may not finish.', true);
  missing.classList.add('sd-hidden');
  missing.setAttribute('role', 'status');
  const layers = h('div', {}, h('p', { class: 'sd-help' }, 'Working out what the AI is told…'));
  let timer = null;
  const refresh = () => { clearTimeout(timer); timer = setTimeout(() => drawLayers(app, exercise, draft, layers, missing), 400); };
  draft.onChange(refresh);
  drawLayers(app, exercise, draft, layers, missing);

  return h('div', {},
    h('div', { class: 'sd-form' },
      row('Model', modelSelect),
      row('Exercise instructions', instructions),
      row('Length', length, help(turns ? `Leave empty to use your account’s limit: ${count(turns, 'turn')}.` : 'Leave empty for no limit.')),
      row('Final message', draft.input('final_phrase', { maxlength: 200, 'aria-label': 'Final message' }), missing,
      help('Words from the message the AI ends this exercise with, like “you’re done with the chat exercise”. When a reply has them, the exercise shows as finished and the participant can’t send more messages.'),
      help('Use words the AI says only at the end. The wording has to match; capitals, bold and punctuation around it don’t. Leave empty if chats don’t end this way.')),
      row('What the AI is told', layers)),
    help('The model, instructions and length are fixed once a participant starts. The final message also works in conversations under way.'),
    draft.saveBar(() => saveChat()));
}

const SOURCE_NAMES = { cloze: 'Cloze', settings: 'Settings', study: 'This study', exercise: 'This exercise', participant: 'Participant' };

// missing: the note shown when the final message isn't in the instructions.
async function drawLayers(app, exercise, draft, box, missing) {
  const unsaved = {};
  for (const f of ['system_prompt_id', 'custom_system_prompt', 'final_phrase']) if (f in draft.edits) unsaved[f] = draft.value(f);
  // Unsaved guide choices from the Guide and help tab count too.
  const guideEdits = app.drafts[`${exercise.id}:guide`] || {};
  for (const f of ['guide_id', 'guide_to_model']) if (f in guideEdits) unsaved[f] = guideEdits[f];
  try {
    const result = await api('POST', `/api/provider/chats/${exercise.id}/prompt-preview`, unsaved);
    missing.classList.toggle('sd-hidden', result.final_message_found !== false);
    const items = result.sections.map((s, i) => h('li', {},
      h('details', {}, h('summary', {}, h('span', {}, `${i + 1}. ${s.label}`), h('span', { class: 'sd-tag', 'data-source': s.source }, SOURCE_NAMES[s.source] || s.source)),
        h('pre', {}, s.text))));
    if (result.clinical) {
      // The safety plan comes before the guide, as in the real prompt.
      const guideAt = result.sections.findIndex((s) => s.label.startsWith('Participant support guide'));
      items.splice(guideAt < 0 ? items.length : guideAt, 0, h('li', {}, h('details', {}, h('summary', {},
        h('span', {}, 'The participant’s safety plan, when they have an approved one'),
        h('span', { class: 'sd-tag', 'data-source': 'participant' }, 'Participant')),
      h('pre', {}, 'Added for each participant from their own plan. It replaces the privacy rules for them.'))));
    }
    box.replaceChildren(h('ol', { class: 'sd-layers' }, items),
      help('In order. Open a part to read its text. The guide is listed only when “Let the AI read it” is on, in Guide and help.'));
  } catch (e) {
    box.replaceChildren(h('p', { class: 'sd-error' }, e.message));
  }
}

// ── Advanced ────────────────────────────────────────────────────

function advancedTab({ app, exercise, group }) {
  const siblings = group.exercises;
  const i = siblings.findIndex((e) => e.id === exercise.id);
  async function move(by) {
    const other = siblings[i + by];
    const report = await get(`/api/provider/chats/${exercise.id}/reach?fields=order_index`);
    if (!await confirmChanges('Change the order?', null, reachItems(report, FIELD_NAMES))) return;
    try {
      // Number them in their new order, so equal order values can't tie.
      const ids = siblings.map((e) => e.id);
      [ids[i], ids[i + by]] = [ids[i + by], ids[i]];
      for (const [index, id] of ids.entries()) await api('PUT', `/api/provider/chats/${id}`, { order_index: index });
      await app.reload('study');
      toast(`Moved ${by < 0 ? 'above' : 'below'} ${other.title}`);
      app.render();
    } catch (e) { toast(e.message); }
  }
  async function remove() {
    const report = await get(`/api/provider/chats/${exercise.id}/reach?fields=delete`);
    if (!await confirmChanges(`Delete ${exercise.title}?`, null, reachItems(report, FIELD_NAMES), 'Delete', true)) return;
    try {
      await api('DELETE', `/api/provider/chats/${exercise.id}`);
      for (const [key] of TABS) delete app.drafts[`${exercise.id}:${key}`];
      await app.reload('study', 'speakers', 'guides');
      toast('Deleted');
      app.go(`#group/${group.id}`);
    } catch (e) { toast(e.message); }
  }
  return h('div', { class: 'sd-form' },
    row('Order', h('span', { style: 'display: flex; gap: 8px' },
      h('button', { type: 'button', class: 'sd-btn', disabled: i === 0, onclick: () => move(-1) }, 'Move up'),
      h('button', { type: 'button', class: 'sd-btn', disabled: i === siblings.length - 1, onclick: () => move(1) }, 'Move down')),
    help('The order within its group.')),
    row('Delete', h('button', { type: 'button', class: 'sd-btn sd-btn-danger', onclick: remove }, 'Delete this exercise'),
      help(`${count(exercise.participants, 'participant')} ${exercise.participants === 1 ? 'has' : 'have'} this exercise. Deleting it hides it from them, and conversations under way stop. Their conversations stay in your data.`)));
}
