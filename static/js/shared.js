/* shared.js — Cloze common utilities
   Loaded by base.html on all authenticated pages. */

// ── Text helpers ──────────────────────────────────────────────

function escapeHtml(s) {
  if (!s) return '';
  return s.replace(/[&<>"'`=\/]/g, function (ch) {
    return { '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;',
             "'":'&#39;', '`':'&#96;', '=':'&#61;', '/':'&#47;' }[ch] || ch;
  });
}

// Model replies are untrusted: a participant can steer a model into emitting
// HTML, and providers view the same replies. Render Markdown, then keep only
// the tags Markdown itself produces. No images (a URL can carry conversation
// text off-site) and no class or style attributes (Tailwind would let a reply
// restyle the page), and no data-* or aria-* attributes (the page's scripts
// find their buttons by data-* attributes, so a reply could otherwise make
// one; DOMPurify allows both by default). Without marked and DOMPurify (both
// loaded by _markdown_scripts.html), fall back to escaped plain text, never
// raw HTML.
var MARKDOWN_ALLOWED_TAGS = ['p', 'br', 'hr', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
  'strong', 'em', 'del', 'code', 'pre', 'blockquote', 'ul', 'ol', 'li', 'a',
  'table', 'thead', 'tbody', 'tr', 'th', 'td'];
var MARKDOWN_ALLOWED_ATTR = ['href', 'title', 'align', 'start'];

function renderMarkdown(text) {
  var plain = escapeHtml(text || '').replace(/\n/g, '<br>');
  if (typeof marked === 'undefined' || typeof DOMPurify === 'undefined') return plain;
  try {
    return DOMPurify.sanitize(marked.parse(text || ''), {
      ALLOWED_TAGS: MARKDOWN_ALLOWED_TAGS,
      ALLOWED_ATTR: MARKDOWN_ALLOWED_ATTR,
      ALLOW_DATA_ATTR: false,
      ALLOW_ARIA_ATTR: false,
    });
  } catch (e) {
    console.error('Markdown rendering failed:', e);
    return plain;
  }
}

// Guides are written by the research team, not a model, and may show images,
// but only from the study's own media library (/media/<id>; the server checks
// each one belongs to the researcher when the guide is saved). Same tags as
// replies plus img; links open in a new tab. Anything else, an image from
// another site included, is dropped. Replies keep renderMarkdown above.
var GUIDE_ALLOWED_TAGS = MARKDOWN_ALLOWED_TAGS.concat(['img']);
var GUIDE_ALLOWED_ATTR = MARKDOWN_ALLOWED_ATTR.concat(['src', 'alt']);
var GUIDE_IMAGE_SRC = /^\/media\/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(\?r=(display|thumb))?$/i;

// A picture's size, from the quoted part after its link (its title): small,
// medium, large or full, or a width and height in pixels from 16 to 2000
// ("300", "x200", "300x200"). null for anything else, which stays a tooltip.
// The same rule as picture_size in services/researcher_markdown.py.
var PICTURE_WIDTHS = { small: 160, medium: 320, large: 480 };
var PICTURE_SIZE = /^(?:([0-9]+) *(?:px)?)? *(?:[x×] *([0-9]+) *(?:px)?)?$/;

function pictureSize(title) {
  var text = String(title || '').trim().toLowerCase();
  if (!text) return null;
  if (text === 'full') return { full: true, width: null, height: null };
  if (Object.prototype.hasOwnProperty.call(PICTURE_WIDTHS, text)) {
    return { full: false, width: PICTURE_WIDTHS[text], height: null };
  }
  var match = PICTURE_SIZE.exec(text);
  if (!match || (!match[1] && !match[2])) return null;
  var width = match[1] ? Number(match[1]) : null;
  var height = match[2] ? Number(match[2]) : null;
  var bad = function (n) { return n !== null && (n < 16 || n > 2000); };
  if (bad(width) || bad(height)) return null;
  return { full: false, width: width, height: height };
}

// Sizes a picture from its title, with numbers only (never the researcher's
// text). A width sets the width; a height is a box it fits inside, so it never
// stretches. The page's CSS keeps it within the column (max-width: 100%).
function sizePicture(img) {
  var size = pictureSize(img.getAttribute('title'));
  if (!size) return;
  img.removeAttribute('title');
  if (size.full) {
    img.style.width = '100%';
  } else if (size.height === null) {
    img.style.width = size.width + 'px';
  } else {
    img.style.maxHeight = size.height + 'px';
    if (size.width !== null) img.style.maxWidth = 'min(' + size.width + 'px, 100%)';
  }
}

