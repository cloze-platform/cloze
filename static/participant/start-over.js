// A test participant's Start over (services/test_participants.py): this
// conversation ends and stays in the data, and a new one opens with the
// exercise as it's saved now.
(function () {
  var button = document.querySelector("[data-start-over]");
  if (!button) return;
  button.addEventListener("click", async function () {
    if (!window.confirm("Start this exercise over? This conversation ends, and a new one starts with the exercise as it's saved now.")) return;
    button.disabled = true;
    try {
      var data = await Cloze.api("POST", "/api/conversations/" + button.dataset.startOver + "/start-over", {});
      window.location.assign("/exercise/" + data.conversation_id);
    } catch (e) {
      button.disabled = false;
      Cloze.announce(e.message);
      window.alert(e.message);
    }
  });
})();
