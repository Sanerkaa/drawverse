(() => {
  'use strict';
  const button = document.querySelector('#profile-button');
  const drawer = document.querySelector('#profile-drawer');
  const shade = document.querySelector('#profile-shade');
  const closeButton = document.querySelector('#profile-close');
  if (!button || !drawer) return;

  function show(open) {
    drawer.hidden = !open;
    shade.hidden = !open;
    button.setAttribute('aria-expanded', String(open));
    if (open) drawer.querySelector('.drawer-link').focus();
  }
  button.addEventListener('click', () => show(drawer.hidden));
  closeButton.addEventListener('click', () => show(false));
  shade.addEventListener('click', () => show(false));
  // Esc закрывает плашку — так ведут себя все выдвижные панели.
  document.addEventListener('keydown', event => { if (event.key === 'Escape' && !drawer.hidden) show(false); });
})();
