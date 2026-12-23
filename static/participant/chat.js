// Sending on the exercise page. Each message gets an id (client_message_id),
// so a send can be tried again without ever being saved twice: the server
// returns the saved reply for an id it has seen. A message that couldn't be
// sent stays where it was written, with Try again and Edit.
(function () {
  var form = document.getElementById("composer");
  if (!form) return;
  var input = document.getElementById("reply");
  var send = document.getElementById("send");
  var list = document.getElementById("conversation");
  var conversationId = form.dataset.conversationId;
  var busy = false;

  var announce = Cloze.announce;

  function newId() {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    return "m-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 12);
  }

  function now() {
    return new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  }

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }

  // ── The reply box grows with its text, up to its max height ──
  function grow() {
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 192) + "px";
  }
  input.addEventListener("input", grow);

  // Enter sends; Shift+Enter starts a new line.
  input.addEventListener("keydown", function (event) {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      form.requestSubmit ? form.requestSubmit() : form.dispatchEvent(new Event("submit", { cancelable: true }));
    }
  });

  // ── Messages ──
  function addOwn(text, clientId) {
    var greeting = document.getElementById("greeting");
    if (greeting) greeting.remove();
    var wrap = el("div", "flex flex-col items-end gap-1");
    wrap.dataset.clientId = clientId;
    wrap.dataset.sentAt = now();
    var bubble = el("div", "max-w-[82%] whitespace-pre-wrap rounded-[20px] rounded-br-md bg-p-accent-soft px-4 py-2.5 text-base leading-relaxed lg:text-[17px]", text);
    bubble.setAttribute("data-bubble", "");
    wrap.appendChild(bubble);
    var status = el("div", "flex flex-wrap items-center justify-end gap-x-3 gap-y-1 pr-1 text-xs text-p-hint");
    status.setAttribute("data-status", "");
    wrap.appendChild(status);
    list.appendChild(wrap);
    return wrap;
  }

  function render(root) {
    if (window.ParticipantExercise) window.ParticipantExercise.renderReplies(root);
  }

  // A speaker's picture: the same markup as speaker_avatar in templates/participant/_speaker.html.
  function avatarNode(sp) {
    if (sp.image_url) {
      var img = el("img", "h-8 w-8 rounded-full object-cover lg:h-9 lg:w-9");
      img.src = sp.image_url;
      img.alt = "";
      return img;
    }
    var initial = el("span", "flex h-8 w-8 items-center justify-center rounded-full bg-p-accent-soft text-xs font-semibold text-p-accent-ink lg:h-9 lg:w-9 lg:text-[13px]", sp.initial);
    initial.setAttribute("aria-hidden", "true");
    return initial;
  }

  // A speaker's part of a reply: the same markup as reply_part in templates/participant/_speaker.html.
  function partNode(part) {
    var node = el("div", "grid grid-cols-[2rem_minmax(0,1fr)] gap-x-3 lg:grid-cols-[2.25rem_minmax(0,1fr)]");
    node.setAttribute("data-part", "");
    var sp = part.speaker;
    var gutter = el("div", "");
    var column = el("div", "flex min-w-0 flex-col gap-0.5");
    if (sp) {
      node.dataset.speaker = sp.name;
      gutter.appendChild(avatarNode(sp));
      var label = el("div", "flex flex-wrap items-baseline gap-x-2");
      label.setAttribute("data-speaker-label", "");
      label.appendChild(el("span", "text-[15px] font-semibold text-p-ink", sp.name));
      if (sp.role) label.appendChild(el("span", "text-[13px] text-p-hint", sp.role));
      column.appendChild(label);
    }
    var body = el("div", "p-prose text-base leading-[1.65] lg:text-[17px]", part.text);
    body.setAttribute("data-md", "");
    column.appendChild(body);
    node.appendChild(gutter);
    node.appendChild(column);
    return node;
  }

  // A reply. In a chat with a cast, its speakers' parts appear one after
  // another, like separate messages (together if the participant prefers
  // less motion). Returns how long until the last part is shown, in ms.
  var PART_GAP = 700;
  function addReply(data) {
    var parts = data.parts && data.parts.length ? data.parts : null;
    var wrap = el("div", parts ? "flex flex-col gap-4" : "flex flex-col gap-1");
    wrap.dataset.messageId = data.message_id;
    // With a cast, the time lines up with the text, past the pictures' column.
    var time = el("time", parts ? "pl-11 text-xs text-p-hint lg:pl-12" : "text-xs text-p-hint", now());
    if (!parts) {
      var body = el("div", "p-prose text-base leading-[1.65] lg:text-[17px]", data.response);
      body.setAttribute("data-md", "");
      wrap.appendChild(body);
      wrap.appendChild(time);
      list.appendChild(wrap);
      render(wrap);
      announce("New reply.");
      return 0;
    }
    var gap = window.matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : PART_GAP;
    wrap.appendChild(time);
    list.appendChild(wrap);
    parts.forEach(function (part, i) {
      function show() {
        wrap.insertBefore(partNode(part), time);
        render(wrap);
        announce(part.speaker ? "New reply from " + part.speaker.name + "." : "New reply.");
        if (i) scrollDown();
      }
      i && gap ? setTimeout(show, i * gap) : show();
    });
    return (parts.length - 1) * gap;
  }

  // "Sky", "Sky and Star", "Sky, Star and Ann".
  function nameList(names) {
    return names.length < 2 ? names.join("") : names.slice(0, -1).join(", ") + " and " + names[names.length - 1];
  }

  // While the reply is written: the study's chosen animation
  // (static/participant/writing.js). With a cast or a picture, it sits in
  // the same columns as a speaker's part, so the reply appears where it was.
  // Any of the cast may reply, so all of them are named.
  function showWaiting() {
    var d = form.dataset;
    var writers = (d.writers ? JSON.parse(d.writers) : []).map(function (w) {
      return { name: w.name, image: w.image_url, initial: w.initial };
    });
    var writer = writers.length ? { name: nameList(writers.map(function (w) { return w.name; })) } : null;
    var W = window.ClozeWriting;
    var picture = W ? W.pictures(d.writing, writers) : null;
    var label = el("span", "text-sm text-p-ink-3",
                   writers.length > 1 ? "are writing" : writer ? "is writing" : "Writing a reply");
    var wrap;
    if (picture) {
      wrap = el("div", "grid grid-cols-[2rem_minmax(0,1fr)] gap-x-3 lg:grid-cols-[2.25rem_minmax(0,1fr)]");
      var gutter = el("div", "");
      gutter.appendChild(picture);
      var column = el("div", "flex min-w-0 flex-col items-start gap-1.5");
      var line = el("div", "flex flex-wrap items-baseline gap-x-2");
      if (writer) line.appendChild(el("span", "text-[15px] font-semibold text-p-ink", writer.name));
      line.appendChild(label);
      column.appendChild(line);
      if (W) column.appendChild(W.animation(d.writing));
      wrap.appendChild(gutter);
      wrap.appendChild(column);
    } else {
      wrap = el("div", "flex items-center gap-3");
      if (W) wrap.appendChild(W.animation(d.writing));
      wrap.appendChild(label);
    }
    wrap.id = "waiting";
    list.appendChild(wrap);
  }

  function hideWaiting() {
    var waiting = document.getElementById("waiting");
    if (waiting) waiting.remove();
  }

  function scrollDown() {
    window.scrollTo({ top: document.body.scrollHeight, behavior: "smooth" });
  }

  // ── Turns left ──
  function updateTurns(left) {
    if (left == null) return;
    var label = left + (left === 1 ? " turn" : " turns") + " left";
    var header = document.getElementById("turns-left");
    if (header) header.textContent = label;
    var notice = document.getElementById("few-turns");
    if (notice && left <= 5) {
      notice.querySelector("[data-few-turns-count]").textContent = label + " in this exercise.";
      notice.classList.remove("hidden");
      notice.classList.add("flex");
    }
  }

  // ── A message without a reply ──
  // retry: send it again with the same id (the server never saves it twice).
  // edit: put the text back in the reply box; only when it wasn't saved.
  // reload: show the page again, which says why replying stopped.
  function markFailed(wrap, text, reason, opts) {
    var status = wrap.querySelector("[data-status]");
    status.textContent = "";
    status.appendChild(el("span", "font-medium text-p-help", reason));
    function action(label, handler) {
      var button = el("button", "min-h-8 rounded-lg px-2 font-semibold text-p-accent-ink hover:bg-p-raised", label);
      button.type = "button";
      button.addEventListener("click", handler);
      status.appendChild(button);
    }
    if (opts.retry) action("Try again", function () { deliver(wrap, text, wrap.dataset.clientId); });
    if (opts.edit) {
      action("Edit", function () {
        wrap.remove();
        input.value = text;
        grow();
        input.focus();
      });
    }
    if (opts.reload) action("See why", function () { window.location.reload(); });
    announce(reason);
  }

  async function deliver(wrap, text, clientId) {
    if (busy) return;
    busy = true;
    send.disabled = true;
    // The message shows its time, as a sent one does: the server saves it
    // before asking for the reply, and the waiting line says a reply is on
    // its way. A send that fails says so here.
    var status = wrap.querySelector("[data-status]");
    status.textContent = "";
    status.appendChild(el("time", "", wrap.dataset.sentAt || now()));
    showWaiting();
    scrollDown();

    var data, failed = null;
    try {
      // The exercise version this page shows (services/exercise_versions.py).
      var body = { message: text, client_message_id: clientId };
      if (form.dataset.versionId) body.version_id = Number(form.dataset.versionId);
      data = await Cloze.api("POST", "/api/conversation/" + conversationId + "/message", body);
    } catch (e) {
      failed = e;
      data = e.data;
    }
    hideWaiting();
    busy = false;
    send.disabled = false;

    if (!failed) {
      wrap.dataset.messageId = data.user_message_id;
      delete wrap.dataset.pendingReply;
      var shownIn = addReply(data);
      updateTurns(data.turns_remaining);
      scrollDown();
      // The reply ended the exercise (its final message, or the last turn):
      // show it as finished, once the reply is all shown. The page then goes
      // to the end of the chat, not back to where it was scrolled: the
      // finished panel is taller than the reply box and would cover the reply.
      if (data.ended) {
        setTimeout(function () {
          if ("scrollRestoration" in history) history.scrollRestoration = "manual";
          window.location.reload();
        }, 1200 + shownIn);
      }
      return;
    }
    if (failed.status === 0) {
      markFailed(wrap, text, "Couldn't reach Cloze. Check your connection.", { retry: true, edit: true });
    } else if (data.saved) {
      // Saved on the server; only the reply is missing.
      wrap.dataset.messageId = data.user_message_id;
      markFailed(wrap, text, "Saved. The reply didn't come through.", { retry: true });
    } else if (data.in_progress) {
      markFailed(wrap, text, "Still sending. Wait a moment, then try again.", { retry: true });
    } else if (failed.status === 403 && (data.ended || data.turn_limit_reached)) {
      markFailed(wrap, text, "Not sent. " + (data.error || "This conversation has ended."), { reload: true });
    } else if (failed.status >= 500) {
      markFailed(wrap, text, "The reply didn't come through.", { retry: true, edit: true });
    } else {
      markFailed(wrap, text, "Not sent. " + (data.error || "Something went wrong."), { edit: true });
    }
  }

  // A message saved earlier whose reply never came (shown by the server).
  list.querySelectorAll("[data-pending-reply]").forEach(function (wrap) {
    var text = wrap.querySelector("[data-bubble]").textContent;
    wrap.querySelector("[data-retry]").addEventListener("click", function () {
      deliver(wrap, text, wrap.dataset.clientId);
    });
  });

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    var text = input.value.trim();
    if (!text || busy) return;
    input.value = "";
    grow();
    var clientId = newId();
    deliver(addOwn(text, clientId), text, clientId);
  });
})();
