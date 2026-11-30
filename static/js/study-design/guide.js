// An exercise's Guide and help tab, and the guide editor. A guide is made
// and edited from the exercise and shared behind the scenes: one guide can
// serve several exercises, and an edit shows in all of them. Guides are
// long, so the editor gets the page's full width, beside what participants
// see, and has its own Save.
import { api, confirmChanges, get, h, help, note, reachItems, row, seg, toast, upload } from './ui.js';
import { Draft, needHelpEditor } from './form.js';
import { FIELD_NAMES } from './exercise.js';

let picking = false;

function words(text) {
  return (text || '').trim().split(/\s+/).filter(Boolean).length;
}

export function guideTab(ctx) {
  const { app, exercise, draft, saveChat } = ctx;
  const box = h('div', {});

  function guidePicker() {
    const current = draft.value('guide_id');
    const rows = app.guides.filter((g) => g.id !== current).map((g) => {
      const used = g.used_by || [];
      return h('div', { class: 'sd-pick-row' },
        h('span', {}, h('strong', { style: 'font-size: 14px' }, g.title), ' ',
          h('small', { class: 'sd-help', style: 'display: inline' }, used.length ? `in ${used.map((u) => u.title).join(', ')}` : 'not in any exercise')),
        h('span', { class: 'sd-card-actions' },
          h('button', { type: 'button', class: 'sd-btn', onclick: () => { draft.set('guide_id', g.id); picking = false; draw(); } }, 'Use'),
          used.length ? null : h('button', { type: 'button', class: 'sd-btn sd-btn-danger', onclick: () => deleteUnused(app, g) }, 'Delete')));
    });
    return h('div', { class: 'sd-pick', style: 'margin-top: 10px' },
      rows.length ? rows : h('p', { class: 'sd-help', style: 'margin: 4px' }, 'You have no other guides yet.'),
      h('div', {}, h('a', { class: 'sd-btn', href: `#guide/new/${exercise.id}` }, 'Write a new guide')));
  }

  function draw() {
    const guideId = draft.value('guide_id');
    const guide = app.guides.find((g) => g.id === guideId);
    let guideBlock;
    if (guide) {
      const others = (guide.used_by || []).filter((u) => u.chat_id !== exercise.id);
      guideBlock = h('div', { class: 'sd-card', style: 'grid-template-columns: minmax(0, 1fr)' },
        h('span', {}, h('strong', {}, guide.title), h('small', {}, `About ${words(guide.body_md)} words`),
          h('small', {}, others.length ? `Also in ${others.map((u) => u.title).join(', ')}` : 'Only in this exercise')),
        h('span', { class: 'sd-card-actions' },
          h('a', { class: 'sd-btn', href: `#guide/${guide.id}/${exercise.id}` }, 'Edit'),
          h('button', { type: 'button', class: 'sd-btn', 'aria-expanded': String(picking), onclick: () => { picking = !picking; draw(); } }, 'Use a different guide'),
          h('button', { type: 'button', class: 'sd-btn', onclick: () => { draft.set('guide_id', null); draw(); } }, 'Remove')));
    } else {
      guideBlock = h('div', {},
        guideId ? note('This exercise’s guide has been deleted. Choose another, or remove it.', true) : null,
        h('span', { class: 'sd-card-actions' },
          h('a', { class: 'sd-btn', href: `#guide/new/${exercise.id}` }, 'Write a guide'),
          h('button', { type: 'button', class: 'sd-btn', 'aria-expanded': String(picking), onclick: () => { picking = !picking; draw(); } }, 'Use an existing guide'),
          guideId ? h('button', { type: 'button', class: 'sd-btn', onclick: () => { draft.set('guide_id', null); draw(); } }, 'Remove') : null));
    }

    const mode = draft.value('need_help_mode') || 'default';
    const disclaimer = app.flags.safety_disclaimer_text;
    box.replaceChildren(
      h('div', { class: 'sd-form' },
        row('Guide', guideBlock, picking ? guidePicker() : null,
          help('Remove takes the guide off this exercise only.'),
          guideId ? draft.check('guide_opens_on_start', 'Open it when the chat starts', 'Otherwise participants open it from the chat’s menu.') : null,
          guideId ? draft.check('guide_to_model', 'Let the AI read it',
            'When a conversation starts, the guide is added to what the AI is told, marked as the participant’s support guide, and the conversation keeps that version. It’s sent with every message, so a long guide makes every reply cost more.') : null),
        row('Need help?',
          seg([['default', 'Use your default'], ['custom', 'Write one for this exercise'], ['off', 'Off']], mode,
            (m) => { draft.set('need_help_mode', m); draw(); }, 'Need help?'),
          mode === 'custom' ? h('div', { style: 'margin-top: 14px' }, needHelpEditor(draft, 'need_help')) : null,
          mode === 'default' ? help('Your default is set in Study settings.') : null,
          h('div', { style: 'margin-top: 14px' },
            h('p', { class: 'sd-help', style: 'margin: 0 0 6px; font-weight: 600' }, 'Safety disclaimer, the same in every exercise'),
            note(disclaimer || 'Cloze’s standard safety disclaimer.'),
            h('a', { class: 'sd-link', href: '/provider/settings' }, 'Edit in Settings')))),
      draft.saveBar(() => saveChat()));
  }
  draw();
  return box;
}

