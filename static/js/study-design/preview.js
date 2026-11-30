// Preview: a still picture of the participant's empty chat beside the exact
// text the AI is told, both from the exercise's unsaved edits. Live replies
// come with Try it, later.
import { api, avatar, h, help } from './ui.js';

const SOURCE_NAMES = { cloze: 'Cloze', settings: 'Settings', study: 'This study', exercise: 'This exercise', participant: 'Participant' };

export function renderPreview(app, id) {
  const found = app.exercise(id);
  if (!found) return h('p', { class: 'sd-error' }, 'This exercise has been deleted.');
  const { exercise } = found;
  // Unsaved edits from the exercise's tabs, over its saved values.
  const edits = Object.assign({}, ...['basics', 'characters', 'guide', 'ai'].map((t) => app.drafts[`${id}:${t}`] || {}));
  const value = (f, saved) => (f in edits ? edits[f] : saved);

  const greetingText = value('greeting_text', exercise.greeting_text) || app.flags.greeting_text || 'Send a message to get started.';
  const imageId = value('greeting_asset_id', exercise.greeting_asset && exercise.greeting_asset.id);
  const image = (imageId && app.media.find((m) => m.id === imageId)) || (!imageId && app.flags.greeting_asset) || null;
  const castIds = value('speaker_ids', exercise.speaker_ids) || [];
  const cast = castIds.map((cid) => app.speakers.find((s) => s.id === cid)).filter(Boolean);
  const mode = value('need_help_mode', exercise.need_help_mode) || 'default';
  const needHelp = mode === 'off' ? null : (mode === 'custom' ? value('need_help', exercise.need_help) : app.flags.need_help);

  const phone = h('div', { class: 'sd-phone' },
    h('div', { class: 'sd-phone-screen' },
      cast.length ? h('div', { class: 'sd-cast' }, cast.map((s) => h('span', { style: 'display: flex; flex-direction: column; align-items: center; gap: 4px; font-size: 12px' }, avatar(s), s.name))) : null,
      image ? h('img', { src: image.url || `/media/${image.id}`, alt: image.alt_text || '' }) : null,
      h('p', { style: 'margin: 0; font-size: 15px' }, greetingText),
      needHelp ? h('p', { class: 'sd-note', style: 'text-align: left' }, h('span', {}, needHelp.heading || 'Stuck on this exercise?')) : null,
      h('div', { style: 'margin-top: auto; width: 100%; box-sizing: border-box; padding: 10px 12px; border: 1px solid var(--sd-field); border-radius: 18px; color: var(--sd-muted); font-size: 13px; text-align: left' }, 'Type a message…')));

  const layers = h('div', {}, help('Working out what the AI is told…'));
  const unsaved = {};
  for (const f of ['system_prompt_id', 'custom_system_prompt', 'guide_id', 'guide_to_model']) if (f in edits) unsaved[f] = edits[f];
  api('POST', `/api/provider/chats/${id}/prompt-preview`, unsaved).then((result) => {
    const words = result.sections.reduce((n, s) => n + s.text.split(/\s+/).length, 0);
    layers.replaceChildren(
      h('p', { class: 'sd-sub' }, `About ${words} words, in ${result.sections.length} parts.`),
      ...result.sections.map((s) => h('section', { style: 'margin-top: 16px' },
        h('p', { style: 'display: flex; gap: 10px; align-items: center; margin: 0 0 6px; font-weight: 600' }, s.label,
          h('span', { class: 'sd-tag', 'data-source': s.source }, SOURCE_NAMES[s.source] || s.source)),
        h('pre', { class: 'sd-mono', style: 'margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; padding: 12px; border: 1px solid var(--sd-rule); border-radius: 12px' }, s.text))),
      result.clinical ? help('A participant with an approved safety plan also gets it, after the parts above (before the guide).') : null);
  }).catch((e) => layers.replaceChildren(h('p', { class: 'sd-error' }, e.message)));

  return h('div', { class: 'sd-wide' },
    h('a', { class: 'sd-link', href: `#exercise/${id}/basics`, style: 'align-self: flex-start' }, `← ${exercise.title}`),
    h('div', {}, h('h2', { class: 'sd-h' }, `Preview: ${exercise.title}`),
      h('p', { class: 'sd-sub' }, Object.keys(edits).length ? 'Includes your unsaved edits.' : 'As saved.')),
    h('div', { class: 'sd-main' },
      h('figure', { style: 'flex: 0 1 360px; margin: 0; display: flex; flex-direction: column; gap: 8px' },
        h('figcaption', { class: 'sd-help', style: 'margin: 0; font-weight: 600' }, 'What the participant sees before they write'), phone),
      h('section', { style: 'flex: 999 1 420px; min-width: 0' },
        h('h3', { style: 'margin: 0 0 4px; font-size: 20px' }, 'What the AI is told'), layers)));
}
