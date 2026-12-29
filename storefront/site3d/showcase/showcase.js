// The app showcase in the hero. The scenes are plain HTML in index.html; this only switches between them.
(function () {
  var box = document.getElementById('showcase');
  if (!box) return;
  var tabs = Array.from(box.querySelectorAll('[role=tab]')), scenes = Array.from(box.querySelectorAll('.sc-scene'));
  var pause = box.querySelector('.sc-pause'), turn = box.querySelector('.sc-turn');
  var still = matchMedia('(prefers-reduced-motion: reduce)'), now = 0, stopped = false, seen = false;

  function run() { box.classList.toggle('is-running', seen && !stopped && !document.hidden && !still.matches); }
  function load(k) { scenes[k].hidden = false; return scenes[k].querySelector('img'); }   // a hidden scene has downloaded nothing yet
  function show(k) {
    now = (k + tabs.length) % tabs.length;
    load(now);
    box.classList.toggle('is-low', now % 2);
    void scenes[now].offsetWidth;                       // so that a scene shown for the first time fades in too
    tabs.forEach(function (tab, n) {
      tab.setAttribute('aria-selected', n === now);
      tab.tabIndex = n === now ? 0 : -1;
      scenes[n].classList.toggle('is-on', n === now);
    });
    if (seen) load((now + 1) % tabs.length);
    // the light behind the window swells once per scene; a light that never rests cost 30% of a small graphics chip
    if (box.classList.contains('is-running') && turn.animate) turn.animate([{ opacity: .8 }, { opacity: 1, offset: .35 }, { opacity: .8 }], { duration: 1600, pseudoElement: '::before' });
  }
  function next() {
    var k = (now + 1) % tabs.length, img = load(k), from = now, go = function () { if (now === from) show(k); };
    if (img.complete) go(); else { img.addEventListener('load', go, { once: true }); img.addEventListener('error', go, { once: true }); }
  }
  function stop(on) {
    stopped = on;
    pause.setAttribute('aria-pressed', on);
    run();
  }
  tabs.forEach(function (tab, n) { tab.addEventListener('click', function () { show(n); }); });
  box.querySelector('[role=tablist]').addEventListener('keydown', function (e) {
    var to = { ArrowRight: now + 1, ArrowLeft: now - 1, Home: 0, End: tabs.length - 1 }[e.key];
    if (to === undefined) return;
    e.preventDefault();
    stop(true);                                         // a reader using the keys must not be moved on
    show(to);
    tabs[now].focus();
  });
  box.addEventListener('animationend', function (e) { if (e.animationName === 'sc-time') next(); });
  pause.addEventListener('click', function () { stop(!stopped); });
  document.addEventListener('visibilitychange', run);
  still.addEventListener('change', run);
  new IntersectionObserver(function (entries) {
    seen = entries[entries.length - 1].isIntersecting;
    if (seen && document.readyState === 'complete') load((now + 1) % tabs.length);
    run();
  }, { threshold: .25 }).observe(box);
  addEventListener('load', function () { load((now + 1) % tabs.length); });

  // The page's own "Pause motion" button also holds the show.
  var calm = false;
  new MutationObserver(function () {
    var page = document.querySelector('.experience'), is = !!page && page.classList.contains('calm');
    if (is !== calm) { calm = is; stop(is); }
  }).observe(document.getElementById('root'), { subtree: true, childList: true, attributes: true, attributeFilter: ['class'] });

  if (matchMedia('(hover: hover) and (min-width: 901px)').matches) {
    var frame = 0, x = 0, y = 0;
    addEventListener('pointermove', function (e) {
      if (!box.classList.contains('is-running')) return;
      x = e.clientX / innerWidth * 2 - 1; y = e.clientY / innerHeight * 2 - 1;
      if (!frame) frame = requestAnimationFrame(function () {
        frame = 0; turn.style.setProperty('--sc-x', x.toFixed(3)); turn.style.setProperty('--sc-y', y.toFixed(3));
      });
    }, { passive: true });
  }
  show(0);
})();
