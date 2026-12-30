// The AVARA world at the end of the home page: a planet of metal plates with light in the seams. Decoration only.
// It turns for a few seconds when it comes into view, then follows the pointer, or the scrolling on a touch screen. Without scripts the eclipse stays.
(function () {
  var host = document.querySelector('.last-call .eclipse');
  if (!host || !window.IntersectionObserver) return;
  var canvas = document.createElement('canvas'), ctx = canvas.getContext('2d');
  if (!ctx) return;
  var still = matchMedia('(prefers-reduced-motion:reduce)').matches;
  function unit(v) { var l = Math.hypot(v[0], v[1], v[2]); return [v[0] / l, v[1] / l, v[2] / l]; }
  function mid(a, b) { return unit([a[0] + b[0], a[1] + b[1], a[2] + b[2]]); }
  // an icosahedron, split three times
  var g = (1 + Math.sqrt(5)) / 2;
  var p = [[-1, g, 0], [1, g, 0], [-1, -g, 0], [1, -g, 0], [0, -1, g], [0, 1, g], [0, -1, -g], [0, 1, -g], [g, 0, -1], [g, 0, 1], [-g, 0, -1], [-g, 0, 1]].map(unit);
  var faces = [[0, 11, 5], [0, 5, 1], [0, 1, 7], [0, 7, 10], [0, 10, 11], [1, 5, 9], [5, 11, 4], [11, 10, 2], [10, 7, 6], [7, 1, 8], [3, 9, 4], [3, 4, 2], [3, 2, 6], [3, 6, 8], [3, 8, 9], [4, 9, 5], [2, 4, 11], [6, 2, 10], [8, 6, 7], [9, 8, 1]]
    .map(function (f) { return [p[f[0]], p[f[1]], p[f[2]]]; });
  for (var n = 0; n < 2; n++) faces = faces.reduce(function (out, f) {
    var a = mid(f[0], f[1]), b = mid(f[1], f[2]), c = mid(f[2], f[0]);
    out.push([f[0], a, c], [f[1], b, a], [f[2], c, b], [a, b, c]); return out;
  }, []);
  var seed = 7;
  function random() { seed = (seed * 16807) % 2147483647; return seed / 2147483647; }
  var metals = [[126, 150, 134], [52, 88, 64], [34, 66, 45], [82, 108, 90], [24, 48, 33]];
  var plates = faces.map(function (f) {
    var c = unit([f[0][0] + f[1][0] + f[2][0], f[0][1] + f[1][1] + f[2][1], f[0][2] + f[1][2] + f[2][2]]), lift = 0.93 + random() * 0.07;
    return { normal: c, metal: metals[Math.floor(random() * metals.length)], lit: random() < 0.035,
      points: f.map(function (v) { return [0, 1, 2].map(function (i) { return (c[i] + (v[i] - c[i]) * 0.93) * lift; }); }) };
  });
  var light = unit([-0.55, 0.75, 0.5]), tilt = 0.38, size = 0;
  function turn(v, s, c, ts, tc) { var x = v[0] * c + v[2] * s, z = v[2] * c - v[0] * s; return [x, v[1] * tc - z * ts, v[1] * ts + z * tc]; }
  function draw(angle) {
    var r = size / 2, s = Math.sin(angle), c = Math.cos(angle), ts = Math.sin(tilt), tc = Math.cos(tilt);
    ctx.clearRect(0, 0, size, size);
    var core = ctx.createRadialGradient(r * 0.7, r * 0.55, 0, r, r, r * 0.95);
    core.addColorStop(0, '#d9f29a'); core.addColorStop(0.55, '#8fc04a'); core.addColorStop(1, '#1c3a1c');
    ctx.fillStyle = core; ctx.beginPath(); ctx.arc(r, r, r * 0.925, 0, 7); ctx.fill();
    plates.forEach(function (plate) {
      var m = turn(plate.normal, s, c, ts, tc);
      if (m[2] < -0.12) return;
      var shade = 0.13 + 1.05 * Math.max(0, m[0] * light[0] + m[1] * light[1] + m[2] * light[2]);
      ctx.fillStyle = plate.lit ? '#c4e47c' : 'rgb(' + plate.metal.map(function (v) { return Math.round(v * shade); }).join() + ')';
      ctx.beginPath();
      plate.points.forEach(function (v) { var q = turn(v, s, c, ts, tc); ctx.lineTo(r + q[0] * r, r - q[1] * r); });
      ctx.closePath(); ctx.fill();
    });
  }
  var angle = 0.4, target = angle, frame = 0, started = false;
  function step() {
    angle += (target - angle) * 0.022;
    draw(angle);
    frame = Math.abs(target - angle) > 0.002 ? requestAnimationFrame(step) : 0;
  }
  function go() { if (!frame) frame = requestAnimationFrame(step); }
  function fit() {
    var next = Math.round(host.clientWidth * Math.min(devicePixelRatio || 1, 2));
    if (next === size) return;  // a phone also reports a resize when its address bar slides away
    size = next;
    canvas.width = canvas.height = size; draw(angle);
  }
  new IntersectionObserver(function (seen) {
    if (!seen[0].isIntersecting) { cancelAnimationFrame(frame); frame = 0; return; }
    if (!size) { fit(); host.append(canvas); host.classList.add('world'); addEventListener('resize', fit); }
    if (still) return;
    if (!started) { started = true; target = angle + 1.9; }
    go();
  }).observe(host);
  var from = scrollY;
  if (!still && matchMedia('(pointer:coarse)').matches) addEventListener('scroll', function () {
    var moved = scrollY - from; from = scrollY;
    if (frame || (started && host.getBoundingClientRect().top < innerHeight && host.getBoundingClientRect().bottom > 0)) { target += moved * 0.003; go(); }
  }, { passive: true });
  if (!still) host.closest('section').addEventListener('pointermove', function (e) {
    if (e.pointerType !== 'mouse' || !size) return;
    target = 2.3 + (e.clientX / innerWidth - 0.5) * 1.6; go();
  });
})();