// The guide's Markdown, sanitized, as a DocumentFragment; null without
// marked and DOMPurify, or if rendering fails.
function guideMarkdownFragment(text) {
  if (typeof marked === 'undefined' || typeof DOMPurify === 'undefined') return null;
  try {
    var fragment = DOMPurify.sanitize(marked.parse(text || ''), {
      ALLOWED_TAGS: GUIDE_ALLOWED_TAGS,
      ALLOWED_ATTR: GUIDE_ALLOWED_ATTR,
      ALLOW_DATA_ATTR: false,
      ALLOW_ARIA_ATTR: false,
      RETURN_DOM_FRAGMENT: true,
    });
    fragment.querySelectorAll('img').forEach(function (img) {
      if (!GUIDE_IMAGE_SRC.test(img.getAttribute('src') || '')) { img.remove(); return; }
      img.setAttribute('loading', 'lazy');
      if (!img.hasAttribute('alt')) img.setAttribute('alt', '');
      sizePicture(img);
    });
    fragment.querySelectorAll('a[href]').forEach(function (a) {
      a.setAttribute('target', '_blank');
      a.setAttribute('rel', 'noopener noreferrer');
    });
    return fragment;
  } catch (e) {
    console.error('Guide rendering failed:', e);
    return null;
  }
}

function renderGuideMarkdown(text) {
  var fragment = guideMarkdownFragment(text);
  if (!fragment) return escapeHtml(text || '').replace(/\n/g, '<br>');
  var holder = document.createElement('div');
  holder.appendChild(fragment);
  return holder.innerHTML;
}

// ── Study pages and the Home message ──────────────────────────
// Written by the research team like a guide, with the guide's sanitizer, and
// one addition: a YouTube link on its own (a paragraph holding only that
// link) becomes a video card. The card is built here, after sanitizing, so a
// researcher's own HTML or iframe never reaches the page. Only the video's
// 11-character id is kept (youtubeVideoId, the same rule as
// services/researcher_markdown.py youtube_id). Until the participant presses
// play, nothing on the page contacts Google, not even for a thumbnail; then
// the card holds YouTube's privacy-enhanced player, without autoplay.

var YOUTUBE_HOSTS = ['youtube.com', 'www.youtube.com', 'm.youtube.com'];
var YOUTUBE_ID = /^[A-Za-z0-9_-]{11}$/;
var YOUTUBE_NOTE = 'Plays from YouTube. When you press play, YouTube can see your IP address and may set cookies.';

function youtubeVideoId(href) {
  var url;
  try { url = new URL(href); } catch (e) { return null; }
  if ((url.protocol !== 'https:' && url.protocol !== 'http:') || url.port || url.username || url.password) return null;
  var host = url.hostname.toLowerCase();
  var id = null;
  var match;
  if (host === 'youtu.be') {
    match = /^\/([^\/]+)$/.exec(url.pathname);
    id = match && match[1];
  } else if (YOUTUBE_HOSTS.indexOf(host) !== -1) {
    if (url.pathname === '/watch') {
      var values = url.searchParams.getAll('v');
      id = values.length === 1 ? values[0] : null;
    } else {
      match = /^\/(?:embed|shorts)\/([^\/]+)\/?$/.exec(url.pathname);
      id = match && match[1];
    }
  }
  return id && YOUTUBE_ID.test(id) ? id : null;
}

// The link a paragraph holds and nothing else, or null.
function onlyLink(p) {
  var link = null;
  for (var i = 0; i < p.childNodes.length; i++) {
    var node = p.childNodes[i];
    if (node.nodeType === 3 && !node.textContent.trim()) continue;
    if (node.nodeType === 1 && node.tagName === 'A' && !link) { link = node; continue; }
    return null;
  }
  return link;
}

function videoCard(id, title) {
  var figure = document.createElement('figure');
  figure.className = 'cz-video';
  var frame = document.createElement('div');
  frame.className = 'cz-video-frame';
  var button = document.createElement('button');
  button.type = 'button';
  button.className = 'cz-video-play';
  var icon = document.createElement('span');
  icon.className = 'cz-video-icon';
  icon.setAttribute('aria-hidden', 'true');
  var svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('width', '28');
  svg.setAttribute('height', '28');
  var path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  path.setAttribute('d', 'M7 4.5v15a1 1 0 0 0 1.5.86l12.5-7.5a1 1 0 0 0 0-1.72L8.5 3.64A1 1 0 0 0 7 4.5z');
  path.setAttribute('fill', 'currentColor');
  svg.appendChild(path);
  icon.appendChild(svg);
  var label = document.createElement('span');
  label.className = 'cz-video-sr';
  label.textContent = 'Play video: ';
  var name = document.createElement('span');
  name.className = 'cz-video-title';
  name.textContent = title;
  button.append(icon, label, name);
  button.addEventListener('click', function () {
    var player = document.createElement('iframe');
    player.setAttribute('src', 'https://www.youtube-nocookie.com/embed/' + id + '?rel=0');
    player.setAttribute('title', title);
    player.setAttribute('loading', 'lazy');
    player.setAttribute('referrerpolicy', 'strict-origin-when-cross-origin');
    player.setAttribute('allow', 'encrypted-media; picture-in-picture; fullscreen');
    player.setAttribute('allowfullscreen', '');
    button.replaceWith(player);
    player.focus();
  });
  frame.appendChild(button);
  var note = document.createElement('figcaption');
  note.className = 'cz-video-note';
  note.textContent = YOUTUBE_NOTE;
  figure.append(frame, note);
  return figure;
}

