// Presentation only: the app showcase, the contents list of long guides, copy buttons and the menu.
// Accounts, downloads and forms live in index.html and reviews.html and do not depend on this file.
(function () {
  'use strict';
  var still = matchMedia('(prefers-reduced-motion: reduce)');

  // ---- the app showcase on the home page
  var stage = document.querySelector('.stage');
  if (stage) {
    var tabs = Array.from(stage.querySelectorAll('[role=tab]')), scenes = Array.from(stage.querySelectorAll('.scene'));
    var pause = stage.querySelector('.scene-pause'), now = 0, stopped = false, seen = false;
    var run = function () { stage.classList.toggle('playing', seen && !stopped && !document.hidden && !still.matches); };
    var load = function (k) { scenes[k].hidden = false; return scenes[k].querySelector('img'); };  // a hidden scene has downloaded nothing yet
    var show = function (k) {
      now = (k + tabs.length) % tabs.length;
      load(now);
      void scenes[now].offsetWidth;  // so that a scene shown for the first time fades in too
      tabs.forEach(function (tab, n) {
        tab.setAttribute('aria-selected', n === now);
        tab.tabIndex = n === now ? 0 : -1;
        scenes[n].classList.toggle('on', n === now);
      });
    };
    var stop = function (on) { stopped = on; pause.setAttribute('aria-pressed', on); run(); };
    tabs.forEach(function (tab, n) { tab.addEventListener('click', function () { stop(true); show(n); }); });
    stage.querySelector('[role=tablist]').addEventListener('keydown', function (e) {
      var to = { ArrowRight: now + 1, ArrowLeft: now - 1, Home: 0, End: tabs.length - 1 }[e.key];
      if (to === undefined) return;
      e.preventDefault(); stop(true); show(to); tabs[now].focus();
    });
    // the line under the chosen tab is the clock
    stage.addEventListener('animationend', function (e) {
      if (e.animationName !== 'scene-time') return;
      var k = (now + 1) % tabs.length, from = now, img = load(k), go = function () { if (now === from && !stopped) show(k); };
      if (img.complete) go(); else { img.loading = 'eager'; img.addEventListener('load', go, { once: true }); }
    });
    pause.addEventListener('click', function () { stop(!stopped); });
    document.addEventListener('visibilitychange', run);
    still.addEventListener('change', run);
    new IntersectionObserver(function (entries) { seen = entries[entries.length - 1].isIntersecting; run(); }, { threshold: .25 }).observe(stage);
    stage.classList.add('ready');
  }

  // ---- contents list beside long guides (wide windows only)
  var doc = document.querySelector('.doc.has-toc');
  if (doc) {
    var toc = document.createElement('nav'), heads = Array.from(doc.querySelectorAll('h2'));
    toc.className = 'toc'; toc.setAttribute('aria-label', 'On this page');
    var links = heads.map(function (head) {
      if (!head.id) head.id = head.textContent.trim().toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');
      var link = document.createElement('a');
      link.href = '#' + head.id; link.textContent = head.textContent; toc.append(link);
      return link;
    });
    doc.querySelector('h1').after(toc);
    if (location.hash) { var at = document.getElementById(decodeURIComponent(location.hash.slice(1))); if (at) at.scrollIntoView(); }
    var spy = new IntersectionObserver(function (entries) {
      entries.forEach(function (entry) {
        if (!entry.isIntersecting) return;
        links.forEach(function (link, n) { if (heads[n] === entry.target) link.setAttribute('aria-current', 'true'); else link.removeAttribute('aria-current'); });
      });
    }, { rootMargin: '-90px 0px -70% 0px' });
    heads.forEach(function (head) { spy.observe(head); });
  }

  // ---- download panels: the button first, then the value to compare; a system without a release leads to its status
  document.querySelectorAll('#installers .feature').forEach(function (card) {
    var link = card.querySelector(':scope > a'), code = card.querySelector('code');
    if (link && code) link.after(code.closest('p'));
    else if (link && link.href.indexOf('platform=mac') > 0) link.textContent = 'Mac download status';
  });

  // ---- copy the SHA-256 of an installer
  if (navigator.clipboard) document.querySelectorAll('#installers .feature code').forEach(function (code) {
    var button = document.createElement('button');
    button.type = 'button'; button.className = 'copy'; button.textContent = 'Copy'; button.setAttribute('aria-label', 'Copy the SHA-256 value');
    button.addEventListener('click', function () {
      navigator.clipboard.writeText(code.textContent).then(function () { button.textContent = 'Copied'; }, function () { button.textContent = 'Select and copy it'; });
      setTimeout(function () { button.textContent = 'Copy'; }, 2000);
    });
    code.after(button);
  });

  // ---- close the menu with Escape or a click elsewhere
  var menu = document.querySelector('.nav-menu');
  if (menu) {
    document.addEventListener('click', function (e) { if (menu.open && !menu.contains(e.target)) menu.open = false; });
    menu.addEventListener('keydown', function (e) { if (e.key === 'Escape' && menu.open) { menu.open = false; menu.querySelector('summary').focus(); } });
    menu.addEventListener('click', function (e) { if (e.target.closest('a')) menu.open = false; });
  }
})();
