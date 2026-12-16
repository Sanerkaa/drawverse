// «Как играть»: сценки сменяются сами, но любое нажатие забирает управление.
// Скрытая сценка не анимируется, поэтому показ = начало её анимации заново.
(() => {
  'use strict';
  const box = document.querySelector('.howto');
  if (!box) return;
  const slides = [...box.querySelectorAll('.howto-slide')];
  const dotsBox = box.querySelector('.howto-dots');
  const PAUSE = 5200;
  let at = 0, timer = 0, startedAt = 0, left = PAUSE;
  // Тем, кому анимация мешает, листаем только по нажатию.
  const calm = matchMedia('(prefers-reduced-motion: reduce)');

  const dots = slides.map((slide, index) => {
    const dot = document.createElement('button');
    dot.type = 'button';
    dot.className = 'howto-dot';
    dot.setAttribute('aria-label', `Шаг ${index + 1}`);
    dot.addEventListener('click', () => { show(index); plan(); });
    dotsBox.append(dot);
    return dot;
  });

  function show(index) {
    at = (index + slides.length) % slides.length;
    slides.forEach((slide, number) => { slide.hidden = number !== at; });
    dots.forEach((dot, number) => dot.setAttribute('aria-current', String(number === at)));
  }
  // Переключили руками — отсчёт начинается заново, и точка заполняется с нуля.
  function plan(ms = PAUSE) {
    clearTimeout(timer);
    if (calm.matches) { box.dataset.auto = 'false'; return; }
    left = ms;
    startedAt = Date.now();
    box.dataset.auto = 'true';
    timer = setTimeout(() => { show(at + 1); plan(); }, ms);
  }
  // Курсор на карточке — замираем вместе с точкой, а не сбрасываемся.
  function freeze() {
    if (box.dataset.auto !== 'true') return;
    clearTimeout(timer);
    left = Math.max(0, left - (Date.now() - startedAt));
    box.dataset.auto = 'paused';
  }
  function thaw() { if (box.dataset.auto === 'paused') plan(left); }

  box.querySelector('[data-howto=back]').addEventListener('click', () => { show(at - 1); plan(); });
  box.querySelector('[data-howto=next]').addEventListener('click', () => { show(at + 1); plan(); });
  box.addEventListener('pointerenter', freeze);
  box.addEventListener('pointerleave', thaw);
  // Во вкладке, которую не видно, крутить сценки незачем.
  document.addEventListener('visibilitychange', () => { document.hidden ? freeze() : thaw(); });

  show(0);
  plan();
})();