// A study page or the Home message, as a DocumentFragment to put on the page.
// options.videos false: the admin has turned videos off, so a video line says
// it isn't available, with no link or request to YouTube.
function renderStudyMarkdown(text, options) {
  var videos = !options || options.videos !== false;
  var fragment = guideMarkdownFragment(text);
  if (!fragment) {
    fragment = document.createDocumentFragment();
    var plain = document.createElement('p');
    plain.style.whiteSpace = 'pre-wrap';
    plain.textContent = text || '';
    fragment.appendChild(plain);
    return fragment;
  }
  fragment.querySelectorAll('p').forEach(function (p) {
    var link = onlyLink(p);
    var id = link && youtubeVideoId(link.getAttribute('href') || '');
    if (!id) return;
    if (!videos) {
      var off = document.createElement('p');
      off.textContent = 'This video isn’t available.';
      p.replaceWith(off);
      return;
    }
    var words = link.textContent.trim();
    var title = !words || words === link.getAttribute('href') || /^(https?:\/\/|www\.)/i.test(words) ? 'Video' : words;
    p.replaceWith(videoCard(id, title));
  });
  return fragment;
}

function highlight(text, query) {
  if (!text || !query) return escapeHtml(text || '');
  var i = text.toLowerCase().indexOf(query.toLowerCase());
  if (i === -1) return escapeHtml(text);
  var before = escapeHtml(text.slice(0, i));
  var match  = escapeHtml(text.slice(i, i + query.length));
  var after  = escapeHtml(text.slice(i + query.length));
  return before + '<mark class="rounded bg-amber-100 px-0.5">' + match + '</mark>' + after;
}

function snippet(text, query, radius) {
  radius = radius || 40;
  var t = text || '';
  var q = (query || '').toLowerCase();
  var i = t.toLowerCase().indexOf(q);
  if (i === -1) return escapeHtml(t.slice(0, radius * 2));
  var start = Math.max(0, i - radius);
  var end   = Math.min(t.length, i + q.length + radius);
  var pre = start > 0 ? '\u2026' : '';
  var suf = end < t.length ? '\u2026' : '';
  return pre + highlight(t.slice(start, end), query) + suf;
}

// ── Date / time formatting ────────────────────────────────────

function formatDate(timestamp) {
  if (!timestamp) return '\u2014';
  var d = new Date(timestamp * 1000);
  return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' });
}

function formatDateTime(timestamp) {
  if (!timestamp) return '\u2014';
  var d = new Date(timestamp * 1000);
  return d.toLocaleString('en-US', { month: 'short', day: 'numeric', year: 'numeric', hour: 'numeric', minute: '2-digit' });
}

function formatRelativeTime(timestamp) {
  if (!timestamp) return '\u2014';
  var now = Date.now() / 1000;
  var diff = now - timestamp;
  if (diff < 3600) {
    var mins = Math.max(1, Math.floor(diff / 60));
    return mins + ' min' + (mins !== 1 ? 's' : '') + ' ago';
  } else if (diff < 86400) {
    var hours = Math.floor(diff / 3600);
    return hours + ' hour' + (hours !== 1 ? 's' : '') + ' ago';
  } else {
    var days = Math.floor(diff / 86400);
    return days + ' day' + (days !== 1 ? 's' : '') + ' ago';
  }
}

// ── Status constants ──────────────────────────────────────────

var STATUS_LABELS = {
  scheduled:         'Scheduled',
  active:            'Active',
  generating_report: 'Generating Report',
  report_ready:      'Report Ready'
};

var STATUS_CLASSES = {
  scheduled:         'bg-amber-50 text-amber-700 ring-1 ring-inset ring-amber-200',
  active:            'bg-emerald-50 text-emerald-700 ring-1 ring-inset ring-emerald-200',
  generating_report: 'bg-indigo-50 text-indigo-700 ring-1 ring-inset ring-indigo-200',
  report_ready:      'bg-violet-50 text-violet-700 ring-1 ring-inset ring-violet-200'
};

// ── Dialogs (replaces browser prompt/confirm/alert) ──────────

