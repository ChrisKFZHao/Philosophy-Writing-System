// Serif template, slides (PDF only): shrink text on overflow, as PowerPoint's autofit does.
// Each slide body (<div class="body">, added by slides.lua) steps its font size down
// through PowerPoint's autofit scales until the text fits the body placeholder.
(function () {
  var scales = [1, 0.925, 0.85, 0.775, 0.7, 0.625, 0.55, 0.475, 0.4];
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
  fit();
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(fit);
  }
})();
