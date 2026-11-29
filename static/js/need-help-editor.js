/* The Need help? editor, shared by Settings (the researcher's default) and
   Study Design (a chat's own). NeedHelpEditor.html(content, inputClass,
   {preview: 'beside' or 'below'}) gives the fields as HTML, with a live
   preview of what participants see; NeedHelpEditor.read(root) gives back
   {heading, message, buttons} for the API, which checks it
   (llm_chat/services/need_help.py). Needs escapeHtml from shared.js. */
var NeedHelpEditor = (function () {
  var BUTTONS = 3;
  var KINDS = [
    ['', 'No button'],
    ['send', 'Fills in the reply box'],
    ['guide', 'Opens the chat’s guide'],
    ['link', 'Goes to a link'],
  ];
  // As llm_chat/services/need_help.py: the heading participants see when
  // none is written, and the links it accepts.
  var DEFAULT_HEADING = 'Stuck on this exercise?';
  var LINK = /^(https:\/\/|mailto:)\S+$/i;
  var VALUE_HINT = {
    send: 'What it writes in the reply box, for example: Star, can you help me with this?',
    link: 'https://… or mailto:…',
  };

  function label(text, control) {
    return '<label class="block"><span class="mb-1 block text-xs font-medium uppercase tracking-wide text-stone-500">' +
      text + '</span>' + control + '</label>';
  }

  function buttonRow(b, i, inputClass) {
    var kind = b.kind || '';
    var options = KINDS.map(function (k) {
      return '<option value="' + k[0] + '"' + (k[0] === kind ? ' selected' : '') + '>' + k[1] + '</option>';
    }).join('');
    var needsValue = kind === 'send' || kind === 'link';
    // The kind and label share a line; the reply text or link gets its own,
    // full width, since it's the long one.
    return '<div data-nh-button class="grid grid-cols-1 gap-2 sm:grid-cols-[auto_minmax(0,1fr)]">' +
      '<select data-nh-kind aria-label="Button ' + (i + 1) + ': what it does" class="' + inputClass + ' cursor-pointer">' + options + '</select>' +
      '<input type="text" data-nh-label maxlength="40" value="' + escapeHtml(b.label || '') + '"' +
        ' aria-label="Button ' + (i + 1) + ': label" placeholder="Label, for example: Ask Star"' +
        ' class="' + inputClass + (kind ? '' : ' hidden') + '">' +
      '<input type="text" data-nh-value maxlength="500" value="' + escapeHtml(b.value || '') + '"' +
        ' aria-label="Button ' + (i + 1) + ': reply text or link" placeholder="' + escapeHtml(VALUE_HINT[kind] || '') + '"' +
        ' class="' + inputClass + ' sm:col-span-2' + (needsValue ? '' : ' hidden') + '">' +
      '</div>';
  }

  function html(content, inputClass, options) {
    content = content || {};
    var buttons = (content.buttons || []).slice(0, BUTTONS);
    while (buttons.length < BUTTONS) buttons.push({});
    var fields = fieldsHtml(content, buttons, inputClass);
    var preview = options && options.preview;
    if (!preview) return '<div data-nh-root>' + fields + '</div>';
    // Beside the fields on a wide page (Settings); below them in a narrow
    // panel (a chat in Study Design).
    var layout = preview === 'below' ? 'grid grid-cols-1 gap-4' : 'grid grid-cols-1 gap-5 lg:grid-cols-2';
    return '<div data-nh-root class="' + layout + '">' + fields +
      '<div class="flex flex-col">' +
        '<span class="mb-1.5 block text-xs font-medium uppercase tracking-wide text-stone-500">Preview</span>' +
        '<div data-nh-preview class="flex flex-1 flex-col justify-center rounded-lg border border-stone-200 bg-stone-50 p-4">' +
          previewHtml(content) +
        '</div>' +
      '</div>' +
    '</div>';
  }

  function fieldsHtml(content, buttons, inputClass) {
    return '<div class="space-y-3">' +
      label('Heading', '<input type="text" data-nh-heading maxlength="80" value="' + escapeHtml(content.heading || '') + '" placeholder="Stuck on this exercise?" class="' + inputClass + '">') +
      label('Message', '<textarea data-nh-message maxlength="1000" rows="3" placeholder="What to try when you’re stuck. A blank line starts a new paragraph." class="' + inputClass + '">' + escapeHtml(content.message || '') + '</textarea>') +
      '<fieldset class="space-y-2"><legend class="mb-1 text-xs font-medium uppercase tracking-wide text-stone-500">Buttons</legend>' +
        buttons.map(function (b, i) { return buttonRow(b, i, inputClass); }).join('') +
        '<p class="text-xs text-stone-400">A reply box button writes its text after anything the participant has typed; they read it and send it themselves. A guide button shows only in chats that have a guide. Links must start with https:// or mailto:. Every Need help? also links to Get help now, for a crisis.</p>' +
      '</fieldset>' +
      '</div>';
  }

  // What participants see, drawn like their dialog
  // (templates/participant/exercise.html): the heading, the message's
  // paragraphs, the buttons in order, and the crisis line at the end.
  function previewHtml(content) {
    var heading = (content.heading || '').trim();
    var message = (content.message || '').trim();
    var buttons = (content.buttons || []).filter(function (b) { return b && b.kind; });
    if (!heading && !message && !buttons.length) {
      return '<p class="mx-auto max-w-xs text-center text-xs text-stone-400">Nothing written yet, so chats that use this show no Need help? button.</p>';
    }
    var paragraphs = message.split(/\n\s*\n/).map(function (p) { return p.trim(); }).filter(Boolean);
    return '<div class="flex flex-col gap-3 rounded-2xl border border-stone-200 bg-white p-5 shadow-sm">' +
      '<div>' +
        '<p class="text-[11px] font-semibold uppercase tracking-wider text-stone-400">From the study team</p>' +
        '<p class="mt-1 text-lg font-semibold text-stone-900">' + escapeHtml(heading || DEFAULT_HEADING) + '</p>' +
      '</div>' +
      paragraphs.map(function (p) {
        return '<p class="whitespace-pre-line text-sm leading-relaxed text-stone-700">' + escapeHtml(p) + '</p>';
      }).join('') +
      (buttons.length ? '<div class="flex flex-col gap-2">' + buttons.map(previewButton).join('') + '</div>' : '') +
      '<p class="border-t border-stone-200 pt-3 text-xs leading-relaxed text-stone-500">In a crisis? <span class="font-semibold text-red-600">Get help now</span> or call or text 988.</p>' +
    '</div>';
  }

  function previewButton(b) {
    var label = (b.label || '').trim();
    var value = (b.value || '').trim();
    var text = label ? escapeHtml(label) : '<span class="font-normal italic opacity-70">No label yet</span>';
    var note = '';
    if (b.kind === 'guide') note = '<p class="mt-1 text-xs text-stone-400">Shows only in chats that have a guide.</p>';
    if (b.kind === 'send' && !value) note = '<p class="mt-1 text-xs text-red-600">Write what it puts in the reply box.</p>';
    if (b.kind === 'link' && !LINK.test(value)) note = '<p class="mt-1 text-xs text-red-600">The link must start with https:// or mailto:.</p>';
    var look = b.kind === 'send' ? 'bg-cloze-indigo text-white' : 'border border-stone-300 bg-white text-stone-900';
    return '<div><div class="rounded-xl px-4 py-2.5 text-sm font-semibold ' + look + '">' + text +
      (b.kind === 'link' ? '<span aria-hidden="true">&nbsp;↗</span>' : '') + '</div>' + note + '</div>';
  }

  function refreshPreview(root) {
    var preview = root && root.querySelector('[data-nh-preview]');
    if (preview) preview.innerHTML = previewHtml(read(root));
  }

  // Typing in any field redraws that editor's preview.
  document.addEventListener('input', function (event) {
    refreshPreview(event.target.closest('[data-nh-root]'));
  });

  // Show the label and value fields a button's kind needs.
  document.addEventListener('change', function (event) {
    var select = event.target.closest('[data-nh-kind]');
    if (!select) return;
    var row = select.closest('[data-nh-button]');
    var kind = select.value;
    var value = row.querySelector('[data-nh-value]');
    row.querySelector('[data-nh-label]').classList.toggle('hidden', !kind);
    value.classList.toggle('hidden', kind !== 'send' && kind !== 'link');
    value.placeholder = VALUE_HINT[kind] || '';
    refreshPreview(select.closest('[data-nh-root]'));
  });

  function read(root) {
    root = root.querySelector('[data-nh-root]') || root;
    var buttons = [];
    root.querySelectorAll('[data-nh-button]').forEach(function (row) {
      var kind = row.querySelector('[data-nh-kind]').value;
      if (!kind) return;
      buttons.push({
        kind: kind,
        label: row.querySelector('[data-nh-label]').value,
        value: kind === 'guide' ? '' : row.querySelector('[data-nh-value]').value,
      });
    });
    return {
      heading: root.querySelector('[data-nh-heading]').value,
      message: root.querySelector('[data-nh-message]').value,
      buttons: buttons,
    };
  }

  return { html: html, read: read };
})();
