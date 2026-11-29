// The notebook (templates/participant/notebook.html and notebook_page.html).
//
// Contents: a New mark on pages with lines saved since the participant last
// opened the notebook (remembered on this device), and search with filters,
// in the browser, over every entry.
//
// A page: the participant's thought on each line, saved as they write and when
// they leave the field or the page (PUT /api/selections/<id>); "…" menus;
// Remove with time to Undo before the line is deleted
// (DELETE /api/selections/<id>).
(function () {
  function remember(key, value) {
    try { localStorage.setItem(key, value); } catch (e) { /* not remembered */ }
  }
  function recall(key) {
    try { return localStorage.getItem(key); } catch (e) { return null; }
  }
  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }

  // The server's clock, so New marks and "Last 7 days" don't depend on the
  // device's.
  var contentsEl = document.querySelector("[data-contents]");
  var serverNow = contentsEl ? parseFloat(contentsEl.getAttribute("data-now")) : NaN;
  if (isNaN(serverNow)) serverNow = Date.now() / 1000;

  // ── Contents: New marks ──
  var SEEN_KEY = "cloze.notebookSeen";
  var cards = document.querySelectorAll("[data-page-card]");
  if (cards.length) {
    var seen = parseFloat(recall(SEEN_KEY));
    if (!isNaN(seen)) {
      cards.forEach(function (card) {
        if (parseFloat(card.getAttribute("data-latest")) > seen) card.querySelector("[data-new]").hidden = false;
      });
    }
    remember(SEEN_KEY, String(serverNow));
  }

  // ── Contents: search and filters ──
  var area = document.querySelector("[data-search-area]");
  var dataEl = document.getElementById("notebook-data");
  if (area && dataEl) {
    var entries = JSON.parse(dataEl.textContent);
    var input = document.getElementById("nb-search");
    var chipsRow = area.querySelector("[data-chips]");
    var chips = Array.prototype.slice.call(area.querySelectorAll("[data-chip]"));
    var results = area.querySelector("[data-results]");
    var count = area.querySelector("[data-result-count]");
    var contents = document.querySelector("[data-contents]");
    var opener = document.querySelector("[data-search-open]");
    var closer = area.querySelector("[data-search-close]");
    var wide = window.matchMedia("(min-width: 1024px)");
    var chip = "all";
    var open = false;   // on a phone: the search screen is showing
    var WEEK = 7 * 86400;

    function fold(s) {
      return (s || "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();
    }
    entries.forEach(function (e) { e._text = fold(e.text + " " + e.thought + " " + e.page + " " + e.chapter); });

    function matches(e, words) {
      if (chip === "thoughts" && !e.thought) return false;
      if (chip === "week" && e.saved < serverNow - WEEK) return false;
      if (chip.indexOf("speaker:") === 0 && e.speaker !== chip.slice(8)) return false;
      return words.every(function (w) { return e._text.indexOf(w) !== -1; });
    }

    function result(e) {
      var item = el("li", "nb-paper flex flex-col gap-2 rounded-md px-4 py-3.5");
      var where = el("a", "self-start text-[13px] font-semibold text-p-accent-ink", e.chapter + " · " + e.page);
      where.href = e.url;
      item.appendChild(where);
      item.appendChild(el("blockquote", "nb-serif text-[17px] leading-relaxed text-p-ink", "“" + e.text + "”"));
      var meta = el("div", "flex flex-wrap items-center gap-x-2 text-[13px] text-p-paper-hint");
      if (e.speaker) meta.appendChild(el("span", "font-semibold text-p-ink-2", e.speaker));
      meta.appendChild(el("span", "", (e.speaker ? "· " : "") + e.date));
      if (e.chat_url) {   // none for a chat that isn't in the Exercises menu
        var back = el("a", "font-semibold text-p-accent-ink", "See it in the chat ↗");
        back.href = e.chat_url;
        meta.appendChild(el("span", "", "·"));
        meta.appendChild(back);
      }
      item.appendChild(meta);
      if (e.thought) item.appendChild(el("p", "text-base leading-relaxed text-p-pen", e.thought));
      return item;
    }

    function update() {
      var words = fold(input.value).split(/\s+/).filter(Boolean);
      var searching = words.length > 0 || chip !== "all";
      // On a computer the chips show while searching, or while focus is
      // anywhere in the search area (so Tab can reach them).
      var showChips = wide.matches ? (searching || area.contains(document.activeElement)) : open;
      chipsRow.classList.toggle("hidden", !showChips);
      chipsRow.classList.toggle("flex", showChips);
      contents.hidden = searching || (!wide.matches && open);
      results.textContent = "";
      results.classList.toggle("hidden", !searching);
      results.classList.toggle("flex", searching);
      if (!searching) { count.textContent = ""; return; }
      var found = entries.filter(function (e) { return matches(e, words); });
      found.forEach(function (e) { results.appendChild(result(e)); });
      count.textContent = found.length ? found.length + (found.length === 1 ? " line" : " lines")
                                       : "Nothing matches. Try other words, or All.";
    }

    input.addEventListener("input", update);
    area.addEventListener("focusin", update);
    area.addEventListener("focusout", function () { setTimeout(update, 0); });
    chips.forEach(function (button) {
      button.addEventListener("click", function () {
        chip = button.getAttribute("data-chip");
        chips.forEach(function (c) { c.setAttribute("aria-pressed", String(c === button)); });
        update();
      });
    });

    function setOpen(value) {
      open = value;
      area.classList.toggle("hidden", !open);
      area.classList.toggle("flex", open);
      if (opener) opener.setAttribute("aria-expanded", String(open));
      if (!open) {
        input.value = "";
        chip = "all";
        chips.forEach(function (c) { c.setAttribute("aria-pressed", String(c.getAttribute("data-chip") === "all")); });
      }
      update();
      if (open) input.focus(); else if (opener) opener.focus();
    }
    if (opener) opener.addEventListener("click", function () { setOpen(true); });
    if (closer) closer.addEventListener("click", function () { setOpen(false); });
    wide.addEventListener("change", update);
  }

  // ── A page: thoughts ──
  function grow(field) {
    field.style.height = "auto";
    field.style.height = field.scrollHeight + "px";
  }

  var unsaved = [];   // each thought's save, for leaving the page

  document.querySelectorAll("[data-entry]").forEach(function (entry) {
    var id = entry.getAttribute("data-entry");
    var field = entry.querySelector("[data-thought]");
    var status = entry.querySelector("[data-thought-status]");
    var saved = field.value.trim();
    var timer = null;
    var queue = Promise.resolve();   // one save at a time, in order
    grow(field);

    function save(leaving) {
      clearTimeout(timer);
      var value = field.value.trim();
      if (value === saved) return queue;
      saved = value;   // what the server will have once this save lands
      status.textContent = "Saving…";
      queue = queue.then(function () {
        return Cloze.api("PUT", "/api/selections/" + id, { note: value }, leaving).then(function () {
          if (status.textContent === "Saving…") status.textContent = "Saved";
          setTimeout(function () { if (status.textContent === "Saved") status.textContent = ""; }, 2000);
        }, function (e) {
          saved = null;   // try again on the next change or blur
          status.textContent = e.message || "Not saved. Check your connection and try again.";
        });
      });
      return queue;
    }
    field.addEventListener("input", function () {
      grow(field);
      clearTimeout(timer);
      timer = setTimeout(save, 1500);
    });
    field.addEventListener("blur", function () { save(); });
    unsaved.push(function () { save(true); });
  });
  window.addEventListener("pagehide", function () { unsaved.forEach(function (flush) { flush(); }); });

  // ── A page: "…" menus ──
  var menus = Array.prototype.slice.call(document.querySelectorAll("[data-menu]"));
  function closeMenus(except) {
    menus.forEach(function (button) {
      var list = document.getElementById(button.getAttribute("aria-controls"));
      if (button === except || !list) return;   // a removed line's menu is gone
      button.setAttribute("aria-expanded", "false");
      list.hidden = true;
    });
  }
  menus.forEach(function (button) {
    var list = document.getElementById(button.getAttribute("aria-controls"));
    button.addEventListener("click", function (event) {
      event.stopPropagation();
      var opening = list.hidden;
      closeMenus(button);
      list.hidden = !opening;
      button.setAttribute("aria-expanded", String(opening));
      if (opening) list.querySelector("[role=menuitem]").focus();
    });
    list.addEventListener("keydown", function (event) {
      if (event.key === "Escape") { list.hidden = true; button.setAttribute("aria-expanded", "false"); button.focus(); }
    });
  });
  document.addEventListener("click", function () { closeMenus(null); });

  // ── A page: remove, with time to undo ──
  // Undo stays while it has focus or the pointer is on it, then 10 seconds
  // more. Leaving the page completes the removal.
  var toast = document.querySelector("[data-toast]");
  var pending = null;   // { entry, timer }
  var UNDO_MS = 10000;

  function deleteNow(id) {
    // keepalive: still sent if the participant leaves the page meanwhile.
    return Cloze.api("DELETE", "/api/selections/" + id, {}, true);
  }
  function startTimer() {
    if (!pending) return;
    clearTimeout(pending.timer);
    pending.timer = setTimeout(commit, UNDO_MS);
  }
  function holdTimer() { if (pending) clearTimeout(pending.timer); }
  // Where focus goes once a removed line is gone: the next line, the one
  // before, or the page's title.
  function focusAfter(entry) {
    var all = Array.prototype.slice.call(document.querySelectorAll("[data-entry]:not([hidden])"));
    var after = all.filter(function (e) { return entry.compareDocumentPosition(e) & Node.DOCUMENT_POSITION_FOLLOWING; });
    var before = all.filter(function (e) { return entry.compareDocumentPosition(e) & Node.DOCUMENT_POSITION_PRECEDING; });
    var next = after[0] || before[before.length - 1];
    return next ? next.querySelector("[data-menu]") : document.getElementById("nb-title");
  }
  function refreshCounts() {
    var left = document.querySelectorAll("[data-entry]:not([hidden])");
    var thoughts = Array.prototype.filter.call(left, function (e) { return e.querySelector("[data-thought]").value.trim(); }).length;
    var counts = document.querySelector("[data-page-counts]");
    if (counts) counts.textContent = left.length + (left.length === 1 ? " line" : " lines") +
      (thoughts ? " · " + thoughts + (thoughts === 1 ? " thought" : " thoughts") : "");
    var empty = document.querySelector("[data-page-empty]");
    if (empty) empty.hidden = left.length > 0;
  }
  function commit() {
    if (!pending) return;
    var entry = pending.entry;
    clearTimeout(pending.timer);
    pending = null;
    var hadFocus = toast.contains(document.activeElement) || document.activeElement === document.body;
    toast.hidden = true;
    toast.classList.remove("flex");
    if (hadFocus) {
      var to = focusAfter(entry);
      if (to) to.focus();
    }
    deleteNow(entry.getAttribute("data-entry")).then(function () {
      entry.remove();
    }, function (e) {
      // Not removed: put the line back and say why.
      entry.hidden = false;
      refreshCounts();
      var status = entry.querySelector("[data-thought-status]");
      if (status) status.textContent = "Not removed. " + e.message;
      Cloze.announce("That line wasn't removed. " + e.message);
    });
  }
  document.querySelectorAll("[data-remove]").forEach(function (button) {
    button.addEventListener("click", function () {
      commit();
      var entry = button.closest("[data-entry]");
      closeMenus(null);
      entry.hidden = true;
      refreshCounts();
      pending = { entry: entry, timer: null };
      toast.hidden = false;
      toast.classList.add("flex");
      toast.querySelector("[data-undo]").focus();
      if (!toast.contains(document.activeElement)) startTimer();   // otherwise it starts when focus leaves
      Cloze.announce("Removed from your notebook. Undo is available for 10 seconds.");
    });
  });
  if (toast) {
    toast.querySelector("[data-undo]").addEventListener("click", function () {
      if (!pending) return;
      clearTimeout(pending.timer);
      pending.entry.hidden = false;
      refreshCounts();
      var focusTo = pending.entry.querySelector("[data-menu]");
      pending = null;
      toast.hidden = true;
      toast.classList.remove("flex");
      Cloze.announce("Put back.");
      if (focusTo) focusTo.focus();
    });
    toast.addEventListener("focusin", holdTimer);
    toast.addEventListener("focusout", startTimer);
    toast.addEventListener("pointerenter", holdTimer);
    toast.addEventListener("pointerleave", function () { if (!toast.contains(document.activeElement)) startTimer(); });
    window.addEventListener("pagehide", commit);
  }

  // ── A page: arriving at one line (from search) ──
  var target = location.hash && document.getElementById(location.hash.slice(1));
  if (target && target.hasAttribute("data-entry")) {
    target.scrollIntoView({ block: "center" });
    target.classList.add("nb-flash");
  }
})();
