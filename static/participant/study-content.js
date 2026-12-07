// The study team's Markdown on Home and on a study page: each
// [data-study-md] holds the text, escaped by the server; it's rendered here
// by renderStudyMarkdown (static/js/shared.js), which sanitises it and builds
// any video card. Without it, the text stays as it is, as plain text.
(function () {
  if (typeof renderStudyMarkdown !== "function") return;
  document.querySelectorAll("[data-study-md]").forEach(function (el) {
    el.replaceChildren(renderStudyMarkdown(el.textContent));
    el.setAttribute("data-study-done", "");
  });
})();
