// An exercise's Characters tab. Characters are made and edited here and
// shared behind the scenes: each says which other exercises have it, and an
// edit to one shows in all of them. "Remove" takes one out of this exercise
// only; one that no exercise has can be deleted from "Add an existing
// character". The tab's one Save covers the cast and character edits.
import { api, avatar, get, h, help, note, reachItems, row, toast } from './ui.js';
import { imagePicker } from './form.js';

const open = new Set();       // cards opened for editing, by "exercise:character"
let picking = false;          // "Add an existing character" list shown
let nextNew = 1;

const SPEAKER_NAMES = { name: 'Name', role: 'Role', picture_asset_id: 'Picture' };

export function charactersTab(ctx) {
  const { app, exercise, draft, saveChat } = ctx;
  const box = h('div', {});
  const byId = Object.fromEntries(app.speakers.map((s) => [s.id, s]));

  // A character as this tab shows it: saved values with this tab's edits.
  const edits = () => draft.value('_edits') || {};
  const fresh = () => draft.value('_new') || [];
  function character(id) {
    const made = fresh().find((n) => n.key === id);
    if (made) return { ...made, id, isNew: true, used_in: [] };
    const saved = byId[id];
    if (!saved) return null;
    const e = edits()[id] || {};
    const picture = 'picture_id' in e ? app.media.find((m) => m.id === e.picture_id) || null : saved.picture;
    return { ...saved, ...e, picture };
  }
  function edit(id, field, value) {
    if (String(id).startsWith('new-')) {
      draft.set('_new', fresh().map((n) => (n.key === id ? { ...n, [field]: value } : n)));
      return;
    }
    const saved = byId[id];
    const mine = { ...(edits()[id] || {}), [field]: value };
    const savedValue = field === 'picture_id' ? (saved.picture ? saved.picture.id : null) : (saved[field] || '');
    if ((value || '') === (savedValue || '')) delete mine[field];
    const all = { ...edits(), [id]: mine };
    if (!Object.keys(mine).length) delete all[id];
    draft.set('_edits', Object.keys(all).length ? all : undefined);
  }
  const cast = () => draft.value('speaker_ids') || [];
  const setCast = (ids) => {
    draft.set('speaker_ids', ids);
    if (!ids.includes(draft.value('main_speaker_id'))) draft.set('main_speaker_id', ids[0] ?? null);
  };
  const setFresh = (list) => draft.set('_new', list.length ? list : undefined);

  // Put `to` where `from` is in the cast (or just drop `from` when `to` is
  // already there). A new character that's replaced or removed goes from
  // this tab's unsaved changes too, so Save doesn't make it anyway.
  function replace(from, to) {
    const wasMain = draft.value('main_speaker_id') === from;
    const ids = cast();
    setFresh(fresh().filter((n) => n.key !== from));
    setCast(to == null || ids.includes(to) ? ids.filter((x) => x !== from) : ids.map((x) => (x === from ? to : x)));
    if (wasMain && to != null) draft.set('main_speaker_id', to);
    open.delete(`${exercise.id}:${from}`);
  }

  // One of the researcher's characters, or another new one here, already
  // called `name`, ignoring case: replies find their character by name, so
  // names are unique.
  function namesake(id, name) {
    const wanted = (name || '').trim().toLowerCase();
    if (!wanted) return null;
    return app.speakers.find((s) => s.id !== id && s.name.toLowerCase() === wanted)
      || fresh().find((n) => n.key !== id && (n.name || '').trim().toLowerCase() === wanted) || null;
  }

  function clashNote(id, name) {
    const other = namesake(id, name);
    if (!other) return null;
    if (other.key) return note(`Another new character here is also called ${other.name.trim()}.`, true);
    const c = character(id);
    return note([`You already have a character called ${other.name}. `,
      c && c.isNew ? h('button', { type: 'button', class: 'sd-link', onclick: () => { replace(id, other.id); draw(); } },
        `Use the existing ${other.name}`) : 'Give this one another name.'], true);
  }

  function card(id, index) {
    const c = character(id);
    if (!c) return null;
    const key = `${exercise.id}:${id}`;
    const others = (c.used_in || []).filter((u) => u.chat_id !== exercise.id);
    const where = c.isNew ? 'New: saved with this tab' : others.length ? `Also in ${others.map((u) => u.title).join(', ')}` : 'Only in this exercise';
    const remove = () => { replace(id, null); draw(); };
    const move = (by) => { const ids = cast().slice(); [ids[index], ids[index + by]] = [ids[index + by], ids[index]]; setCast(ids); draw(); };

    if (!open.has(key)) {
      return h('li', { class: 'sd-card' }, avatar(c),
        h('span', {}, h('strong', {}, c.name || 'New character'), h('small', {}, c.role || 'No role yet'), h('small', {}, where)),
        h('span', { class: 'sd-card-actions' },
          h('button', { type: 'button', class: 'sd-btn', onclick: () => { open.add(key); draw(); } }, 'Edit'),
          h('button', { type: 'button', class: 'sd-btn', 'aria-label': `Move ${c.name} up`, disabled: index === 0, onclick: () => move(-1) }, '↑'),
          h('button', { type: 'button', class: 'sd-btn', 'aria-label': `Move ${c.name} down`, disabled: index === cast().length - 1, onclick: () => move(1) }, '↓'),
          h('button', { type: 'button', class: 'sd-btn', onclick: remove }, 'Remove')));
    }
    const currentPicture = c.isNew ? c.picture_id || null : ('picture_id' in (edits()[id] || {}) ? edits()[id].picture_id : (c.picture ? c.picture.id : null));
    const clash = h('div', {}, clashNote(id, c.name));
    return h('li', { class: 'sd-card sd-editing' },
      h('div', { style: 'display: flex; align-items: center; gap: 14px; justify-content: space-between' },
        h('span', { style: 'display: flex; align-items: center; gap: 14px' }, avatar(c), h('strong', {}, c.name || 'New character')),
        h('button', { type: 'button', class: 'sd-btn', onclick: () => { open.delete(key); draw(); } }, 'Done')),
      h('label', { class: 'sd-field' }, h('span', {}, 'Name'),
        h('input', { type: 'text', class: 'sd-input', maxlength: 40, value: c.name || '', placeholder: 'As the instructions write it, for example Sky',
          oninput: (e) => { edit(id, 'name', e.target.value); clash.replaceChildren(clashNote(id, e.target.value) || ''); } })),
      clash,
      h('label', { class: 'sd-field' }, h('span', {}, 'Role'),
        h('input', { type: 'text', class: 'sd-input', maxlength: 60, value: c.role || '', placeholder: 'For example: Learning alongside you',
          oninput: (e) => edit(id, 'role', e.target.value) })),
      h('div', { class: 'sd-field' }, h('span', {}, 'Picture'),
        imagePicker(app, currentPicture, (picture) => { edit(id, 'picture_id', picture); }, 'No picture: shows their initials')),
      others.length ? note(`${c.name} is also in ${others.map((u) => u.title).join(' and ')}. Changes show there too.`) : null,
      h('div', { class: 'sd-card-actions' }, h('button', { type: 'button', class: 'sd-btn', onclick: remove }, 'Remove from this exercise')));
  }

  function picker() {
    const inCast = new Set(cast());
    const rows = app.speakers.filter((s) => !inCast.has(s.id)).map((s) => {
      const used = s.used_in || [];
      return h('div', { class: 'sd-pick-row' },
        h('span', { style: 'display: flex; align-items: center; gap: 10px' }, avatar(s, true),
          h('span', {}, h('strong', { style: 'font-size: 14px' }, s.name), ' ',
            h('small', { class: 'sd-help', style: 'display: inline' }, used.length ? `in ${used.map((u) => u.title).join(', ')}` : 'not in any exercise'))),
        h('span', { class: 'sd-card-actions' },
          h('button', { type: 'button', class: 'sd-btn', onclick: () => { setCast([...cast(), s.id]); picking = false; draw(); } }, 'Add'),
          used.length ? null : h('button', { type: 'button', class: 'sd-btn sd-btn-danger', onclick: () => deleteUnused(app, s) }, 'Delete')));
    });
    return h('div', { class: 'sd-pick', style: 'margin-top: 10px' },
      rows.length ? rows : h('p', { class: 'sd-help', style: 'margin: 4px' }, 'All your characters are already in this exercise.'));
  }

  function draw() {
    const ids = cast();
    const main = draft.value('main_speaker_id');
    const members = ids.map(character).filter(Boolean);
    const sample = members.length ? h('div', { class: 'sd-note', style: 'display: block' },
      h('p', { class: 'sd-help', style: 'margin: 0 0 6px' }, 'A reply line that starts with a name shows under that character:'),
      h('p', { class: 'sd-mono', style: 'margin: 0 0 8px' }, `${members[0].name || 'Sky'}: What happens first, the thought or the feeling?`),
      h('span', { style: 'display: flex; gap: 8px; align-items: center' }, avatar(members[0], true),
        h('span', {}, 'What happens first, the thought or the feeling?'))) : null;

    box.replaceChildren(
      h('div', { class: 'sd-form' },
        row('In this exercise',
          ids.length ? h('ul', { class: 'sd-cards' }, ids.map(card)) : h('p', { class: 'sd-help', style: 'margin-top: 9px' }, 'No characters: replies show as one voice.'),
          h('div', { class: 'sd-card-actions', style: 'padding-top: 12px' },
            h('button', { type: 'button', class: 'sd-btn', onclick: () => {
              const key = `new-${nextNew++}`;
              draft.set('_new', [...fresh(), { key, name: '', role: '', picture_id: null }]);
              setCast([...cast(), key]);
              open.add(`${exercise.id}:${key}`);
              draw();
            } }, 'New character'),
            h('button', { type: 'button', class: 'sd-btn', 'aria-expanded': String(picking), onclick: () => { picking = !picking; draw(); } },
              'Add an existing character')),
          picking ? picker() : null,
          help('Remove takes a character out of this exercise only. A character you make here can be added to any of your exercises.')),
        members.length ? row('Unnamed lines', h('select', { class: 'sd-select sd-narrow', 'aria-label': 'Show lines without a name under',
          onchange: (e) => draft.set('main_speaker_id', e.target.value.startsWith('new-') ? e.target.value : Number(e.target.value)) },
        members.map((m) => h('option', { value: m.id, selected: m.id === main }, m.name || 'New character'))),
        help('Lines without a name show under this character.')) : null,
        members.length ? row('How it looks', sample,
          help('Characters change only how replies are shown. The AI isn’t told about them, so your exercise instructions need to name them and say how to write each line.')) : null),
      draft.saveBar(save));
  }

  async function save() {
    // Names the server would refuse, said before anything is saved.
    for (const made of fresh()) {
      if (!(made.name || '').trim()) { toast('Give each new character a name.'); return; }
      const other = namesake(made.key, made.name);
      if (other) {
        toast(other.key ? `Two new characters are called ${made.name.trim()}.`
          : `You already have a character called ${other.name}. Use the existing one, or give this one another name.`);
        open.add(`${exercise.id}:${made.key}`);
        draw();
        return;
      }
    }
    const extra = [];
    // Each edited character that other exercises have: who that reaches.
    for (const [id, changes] of Object.entries(edits())) {
      const fields = Object.keys(changes).map((f) => (f === 'picture_id' ? 'picture_asset_id' : f));
      const report = await get(`/api/provider/speakers/${id}/reach?fields=${fields.join(',')}`);
      const names = report.used_in.map((u) => u.title).join(', ');
      extra.push(...reachItems(report, SPEAKER_NAMES).map((item) => ({ ...item, what: `${byId[id].name}: ${item.what} (in ${names || 'no exercise yet'})` })));
    }
    for (const made of fresh()) extra.push({ what: `New character: ${made.name || '(no name)'}`, reaches: 'Saved to your characters, so other exercises can use it too.' });
    const saved = await saveChat(extra, async () => {
      const made = fresh();
      for (const n of made) {
        const created = await api('POST', '/api/provider/speakers', { name: n.name, role: n.role || null, picture_id: n.picture_id || null });
        // It's one of the researcher's characters now: if the rest of the
        // save fails, the next Save uses it instead of making it again.
        app.speakers.push(created);
        byId[created.id] = created;
        replace(n.key, created.id);
      }
      for (const [id, changes] of Object.entries(edits())) await api('PUT', `/api/provider/speakers/${id}`, changes);
      const body = {};
      if (made.length || 'speaker_ids' in draft.edits) body.speaker_ids = cast();
      if (made.length || 'main_speaker_id' in draft.edits) body.main_speaker_id = draft.value('main_speaker_id');
      return body;
    });
    if (!saved) draw();
  }

  draw();
  return box;
}

async function deleteUnused(app, speaker) {
  const ok = await window.showDialog({ title: `Delete ${speaker.name}?`, message: 'No exercise has this character, so no participant sees it. Replies already written keep their text.', confirmText: 'Delete', danger: true });
  if (!ok) return;
  try {
    await api('DELETE', `/api/provider/speakers/${speaker.id}`);
    await app.reload('speakers');
    toast('Deleted');
    app.render();
  } catch (e) { toast(e.message); }
}
