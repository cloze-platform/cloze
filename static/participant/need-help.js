// Need help?: the study team's help with this exercise, in a dialog from the
// reply box. Its buttons fill in the reply box ("Star, can you help me?") for
// the participant to read and send, open the chat's guide, or go to a link.
// Nothing is sent for them, and what they'd already typed stays. Get help now
// (help.js) is separate, for a crisis.
(function () {
  var dialog = document.getElementById("need-help-dialog");
  if (!dialog || typeof dialog.showModal !== "function") return;
  var reply = document.getElementById("reply");

  // Capture, so this dialog is closed before another opens (Get help now, the
  // guide) and its focus doesn't come back here.
  document.addEventListener("click", function (event) {
    if (event.target.closest("[data-need-help-open]")) {
      event.preventDefault();
      dialog.showModal();
      return;
    }
    if (!dialog.open) return;
    if (event.target === dialog || event.target.closest("[data-need-help-close], [data-need-help-dismiss]")) {
      dialog.close();
      return;
    }
    if (event.target.closest("[data-need-help-guide]")) {
      dialog.close();
      if (window.ParticipantPanel) window.ParticipantPanel.open("guide");
      return;
    }
    var fill = event.target.closest("[data-need-help-fill]");
    if (fill && reply) {
      dialog.close();
      var words = fill.getAttribute("data-need-help-fill");
      var draft = reply.value.replace(/\s+$/, "");
      reply.value = draft ? draft + "\n" + words : words;
      reply.dispatchEvent(new Event("input", { bubbles: true }));   // the box grows to fit
      reply.focus();
      reply.setSelectionRange(reply.value.length, reply.value.length);
      if (window.Cloze) Cloze.announce("Added to your reply. Read it, then send it when you're ready.");
    }
  }, true);
})();
