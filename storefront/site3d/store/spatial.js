// The spatial 3D scene. One WebGL2 canvas, no library. The app screens are the page's own <img> elements used as textures.
// Without WebGL2 (or this file) the page keeps its normal layout: the layout hangs on the class "spatial" on <html>
// (set in the page's head, so nothing moves later), and "live" says that the scene has taken the picture's place.
(function () {
  'use strict';
  var root = document.documentElement, still = matchMedia('(prefers-reduced-motion: reduce)');
  var space = document.querySelector('.space'), plain = document.querySelector('.hero:not(.launch)');

  // ---- glass slabs lean towards the pointer (mouse only)
  if (matchMedia('(hover:hover) and (pointer:fine)').matches) {
    document.querySelectorAll('.plan,.step,#installers .feature,.links .feature,.founders > div,.download-card,.price-list tbody tr').forEach(function (slab) {
      slab.classList.add('slab');
      slab.addEventListener('pointermove', function (e) {
        if (still.matches) return;
        var r = slab.getBoundingClientRect(), x = (e.clientX - r.left) / r.width, y = (e.clientY - r.top) / r.height, k = Math.min(1, 320 / r.width);
        slab.style.setProperty('--ry', ((x - .5) * 14 * k).toFixed(2) + 'deg'); slab.style.setProperty('--rx', ((.5 - y) * 9 * k).toFixed(2) + 'deg');
        slab.style.setProperty('--gx', (x * 100).toFixed(1) + '%'); slab.style.setProperty('--gy', (y * 100).toFixed(1) + '%');
      });
      slab.addEventListener('pointerleave', function () { slab.style.setProperty('--ry', '0deg'); slab.style.setProperty('--rx', '0deg'); });
    });
  }

  var host = space || plain;
  if (!host) return;
  var sky = document.createElement('div'), canvas = document.createElement('canvas');
  sky.className = 'sky'; sky.setAttribute('aria-hidden', 'true'); sky.append(canvas);
  var track = document.createElement('div'); track.className = 'sky-track'; track.append(sky);   // the scene stays inside its own part of the page
  // the page comes first: the scene starts when everything has loaded and the browser is idle; until then the picture is there
  function soon() { (window.requestIdleCallback || setTimeout)(start, window.requestIdleCallback ? { timeout: 2500 } : 300); }
  if (document.readyState === 'complete') soon(); else addEventListener('load', soon);

  function start() {
  var gl = canvas.getContext('webgl2', { alpha: true, antialias: true, powerPreference: 'low-power', failIfMajorPerformanceCaveat: true });
  if (!gl) { root.classList.remove('spatial'); return; }  // no graphics chip: the normal layout and picture
  host.prepend(track);
  canvas.addEventListener('webglcontextlost', function () { root.classList.remove('spatial', 'live'); track.remove(); dead = true; });
  var dead = false, live = false;

  // ---- small matrix kit (column major)
  function mul(a, b) { var o = new Float32Array(16); for (var c = 0; c < 4; c++) for (var r = 0; r < 4; r++) o[c * 4 + r] = a[r] * b[c * 4] + a[4 + r] * b[c * 4 + 1] + a[8 + r] * b[c * 4 + 2] + a[12 + r] * b[c * 4 + 3]; return o; }
  function move(x, y, z) { return new Float32Array([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, x, y, z, 1]); }
  function size(x, y, z) { return new Float32Array([x, 0, 0, 0, 0, y, 0, 0, 0, 0, z, 0, 0, 0, 0, 1]); }
  function rx(a) { var c = Math.cos(a), s = Math.sin(a); return new Float32Array([1, 0, 0, 0, 0, c, s, 0, 0, -s, c, 0, 0, 0, 0, 1]); }
  function ry(a) { var c = Math.cos(a), s = Math.sin(a); return new Float32Array([c, 0, -s, 0, 0, 1, 0, 0, s, 0, c, 0, 0, 0, 0, 1]); }
  function rz(a) { var c = Math.cos(a), s = Math.sin(a); return new Float32Array([c, s, 0, 0, -s, c, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]); }
  function all() { return Array.prototype.reduce.call(arguments, mul); }
  function mix(a, b, t) { return a + (b - a) * t; }
  function ease(t) { t = Math.max(0, Math.min(1, t)); return t * t * (3 - 2 * t); }

  // ---- shaders
  // compiled in the background; asking for a result too early would freeze a slow phone
  var programs = [], later = gl.getExtension('KHR_parallel_shader_compile');
  function program(v, f) {
    var p = gl.createProgram(), s = { p: p, u: {} };
    [[gl.VERTEX_SHADER, v], [gl.FRAGMENT_SHADER, f]].forEach(function (k) {
      var o = gl.createShader(k[0]); gl.shaderSource(o, '#version 300 es\nprecision highp float;\n' + k[1]); gl.compileShader(o); gl.attachShader(p, o);
    });
    gl.linkProgram(p); programs.push(s);
    return s;
  }
  function compiled(then) {
    var k = 0;
    (function look() {
      if (dead) return;
      if (k === programs.length) return then();
      var s = programs[k];
      if (!later || gl.getProgramParameter(s.p, later.COMPLETION_STATUS_KHR)) {
        if (!gl.getProgramParameter(s.p, gl.LINK_STATUS)) { dead = true; root.classList.remove('spatial'); track.remove(); return; }
        for (var i = gl.getProgramParameter(s.p, gl.ACTIVE_UNIFORMS) - 1; i >= 0; i--) { var n = gl.getActiveUniform(s.p, i).name; s.u[n] = gl.getUniformLocation(s.p, n); }
        k++;
      }
      setTimeout(look, 16);
    })();
  }
  function mesh(data, parts) {
    var a = gl.createVertexArray(), b = gl.createBuffer(), step = parts.reduce(function (x, y) { return x + y; }, 0), at = 0;
    gl.bindVertexArray(a); gl.bindBuffer(gl.ARRAY_BUFFER, b); gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(data), gl.STATIC_DRAW);
    parts.forEach(function (n, i) { gl.enableVertexAttribArray(i); gl.vertexAttribPointer(i, n, gl.FLOAT, false, step * 4, at * 4); at += n; });
    return { a: a, n: data.length / step };
  }
  var PANEL = program(
    'layout(location=0) in vec2 q; uniform mat4 M,V; uniform vec2 S; out vec2 p; out vec3 w; void main(){ p=q*S; vec4 g=M*vec4(p,0,1); w=g.xyz; gl_Position=V*g; }',
    'in vec2 p; in vec3 w; uniform vec2 S; uniform sampler2D T; uniform float on,al,lit,mir,sheen; out vec4 o;' +
    'void main(){ vec2 h=S*.5; float r=.09; vec2 d=abs(p)-h+r; float s=length(max(d,0.))+min(max(d.x,d.y),0.)-r; float aa=fwidth(s)+1e-4;' +
    'float a=smoothstep(aa,-aa,s); vec2 uv=p/S+.5; uv.y=1.-uv.y; vec3 c=mix(vec3(.02,.05,.035),texture(T,uv).rgb,on)*lit;' +
    'float edge=smoothstep(.022+aa,.022-aa,-s); c=mix(c,vec3(.42,.95,.66)*(.35+.65*lit),edge*.75);' +
    'float g=smoothstep(.22,0.,abs((uv.x+uv.y*.45)-sheen)); c+=vec3(.75,1.,.86)*g*.09;' +
    'a*=al; if(mir>0.){ a*=pow(max(uv.y,0.),3.)*.3; } if(a<.004) discard; o=vec4(c*a,a); }');
  var RING = program(
    'layout(location=0) in vec2 q; uniform mat4 M,V; uniform vec2 R; out float t; out vec2 k; void main(){ t=q.x; k=vec2(q.y,0.); float a=q.x*6.2831853,r=R.x+q.y*R.y; gl_Position=V*M*vec4(cos(a)*r,sin(a)*r,0,1); }',
    'in float t; in vec2 k; uniform vec4 C; uniform vec2 D; out vec4 o; void main(){ float x=t*D.x, f=abs(fract(x)-.5)*2., w=fwidth(x)*2.+1e-4; float a=D.x>0.?smoothstep(D.y+w,D.y-w,f):1.; a*=C.a; if(a<.01) discard; o=vec4(C.rgb*a,a); }');
  var MARK = program(
    'layout(location=0) in vec3 q; layout(location=1) in vec3 m; uniform mat4 M,V; out vec3 n,w; void main(){ vec4 g=M*vec4(q,1); w=g.xyz; n=mat3(M)*m; gl_Position=V*g; }',
    'in vec3 n,w; uniform vec3 L,E; uniform float al; out vec4 o; void main(){ vec3 N=normalize(n),I=normalize(E-w),R=reflect(-I,N); if(dot(N,I)<0.) N=-N;' +
    'float d=max(dot(N,normalize(L-w)),0.), s=pow(max(dot(R,normalize(L-w)),0.),26.), f=pow(1.-max(dot(N,I),0.),2.5), band=smoothstep(-.9,1.1,w.y*.75+R.y*.8+.35*R.x);' +
    'vec3 c=mix(vec3(.05,.16,.1),vec3(.86,.93,.88),band*.75+d*.35)+s*vec3(1.)+f*vec3(.2,.95,.55); o=vec4(c*al,al); }');
  var GLOW = program(
    'layout(location=0) in vec2 q; uniform mat4 M,V; out vec2 p; void main(){ p=q*2.; gl_Position=V*M*vec4(q,0,1); }',
    'in vec2 p; uniform vec4 C; out vec4 o; void main(){ float a=pow(max(1.-length(p),0.),2.)*C.a; o=vec4(C.rgb*a,0.); }');
  var DUST = program(
    'layout(location=0) in vec4 q; uniform mat4 V; uniform float t,px; out float b; void main(){ float a=q.x*6.2831853+t*(.012+.03*q.w); float r=1.6+q.y*7.; vec4 g=V*vec4(cos(a)*r,(q.z-.5)*7.+sin(t*.2+q.x*40.)*.12,sin(a)*r*.75-2.2,1); gl_Position=g; gl_PointSize=px*(.012+.03*q.w*q.w)/max(g.w,.6); b=(.25+.75*q.w)*smoothstep(1.2,3.,g.w); }',
    'in float b; uniform float al; out vec4 o; void main(){ float d=length(gl_PointCoord-.5)*2.; float a=smoothstep(1.,.1,d)*b*al*.5; o=vec4(vec3(.5,1.,.72)*a,0.); }');

  // ---- geometry
  var quad = mesh([-.5, -.5, .5, -.5, -.5, .5, .5, .5], [2]), strip = [], dust = [], i;
  for (i = 0; i <= 240; i++) strip.push(i / 240, -.5, i / 240, .5);
  for (i = 0; i < 210; i++) dust.push(Math.random(), Math.random(), Math.random(), Math.random());
  var ring = mesh(strip, [2]), specks = mesh(dust, [4]);
  var lambda = (function () {  // the A of the AVARA wordmark, given depth
    var P = [[0, 48], [23, 0], [34, 0], [58, 48], [46, 48], [28.5, 11], [12, 48]].map(function (p) { return [(p[0] - 29) / 48, (24 - p[1]) / 48]; });
    var out = [], z = .13;
    [[0, 1, 5], [0, 5, 6], [1, 2, 5], [2, 3, 4], [2, 4, 5]].forEach(function (t) {
      [z, -z].forEach(function (d) { t.forEach(function (k) { out.push(P[k][0], P[k][1], d, 0, 0, d > 0 ? 1 : -1); }); });
    });
    P.forEach(function (a, k) {
      var b = P[(k + 1) % P.length], nx = -(b[1] - a[1]), ny = b[0] - a[0], l = Math.hypot(nx, ny); nx /= l; ny /= l;
      [[a, z], [b, z], [a, -z], [b, z], [b, -z], [a, -z]].forEach(function (v) { out.push(v[0][0], v[0][1], v[1], nx, ny, 0); });
    });
    return mesh(out, [3, 3]);
  })();

  // ---- textures from the page's own pictures
  var aniso = gl.getExtension('EXT_texture_filter_anisotropic');
  function texture(img) {
    var t = { id: gl.createTexture(), on: 0, ready: false, ratio: 1.6 };
    gl.bindTexture(gl.TEXTURE_2D, t.id); gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 1, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, new Uint8Array([5, 12, 8, 255]));
    function put(bits) {
      if (dead) return;
      gl.bindTexture(gl.TEXTURE_2D, t.id); gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, bits); gl.generateMipmap(gl.TEXTURE_2D);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      if (aniso) gl.texParameterf(gl.TEXTURE_2D, aniso.TEXTURE_MAX_ANISOTROPY_EXT, 8);
      t.ratio = img.naturalWidth / img.naturalHeight; t.ready = true; if (bits.close) bits.close(); wake();
    }
    t.want = function () {  // decoded away from the main thread
      img.loading = 'eager';
      return img.decode().then(function () { return window.createImageBitmap ? createImageBitmap(img) : img; }).then(put, function () {});
    };
    return t;
  }

  // ---- state
  var W = 0, H = 0, dpr = 1, time = 0, last = 0, raf = 0, shown = true, frozen = false, slow = 0;
  var pos = 0, goal = 0, dragging = false, px = 0, py = 0, tx = 0, ty = 0, enter = still.matches ? 1 : 0;
  var tabs = [], shots = [], extra = {}, articles = [], windowBox, features, control, chapter = -1;
  if (space) {
    windowBox = space.querySelector('.window'); features = space.querySelector('#features'); control = space.querySelector('#control');
    tabs = Array.from(space.querySelectorAll('[role=tab]'));
    shots = Array.from(space.querySelectorAll('.scene')).map(function (s) { s.hidden = false; return texture(s.querySelector('picture img')); });
    articles = Array.from(space.querySelectorAll('.work article'));
    extra[2] = texture(articles[1].querySelector('img')); extra[3] = texture(articles[2].querySelector('img'));
    pos = goal = Math.max(0, chosen());
    var first = shots[pos], list = [0, 1, 5, 2, 4, 3].filter(function (k) { return k !== pos; }).map(function (k) { return shots[k]; }).concat(extra[2], extra[3]);
    compiled(function () { first.want().then(function next() {  // the front screen takes the picture's place, then the others arrive one at a time
      if (dead) return;
      if (!live && first.ready) { first.on = 1; begin(); }
      var one = live && list.shift(); if (one) setTimeout(function () { one.want().then(next); }, 120);
    }); });
    // storefront.js runs the tabs, the keys and the timer; the scene follows the chosen tab
    new MutationObserver(function () {
      var n = chosen();
      shots.forEach(function (s, k) { space.querySelectorAll('.scene')[k].hidden = false; });
      if (n >= 0 && chapter < 0) aim(n);
    }).observe(space.querySelector('[role=tablist]'), { subtree: true, attributes: true, attributeFilter: ['aria-selected'] });
    space.querySelector('.scene-pause').addEventListener('click', function () { frozen = this.getAttribute('aria-pressed') === 'true'; wake(); });
    space.querySelector('.stage-note').prepend('Drag the scene to look around. ');
  }
  function chosen() { return tabs.findIndex(function (t) { return t.getAttribute('aria-selected') === 'true'; }); }
  function begin() { live = true; root.classList.add('live'); resize(); wake(); }
  if (!space) compiled(begin);
  function aim(n) { var len = shots.length; goal = n + len * Math.round((goal - n) / len); if (still.matches) pos = goal; wake(); }

  // ---- where things should be on the screen, from the page's own layout
  function layout() {
    var wide = innerWidth >= 1000, box = sky.getBoundingClientRect(), at = { x: W * .5, y: H * .5, w: W * .5, open: 0 };
    if (!space) { at.x = W * (wide ? .75 : .5); at.y = wide ? H * .52 : 205; at.w = wide ? Math.min(W * .4, 560) : 165; at.open = 1; return at; }
    var win = windowBox.getBoundingClientRect(), f = features.getBoundingClientRect(), c = control.getBoundingClientRect(), vh = innerHeight;
    var go = ease(1 - (f.top - box.top) / (vh * .9)), open = ease(1 - (c.top - vh * .25) / (vh * .75));
    var fx = wide ? W * .69 : W * .5, fy = wide ? H * .52 : H * .33, fw = wide ? Math.min(W * .5, 900, H * 1.05) : Math.min(W * .84, H * .5);
    at.x = mix(win.left - box.left + win.width / 2, fx, go); at.y = mix(win.top - box.top + win.height / 2, fy, go); at.w = mix(win.width, fw, go); at.open = open; at.go = go;
    if (open > 0) { at.x = mix(at.x, wide ? W * .73 : W * .5, open); at.y = mix(at.y, wide ? H * .52 : H * .3, open); }
    // the article nearest the middle of the window chooses the screen
    var now = -1;
    if (f.top < vh * .55) articles.forEach(function (a, k) { var r = a.getBoundingClientRect(); if (r.top < vh * .6) now = k; });
    if (now !== chapter) {
      chapter = now;
      articles.forEach(function (a, k) { a.classList.toggle('now', k === now); });
      aim(now < 0 ? Math.max(0, chosen()) : now + 1);
    }
    return at;
  }

  // ---- drawing
  var CAM = 9, PW = 3.2, hits = [], view;
  function use(s) { gl.useProgram(s.p); gl.uniformMatrix4fv(s.u.V, false, view); return s.u; }
  function drawPanel(t, m, w, h, alpha, lit, sheen, mirror) {
    var u = use(PANEL); gl.bindVertexArray(quad.a); gl.bindTexture(gl.TEXTURE_2D, t.id);
    gl.uniform2f(u.S, w, h); gl.uniform1f(u.on, t.on); gl.uniform1f(u.al, alpha); gl.uniform1f(u.lit, lit); gl.uniform1f(u.sheen, sheen); gl.uniform1f(u.mir, mirror ? 1 : 0);
    gl.uniformMatrix4fv(u.M, false, m); gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
  }
  function drawRing(m, r, w, n, duty, c, a) {
    var u = use(RING); gl.bindVertexArray(ring.a); gl.uniformMatrix4fv(u.M, false, m); gl.uniform2f(u.R, r, w); gl.uniform2f(u.D, n, duty); gl.uniform4f(u.C, c[0], c[1], c[2], a); gl.drawArrays(gl.TRIANGLE_STRIP, 0, ring.n);
  }
  function drawGlow(m, a) { var u = use(GLOW); gl.bindVertexArray(quad.a); gl.uniformMatrix4fv(u.M, false, m); gl.uniform4f(u.C, .1, .72, .38, a); gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4); }
  var PLAT = [.88, .93, .89], EM = [.3, .9, .58];

  function draw(at) {
    var f = 1 / Math.tan(.31), unit = H * f / (2 * CAM), s = at.w / PW / unit;  // the front panel is exactly as wide as its place on the page
    var P = new Float32Array([f * H / W, 0, 0, 0, 0, f, 0, 0, 1 - 2 * at.x / W, 2 * at.y / H - 1, -(60 + .1) / (60 - .1), -1, 0, 0, -2 * 60 * .1 / (60 - .1), 0]);
    view = all(P, move(0, 0, -CAM), size(s, s, s), rx(ty * .16), ry(tx * .24));
    gl.viewport(0, 0, canvas.width, canvas.height); gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    gl.enable(gl.BLEND); gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA); gl.enable(gl.DEPTH_TEST);
    var o = at.open, t = time, come = ease(enter);

    // the core: rings of the app's Home screen as a gimbal around the solid mark
    var core = all(move(0, mix(.35, 0, o), mix(-3.3, 0, o)), size(mix(1, .62, o), mix(1, .62, o), mix(1, .62, o))), a = mix(.8, 1, o) * come, g = mix(.16, 1, o);
    gl.depthMask(false); drawGlow(all(core, move(0, 0, -.6), size(9.5, 9.5, 1)), mix(.5, .62, o)); gl.depthMask(true);
    drawRing(all(core, rx(-.5 * g), ry(.35 * g + t * .05 * o), rz(t * .03)), 3.0, .16, 120, .16, PLAT, a * .75);
    drawRing(all(core, rx(-.5 * g), ry(.35 * g + t * .05 * o), rz(t * .03)), 2.8, .022, 0, 0, PLAT, a * .5);
    drawRing(all(core, rx(.75 * g + t * .11 * o), ry(-.5 * g), rz(-t * .08)), 2.55, .07, 3, .62, EM, a * .95);
    drawRing(all(core, rx(-.9 * g), ry(.9 * g + t * .16 * o), rz(t * .12)), 2.28, .035, 4, .55, PLAT, a * .75);
    drawRing(all(core, rx(1.25 * g), ry(t * .22 * o + .4), rz(-t * .15)), 1.95, .02, 0, 0, EM, a * .6);
    if (o > .02) {
      var u = use(MARK), m = all(core, ry(Math.sin(t * .35) * .5 + tx * .5 + (1 - o) * 2.4), rx(Math.sin(t * .27) * .1), size(2.5 * o, 2.5 * o, 2.5 * o));
      gl.bindVertexArray(lambda.a); gl.uniformMatrix4fv(u.M, false, m); gl.uniform3f(u.L, tx * 5 + 2, 3.5 - ty * 3, 5); gl.uniform3f(u.E, 0, 0, CAM / s); gl.uniform1f(u.al, 1); gl.drawArrays(gl.TRIANGLES, 0, lambda.n);
    }

    // the app screens
    hits = [];
    if (shots.length && o < .995) {
      var n = shots.length, list = [];
      gl.depthMask(false); drawGlow(all(move(0, 0, -.5), size(6.4, 5, 1)), .42 * (1 - o) * come);
      shots.forEach(function (tex, k) {
        var d = ((k - pos) % n + n) % n; if (d > n / 2) d -= n;
        var ad = Math.abs(d), sg = d < 0 ? -1 : 1, out = Math.pow(o, 1.3), late = ad < .5 ? 1 : ease(come * 1.6 - ad * .18);
        var x = sg * (Math.min(ad, 1) * 2.75 + Math.max(ad - 1, 0) * 1.35), z = -Math.min(ad, 1) * 1.75 - Math.max(ad - 1, 0) * 1.9;
        list.push({ k: k, d: d, z: z, al: Math.max(0, Math.min(1, 2.75 - ad)) * (1 - ease(o * 1.5)) * late,
          m: all(move(x * (1 + out * 1.6), Math.sin(t * .5 + k * 1.7) * .045 + out * (k % 2 ? 2.4 : -2.4) - (1 - late) * .7, z - out * 3), ry(-sg * Math.min(ad, 1.4) * .68 + out * sg), rx(Math.sin(t * .4 + k) * .012)) });
      });
      list.sort(function (p, q) { return p.z - q.z; });
      list.forEach(function (it) {
        if (it.al < .01) return;
        var tex = shots[it.k], h = PW / tex.ratio, near = Math.max(0, 1 - Math.abs(it.d)), lit = mix(.4, 1, ease(near * 1.3)), sheen = it.d * .9 + tx * .5 + .1;
        drawPanel(tex, all(it.m, move(0, -h - .1, 0), size(1, -1, 1)), PW, h, it.al * .8, lit, 9, true);
        drawPanel({ id: tex.id, on: 0 }, mul(it.m, move(0, 0, -.09)), PW, h, it.al, .5, 9);
        drawPanel(tex, it.m, PW, h, it.al, lit, sheen);
        hits.push({ k: it.k, d: it.d, m: mul(view, it.m), w: PW, h: h });
        var more = extra[it.k];  // what AVARA made floats in front of the screen that made it
        if (more && more.ready && near > .02) {
          var e = ease(near), mw = 1.5, mh = mw / more.ratio;
          drawPanel(more, all(it.m, move(W < 1000 ? .62 : .84, -h * .3, .25 + .45 * e), ry(-.12)), mw, mh, it.al * e, 1, 9);
        }
      });
    }
    gl.depthMask(false);
    var q = use(DUST); gl.bindVertexArray(specks.a); gl.uniform1f(q.t, t); gl.uniform1f(q.px, canvas.height * f * s); gl.uniform1f(q.al, come); gl.drawArrays(gl.POINTS, 0, specks.n);
    gl.depthMask(true);
  }

  // ---- the loop: only while the scene is on the screen; with reduced motion only when something changed
  function resize() {
    W = sky.clientWidth; H = sky.clientHeight; var k = Math.min(devicePixelRatio || 1, W < 1000 ? 1.5 : 2) * [1, .75, .5][slow];
    var w = Math.max(1, Math.round(W * k)), h = Math.max(1, Math.round(H * k));
    if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
  }
  var heavy = 0;
  function frame(now) {
    raf = 0; if (dead) return;
    var gap = last ? now - last : 16, dt = Math.min(gap, 50) / 1000; last = now;
    if (gap > 34 && gap < 400) { if (++heavy > 24 && slow < 2) { slow++; heavy = 0; resize(); } } else heavy = Math.max(0, heavy - .5);  // a small graphics chip gets fewer pixels
    if (!W) resize();
    var at = layout(), calm = still.matches, k = calm ? 1 : 1 - Math.exp(-dt * 7), busy = false;
    if (!calm && !frozen) time += dt;
    if (!dragging) pos += (goal - pos) * k;
    tx += (px - tx) * (calm ? 1 : 1 - Math.exp(-dt * 5)); ty += (py - ty) * (calm ? 1 : 1 - Math.exp(-dt * 5));
    enter = calm ? 1 : Math.min(1, enter + dt / 1.1);
    shots.concat(extra[2] || [], extra[3] || []).forEach(function (t) { if (t.ready && t.on < 1) { t.on = calm ? 1 : Math.min(1, t.on + dt * 2.5); busy = true; } });
    draw(at);
    busy = busy || Math.abs(goal - pos) > .001 || Math.abs(px - tx) + Math.abs(py - ty) > .002 || enter < 1 || dragging;
    if (shown && !document.hidden && ((!calm && !frozen) || busy)) wake(); else last = 0;
  }
  function wake() { if (live && !raf && !dead && shown) raf = requestAnimationFrame(frame); }
  new IntersectionObserver(function (e) { shown = e[e.length - 1].isIntersecting; wake(); }).observe(sky);
  document.addEventListener('visibilitychange', wake); addEventListener('scroll', wake, { passive: true }); still.addEventListener('change', wake);
  new ResizeObserver(function () { resize(); wake(); }).observe(sky);

  // ---- hands: drag to turn, click a side screen to bring it forward, move to look
  host.addEventListener('pointermove', function (e) {
    if (e.pointerType !== 'mouse' || still.matches || dragging) return;
    px = e.clientX / innerWidth * 2 - 1; py = e.clientY / innerHeight * 2 - 1; wake();
  });
  if (!space) return;
  function under(e) {  // the nearest screen under the pointer
    var r = sky.getBoundingClientRect(), x = (e.clientX - r.left) / W * 2 - 1, y = 1 - (e.clientY - r.top) / H * 2, best = null;
    hits.forEach(function (h) {
      var c = [[-1, -1], [1, -1], [1, 1], [-1, 1]].map(function (q) { var a = q[0] * h.w / 2, b = q[1] * h.h / 2, m = h.m, w = m[3] * a + m[7] * b + m[15]; return [(m[0] * a + m[4] * b + m[12]) / w, (m[1] * a + m[5] * b + m[13]) / w]; });
      var side = 0, inside = c.every(function (p, k) { var q = c[(k + 1) % 4], z = (q[0] - p[0]) * (y - p[1]) - (q[1] - p[1]) * (x - p[0]); if (!side) side = Math.sign(z); return Math.sign(z) === side; });
      if (inside) best = h;
    });
    return best;
  }
  function choose(n) { n = ((n % shots.length) + shots.length) % shots.length; if (chapter < 0) tabs[n].click(); aim(n); }
  var from = null;
  space.addEventListener('pointerdown', function (e) {
    if (e.button || e.target.closest('a,button,p,h1,h2,h3,dl')) return;
    from = { x: e.clientX, y: e.clientY, pos: pos, py: py, id: e.pointerId, t: performance.now() };
  });
  addEventListener('pointermove', function (e) {
    if (!from || e.pointerId !== from.id) {
      if (!from && e.pointerType === 'mouse' && space.contains(e.target)) { var over = !e.target.closest('a,button,p,h1,h2,h3,dl') && under(e); space.style.cursor = over ? (Math.abs(over.d) > .5 ? 'pointer' : 'grab') : ''; }
      return;
    }
    var dx = e.clientX - from.x;
    if (!dragging && Math.abs(dx) > 6) { dragging = true; space.classList.add('dragging'); }
    if (dragging) { pos = from.pos - dx / (Math.min(W, 1100) * .42); if (e.pointerType === 'mouse') py = Math.max(-1.4, Math.min(1.4, from.py + (e.clientY - from.y) / H * 2)); wake(); }
  });
  function drop(e) {
    if (!from || e.pointerId !== from.id) return;
    var moved = pos - from.pos, fast = Math.abs(moved) / Math.max(60, performance.now() - from.t) * 1000 > .9;
    if (dragging) { goal = pos; choose(fast && Math.abs(moved) < .5 ? Math.round(from.pos) + Math.sign(moved) : Math.round(pos)); }
    else if (e.type === 'pointerup') { var h = under(e); if (h && Math.abs(h.d) > .5) choose(h.k); }
    dragging = false; from = null; space.classList.remove('dragging'); wake();
  }
  addEventListener('pointerup', drop); addEventListener('pointercancel', drop);
  }
})();
