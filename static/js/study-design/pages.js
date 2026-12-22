// The study's pages (routes/study_pages.py): the list in Study settings, and
// the page editor (#page/<id>, #page/new). Participants open the pages from
// Home and the menu. A page is Markdown with pictures from the media library
// and YouTube videos, previewed with the participant page's own renderer
// (renderStudyMarkdown in static/js/shared.js). A new page starts hidden, so
// it can be read with a test participant first. Every change is read by
// participants the next time a page loads (services/reach.py).
import { api, confirmChanges, count, get, h, help, note, reachItems, row, seg, toast } from './ui.js';
import { Draft, PICTURE_HELP, livePreview, pictureTools } from './form.js';

// What the editors say about the Markdown. Videos only when the admin allows them.
export function markdownHelp(app) {
  return (app.flags.videos_allowed === false
    ? 'Headings, lists, bold and pictures work. Videos are turned off on this Cloze. '
    : 'Headings, lists, bold and pictures work. For a video, put its YouTube link on a line of its own, with an empty line above and below: '
      + '[Title](https://youtu.be/…). Unlisted videos play; private ones don’t. ') + PICTURE_HELP;
}

// The preview's options for renderStudyMarkdown (static/js/shared.js).
export function studyMarkdownOptions(app) {
  return { videos: app.flags.videos_allowed !== false };
}

function words(text) {
  return (text || '').trim().split(/\s+/).filter(Boolean).length;
}

// Who a change to the pages reaches, as confirmation items.
async function reach(what) {
  const report = await get('/api/provider/study/reach?fields=study_pages');
  return reachItems(report, { study_pages: what });
}

export async function setPageHidden(app, page, hide) {
  const items = await reach(hide ? `Hide ${page.title}` : `Show ${page.title}`);
  if (!await confirmChanges(hide ? `Hide ${page.title}?` : `Show ${page.title} to participants?`, null, items,
    hide ? 'Hide' : 'Show')) return;
  try {
    await api('PUT', `/api/provider/study-pages/${page.id}`, { hidden: hide });
    await app.reload('pages');
    toast(hide ? 'Hidden from participants' : 'Shown to participants');
    app.render();
  } catch (e) { toast(e.message); }
}

async function deletePage(app, page) {
  const items = await reach(`Delete ${page.title}`);
  if (!await confirmChanges(`Delete ${page.title}?`, null, items, 'Delete', true)) return;
  try {
    await api('DELETE', `/api/provider/study-pages/${page.id}`);
    delete app.drafts[`page:${page.id}`];
    await app.reload('pages');
    toast('Deleted');
    app.go('#study');
  } catch (e) { toast(e.message); }
}

async function movePage(app, index, by) {
  const ids = app.pages.map((p) => p.id);
  [ids[index], ids[index + by]] = [ids[index + by], ids[index]];
  try {
    await api('PUT', '/api/provider/study-pages/order', { page_ids: ids });
    await app.reload('pages');
    toast('Moved. Participants see the new order the next time a page loads.');
    app.render();
  } catch (e) { toast(e.message); }
}

// The Study pages row of Study settings.
export function pagesList(app) {
  const pages = app.pages;
  const rows = pages.map((page, i) => h('li', { class: 'sd-card', style: 'grid-template-columns: minmax(0, 1fr); gap: 10px' },
    h('span', {},
      h('strong', {}, page.title, ' ', page.hidden ? h('span', { class: 'sd-tag' }, 'Hidden') : null),
      h('small', {}, `About ${count(words(page.body_md), 'word')}`)),
    h('span', { class: 'sd-card-actions' },
      h('a', { class: 'sd-btn', href: `#page/${page.id}` }, 'Edit'),
      h('button', { type: 'button', class: 'sd-btn', disabled: i === 0, onclick: () => movePage(app, i, -1) }, 'Move up'),
      h('button', { type: 'button', class: 'sd-btn', disabled: i === pages.length - 1, onclick: () => movePage(app, i, 1) }, 'Move down'),
      h('button', { type: 'button', class: 'sd-btn', onclick: () => setPageHidden(app, page, !page.hidden) }, page.hidden ? 'Show' : 'Hide'),
      h('button', { type: 'button', class: 'sd-btn sd-btn-danger', onclick: () => deletePage(app, page) }, 'Delete'))));
  return h('div', { style: 'display: flex; flex-direction: column; gap: 12px' },
    rows.length ? h('ul', { class: 'sd-cards' }, rows) : null,
    h('span', {}, h('a', { class: 'sd-btn', href: '#page/new' }, 'Add a page')),
    help('Pages participants open from Home and the menu, in this order, such as “About this study” or “How to use Cloze”. '
      + 'A new page starts hidden: only your test participants see it until you show it.'));
}

