// The study team's Markdown on Home and on a study page: each
// [data-study-md] holds the text, escaped by the server; it's rendered here
// by renderStudyMarkdown (static/js/shared.js), which sanitizes it and builds
// any video card. Without it, the text stays as it is, as plain text.
// data-videos="off": the admin has turned videos off, so no card is built.
(function () {
  if (typeof renderStudyMarkdown !== "function") return;
  document.querySelectorAll("[data-study-md]").forEach(function (el) {
    el.replaceChildren(renderStudyMarkdown(el.textContent, { videos: el.dataset.videos !== "off" }));
    el.setAttribute("data-study-done", "");
  });
})();
