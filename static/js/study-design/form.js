// Unsaved edits and the controls shared by several panels.
import { h, help, toast, upload } from './ui.js';

function same(a, b) {
  return JSON.stringify(a ?? null) === JSON.stringify(b ?? null);
}

// One panel's unsaved edits, over the saved values (original). Kept in
// app.drafts[key], so moving to another panel and back keeps them.
export class Draft {
  constructor(app, key, original) {
    this.app = app;
    this.key = key;
    this.original = original;
    this.edits = app.drafts[key] || (app.drafts[key] = {});
    this.listeners = [];
  }

  value(field) {
    return field in this.edits ? this.edits[field] : this.original[field];
  }

  set(field, value) {
    if (same(value, this.original[field])) delete this.edits[field];
    else this.edits[field] = value;
    this.listeners.forEach((fn) => fn());
  }

  get fields() {
    return Object.keys(this.edits);
  }

  get dirty() {
    return this.fields.length > 0;
  }

  onChange(fn) {
    this.listeners.push(fn);
  }

  discard() {
    delete this.app.drafts[this.key];
  }

  // The panel's Save, enabled when there's something to save.
  saveBar(onSave, noteText) {
    const button = h('button', { type: 'button', class: 'sd-btn sd-btn-primary', onclick: async () => {
      button.disabled = true;
      try { await onSave(); } finally { button.disabled = !this.dirty; }
    } }, 'Save');
    const discard = h('button', { type: 'button', class: 'sd-link', onclick: () => {
      this.discard();
      this.app.render();
    } }, 'Undo changes');
    const sync = () => { button.disabled = !this.dirty; discard.classList.toggle('sd-hidden', !this.dirty); };
    this.onChange(sync);
    sync();
    return h('div', { class: 'sd-savebar' }, button,
      h('span', {}, noteText || 'Before saving, you’ll see who each change reaches.'), discard);
  }

  // A text field bound to a field of this draft.
  input(field, attrs) {
    return h('input', { type: 'text', class: 'sd-input', value: this.value(field) ?? '', ...attrs,
      oninput: (e) => this.set(field, e.target.value) });
  }

  textarea(field, attrs) {
    const el = h('textarea', { class: 'sd-textarea', ...attrs, oninput: (e) => this.set(field, e.target.value) });
    el.value = this.value(field) ?? '';
    return el;
  }

  check(field, label, detail) {
    return h('label', { class: 'sd-check' },
      h('input', { type: 'checkbox', role: 'switch', class: 'cz-switch', checked: Boolean(this.value(field)),
        onchange: (e) => this.set(field, e.target.checked) }),
      h('span', {}, label, detail ? h('span', {}, detail) : null));
  }
}

// Choose an image from the media library, or upload one. current: the
// public id or null. noneLabel: what "no image" means here.
export function imagePicker(app, current, onChoose, noneLabel) {
  const options = [h('option', { value: '' }, noneLabel || 'No image')];
  for (const asset of app.media) {
    options.push(h('option', { value: asset.id, selected: asset.id === current }, asset.label || asset.original_filename || 'Image'));
  }
  const select = h('select', { class: 'sd-select sd-narrow', 'aria-label': 'Image', onchange: (e) => onChoose(e.target.value || null) }, options);
  const file = h('input', { type: 'file', accept: 'image/png,image/jpeg,image/webp', class: 'sd-hidden',
    onchange: async (e) => {
      const chosen = e.target.files[0];
      if (!chosen) return;
      try {
        const asset = await upload(chosen);
        await app.reload('media');
        onChoose(asset.id);
        select.append(h('option', { value: asset.id, selected: true }, asset.label || chosen.name));
        select.value = asset.id;
        toast('Uploaded');
      } catch (err) {
        toast(err.message);
      }
    } });
  return h('span', { style: 'display: flex; flex-wrap: wrap; gap: 10px; align-items: center' },
    select, h('button', { type: 'button', class: 'sd-btn', onclick: () => file.click() }, 'Upload'), file);
}

// A greeting: text and an image, each falling back to a default.
export function greetingFields(app, draft, textLabel, imageNone) {
  return h('div', { style: 'display: flex; flex-direction: column; gap: 10px' },
    draft.input('greeting_text', { maxlength: 200, placeholder: textLabel, 'aria-label': 'Greeting text' }),
    imagePicker(app, draft.value('greeting_asset_id'), (id) => draft.set('greeting_asset_id', id), imageNone),
    help('Shown in an empty chat, above the reply box, until the participant sends their first message.'));
}

