// Испорченный телефон: лобби, свой ход и показ цепочек. Всё состояние приходит
// с сервера обычным опросом — браузер только рисует то, что ему рассказали.
(() => {
  'use strict';
  const page = document.querySelector('.game');
  const api = page.dataset.api;
  const joinApi = page.dataset.join;
  const startApi = page.dataset.start;
  const handInApi = page.dataset.handIn;
  const albumsApi = page.dataset.albums;
  const againApi = page.dataset.again;
  const inviteApi = page.dataset.invite;
  const csrf = document.querySelector('[name=csrfmiddlewaretoken]').value;
  const status = document.querySelector('#status');
  const screens = {
    lobby: document.querySelector('#lobby'),
    turn: document.querySelector('#turn'),
    final: document.querySelector('#final'),
  };
  const nameField = document.querySelector('#player-name');
  const joinButton = document.querySelector('#join');
  const seatsBox = document.querySelector('#seats');
  const joinBox = document.querySelector('.game-join');
  const startButton = document.querySelector('#start');
  const lobbyNote = document.querySelector('#lobby-note');
  const againButton = document.querySelector('#again');
  const finalNote = document.querySelector('#final-note');
  const phaseLabel = document.querySelector('#phase-label');
  const phaseIcon = document.querySelector('#phase-icon');
  const stepDots = document.querySelector('#step-dots');
  const handDots = document.querySelector('#hand-dots');
  const timerBox = document.querySelector('#timer');
  const timerArc = document.querySelector('#timer-arc');
  const clock = document.querySelector('#clock');
  const sourceBox = document.querySelector('#source');
  const sourceLabel = document.querySelector('#source-label');
  const sourceText = document.querySelector('#source-text');
  const sourcePicture = document.querySelector('#source-picture');
  const sourceMissed = document.querySelector('#source-missed');
  const phraseBox = document.querySelector('#phrase-task');
  const phraseField = document.querySelector('#phrase');
  const drawingBox = document.querySelector('#drawing-task');
  const handInButton = document.querySelector('#hand-in');
  const turnNote = document.querySelector('#turn-note');
  const tabsBox = document.querySelector('#album-tabs');
  const chainBox = document.querySelector('#chain');
  const canvas = document.querySelector('#canvas');
  const ctx = canvas.getContext('2d');
  const color = document.querySelector('#color');
  const swatches = [...document.querySelectorAll('[data-color]')];
  // Кольцо у того кружка, которым рисуют: поле цвета о правке из кода не
  // сообщает, поэтому отмечаем сами.
  function markColour() {
    for (const button of swatches) {
      button.setAttribute('aria-pressed', String(button.dataset.color === color.value));
    }
  }
  const width = document.querySelector('#width');
  const nameKey = 'draw-together-name';
  // Столько же штрихов и точек принимает сервер: предупредить лучше до отказа.
  const PICTURE_LIMIT = 400, POINT_LIMIT = 500, TEXT_LIMIT = 120, NAME_LIMIT = 24;
  const FAST = 1000, SLOW = 3000;
  // На показе цепочек спешить некуда: ждём лишь того, что кто-то позовёт
  // играть снова. Но ждать приходится, иначе позвавшего никто не услышит.
  const RESTING = 4000;
  // Сроки шага приходят из настроек сервера: круг таймера должен считать то же самое.
  const SECONDS = {phrase: Number(page.dataset.phraseSeconds) || 60, drawing: Number(page.dataset.drawingSeconds) || 150};
  const RING = 2 * Math.PI * 20;

  let here = {state: '', step: -1, round: 0};
  let picture = [], active = null, erasing = false, tool = 'brush';
  // Отменённое лежит стопкой, пока не нарисуют новое: тогда идти вперёд уже некуда.
  const dropped = [];
  let busy = false, stopped = false, delay = FAST, timer = 0, holdUntil = 0;
  let deadlineAt = 0, chains = null;

  function tell(text, error = false) { status.textContent = text; status.dataset.error = error; }
  // Ответ на действие держится несколько секунд, иначе его затрёт обычный отчёт опроса.
  function hold(text, error = false) { tell(text, error); holdUntil = Date.now() + 4000; }
  function calm(text) { if (Date.now() >= holdUntil) tell(text); }
  function show(name) {
    for (const [key, node] of Object.entries(screens)) node.hidden = key !== name;
  }

  // Кружок с буквой вместо строки с именем: за столом сразу видно, кто собрался.
  const TINTS = ['#7770b7', '#ee9cb6', '#c99a2e', '#488775', '#a074b4', '#5350b9', '#c07a52', '#5f92ad'];
  function avatar(name) {
    let sum = 0;
    for (const letter of name) sum = (sum * 31 + letter.codePointAt(0)) % 9973;
    const mark = document.createElement('span');
    mark.className = 'avatar';
    mark.style.setProperty('--tint', TINTS[sum % TINTS.length]);
    mark.textContent = ([...name][0] || '?').toUpperCase();
    return mark;
  }
  function dotRow(box, count, filled, now = -1) {
    box.textContent = '';
    for (let at = 0; at < count; at++) {
      const dot = document.createElement('i');
      dot.dataset.on = at < filled;
      if (at === now) dot.dataset.now = true;
      box.append(dot);
    }
  }

  async function request(url, options = {}) {
    const response = await fetch(url, {...options, signal: AbortSignal.timeout(15000)});
    // Сервер отвечает JSON, но страницы ошибок приходят обычным HTML.
    let body = null;
    try { body = await response.json(); } catch { body = null; }
    if (!response.ok || body === null) {
      const error = new Error(body?.error || 'Не получилось. Попробуем ещё раз.');
      error.status = response.status;
      throw error;
    }
    return body;
  }
  const send = (url, payload) => request(url, {
    method: 'POST',
    headers: {'X-CSRFToken': csrf, 'Content-Type': 'application/json'},
    body: JSON.stringify(payload || {}),
  });

  // --- черновик хода ------------------------------------------------------
  // Свой ответ можно переписать, пока шаг не закрыт, поэтому черновик живёт в
  // браузере: после случайной перезагрузки рисунок не придётся начинать с нуля.
  // Номер игры в ключе: шаги у новой партии те же самые, и без него в неё
  // приехал бы черновик из прошлой.
  const draftKey = step => `draw-verse-game:${api}:${here.round}:${step}`;
  let draftTimer = 0;
  function keepDraft() {
    clearTimeout(draftTimer);
    draftTimer = setTimeout(() => {
      try {
        localStorage.setItem(draftKey(here.step), JSON.stringify(
          here.state === 'phrase' ? {text: phraseField.value} : {picture},
        ));
      } catch { /* приватный режим или кончилось место — просто не запомним */ }
    }, 400);
  }
  function loadDraft(step) {
    try {
      const kept = JSON.parse(localStorage.getItem(draftKey(step)) || '{}');
      return kept && typeof kept === 'object' ? kept : {};
    } catch { return {}; }
  }
  function forgetDrafts(total) {
    // Игра кончилась — черновики шагов больше ни к чему.
    try {
      for (let step = 0; step < total; step++) localStorage.removeItem(draftKey(step));
    } catch { /* приватный режим */ }
  }

  // --- холст хода ---------------------------------------------------------
  const sheet = document.createElement('canvas');
  sheet.width = canvas.width; sheet.height = canvas.height;
  const pen = sheet.getContext('2d', {willReadFrequently: true});
  function repaint() {
    // Штрихи ложатся на прозрачный лист: ластик вырезает нарисованное, а не мажет белым.
    pen.clearRect(0, 0, sheet.width, sheet.height);
    for (const data of picture) Paint.stroke(pen, data, sheet.width, sheet.height);
    if (active) Paint.stroke(pen, active, sheet.width, sheet.height);
    ctx.fillStyle = '#ffffff'; ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(sheet, 0, 0);
  }
  const brushField = document.querySelector('#brush');
  const alpha = document.querySelector('#alpha');
  // Ластик всегда плотный: полупрозрачным он оставлял бы призрак стёртого.
  const density = () => (erasing ? 1 : Number(alpha?.value ?? 100) / 100);
  function newStroke(spot) {
    return {
      color: erasing ? '#ffffff' : color.value, width: Number(width.value), erase: erasing,
      alpha: density(),
      brush: erasing ? 'brush' : (brushField?.value || 'brush'), points: [spot],
    };
  }
  // Заливка — такой же штрих из одной точки, как и на холсте.
  function pour(spot) {
    active = newStroke(spot);
    active.fill = true;
    finish();
  }
  function finish() {
    if (!active) return;
    // Клетка собирается по списку полей, а не копией: в неё едет только то,
    // что рисует холст, и лишнего вроде pointerId туда попасть не должно.
    // Поэтому новое поле надо не забыть вписать сюда же — иначе оно доживёт
    // до конца штриха и пропадёт на сдаче.
    const done = {color: active.color, width: active.width, erase: active.erase,
                  alpha: active.alpha, brush: active.brush,
                  fill: Boolean(active.fill), points: active.points};
    if (picture.length < PICTURE_LIMIT) { picture.push(done); dropped.length = 0; }
    else hold(`Больше ${PICTURE_LIMIT} штрихов в клетку не влезет — сдавай как есть.`, true);
    active = null;
    keepDraft();
    repaint();
  }
  canvas.addEventListener('pointerdown', event => {
    if (active || event.button !== 0) return;
    if (tool === 'pick') { pick(Paint.spot(canvas, event)); return; }
    if (tool === 'fill') { pour(Paint.spot(canvas, event)); return; }
    canvas.setPointerCapture(event.pointerId);
    active = newStroke(Paint.spot(canvas, event));
    active.pointerId = event.pointerId;
    active.origin = active.points[0];
    repaint();
  });
  canvas.addEventListener('pointermove', event => {
    if (!active || active.pointerId !== event.pointerId) return;
    const spot = Paint.spot(canvas, event);
    if (Paint.SHAPES.includes(tool)) { active.points=Paint.shape(tool,active.origin,spot);repaint();return; }
    if (active.points.length >= POINT_LIMIT) {
      // Длинная линия делится на части: штрихи длиннее сервер не берёт.
      const pointerId = active.pointerId, last = active.points.at(-1);
      finish();
      active = newStroke(last);
      active.pointerId = pointerId;
    }
    active.points.push(spot);
    repaint();
  });
  for (const type of ['pointerup', 'pointercancel', 'lostpointercapture']) {
    canvas.addEventListener(type, event => { if (active?.pointerId === event.pointerId) finish(); });
  }
  // Инструментов тут трое, поэтому вместо отдельных признаков — одно слово.
  function setTool(next) {
    tool = next;
    erasing = next === 'erase';
    document.querySelectorAll('#drawing-task [data-tool]').forEach(button => {
      button.setAttribute('aria-pressed', String(button.dataset.tool === next));
    });
    const wrap = document.querySelector('#drawing-task .canvas-wrap');
    wrap.classList.toggle('canvas-pick', next === 'pick');
    wrap.classList.toggle('canvas-erase', next === 'erase');
    wrap.classList.toggle('canvas-fill', next === 'fill');
  }
  const sample = document.querySelector('#brush-sample');
  function drawSample() {
    if (!sample) return;
    const sheet = sample.getContext('2d');
    sheet.clearRect(0, 0, sample.width, sample.height);
    const wave = [];
    for (let step = 0; step <= 48; step++) {
      const along = step / 48;
      wave.push([0.08 + 0.84 * along, 0.5 + 0.26 * Math.sin(along * Math.PI * 2)]);
    }
    Paint.stroke(sheet, {
      color: color.value, width: Math.min(Number(width.value), 14),
      alpha: Number(alpha?.value ?? 100) / 100,
      brush: brushField?.value || 'brush', points: wave,
    }, sample.width, sample.height);
  }
  brushField?.addEventListener('change', () => { if (tool === 'erase' || tool === 'pick') setTool('brush'); drawSample(); });
  drawSample();
  const setEraser = value => setTool(value ? 'erase' : 'brush');
  // Пипетка берёт цвет с самого рисунка, вместе со всем, что под курсором.
  function pick(spot) {
    const dot = ctx.getImageData(
      Math.min(canvas.width - 1, Math.round(spot[0] * canvas.width)),
      Math.min(canvas.height - 1, Math.round(spot[1] * canvas.height)), 1, 1,
    ).data;
    color.value = '#' + [...dot].slice(0, 3).map(part => part.toString(16).padStart(2, '0')).join('');
    markColour();
    setTool('brush');
    drawSample();
  }
  // Цвет из кружка ставится кодом, а поле о такой правке не сообщает — образец
  // кисти перерисовываем сами, иначе он оставался бы прежнего цвета.
  document.querySelectorAll('[data-color]').forEach(button => button.addEventListener('click', () => {
    color.value = button.dataset.color; markColour(); setEraser(false); drawSample();
  }));
  document.querySelectorAll('#drawing-task [data-tool]').forEach(button => {
    button.addEventListener('click', () => setTool(button.dataset.tool));
  });
  color.addEventListener('input', () => { if (tool !== 'pick') setEraser(false); drawSample(); });
  width.addEventListener('input', () => { document.querySelector('#width-value').value = width.value; drawSample(); });
  alpha?.addEventListener('input', () => { document.querySelector('#alpha-value').value = alpha.value + '%'; drawSample(); });
  document.querySelector('#undo').addEventListener('click', () => {
    const back = picture.pop();
    if (back) dropped.push(back);
    keepDraft(); repaint();
  });
  document.querySelector('#redo').addEventListener('click', () => {
    const back = dropped.pop();
    if (!back) return;
    picture.push(back); keepDraft(); repaint();
  });
  document.querySelector('#clear').addEventListener('click', () => {
    if (!picture.length || confirm('Начать рисунок заново?')) { picture = []; dropped.length = 0; keepDraft(); repaint(); }
  });

  // --- лобби -------------------------------------------------------------
  function seat(player, mine) {
    const row = document.createElement('li');
    row.className = 'seat' + (mine ? ' seat-me' : '');
    row.append(avatar(player.name), Object.assign(document.createElement('span'), {textContent: player.name}));
    return row;
  }
  function renderLobby(body) {
    show('lobby');
    const playing = body.state === 'phrase' || body.state === 'drawing';
    seatsBox.textContent = '';
    body.players.forEach(player => seatsBox.append(seat(player, player.seat === body.me)));
    // Пустые стулья видно сразу: вдвоём — уже игра.
    for (let free = body.players.length; free < 2; free++) {
      const empty = document.createElement('li');
      empty.className = 'seat seat-empty';
      empty.textContent = 'свободно';
      seatsBox.append(empty);
    }
    // Опоздавший ждёт следующей игры: сесть за стол посреди круга нельзя.
    joinBox.hidden = playing;
    startButton.hidden = !(body.host && body.state === 'lobby');
    startButton.disabled = body.players.length < 2;
    joinButton.textContent = body.me === null ? 'За стол ↗' : 'Сменить имя';
    if (playing) lobbyNote.textContent = `идёт шаг ${body.step + 1} из ${body.steps_total} — дождись цепочек`;
    // Поле с кнопкой и так на виду: подсказывать «впиши имя» незачем.
    else if (body.me === null) lobbyNote.textContent = '';
    else if (body.host) lobbyNote.textContent = body.players.length < 2 ? 'нужен ещё игрок' : 'все на месте — начинай';
    else lobbyNote.textContent = 'ждём ведущего';
    calm(playing ? 'Игра идёт без тебя — ждём конца круга' : '');
  }

  // --- свой ход ----------------------------------------------------------
  function showSource(task) {
    const source = task.source;
    sourceBox.hidden = source === null;
    if (source === null) return;
    const drawing = source.kind === 'drawing';
    sourceLabel.textContent = drawing ? 'рисунок соседа' : 'фраза соседа';
    sourceMissed.hidden = !source.missed;
    sourceText.hidden = drawing || source.missed;
    sourcePicture.hidden = !drawing || source.missed;
    if (!drawing && !source.missed) sourceText.textContent = source.text;
    if (drawing && !source.missed) {
      Paint.sketch(sourcePicture.getContext('2d'), source.picture || [], sourcePicture.width, sourcePicture.height);
    }
  }
  function openStep(body) {
    // Номер игры сюда же: на нём стоят ключи черновиков, и потерять его
    // значит унести черновик хода в следующую партию.
    here = {state: body.state, step: body.step, round: body.round || here.round};
    const draft = loadDraft(body.step);
    phraseField.value = typeof draft.text === 'string' ? draft.text.slice(0, TEXT_LIMIT) : '';
    picture = Array.isArray(draft.picture) ? draft.picture : [];
    active = null;
    setEraser(false);
    repaint();
    showSource(body.task);
    const drawing = body.state === 'drawing';
    phaseIcon.setAttribute('href', drawing ? '#icon-brush' : body.step === 0 ? '#icon-note' : '#icon-guess');
    phaseLabel.textContent = drawing ? 'нарисуй фразу' : body.step === 0 ? 'придумай фразу' : 'опиши рисунок';
    phraseBox.hidden = drawing;
    drawingBox.hidden = !drawing;
    if (!drawing) phraseField.focus();
  }
  function renderTurn(body) {
    // Не игрок — значит, зритель: ему показываем лобби с пометкой, что круг уже пошёл.
    if (body.me === null || body.task === null) { renderLobby(body); return; }
    show('turn');
    if (here.state !== body.state || here.step !== body.step) openStep(body);
    deadlineAt = body.seconds_left === null ? 0 : Date.now() + body.seconds_left * 1000;
    tickClock();
    dotRow(stepDots, body.steps_total, body.step, body.step);
    dotRow(handDots, body.players.length, body.handed_in);
    handInButton.textContent = body.task.done ? 'Переделать ↗' : 'Сдать ↗';
    turnNote.textContent = body.task.done ? 'сдано — можно переписать' : '';
    calm(body.task.done ? 'Ждём остальных' : 'Твой ход');
  }
  function tickClock() {
    if (screens.turn.hidden || !deadlineAt) { clock.textContent = ''; return; }
    const left = Math.max(0, Math.round((deadlineAt - Date.now()) / 1000));
    clock.textContent = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}`;
    timerBox.dataset.soon = left <= 10;
    const whole = SECONDS[here.state] || 60;
    timerArc.style.strokeDasharray = RING;
    timerArc.style.strokeDashoffset = RING * (1 - Math.min(1, left / whole));
  }
  setInterval(tickClock, 250);

  async function handIn() {
    // Кнопка гасится на время отправки: опрос в это время идёт своим чередом и не мешает.
    if (handInButton.disabled) return;
    const drawing = here.state === 'drawing';
    if (!drawing && !phraseField.value.trim()) { hold('Напиши хоть что-нибудь.', true); phraseField.focus(); return; }
    if (drawing && !picture.length) { hold('Нарисуй хоть что-нибудь — пустую клетку не разгадать.', true); return; }
    handInButton.disabled = true;
    try {
      const body = await send(handInApi, drawing ? {picture} : {text: phraseField.value.trim().slice(0, TEXT_LIMIT)});
      hold(drawing ? 'Рисунок сдан.' : 'Фраза сдана.');
      apply(body);
    } catch (error) {
      hold(error.message, true);
    } finally {
      handInButton.disabled = false;
      delay = FAST; schedule(0);
    }
  }
  handInButton.addEventListener('click', handIn);
  phraseField.addEventListener('input', keepDraft);
  phraseField.addEventListener('keydown', event => { if (event.key === 'Enter') handIn(); });

  // --- цепочки -----------------------------------------------------------
  function cell(item) {
    const box = document.createElement('article');
    box.className = 'chain-cell paper-card';
    const who = document.createElement('p');
    who.className = 'chain-who';
    who.append(avatar(item.author || '?'), Object.assign(document.createElement('span'), {
      textContent: item.author || 'кто-то',
    }));
    box.append(who);
    if (item.missed) {
      box.append(Object.assign(document.createElement('p'), {className: 'chain-missed', textContent: 'пусто — не успели'}));
    } else if (item.kind === 'phrase') {
      box.append(Object.assign(document.createElement('p'), {className: 'game-phrase', textContent: item.text}));
    } else {
      const drawn = document.createElement('canvas');
      drawn.width = 1200; drawn.height = 800;
      Paint.sketch(drawn.getContext('2d'), item.picture || [], drawn.width, drawn.height);
      box.append(drawn);
    }
    return box;
  }
  function showChain(index) {
    chainBox.textContent = '';
    tabsBox.querySelectorAll('button').forEach((button, at) => button.setAttribute('aria-pressed', String(at === index)));
    const chain = chains[index];
    if (!chain) return;
    chain.cells.forEach((item, at) => {
      if (at) chainBox.append(Object.assign(document.createElement('span'), {className: 'chain-arrow', textContent: '↓'}));
      chainBox.append(cell(item));
    });
  }
  async function renderFinal(body) {
    show('final');
    againButton.hidden = !body.host;
    finalNote.textContent = body.host
      ? ''
      : 'ведущий может позвать ещё раз';
    if (chains !== null) return;
    try {
      chains = (await request(albumsApi)).albums;
    } catch (error) { hold(error.message, true); return; }
    forgetDrafts(body.steps_total);
    tabsBox.textContent = '';
    chains.forEach((chain, index) => {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'game-tab';
      button.append(avatar(chain.started_by || '?'), Object.assign(document.createElement('span'), {
        textContent: chain.started_by || 'альбом',
      }));
      button.addEventListener('click', () => showChain(index));
      tabsBox.append(button);
    });
    showChain(0);
    calm('Игра закончена');
  }

  // --- опрос -------------------------------------------------------------
  function apply(body) {
    // Позвали играть снова: прошлые цепочки больше не показываются, и черновики
    // новой партии лягут под своим номером, а не поверх прошлых.
    if (body.round && body.round !== here.round) chains = null;
    if (body.round) here.round = body.round;
    if (body.state === 'done') { renderFinal(body); return; }
    if (body.state === 'none' || body.state === 'lobby') { renderLobby(body); return; }
    renderTurn(body);
  }
  function schedule(ms) { clearTimeout(timer); timer = setTimeout(look, ms); }
  async function look() {
    if (busy || stopped) return;
    busy = true;
    try {
      const body = await request(api);
      apply(body);
      // На показе цепочек ждать нечего, кроме приглашения сыграть ещё, — но
      // ждать приходится, иначе позвавшего никто не услышит. В ходе наоборот:
      // ближе к сроку опрос частит, смену шага хочется увидеть сразу.
      if (body.state === 'done') delay = RESTING;
      else delay = body.seconds_left !== null && body.seconds_left <= 10 ? FAST : SLOW;
    } catch (error) {
      if (error.status === 403) { stopped = true; tell('Доступ к комнате потерян. Открой ссылку заново.', true); }
      else if (error.status === 404) { stopped = true; tell('Такой комнаты нет: возможно, ссылка устарела.', true); }
      else tell('Связь прервалась, пробуем снова…', true);
    } finally {
      busy = false;
      if (!stopped) schedule(delay);
    }
  }

  markColour();
  color.addEventListener('input', markColour);
  // Лобби приходит с сервера, но пустой стол показываем сразу.
  renderLobby({state: 'none', step: 0, steps_total: 0, players: [], me: null, host: false});
  joinButton.addEventListener('click', async () => {
    const value = nameField.value.trim().slice(0, NAME_LIMIT);
    if (!value) { hold('Для игры нужно имя.', true); nameField.focus(); return; }
    try {
      apply(await send(joinApi, {name: value}));
      try { localStorage.setItem(nameKey, value); } catch { /* приватный режим */ }
      hold('Ты за столом.');
    } catch (error) { hold(error.message, true); }
    delay = FAST; schedule(0);
  });
  startButton.addEventListener('click', async () => {
    startButton.disabled = true;
    try { apply(await send(startApi)); hold('Погнали!'); }
    catch (error) { hold(error.message, true); startButton.disabled = false; }
    delay = FAST; schedule(0);
  });
  document.querySelector('#share').addEventListener('click', async () => {
    try { await navigator.clipboard.writeText(location.href); hold('Ссылка скопирована — отправь друзьям!'); }
    catch { prompt('Скопируй ссылку на игру:', location.href); }
  });
  // Позвать друга можно только из лобби: в начатую игру не подсаживаются.
  const friendField = document.querySelector('#friend');
  // Кнопку держим в переменной, а не берём из события: currentTarget браузер
  // обнуляет сразу после синхронной части обработчика, то есть на первом же
  // await. Обратно её тогда не включить — падает вся строчка.
  const callButton = document.querySelector('#call-friend');
  callButton?.addEventListener('click', async () => {
    const username = friendField?.value;
    if (!username) return;
    callButton.disabled = true;
    try {
      const body = await send(inviteApi, {username});
      hold(`${body.invited} получит приглашение на странице друзей.`);
    } catch (error) {
      hold(error.message || 'Не получилось позвать. Попробуй ещё раз.', true);
    } finally {
      callButton.disabled = false;
    }
  });
  againButton.addEventListener('click', async () => {
    againButton.disabled = true;
    try {
      apply(await send(againApi));
      hold('Собираемся заново.');
    } catch (error) {
      hold(error.message || 'Не получилось позвать на новую игру.', true);
    } finally {
      againButton.disabled = false;
    }
  });
  nameField.addEventListener('keydown', event => { if (event.key === 'Enter') joinButton.click(); });

  // У вошедшего имя уже подставлено сервером — его не перебиваем.
  if (!nameField.value) {
    try { nameField.value = localStorage.getItem(nameKey) || ''; } catch { /* приватный режим */ }
  }
  repaint();
  look();
})();
