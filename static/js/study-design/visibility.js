// Hidden from participants: the team can try a group or exercise with test
// participants before anyone else sees it. New ones start hidden. Showing or
// hiding saves at once, after confirming who it reaches (services/reach.py).
import { api, confirmChanges, get, h, help, seg, toast } from './ui.js';

function url(kind, target) {
  return kind === 'group' ? `/api/provider/phases/${target.id}` : `/api/provider/chats/${target.id}`;
}

function nameOf(kind, target) {
  return kind === 'group' ? target.name : target.title;
}

export async function setHidden(app, kind, target, hide) {
  const name = nameOf(kind, target);
  const report = await get(`${url(kind, target)}/reach?fields=${hide ? 'hide' : 'show'}`);
  const items = report.changes.map((c) => ({ what: hide ? `Hide ${name}` : `Show ${name}`, reaches: c.reaches, detail: c.detail }));
  if (!await confirmChanges(hide ? `Hide ${name}?` : `Show ${name} to participants?`, null, items, hide ? 'Hide' : 'Show')) return;
  try {
    await api('PUT', url(kind, target), { hidden: hide });
    await app.reload('study');
    toast(hide ? 'Hidden from participants' : 'Shown to participants');
    app.render();
  } catch (e) { toast(e.message); }
}

// The notice at the top of a hidden group's or exercise's panel, with the
// way to show it. group: an exercise's group. Null when participants see it.
export function hiddenNotice(app, kind, target, group) {
  const groupHidden = kind === 'exercise' && group.hidden;
  if (!target.hidden && !groupHidden) return null;
  let text, action;
  if (target.hidden) {
    text = kind === 'group'
      ? 'Hidden from participants. Only your test participants see this group and its exercises.'
      : 'Hidden from participants. Only your test participants see it.'
        + (groupHidden ? ` Its group, ${group.name}, is hidden too.` : '');
    action = h('button', { type: 'button', class: 'sd-btn sd-btn-primary', onclick: () => setHidden(app, kind, target, false) },
      'Show to participants');
  } else {
    text = `Hidden with its group, ${group.name}. Only your test participants see it until you show the group.`;
    action = h('a', { class: 'sd-btn', href: `#group/${group.id}` }, `Go to ${group.name}`);
  }
  return h('div', { class: 'sd-hidden-notice', role: 'status' }, h('span', {}, text), action);
}

// The Participants row: shown or hidden, saved when chosen.
export function visibilityRow(app, kind, target, group) {
  const choose = (value) => {
    if ((value === 'hidden') !== Boolean(target.hidden)) setHidden(app, kind, target, value === 'hidden');
  };
  return [
    seg([['shown', 'Shown'], ['hidden', 'Hidden']], target.hidden ? 'hidden' : 'shown', choose, 'Participants'),
    help(kind === 'exercise' && group.hidden && !target.hidden
      ? `Its group, ${group.name}, is hidden, so participants see it when you show the group.`
      : 'Hidden: only your test participants see it. Exercises participants have already started stay with them.'),
  ];
}
