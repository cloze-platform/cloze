// While a reply is written: the animation the study chose (Study settings,
// "While a reply is written"; ProviderFeatureFlags.writing_indicator).
//   dots      three bouncing dots in a bubble
//   pencil    a pencil drawing a line
//   robot     a little robot writing
//   scribble  a pencil on the writer's picture, and a handwriting line
// Styled by static/participant/writing.css in the site's palette. Used by
// static/participant/chat.js and by Study Design's preview of the four.
(function () {
  "use strict";

  var STYLES = ["dots", "pencil", "robot", "scribble"];

  // The site's pencil icon (llm_chat/utils/icons.py, "pencil").
  function pencil(size) {
    return '<svg aria-hidden="true" focusable="false" width="' + size + '" height="' + size + '" viewBox="0 0 24 24" ' +
      'fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' +
      '<path d="M4 20h4l10.5-10.5a2.83 2.83 0 0 0-4-4L4 16v4"/><path d="M13.5 6.5l4 4"/></svg>';
  }

  // Fixed markup: nothing in it comes from the page or the study.
  var MARKUP = {
    dots: "<span></span><span></span><span></span>",
    pencil: '<span class="czw-line"></span>' + pencil(20),
    robot: '<svg width="150" height="40" viewBox="0 0 150 40" aria-hidden="true" focusable="false">' +
      '<line class="czw-antenna" x1="17" y1="6" x2="17" y2="11"/><circle class="czw-bulb" cx="17" cy="5" r="2.2"/>' +
      '<rect class="czw-body" x="6" y="11" width="22" height="16" rx="6"/>' +
      '<g class="czw-eyes"><circle class="czw-eye" cx="13" cy="19" r="1.8"/><circle class="czw-eye" cx="21" cy="19" r="1.8"/></g>' +
      '<rect class="czw-body" x="9" y="28" width="16" height="9" rx="3"/>' +
      '<g class="czw-hand"><line class="czw-arm" x1="25" y1="32" x2="36" y2="30"/><line class="czw-tip" x1="36" y1="30" x2="42" y2="36"/></g>' +
      '<path class="czw-ink" d="M46 34C52 24 58 40 64 30S76 22 82 32 94 40 100 30 112 22 118 32 130 38 138 30"/></svg>',
    scribble: '<svg width="120" height="24" viewBox="0 0 120 24" aria-hidden="true" focusable="false">' +
      '<path class="czw-ink" d="M2 16C8 4 14 24 20 12S32 4 38 14 50 22 56 12 68 4 74 14 86 22 92 12 104 6 116 14"/></svg>'
  };

  function valid(style) {
    return STYLES.indexOf(style) >= 0 ? style : STYLES[0];
  }

  // The animation. It's decorative: the words beside it say what's happening.
  function animation(style) {
    style = valid(style);
    var node = document.createElement("span");
    node.className = "czw czw-" + style;
    node.setAttribute("aria-hidden", "true");
    node.innerHTML = MARKUP[style];
    return node;
  }

  // What goes in the pictures' column, or null: the writer's picture (with a
  // moving pencil for "scribble"), or for "scribble" in a chat without
  // characters, a pencil in a circle. writer: {name, image, initial} or null.
  function picture(style, writer) {
    style = valid(style);
    if (!writer && style !== "scribble") return null;
    var wrap = document.createElement("span");
    wrap.className = "czw-picture";
    wrap.setAttribute("aria-hidden", "true");
    if (!writer) {
      wrap.className += " czw-pen";
      wrap.innerHTML = pencil(18);
      return wrap;
    }
    if (writer.image) {
      var img = document.createElement("img");
      img.className = "czw-face";
      img.src = writer.image;
      img.alt = "";
      wrap.appendChild(img);
    } else {
      var initial = document.createElement("span");
      initial.className = "czw-face czw-initial";
      initial.textContent = writer.initial || (writer.name || "").charAt(0);
      wrap.appendChild(initial);
    }
    if (style === "scribble") {
      var badge = document.createElement("span");
      badge.className = "czw-badge";
      badge.innerHTML = pencil(12);
      wrap.appendChild(badge);
    }
    return wrap;
  }

  // The same for a chat's cast, any of whom may reply: one writer's picture
  // as above; with more, the first two pictures overlapping. writers: a list
  // of {name, image, initial}.
  function pictures(style, writers) {
    if (!writers || writers.length < 2) return picture(style, writers && writers[0]);
    var wrap = picture(style, writers[0]);
    var second = picture(style, writers[1]).querySelector(".czw-face");
    wrap.insertBefore(second, wrap.querySelector(".czw-face").nextSibling);
    wrap.className += " czw-group";
    return wrap;
  }

  window.ClozeWriting = { STYLES: STYLES, animation: animation, picture: picture, pictures: pictures };
})();