// ── The page editor ─────────────────────────────────────────────

export function renderPageEditor(app, route) {
  const page = route.id ? app.pages.find((p) => p.id === route.id) : null;
  if (route.id && !page) {
    return h('div', { class: 'sd-wide' }, h('p', { class: 'sd-error' }, 'This page isn’t one of yours, or has been deleted.'),
      h('a', { class: 'sd-link', href: '#study' }, 'Back'));
  }
  const draft = new Draft(app, `page:${route.id || 'new'}`, { title: page ? page.title : '', body_md: page ? page.body_md : '' });

  const preview = livePreview(draft,
    () => window.renderStudyMarkdown(`# ${draft.value('title') || 'Untitled page'}\n\n${draft.value('body_md') || ''}`,
      studyMarkdownOptions(app)),
    { class: 'sd-phone-screen sd-guide-preview sd-study-preview' });
  const body = draft.textarea('body_md', { rows: 18, class: 'sd-textarea sd-mono', 'aria-label': 'Text' });

  async function save() {
    try {
      const payload = { title: draft.value('title'), body_md: draft.value('body_md') };
      if (page) {
        const items = await reach(draft.fields.map((f) => (f === 'title' ? 'Title' : 'Text')).join(', '));
        if (!await confirmChanges(`Save ${page.title}?`, null, items)) return;
        await api('PUT', `/api/provider/study-pages/${page.id}`, payload);
        draft.discard();
        await app.reload('pages');
        toast('Saved');
        app.render();
      } else {
        const created = await api('POST', '/api/provider/study-pages', payload);
        draft.discard();
        await app.reload('pages');
        toast('Page added. It’s hidden from participants until you show it.');
        app.go(`#page/${created.id}`);
      }
    } catch (e) { toast(e.message); }
  }

  const choose = (value) => { if ((value === 'hidden') !== page.hidden) setPageHidden(app, page, value === 'hidden'); };
  return h('div', { class: 'sd-wide' },
    h('a', { class: 'sd-link', href: '#study', style: 'align-self: flex-start' }, '← Study settings'),
    h('div', {}, h('p', { class: 'sd-kicker' }, 'Study page'), h('h2', { class: 'sd-h' }, page ? page.title : 'Add a page')),
    page && page.hidden ? h('div', { class: 'sd-hidden-notice', role: 'status' },
      h('span', {}, 'Hidden from participants. Only your test participants see it.'),
      h('button', { type: 'button', class: 'sd-btn sd-btn-primary', onclick: () => setPageHidden(app, page, false) }, 'Show to participants')) : null,
    page ? h('div', { class: 'sd-form' }, row('Participants',
      seg([['shown', 'Shown'], ['hidden', 'Hidden']], page.hidden ? 'hidden' : 'shown', choose, 'Participants'),
      help('Hidden: only your test participants see it, marked Hidden.'))) : note('A new page starts hidden: only your test participants see it until you show it.'),
    h('div', { class: 'sd-main', style: 'gap: 32px' },
      h('div', { style: 'flex: 1 1 420px; min-width: 0; display: flex; flex-direction: column; gap: 14px' },
        h('label', { style: 'display: flex; flex-direction: column; gap: 6px; font-size: 14px' }, h('span', { class: 'sd-help', style: 'margin: 0' }, 'Title'),
          draft.input('title', { maxlength: 80 })),
        h('label', { style: 'display: flex; flex-direction: column; gap: 6px; font-size: 14px' }, h('span', { class: 'sd-help', style: 'margin: 0' }, 'Text'), body),
        pictureTools(app, draft, 'body_md', body),
        help(markdownHelp(app))),
      h('figure', { style: 'flex: 1 1 340px; margin: 0; display: flex; flex-direction: column; gap: 8px' },
        h('figcaption', { class: 'sd-help', style: 'margin: 0; font-weight: 600' }, 'What participants see'),
        h('div', { class: 'sd-phone' }, preview))),
    draft.saveBar(save, page ? 'Before saving, you’ll see who the change reaches.' : 'Saving adds it to your pages, hidden.'));
}
