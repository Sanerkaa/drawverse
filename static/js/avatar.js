// Картинка профиля: браузер вырезает из выбранного файла квадрат по центру и
// ужимает его до 96×96, а на сервер уходит маленький PNG. Так обходимся без
// файлового хранилища — аватар лежит в базе рядом с остальным.
(() => {
  'use strict';
  const file = document.querySelector('#avatar-file');
  const shot = document.querySelector('#avatar-shot');
  const drop = document.querySelector('#avatar-drop');
  const note = document.querySelector('#avatar-note');
  if (!file || !shot) return;
  const csrf = document.querySelector('[name=csrfmiddlewaretoken]').value;
  const SIDE = 96;

  async function send(picture) {
    const answer = await fetch('/profile/avatar/', {
      method: 'POST',
      headers: {'X-CSRFToken': csrf, 'Content-Type': 'application/json'},
      body: JSON.stringify({picture}),
    });
    const body = await answer.json().catch(() => null);
    if (!answer.ok) throw new Error(body?.error || 'Не получилось сохранить картинку.');
    return body;
  }
  function show(src) {
    shot.textContent = '';
    if (!src) { shot.textContent = (shot.dataset.letter || '?'); drop.hidden = true; return; }
    const image = document.createElement('img');
    image.src = src;
    image.alt = '';
    shot.append(image);
    drop.hidden = false;
  }
  shot.dataset.letter = shot.textContent.trim();

  function square(source) {
    // Берём квадрат из середины: иначе широкая фотография сплющивается.
    const side = Math.min(source.width, source.height);
    const sheet = document.createElement('canvas');
    sheet.width = SIDE; sheet.height = SIDE;
    sheet.getContext('2d').drawImage(
      source, (source.width - side) / 2, (source.height - side) / 2, side, side, 0, 0, SIDE, SIDE,
    );
    return sheet.toDataURL('image/png');
  }
  file.addEventListener('change', async () => {
    const chosen = file.files?.[0];
    if (!chosen) return;
    note.textContent = 'Готовим картинку…';
    try {
      const source = await createImageBitmap(chosen);
      const picture = square(source);
      await send(picture);
      show(picture);
      note.textContent = 'Картинка профиля обновлена.';
    } catch (error) {
      note.textContent = error.message || 'Такую картинку не вышло прочитать.';
    }
    file.value = '';
  });
  drop.addEventListener('click', async () => {
    try {
      await send('');
      show('');
      note.textContent = 'Картинки больше нет — снова буква.';
    } catch (error) { note.textContent = error.message; }
  });
})();
