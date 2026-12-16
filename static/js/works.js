(() => {
  'use strict';
  const panel = document.querySelector('.works');
  const api = panel.dataset.api;
  const signed = panel.dataset.signed === '1';
  const listBox = document.querySelector('#works-list');
  const note = document.querySelector('#works-note');
  const csrf = document.querySelector('[name=csrfmiddlewaretoken]').value;
  const shelfKey = 'draw-verse-works';

  // Без входа работы лежат в браузере, с входом — на сервере. Снаружи разницы нет.
  const shelf = {
    all() {
      try { const kept = JSON.parse(localStorage.getItem(shelfKey) || '[]'); return Array.isArray(kept) ? kept : []; }
      catch { return []; }
    },
    keep(list) {
      try { localStorage.setItem(shelfKey, JSON.stringify(list)); return true; }
      catch { note.textContent = 'В браузере кончилось место. Удали лишние работы или войди в аккаунт.'; return false; }
    },
  };

  async function request(url, options = {}) {
    const response = await fetch(url, {...options, signal: AbortSignal.timeout(15000)});
    let body = null;
    try { body = await response.json(); } catch { body = null; }
    if (!response.ok || body === null) throw new Error(body?.error || 'Не получилось. Попробуй ещё раз.');
    return body;
  }
  const send = (url, payload) => request(url, {
    method: 'POST',
    headers: {'X-CSRFToken': csrf, 'Content-Type': 'application/json'},
    body: JSON.stringify(payload || {}),
  });

  async function load() {
    if (!signed) return shelf.all().map(item => ({id: item.id, title: item.title, preview: item.preview, updated: item.updated}));
    return (await request(api)).works;
  }

  async function create({title, width, height}) {
    if (!signed) {
      const id = 'l' + Date.now().toString(36) + Math.random().toString(36).slice(2, 7);
      const list = shelf.all();
      list.unshift({id, title, width, height, preview: '', picture: [], updated: new Date().toISOString()});
      if (!shelf.keep(list)) return null;
      return id;
    }
    return (await send(api, {title, width, height})).id;
  }

  async function rename(id, title) {
    if (!signed) {
      const list = shelf.all();
      const item = list.find(row => row.id === id);
      if (item) { item.title = title; shelf.keep(list); }
      return;
    }
    await send(`${api}${id}/`, {title});
  }

  async function remove(id) {
    if (!signed) { shelf.keep(shelf.all().filter(row => row.id !== id)); return; }
    await send(`${api}${id}/delete/`);
  }

  function card(item) {
    const box = document.createElement('article');
    box.className = 'work-card';
    const open = document.createElement('a');
    open.className = 'work-picture';
    open.href = `/solo/?work=${encodeURIComponent(item.id)}`;
    if (item.preview) {
      const image = document.createElement('img');
      image.src = item.preview; image.alt = item.title; image.loading = 'lazy';
      open.append(image);
    } else {
      open.append(Object.assign(document.createElement('span'), {textContent: 'пустой холст'}));
    }
    box.append(open);
    const title = document.createElement('a');
    title.className = 'work-title';
    title.href = open.href;
    title.textContent = item.title;
    box.append(title);
    const row = document.createElement('div');
    row.className = 'work-row';
    const renameButton = Object.assign(document.createElement('button'), {textContent: 'Переименовать', type: 'button', className: 'button light'});
    renameButton.addEventListener('click', async () => {
      const next = prompt('Название работы:', item.title);
      if (next === null) return;
      const clean = next.trim().slice(0, 60);
      if (!clean) { note.textContent = 'Название не может быть пустым.'; return; }
      try { await rename(item.id, clean); draw(); } catch (error) { note.textContent = error.message; }
    });
    const dropButton = Object.assign(document.createElement('button'), {textContent: 'Удалить', type: 'button', className: 'button light'});
    dropButton.addEventListener('click', async () => {
      if (!confirm(`Удалить «${item.title}»? Вернуть не получится.`)) return;
      try { await remove(item.id); draw(); } catch (error) { note.textContent = error.message; }
    });
    row.append(renameButton, dropButton);
    box.append(row);
    return box;
  }

  async function draw() {
    listBox.textContent = '';
    let items = [];
    try { items = await load(); }
    catch (error) { note.textContent = error.message; return; }
    note.textContent = signed
      ? 'Работы хранятся в аккаунте — откроются с любого устройства.'
      : 'Работы хранятся только в этом браузере. Войди в аккаунт, чтобы они не потерялись.';
    if (!items.length) {
      listBox.append(Object.assign(document.createElement('p'), {className: 'small-note', textContent: 'Пока пусто. Заведи первую работу.'}));
      return;
    }
    items.forEach(item => listBox.append(card(item)));
  }

  // Окно с названием и размером: размер потом не поменяешь, поэтому спрашиваем сразу.
  const window_ = document.querySelector('#new-work-window');
  const form = document.querySelector('#new-work-form');
  const sizeField = document.querySelector('#work-size');
  const customBox = document.querySelector('#work-custom');
  const widthField = document.querySelector('#work-width');
  const heightField = document.querySelector('#work-height');
  const titleField = document.querySelector('#work-title');
  const errorBox = document.querySelector('#work-error');
  const MIN_SIDE = 400, MAX_SIDE = 3000;

  function chosenSize() {
    if (sizeField.value !== 'custom') {
      const [width, height] = sizeField.value.split('x').map(Number);
      return {width, height};
    }
    return {width: Number(widthField.value), height: Number(heightField.value)};
  }
  function fits(value) { return Number.isFinite(value) && value >= MIN_SIDE && value <= MAX_SIDE; }

  sizeField.addEventListener('change', () => { customBox.hidden = sizeField.value !== 'custom'; });
  document.querySelector('#new-work').addEventListener('click', () => {
    errorBox.hidden = true;
    titleField.value = '';
    window_.showModal();
  });
  form.addEventListener('submit', async event => {
    if (event.submitter && event.submitter.value === 'cancel') return;
    event.preventDefault();
    const {width, height} = chosenSize();
    if (!fits(width) || !fits(height)) {
      errorBox.textContent = `Сторона холста — от ${MIN_SIDE} до ${MAX_SIDE} точек.`;
      errorBox.hidden = false;
      return;
    }
    const title = titleField.value.trim().slice(0, 60) || 'Без названия';
    try {
      const id = await create({title, width, height});
      if (id !== null) location.href = `/solo/?work=${encodeURIComponent(id)}`;
    } catch (error) {
      errorBox.textContent = error.message;
      errorBox.hidden = false;
    }
  });

  draw();
})();
