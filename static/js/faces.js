// Стайка на странице входа подсматривает за формой: зрачки ведут за полем, в
// котором пишут, а без формы — за курсором. На пароле все зажмуриваются, и
// только тёмный приоткрывает глаз, если пароль показать.
// Настроение — одно слово в data-mood, всю мимику дальше делает CSS.
(() => {
  'use strict';
  const art = document.querySelector('.auth-art');
  const form = document.querySelector('.auth-card form');
  if (!art || !form) return;
  // Пароля на странице может и не быть — на «забыли пароль» спрашивают только
  // почту. Стайка всё равно при деле: ей есть за чем следить.
  const secrets = [...form.querySelectorAll('input[type=password]')];
  // Насколько зрачок отъезжает от середины глаза, в долях холста рисунка.
  const REACH = 3.4;

  // Пока глазок зажат, настроение не трогаем: между нажатием и отпусканием
  // фокус успевает уйти из поля, и стайка на долю секунды открывает глаза.
  let pressed = false;
  const eyes = new Map();

  function icon(name) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
    use.setAttribute('href', `#${name}`);
    svg.append(use);
    return svg;
  }
  // Глазок рисуем здесь, а не в шаблоне: без скриптов показывать пароль нечем,
  // и кнопка, которая ничего не делает, была бы обманом.
  function watchOver(field) {
    const box = document.createElement('div');
    box.className = 'secret';
    field.replaceWith(box);
    box.append(field);
    const eye = document.createElement('button');
    eye.type = 'button';
    eye.className = 'eye link-button';
    eye.setAttribute('aria-label', 'Показать пароль');
    eye.append(icon('icon-eye'));
    // Фокус при нажатии лучше оставить в поле: курсор не прыгает в конец строки.
    eye.addEventListener('mousedown', event => event.preventDefault());
    eye.addEventListener('pointerdown', () => { pressed = true; });
    eye.addEventListener('click', () => {
      pressed = false;
      reveal(field, field.type === 'password');
      field.focus();
      paint();
    });
    box.append(eye);
    eyes.set(field, eye);
  }
  function reveal(field, on) {
    const eye = eyes.get(field);
    field.type = on ? 'text' : 'password';
    eye.setAttribute('aria-label', on ? 'Скрыть пароль' : 'Показать пароль');
    eye.firstChild.firstChild.setAttribute('href', on ? '#icon-eye-off' : '#icon-eye');
  }
  // Глазок — часть поля: фокус на нём не считается уходом.
  const inSecret = node => Boolean(node?.closest?.('.secret'));
  // Ушли из поля — пароль снова прячем: показ нужен, только пока его набирают.
  function tidy() {
    const at = document.activeElement;
    for (const field of secrets) {
      if (field.type === 'text' && at !== field && at !== eyes.get(field)) reveal(field, false);
    }
  }
  secrets.forEach(watchOver);

  // Поля имени и почты — то, на что можно смотреть без стеснения.
  const open = [...form.querySelectorAll('input')].filter(field => !secrets.includes(field));
  // Пароль на экране — неловко, даже если строка пока пустая.
  const shown = () => secrets.find(field => field.type === 'text');
  function mood() {
    if (shown()) return 'exposed';
    if (secrets.includes(document.activeElement) || inSecret(document.activeElement)) return 'shy';
    if (open.includes(document.activeElement)) return 'nosy';
    return 'idle';
  }

  let pointer = null, planned = false;
  function middle(node) {
    const box = node.getBoundingClientRect();
    return {x: box.left + box.width / 2, y: box.top + box.height / 2};
  }
  // За чем следить: за полем, в котором пишут, иначе за курсором.
  function watched() {
    const at = document.activeElement;
    const open_secret = shown();
    if (open_secret) return middle(open_secret);
    if (form.contains(at) && at.tagName === 'INPUT') return middle(at);
    return pointer;
  }
  function aim() {
    planned = false;
    const goal = watched();
    if (!goal) { art.style.setProperty('--px', 0); art.style.setProperty('--py', 0); return; }
    const box = art.getBoundingClientRect();
    // Глаза сидят в верхней половине рисунка, оттуда и смотрим.
    const dx = goal.x - (box.left + box.width / 2);
    const dy = goal.y - (box.top + box.height * 0.45);
    const away = Math.hypot(dx, dy) || 1;
    art.style.setProperty('--px', (dx / away * REACH).toFixed(2));
    art.style.setProperty('--py', (dy / away * REACH).toFixed(2));
  }
  // Курсор двигается часто, а перерисовка нужна раз в кадр.
  function plan() { if (!planned) { planned = true; requestAnimationFrame(aim); } }
  function paint() {
    if (pressed) return;
    tidy();
    art.dataset.mood = mood();
    plan();
  }

  // focusout срабатывает до того, как фокус доедет до нового поля, поэтому ждём кадр.
  for (const event of ['focusin', 'focusout', 'input']) {
    form.addEventListener(event, () => setTimeout(paint));
  }
  // Отпустили мимо кнопки — защёлку тоже снимаем, иначе она останется навсегда.
  // Ждём такт: клик приходит после pointerup и снимает её сам.
  function release() {
    if (!pressed) return;
    setTimeout(() => { if (pressed) { pressed = false; paint(); } });
  }
  document.addEventListener('pointerup', release);
  document.addEventListener('pointercancel', release);
  document.addEventListener('pointermove', event => { pointer = {x: event.clientX, y: event.clientY}; plan(); });
  document.addEventListener('pointerleave', () => { pointer = null; plan(); });
  addEventListener('scroll', plan, {passive: true});
  addEventListener('resize', plan);
  paint();
})();
