// Serif template, slides (PDF only): shrink text on overflow, as PowerPoint's autofit does,
// and keep a paragraph from ending on a line of one or two characters.
// Each slide body (<div class="body">, added by slides.lua) steps its font size down
// through PowerPoint's autofit scales until the text fits the body placeholder.
(function () {
  var scales = [1, 0.925, 0.85, 0.775, 0.7, 0.625, 0.55, 0.475, 0.4];
  var MIN_LAST = 4; // fewest characters allowed on a paragraph's last line

  function fit() {
    var bodies = document.querySelectorAll("section.level1 > .body");
    for (var b = 0; b < bodies.length; b++) {
      var body = bodies[b];
      for (var i = 0; i < scales.length; i++) {
        body.style.fontSize = scales[i] === 1 ? "" : scales[i] * 100 + "%";
        if (body.scrollHeight <= body.clientHeight + 1) break;
      }
      body.setAttribute("data-scale", body.style.fontSize || "100%");
    }
  }

  // The last non-blank text node of a list item or paragraph, not counting nested lists.
  function lastTextNode(el) {
    var walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    var last = null;
    var node;
    while ((node = walker.nextNode())) {
      var nested = false;
      for (var p = node.parentNode; p && p !== el; p = p.parentNode) {
        if (p.tagName === "UL" || p.tagName === "OL") { nested = true; break; }
      }
      if (!nested && node.nodeValue.trim()) last = node;
    }
    return last;
  }

  function charTop(node, offset) {
    var range = document.createRange();
    range.setStart(node, offset);
    range.setEnd(node, offset + 1);
    return range.getBoundingClientRect().top;
  }

  // A short last line takes a few characters from the line above: the paragraph's tail
  // is wrapped in a no-wrap span. The moved characters fit on the short line, so this
  // never adds a line and cannot make a fitted slide overflow.
  function fixOrphans() {
    var blocks = document.querySelectorAll("section.level1 > .body li, section.level1 > .body p");
    for (var i = 0; i < blocks.length; i++) {
      var el = blocks[i];
      var node = lastTextNode(el);
      if (!node || (node.parentNode.className || "").indexOf("orphan-guard") >= 0) continue;
      var end = node.nodeValue.replace(/\s+$/, "").length;
      if (end < MIN_LAST + 2) continue;
      var tolerance = parseFloat(getComputedStyle(node.parentNode).fontSize) / 2;
      var lastTop = charTop(node, end - 1);
      var count = 1;
      while (count < MIN_LAST && end - 1 - count >= 0 &&
             Math.abs(charTop(node, end - 1 - count) - lastTop) < tolerance) {
        count++;
      }
      if (count >= MIN_LAST || end - 1 - count < 0) continue;
      var tail = node.splitText(end - (MIN_LAST + 1));
      var guard = document.createElement("span");
      guard.className = "orphan-guard";
      guard.style.whiteSpace = "nowrap";
      tail.parentNode.insertBefore(guard, tail);
      guard.appendChild(tail);
    }
  }

  function layout() {
    fit();
    fixOrphans();
  }

  layout();
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(layout);
  }
})();