async function deleteUnused(app, guide) {
  const ok = await window.showDialog({ title: `Delete ${guide.title}?`, message: 'No exercise uses this guide, so no participant sees it.', confirmText: 'Delete', danger: true });
  if (!ok) return;
  try {
    await api('DELETE', `/api/provider/guides/${guide.id}`);
    await app.reload('guides');
    toast('Deleted');
    app.render();
  } catch (e) { toast(e.message); }
}

// ── The guide editor ────────────────────────────────────────────

export function renderGuideEditor(app, route) {
  const guide = route.id ? app.guides.find((g) => g.id === route.id) : null;
  const found = route.from ? app.exercise(route.from) : null;
  const back = found ? `#exercise/${found.exercise.id}/guide` : '#study';
  if (route.id && !guide) {
    return h('div', { class: 'sd-wide' }, h('p', { class: 'sd-error' }, 'This guide isn’t one of yours, or has been deleted.'),
      h('a', { class: 'sd-link', href: back }, 'Back'));
  }
  const draft = new Draft(app, `guide:${route.id || 'new'}:${route.from || ''}`,
    { title: guide ? guide.title : '', body_md: guide ? guide.body_md : '' });
  const others = guide ? (guide.used_by || []).filter((u) => !found || u.chat_id !== found.exercise.id) : [];

  const preview = h('div', { class: 'sd-phone-screen sd-guide-preview', style: 'justify-content: flex-start; align-items: stretch; text-align: left; min-height: 360px; display: block' });
  const drawPreview = () => {
    // The participant page's own sanitiser (static/js/shared.js).
    preview.innerHTML = window.renderGuideMarkdown(`# ${draft.value('title') || 'Untitled guide'}\n\n${draft.value('body_md') || ''}`);
  };
  draft.onChange(drawPreview);
  drawPreview();

  const body = draft.textarea('body_md', { rows: 18, class: 'sd-textarea sd-mono', 'aria-label': 'Text' });
  const insert = (asset) => {
    const tag = `![${asset.alt_text || asset.label || 'Picture'}](/media/${asset.id})`;
    const at = body.selectionStart ?? body.value.length;
    body.value = body.value.slice(0, at) + tag + body.value.slice(at);
    draft.set('body_md', body.value);
  };
  const pictures = h('select', { class: 'sd-select sd-narrow', 'aria-label': 'Add a picture from your media',
    onchange: (e) => { const a = app.media.find((m) => m.id === e.target.value); if (a) insert(a); e.target.value = ''; } },
  h('option', { value: '' }, 'Add a picture…'), app.media.map((m) => h('option', { value: m.id }, m.label || 'Image')));
  const file = h('input', { type: 'file', accept: 'image/png,image/jpeg,image/webp', class: 'sd-hidden', onchange: async (e) => {
    if (!e.target.files[0]) return;
    try { const asset = await upload(e.target.files[0]); await app.reload('media'); insert(asset); toast('Uploaded'); } catch (err) { toast(err.message); }
  } });

  async function save() {
    const changed = draft.fields;
    const items = [];
    if (guide) {
      const report = await get(`/api/provider/guides/${guide.id}/reach?fields=${changed.join(',')}`);
      const where = report.used_by.map((u) => u.title).join(', ');
      items.push(...reachItems(report, { title: 'Title', body_md: 'Text' }).map((i) => ({ ...i, what: `${i.what}${where ? ` (in ${where})` : ''}` })));
    } else {
      items.push({ what: 'New guide', reaches: 'Saved to your guides, so other exercises can use it too.' });
      if (found) {
        const report = await get(`/api/provider/chats/${found.exercise.id}/reach?fields=guide_id`);
        items.push(...reachItems(report, FIELD_NAMES).map((i) => ({ ...i, what: `The guide for ${found.exercise.title}` })));
      }
    }
    if (!await confirmChanges(guide ? `Save ${guide.title}?` : 'Save this guide?', null, items)) return;
    try {
      const payload = { title: draft.value('title'), body_md: draft.value('body_md') };
      if (guide) {
        await api('PUT', `/api/provider/guides/${guide.id}`, payload);
      } else {
        const created = await api('POST', '/api/provider/guides', payload);
        if (found) await api('PUT', `/api/provider/chats/${found.exercise.id}`, { guide_id: created.id });
      }
      draft.discard();
      if (found) delete app.drafts[`${found.exercise.id}:guide`];
      await app.reload('guides', 'study');
      toast('Saved');
      app.go(back);
    } catch (e) { toast(e.message); }
  }

  return h('div', { class: 'sd-wide' },
    h('a', { class: 'sd-link', href: back, style: 'align-self: flex-start' }, found ? `← ${found.exercise.title} · Guide and help` : '← Study settings'),
    h('div', {}, h('h2', { class: 'sd-h' }, guide ? 'Edit guide' : 'Write a guide'),
      h('p', { class: 'sd-sub' }, guide ? `Used in ${(guide.used_by || []).map((u) => u.title).join(', ') || 'no exercise yet'}`
        : found ? `For ${found.exercise.title}` : '')),
    others.length ? note(`This guide is also in ${others.map((u) => u.title).join(' and ')}, so changes show there too. Participants see them at once. Where the AI reads the guide, it gets them in conversations that start after you save.`) : null,
    h('div', { class: 'sd-main', style: 'gap: 32px' },
      h('div', { style: 'flex: 1 1 420px; min-width: 0; display: flex; flex-direction: column; gap: 14px' },
        h('label', { style: 'display: flex; flex-direction: column; gap: 6px; font-size: 14px' }, h('span', { class: 'sd-help', style: 'margin: 0' }, 'Title'),
          draft.input('title', { maxlength: 120 })),
        h('label', { style: 'display: flex; flex-direction: column; gap: 6px; font-size: 14px' }, h('span', { class: 'sd-help', style: 'margin: 0' }, 'Text'), body),
        h('span', { style: 'display: flex; flex-wrap: wrap; gap: 10px; align-items: center' }, pictures,
          h('button', { type: 'button', class: 'sd-btn', onclick: () => file.click() }, 'Upload a picture'), file),
        help('Headings, lists and bold work. Pictures come from your media, or upload one.')),
      h('figure', { style: 'flex: 1 1 340px; margin: 0; display: flex; flex-direction: column; gap: 8px' },
        h('figcaption', { class: 'sd-help', style: 'margin: 0; font-weight: 600' }, 'What participants see'),
        h('div', { class: 'sd-phone' }, preview))),
    draft.saveBar(save, guide ? 'Before saving, you’ll see who the change reaches.' : 'Saving adds it to this exercise.'));
}