// The Need help? editor (static/js/need-help-editor.js), bound to a draft field.
export function needHelpEditor(draft, field) {
  const box = h('div', { 'data-need-help-editor': '' });
  box.innerHTML = window.NeedHelpEditor.html(draft.value(field),
    'w-full rounded-lg border border-stone-200 px-2 py-1.5 text-sm', { preview: 'below' });
  const read = () => draft.set(field, window.NeedHelpEditor.read(box));
  box.addEventListener('input', read);
  box.addEventListener('change', read);
  return box;
}

// Add a picture to a Markdown text field at the cursor: one from the media
// library, or a new upload. It's written as ![description](/media/<id>), the
// one form the server accepts for images (services/researcher_markdown.py).
// The sizes a picture can be added at. The size goes in quotes after its link
// (pictureSize in static/js/shared.js).
const PICTURE_SIZES = [['', 'As uploaded'], ['small', 'Small'], ['medium', 'Medium'], ['large', 'Large'],
  ['full', 'Full width'], ['custom', 'Custom…']];

export const PICTURE_HELP = 'To size a picture already in the text, put small, medium, large, full, or a width '
  + 'and height in pixels in quotes after its link, like ![Sky](/media/… "300x200").';

export function pictureTools(app, draft, field, textarea) {
  const number = (label) => h('input', { type: 'number', min: 16, max: 2000, step: 1, inputmode: 'numeric',
    class: 'sd-input', style: 'width: 92px', placeholder: label, 'aria-label': `${label} in pixels` });
  const width = number('Width');
  const height = number('Height');
  const custom = h('span', { class: 'sd-hidden', style: 'display: inline-flex; gap: 6px; align-items: center' },
    width, '×', height, 'px');
  const size = h('select', { class: 'sd-select', style: 'width: auto', 'aria-label': 'Size of the picture',
    onchange: () => custom.classList.toggle('sd-hidden', size.value !== 'custom') },
  PICTURE_SIZES.map(([value, label]) => h('option', { value }, label)));
  // The size to write, '' for none, or null when Custom… isn't a size.
  const chosen = () => {
    if (size.value !== 'custom') return size.value;
    const text = `${width.value.trim()}${height.value.trim() ? `x${height.value.trim()}` : ''}`;
    return text && window.pictureSize(text) ? text : null;
  };
  const insert = (asset) => {
    const sized = chosen();
    if (sized === null) {
      toast('Give a width, a height or both, from 16 to 2,000 pixels.');
      return;
    }
    const tag = `![${asset.alt_text || asset.label || 'Picture'}](/media/${asset.id}${sized ? ` "${sized}"` : ''})`;
    const at = textarea.selectionStart ?? textarea.value.length;
    textarea.value = textarea.value.slice(0, at) + tag + textarea.value.slice(at);
    draft.set(field, textarea.value);
  };
  const pictures = h('select', { class: 'sd-select sd-narrow', 'aria-label': 'Add a picture from your media',
    onchange: (e) => { const a = app.media.find((m) => m.id === e.target.value); if (a) insert(a); e.target.value = ''; } },
  h('option', { value: '' }, 'Add a picture…'), app.media.map((m) => h('option', { value: m.id }, m.label || 'Image')));
  const file = h('input', { type: 'file', accept: 'image/png,image/jpeg,image/webp', class: 'sd-hidden', onchange: async (e) => {
    if (!e.target.files[0]) return;
    try { const asset = await upload(e.target.files[0]); await app.reload('media'); insert(asset); toast('Uploaded'); } catch (err) { toast(err.message); }
  } });
  return h('span', { style: 'display: flex; flex-wrap: wrap; gap: 10px; align-items: center' },
    h('span', { class: 'sd-help', style: 'margin: 0' }, 'Size'), size, custom, pictures,
    h('button', { type: 'button', class: 'sd-btn', onclick: () => file.click() }, 'Upload a picture'), file);
}

// What participants see, drawn again whenever the draft changes, by the
// participant page's own renderer (static/js/shared.js). draw() returns
// sanitized HTML as a string, or a node.
export function livePreview(draft, draw, attrs) {
  const preview = h('div', attrs);
  const paint = () => {
    const out = draw();
    if (typeof out === 'string') preview.innerHTML = out; else preview.replaceChildren(out);
  };
  draft.onChange(paint);
  paint();
  return preview;
}
