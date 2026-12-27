// Clicking on pictures (areas and teaching), showing the right rule fields, fresh pictures.
(function () {
  "use strict";

  function board(box) {
    var img = box.querySelector("img"), canvas = box.querySelector("canvas");
    var form = document.getElementById(box.dataset.form);
    var teaching = box.dataset.mode === "teach";
    var points = [], clicks = [];

    function draw() {
      canvas.width = img.clientWidth;
      canvas.height = img.clientHeight;
      var pen = canvas.getContext("2d"), w = canvas.width, h = canvas.height;
      if (teaching) {
        clicks.forEach(function (c) {
          pen.beginPath();
          pen.arc(c.x * w, c.y * h, 6, 0, 2 * Math.PI);
          pen.fillStyle = c.yes ? "#16a34a" : "#dc2626";
          pen.strokeStyle = "#fff";
          pen.lineWidth = 2;
          pen.fill();
          pen.stroke();
        });
        form.elements.yes.value = JSON.stringify(clicks.filter(function (c) { return c.yes; }).map(function (c) { return [c.x, c.y]; }));
        form.elements.no.value = JSON.stringify(clicks.filter(function (c) { return !c.yes; }).map(function (c) { return [c.x, c.y]; }));
        document.getElementById("count").textContent = clicks.filter(function (c) { return c.yes; }).length + " marked as it, " +
          clicks.filter(function (c) { return !c.yes; }).length + " as not it";
      } else {
        if (points.length) {
          pen.beginPath();
          points.forEach(function (p, i) { pen[i ? "lineTo" : "moveTo"](p[0] * w, p[1] * h); });
          pen.closePath();
          pen.fillStyle = "rgba(255, 210, 0, 0.2)";
          pen.strokeStyle = "#ffd200";
          pen.lineWidth = 3;
          pen.fill();
          pen.stroke();
          points.forEach(function (p) { pen.fillStyle = "#ffd200"; pen.fillRect(p[0] * w - 4, p[1] * h - 4, 8, 8); });
        }
        form.elements.points.value = JSON.stringify(points);
      }
    }

    canvas.addEventListener("click", function (event) {
      var r = canvas.getBoundingClientRect();
      var x = Math.min(1, Math.max(0, (event.clientX - r.left) / r.width));
      var y = Math.min(1, Math.max(0, (event.clientY - r.top) / r.height));
      x = Math.round(x * 10000) / 10000;
      y = Math.round(y * 10000) / 10000;
      if (teaching) {
        clicks.push({ x: x, y: y, yes: form.querySelector("input[name=side]:checked").value === "yes" });
      } else {
        points.push([x, y]);
      }
      draw();
    });
    box.parentNode.querySelectorAll("button[data-do]").forEach(function (button) {
      button.addEventListener("click", function () {
        var list = teaching ? clicks : points;
        if (button.dataset.do === "undo") { list.pop(); } else { list.length = 0; }
        draw();
      });
    });
    if (box.dataset.area) { points = JSON.parse(box.dataset.area) || []; }
    if (img.complete) { draw(); } else { img.addEventListener("load", draw); }
    window.addEventListener("resize", draw);
  }

  function fields() {
    var type = document.getElementById("rule-type");
    if (!type) { return; }
    function show() {
      document.querySelectorAll("[data-for]").forEach(function (row) {
        row.hidden = row.dataset.for.split(" ").indexOf(type.value) < 0;
      });
    }
    type.addEventListener("change", show);
    show();
  }

  function fresh() {
    document.querySelectorAll("img[data-fresh]").forEach(function (img) {
      var base = img.getAttribute("src");
      window.setInterval(function () {
        var next = new Image();
        next.onload = function () { img.src = next.src; };
        next.src = base + "&at=" + Date.now();
      }, 5000);
    });
  }

  document.querySelectorAll(".board").forEach(board);
  fields();
  fresh();
})();