/**
 * Show a custom dialog. Returns a Promise.
 *
 * Usage:
 *   var name = await showDialog({ title: 'Rename', input: 'current name', confirmText: 'Save' });
 *   if (name === null) return; // canceled
 *
 *   var ok = await showDialog({ title: 'Delete?', message: 'This cannot be undone.', confirmText: 'Delete', danger: true });
 *   if (!ok) return; // canceled
 */
function showDialog(options) {
  return new Promise(function(resolve) {
    var overlay = document.getElementById('dialogOverlay');
    var title = document.getElementById('dialogTitle');
    var message = document.getElementById('dialogMessage');
    var input = document.getElementById('dialogInput');
    var cancelBtn = document.getElementById('dialogCancel');
    var confirmBtn = document.getElementById('dialogConfirm');

    title.textContent = options.title || '';
    message.textContent = options.message || '';
    message.classList.toggle('hidden', !options.message);
    confirmBtn.textContent = options.confirmText || 'Confirm';

    if (options.danger) {
      confirmBtn.className = 'rounded-lg px-4 py-2 text-sm font-medium text-white bg-red-500 hover:bg-red-600 transition-colors';
    } else {
      confirmBtn.className = 'rounded-lg px-4 py-2 text-sm font-medium text-white bg-cloze-indigo hover:bg-cloze-hover transition-colors';
    }

    if (options.input !== undefined) {
      input.classList.remove('hidden');
      input.value = options.input || '';
      input.placeholder = options.placeholder || '';
      setTimeout(function() { input.focus(); input.select(); }, 50);
    } else {
      input.classList.add('hidden');
    }

    overlay.classList.remove('hidden');
    overlay.classList.add('flex');

    function cleanup() {
      overlay.classList.add('hidden');
      overlay.classList.remove('flex');
      cancelBtn.onclick = null;
      confirmBtn.onclick = null;
      input.onkeydown = null;
    }

    cancelBtn.onclick = function() { cleanup(); resolve(null); };
    confirmBtn.onclick = function() {
      cleanup();
      resolve(options.input !== undefined ? input.value : true);
    };
    if (options.input !== undefined) {
      input.onkeydown = function(e) {
        if (e.key === 'Enter') confirmBtn.click();
        if (e.key === 'Escape') cancelBtn.click();
      };
    }
  });
}

// ── Auto-resizing textareas ──────────────────────────────────

function autoResize(textarea) {
  textarea.style.height = 'auto';
  textarea.style.height = textarea.scrollHeight + 'px';
}

function initAutoResize(selector) {
  document.querySelectorAll(selector || 'textarea.auto-resize').forEach(function(ta) {
    ta.style.overflow = 'hidden';
    ta.style.resize = 'none';
    ta.addEventListener('input', function() { autoResize(this); });
    // Initial sizing
    setTimeout(function() { autoResize(ta); }, 0);
  });
}

// ── Auth ──────────────────────────────────────────────────────

async function logout() {
  await fetch('/logout');
  window.location.href = '/login';
}

// ── Sidebar toggle (mobile) ──────────────────────────────────

(function initSidebar() {
  var menuBtn = document.getElementById('menuBtn');
  var sidebar = document.getElementById('sidebar');
  var overlay = document.getElementById('overlay');

  if (!menuBtn || !sidebar) return;

  function openSide() {
    sidebar.classList.remove('-translate-x-full');
    if (overlay) overlay.classList.remove('hidden');
  }
  function closeSide() {
    sidebar.classList.add('-translate-x-full');
    if (overlay) overlay.classList.add('hidden');
  }

  menuBtn.addEventListener('click', function () {
    sidebar.classList.contains('-translate-x-full') ? openSide() : closeSide();
  });
  if (overlay) overlay.addEventListener('click', closeSide);
  if (window.innerWidth >= 1024) sidebar.classList.remove('-translate-x-full');
})();

// ── Active nav link highlighting ─────────────────────────────

(function markActive() {
  var path = location.pathname.replace(/\/+$/, '');
  var hash = location.hash || '';
  var fullUrl = path + hash;
  document.querySelectorAll('#sidebar a[href]').forEach(function (a) {
    var href = a.getAttribute('href').replace(/\/+$/, '');
    // For hash-based links (e.g. /admin/dashboard#patients), match exactly
    var isMatch = false;
    if (href.indexOf('#') !== -1) {
      isMatch = (href === fullUrl);
    } else {
      isMatch = href && (href === path || (href !== '/' && path.startsWith(href)));
    }
    if (isMatch) {
      a.classList.remove('text-stone-600', 'hover:bg-violet-50');
      a.classList.add('bg-cloze-lavender', 'text-cloze-indigo', 'font-medium');
      var icon = a.querySelector('svg');
      if (icon) {
        icon.classList.remove('text-stone-400');
        icon.classList.add('text-cloze-indigo');
      }
    }
  });
})();
