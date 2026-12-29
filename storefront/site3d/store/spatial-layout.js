// Runs before the page is drawn, so that the 3D layout is there from the first moment and nothing jumps. The scene itself is spatial.js.
if (window.WebGL2RenderingContext) document.documentElement.classList.add('spatial');
