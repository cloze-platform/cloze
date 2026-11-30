// Small helpers for the Study Design screen: API calls, building elements,
// the save confirmation, and short notices. No framework, no build step.

export async function api(method, url, body) {
  const options = { method, headers: {} };
  if (body !== undefined) {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  } else if (method !== 'GET') {
    // The server takes state-changing API calls only as JSON (csrf_protect).
    options.headers['Content-Type'] = 'application/json';
    options.body = '{}';
  }
  const resp = await fetch(url, options);
  let data = null;
  try { data = await resp.json(); } catch (e) { data = null; }
  if (!resp.ok) {
    const error = new Error((data && data.error) || 'Something went wrong. Please try again.');
    error.status = resp.status;
    throw error;
  }
  return data;
}

export const get = (url) => api('GET', url);

export async function upload(file, label, alt) {
  const form = new FormData();
  form.append('file', file);
  form.append('label', label || file.name.replace(/\.[^.]+$/, ''));
  form.append('alt_text', alt || '');
  // The header marks this as our own page's request (see csrf_protect).
  const resp = await fetch('/api/provider/media', { method: 'POST', headers: { 'X-Requested-With': 'fetch' }, body: form });
  const data = resp.status === 413 ? { error: 'That image is over 10 MB.' } : await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.error || 'The upload failed.');
  return data;
}

// h('button', {class: 'sd-btn', onclick: fn}, 'Save'): an element. Attributes
// named on* become listeners; null and false attributes are left out; text
// children are added as text, never as HTML.
export function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key.startsWith('on') && typeof value === 'function') el.addEventListener(key.slice(2), value);
    else if (key === 'value') el.value = value;
    else if (key === 'checked') el.checked = Boolean(value);
    else el.setAttribute(key, value === true ? '' : String(value));
  }
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

export function count(n, one, many) {
  return `${n} ${n === 1 ? one : (many || one + 's')}`;
}

export function initials(name) {
  return (name || '?').trim().slice(0, 2);
}

export function avatar(speaker, small) {
  const cls = 'sd-avatar' + (small ? ' sd-avatar-sm' : '');
  if (speaker && speaker.picture) {
    return h('img', { class: cls, src: speaker.picture.thumb_url, alt: '' });
  }
  return h('span', { class: cls, 'aria-hidden': 'true' }, initials(speaker && speaker.name));
}

export function toast(message) {
  const el = h('div', { class: 'sd-toast', role: 'status' }, message);
  document.body.append(el);
  setTimeout(() => el.remove(), 2600);
}

// A dialog over the page. buttons: [{label, kind, value}]. Resolves with the
// chosen button's value (or null when closed with Escape or Cancel).
export function modal(title, body, buttons) {
  return new Promise((resolve) => {
    const previous = document.activeElement;
    const close = (value) => { overlay.remove(); document.removeEventListener('keydown', onKey); if (previous) previous.focus(); resolve(value); };
    const onKey = (e) => { if (e.key === 'Escape') close(null); };
    const box = h('div', { class: 'sd-modal-box', role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': 'sd-modal-title' },
      h('h2', { id: 'sd-modal-title' }, title),
      body,
      h('div', { class: 'sd-savebar', style: 'justify-content: flex-end' },
        buttons.map((b) => h('button', {
          type: 'button', class: b.kind === 'primary' ? 'sd-btn sd-btn-primary' : b.kind === 'danger' ? 'sd-btn sd-btn-danger' : 'sd-btn',
          onclick: () => close(b.value === undefined ? null : b.value),
        }, b.label))));
    const overlay = h('div', { class: 'sd sd-modal', onclick: (e) => { if (e.target === overlay) close(null); } }, box);
    document.body.append(overlay);
    document.addEventListener('keydown', onKey);
    const first = box.querySelector('.sd-btn-primary, .sd-btn-danger') || box.querySelector('button');
    if (first) first.focus();
  });
}

// The save confirmation: each change and who it reaches, in the server's
// words (services/reach.py). items: [{what, reaches, detail}].
export function confirmChanges(title, intro, items, confirmLabel, danger) {
  const list = h('ul', { class: 'sd-changes' }, items.map((item) =>
    h('li', {}, h('strong', {}, item.what), item.reaches, item.detail ? h('p', { class: 'sd-help' }, item.detail) : null)));
  return modal(title, h('div', {}, intro ? h('p', { class: 'sd-sub' }, intro) : null, list,
    h('p', { class: 'sd-help' }, 'Every save is recorded with what changed.')),
  [{ label: 'Cancel' }, { label: confirmLabel || 'Save', kind: danger ? 'danger' : 'primary', value: true }]);
}

// Turns a reach report into confirmation items, naming each field group.
export function reachItems(report, names) {
  return report.changes.map((change) => ({
    what: change.fields.map((f) => names[f] || f).filter((v, i, a) => a.indexOf(v) === i).join(', '),
    reaches: change.reaches,
    detail: change.detail,
  }));
}

export function seg(options, chosen, onChoose, label) {
  return h('div', { class: 'sd-seg', role: 'group', 'aria-label': label },
    options.map(([value, text]) => h('button', {
      type: 'button', 'aria-pressed': String(value === chosen), onclick: () => onChoose(value),
    }, text)));
}

export function row(label, ...body) {
  return h('div', { class: 'sd-row' }, h('span', { class: 'sd-label' }, label), h('div', { style: 'min-width: 0' }, ...body));
}

export function help(text) {
  return h('p', { class: 'sd-help' }, text);
}

export function note(content, warn) {
  return h('p', { class: 'sd-note' + (warn ? ' sd-warn' : '') }, h('span', {}, content));
}

export function errorText(message) {
  return h('p', { class: 'sd-error', role: 'alert' }, message);
}
