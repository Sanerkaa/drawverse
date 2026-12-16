(() => {
  'use strict';
  const studio = document.querySelector('.studio');
  const api = studio.dataset.api;
  const undoApi = studio.dataset.undo;
  const redoApi = studio.dataset.redo;
  const clearApi = studio.dataset.clear;
  const nameApi = studio.dataset.name;
  const titleApi = studio.dataset.title;
  const inviteApi = studio.dataset.invite;
  const layersApi = studio.dataset.layers;
  const beatApi = studio.dataset.beat;
  const livePath = studio.dataset.live;
  const canvas = document.querySelector('#canvas');
  const ctx = canvas.getContext('2d');
  const status = document.querySelector('#status');
  const color = document.querySelector('#color');
  const width = document.querySelector('#width');
  const nameField = document.querySelector('#name');
  const titleField = document.querySelector('#room-title');
  const friendField = document.querySelector('#friend');
  const layersBox = document.querySelector('#layers');
  const csrf = document.querySelector('[name=csrfmiddlewaretoken]').value;
  const draftKey = 'draw-together-draft-v1';
  const draftLayersKey = 'draw-together-draft-layers-v1';
  const queueKey = `draw-together-pending:${api}`;
  const nameKey = 'draw-together-name';
  const localHiddenKey = `draw-together-hidden-layers:${api}`;
  // Пока идёт общая работа, опрос частый; в тишине интервал растёт, чтобы не жечь ресурсы хостинга.
  // Когда открыт живой канал, опрос остаётся только страховкой и отходит подальше:
  // о каждой перемене страница и так узнаёт сразу.
  const FAST = 1000, POLL_SLOW = 5000, LIVE_SLOW = 12000;
  let SLOW = POLL_SLOW;
  // Чаще этого за изменениями ходить незачем: пока рука ведёт линию, сервер
  // получает её кусочками по нескольку раз в секунду, и каждый кусочек — повод
  // сходить. Без этой паузы живой канал устроил бы опрос чаще прежнего.
  const NUDGE_GAP = 250;
  // Шаг отметки присутствия у свёрнутой вкладки. Втрое короче окна, за
  // которое сервер считает человека ушедшим, — чтобы одна потерянная
  // отметка ничего не решала.
  const BEAT = 10000;
  let strokes = [], pending = [], active = null, after = 0, rev = 0, erasing = false;
  // Фигуры хранятся теми же точками, что и обычный штрих: так их понимают и
  // отмена, и комната, и сохранение — ничего нового в формат добавлять не нужно.
  let tool = 'brush', from = null;
  let busy = false, stopped = false, locked = false, online = 1, names = [], holdUntil = 0, delay = FAST, timer = 0;
  let layers = [], active_layer = null, syncedAt = 0;
  // На личном холсте слоями распоряжается сама страница: сервера, который
  // раздавал бы им номера, здесь нет. Номер не занимаем дважды даже после
  // удаления слоя — иначе штрихи уехали бы на чужой слой.
  const LAYER_LIMIT = 8;
  let nextLayer = 0, seq = 0;
  const roomLayers = Boolean(layersApi);
  // Чужие слои прячутся только у себя: на чужую работу это не влияет.
  const localHidden = new Set(), layerRank = new Map(), invisible = new Set();
  const seen = new Set(), removed = new Set();
  // Отменённое на личном холсте: в комнате возврат живёт на сервере, здесь — тут.
  const dropped = [];
  function tell(text, error = false) { status.textContent = text; status.dataset.error = error; }
  // Ответ на действие держится несколько секунд, иначе его затрёт обычный отчёт синхронизации.
  function hold(text, error = false) { tell(text, error); holdUntil = Date.now() + 4000; }
  // Кто в комнате, видно по кружкам в шапке, поэтому строка состояния молчит,
  // пока ей есть что сказать по делу.
  function connected() {
    if (Date.now() < holdUntil) return;
    tell(pending.length ? 'Отправляем оставшиеся штрихи…' : '');
  }
  const peopleBox = document.querySelector('#people');
  const TINTS = ['#7770b7', '#ee9cb6', '#c99a2e', '#488775', '#a074b4', '#5350b9', '#c07a52', '#5f92ad'];
  function tint(name) {
    let sum = 0;
    for (const letter of name) sum = (sum * 31 + letter.codePointAt(0)) % 9973;
    return TINTS[sum % TINTS.length];
  }
  async function ask(person) {
    try {
      const body = await send(peopleBox.dataset.ask, {username: person.account});
      hold(body.state);
    } catch (error) { hold(error.message || 'Не получилось позвать.', true); }
  }
  function drawPeople(list) {
    if (!peopleBox) return;
    peopleBox.textContent = '';
    for (const person of list) {
      const seat = document.createElement('span');
      seat.className = 'seat' + (person.mine ? ' seat-me' : '');
      // На кружок соседа нажимают, чтобы позвать в друзья: аноним так не зовётся.
      if (person.mine) seat.title = 'Это ты';
      else if (!person.account) seat.title = 'Участник без аккаунта — в друзья не позвать';
      else if (!peopleBox.dataset.signed) seat.title = 'Войди, чтобы позвать в друзья';
      else { seat.title = 'Позвать в друзья'; seat.classList.add('seat-ask'); seat.addEventListener('click', () => ask(person)); }
      const mark = document.createElement('span');
      mark.className = 'avatar';
      mark.style.setProperty('--tint', tint(person.name || '?'));
      if (person.avatar) {
        const image = document.createElement('img');
        image.src = person.avatar;
        image.alt = '';
        mark.append(image);
      } else {
        mark.textContent = ([...(person.name || '?')][0] || '?').toUpperCase();
      }
      seat.append(mark, Object.assign(document.createElement('span'), {
        textContent: person.name || 'без имени',
      }));
      peopleBox.append(seat);
    }
  }
  function storage(key, value) {
    try { localStorage.setItem(key, JSON.stringify(value)); }
    catch { tell('Память браузера заполнена. Скачай рисунок, чтобы сохранить его.', true); }
  }
  // Каждый слой живёт на своём полотне: ластик вырезает только то, что на нём самом.
  const surfaces = new Map(), groups = new Map();
  function slot(id) { return (id === null || id === undefined) ? 'base' : id; }
  function surface(key) {
    let item = surfaces.get(key);
    if (!item) {
      const done = document.createElement('canvas'), sheet = document.createElement('canvas');
      done.width = sheet.width = canvas.width;
      done.height = sheet.height = canvas.height;
      // willReadFrequently: заливка читает пиксели слоя целиком, и без этой
      // подсказки браузер держит полотно в видеопамяти, откуда чтение дорогое.
      item = {done, doneCtx: done.getContext('2d', {willReadFrequently: true}),
              sheet, ctx: sheet.getContext('2d'), stale: true};
      surfaces.set(key, item);
    }
    return item;
  }
  function staleAll() { surfaces.forEach(item => { item.stale = true; }); }
  // Отрисовка штриха общая с игрой и лежит в paint.js.
  const renderStroke = (target, data) => Paint.stroke(target, data, canvas.width, canvas.height);
  // Порядок отрисовки: сначала по высоте слоя, внутри слоя — по времени.
  function rank(id) {
    if (id === null || id === undefined) return -1;
    return layerRank.has(id) ? layerRank.get(id) : layers.length;
  }
  // Внутри слоя порядок задаёт номер из базы, а на личном холсте — счёт по
  // мере рисования: без него у всех штрихов был бы один и тот же «нет номера».
  const when = stroke => stroke.id ?? stroke.seq ?? Infinity;
  function sortStrokes() {
    strokes.sort((a,b) => rank(a.layer)-rank(b.layer) || when(a)-when(b));
    groups.clear();
    for (const stroke of strokes) {
      const key = slot(stroke.layer);
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(stroke);
    }
    staleAll();
  }
  function setLayers(list) {
    layers = list;
    layerRank.clear(); invisible.clear();
    layers.forEach((layer, index) => {
      layerRank.set(layer.id, index);
      if (layer.hidden || (!layer.mine && localHidden.has(layer.id))) invisible.add(layer.id);
    });
    // Полотна исчезнувших слоёв держать незачем.
    for (const key of [...surfaces.keys()]) if (key !== 'base' && !layerRank.has(key)) surfaces.delete(key);
    const mine = layers.filter(layer => layer.mine);
    if (!mine.some(layer => layer.id === active_layer)) active_layer = mine.length ? mine[mine.length-1].id : null;
    sortStrokes(); drawLayers();
  }
  // Законченные штрихи слоя собираются один раз и лежат готовыми.
  function bake(key, item) {
    item.doneCtx.clearRect(0,0,canvas.width,canvas.height);
    (groups.get(key) || []).forEach(stroke => renderStroke(item.doneCtx, stroke.data));
    item.stale = false;
  }
  // Слой, в котором рисуют прямо сейчас, дособирается поверх испечённого, а не
  // с нуля: иначе заливка пересчитывалась бы на каждом движении руки.
  function ready(key, item) {
    if (item.stale) bake(key, item);
    if (key !== slot(active_layer)) return item.done;
    const live = pending.filter(s => !seen.has(s.client_id));
    if (!live.length && !active) return item.done;
    item.ctx.clearRect(0,0,canvas.width,canvas.height);
    item.ctx.drawImage(item.done, 0, 0);
    live.forEach(s => renderStroke(item.ctx, s.data));
    if (active) renderStroke(item.ctx, active.data);
    return item.sheet;
  }
  function repaint() {
    const order = ['base', ...layers.map(layer => layer.id)];
    ctx.fillStyle = '#ffffff'; ctx.fillRect(0,0,canvas.width,canvas.height);
    for (const key of order) {
      if (invisible.has(key)) continue;
      ctx.drawImage(ready(key, surface(key)), 0, 0);
    }
  }
  const point = event => Paint.spot(canvas, event);
  const uuid = () => Paint.uuid();
  const alpha = document.querySelector('#alpha');
  const brushField = document.querySelector('#brush');
  // Свои кисти из мастерской: в списке они стоят под своим именем, а в штрих
  // едут рецептом. Имени мало — у соседа этой кисти нет, и по одному имени он
  // нарисовал бы обычную линию вместо чужого следа.
  const MINE = {};
  try {
    for (const item of JSON.parse(document.querySelector('#my-brushes')?.textContent || '[]')) {
      MINE[`custom:${item.id}`] = item.recipe;
    }
  } catch { /* список не приехал — рисуем готовыми */ }
  function dressBrush(data) {
    const chosen = brushField?.value || 'brush';
    const own = MINE[chosen];
    if (own) { data.brush = Paint.CUSTOM; data.recipe = own; }
    else data.brush = chosen;
  }
  function makeStroke(p) {
    const data = {
      color: erasing ? '#ffffff' : color.value,
      width: Number(width.value),
      erase: erasing,
      brush: 'brush',
      alpha: Number(alpha?.value ?? 100) / 100,
      points: [p],
    };
    // Ластик стирает начисто, каким бы кончиком ни рисовали до него.
    if (!erasing) dressBrush(data);
    return {client_id: uuid(), layer: active_layer, data};
  }
  // Заливка — штрих из одной точки: её так же отменяют, так же сохраняют и
  // так же передают соседям, ничего нового в порядок добавлять не нужно.
  function pour(spot) {
    const splash = makeStroke(spot);
    splash.data.fill = true;
    active = splash;
    finish();
  }
  // Фигура — это те же точки: прямоугольник из пяти, круг из сорока.
  const shape = (a,b) => Paint.shape(tool,a,b);
  // Пипетка берёт цвет с самого холста, вместе со всем, что под курсором.
  function pick(spot) {
    const dot = ctx.getImageData(
      Math.min(canvas.width - 1, Math.round(spot[0] * canvas.width)),
      Math.min(canvas.height - 1, Math.round(spot[1] * canvas.height)), 1, 1,
    ).data;
    color.value = '#' + [...dot].slice(0, 3).map(part => part.toString(16).padStart(2, '0')).join('');
    markColour();
    setTool('brush');
    drawSample();
    hold('Цвет взят с холста.');
  }
  const swatches = [...document.querySelectorAll('[data-color]')];
  // Кольцо у того кружка, которым сейчас рисуют. Поле цвета о правке из кода
  // не сообщает — события от него приходят только на выбор человеком, — так
  // что отмечаем сами отовсюду, где цвет меняется.
  function markColour() {
    for (const button of swatches) {
      button.setAttribute('aria-pressed', String(button.dataset.color === color.value));
    }
  }
  const canvasWrap = document.querySelector('.canvas-wrap');
  function setTool(next) {
    tool = next;
    erasing = next === 'erase';
    document.querySelectorAll('[data-tool]').forEach(button => {
      button.setAttribute('aria-pressed', String(button.dataset.tool === next));
    });
    // Пипетка меняет и курсор: иначе непонятно, что холст сейчас не рисует, а берёт.
    canvasWrap.classList.toggle('canvas-pick', next === 'pick');
    canvasWrap.classList.toggle('canvas-erase', next === 'erase');
    canvasWrap.classList.toggle('canvas-fill', next === 'fill');
  }
  // Пока рука ведёт линию, её кусочки уезжают на сервер под тем же client_id,
  // и он дописывает сохранённое. Иначе сосед увидел бы штрих только после того,
  // как его отпустили, — а это и есть «рисую, а у друга пусто».
  // Кусок уезжает примерно семь раз в секунду. Было три, и линия у соседа
  // росла заметными рывками. Чаще — дороже: каждый кусок везёт штрих целиком,
  // чтобы порядок доставки не имел значения. Это окупилось округлением точек:
  // кусок похудел вдвое с лишним, и трафик остался прежним.
  const LIVE_PAUSE = 150;
  let streaming = false, streamedAt = 0;
  function stream() {
    if (!api || !active || streaming || Date.now() - streamedAt < LIVE_PAUSE) return;
    streamedAt = Date.now();
    streaming = true;
    const piece = {client_id: active.client_id, layer: active.layer,
                   data: {...active.data, points: active.data.points.slice()}};
    send(api, piece).catch(() => { /* не доехало — доедет следующий кусок */ })
      .finally(() => { streaming = false; });
  }
  // Штрих, который ещё у нас в руках или не отправлен, мы знаем лучше сервера:
  // его ответ про этот же client_id устарел ровно на время дороги.
  const ours = id => active?.client_id === id || pending.some(item => item.client_id === id);
  function finish() {
    if (!active) return;
    if (api) { pending.push(active); storage(queueKey,pending); tell('Сохраняем штрих…'); delay = FAST; schedule(0); }
    // Новый штрих обрывает цепочку возвратов: вперёд идти уже некуда.
    else { active.seq = ++seq; strokes.push(active); dropped.length = 0; storage(draftKey,strokes); sortStrokes(); planSave(); }
    active = null; repaint();
  }
  canvas.addEventListener('pointerdown', event => {
    if (active || event.button !== 0) return;
    const spot = point(event);
    if (tool === 'pick') { pick(spot); return; }
    if (tool === 'fill') { pour(spot); return; }
    canvas.setPointerCapture(event.pointerId);
    from = spot;
    active = makeStroke(spot); active.pointerId = event.pointerId; repaint();
  });
  canvas.addEventListener('pointermove', event => {
    if (!active || active.pointerId !== event.pointerId) return;
    const p = point(event);
    if (Paint.SHAPES.includes(tool)) { active.data.points = shape(from, p); repaint(); stream(); return; }
    if(active.data.points.length>=500) { const pointerId=active.pointerId; const last=active.data.points.at(-1); finish(); active=makeStroke(last); active.pointerId=pointerId; }
    active.data.points.push(p); repaint(); stream();
  });
  for (const type of ['pointerup','pointercancel','lostpointercapture']) canvas.addEventListener(type,event=>{if(active?.pointerId===event.pointerId)finish();});
  // Цвет из кружка ставится кодом, а поле о такой правке не сообщает — образец
  // кисти перерисовываем сами, иначе он оставался бы прежнего цвета.
  swatches.forEach(button=>button.addEventListener('click',()=>{color.value=button.dataset.color;markColour();setTool(tool==='erase'?'brush':tool);drawSample();}));
  color.addEventListener('input', markColour);
  document.querySelectorAll('[data-tool]').forEach(button => {
    button.addEventListener('click', () => setTool(button.dataset.tool));
  });
  // Образец кисти: словами разницу между пером и распылителем не объяснить.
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
    const shown = {
      color: color.value, width: Math.min(Number(width.value), 14),
      alpha: Number(alpha?.value ?? 100) / 100, points: wave,
    };
    dressBrush(shown);
    Paint.stroke(sheet, shown, sample.width, sample.height);
  }
  brushField?.addEventListener('change', () => { if (tool === 'erase' || tool === 'pick') setTool('brush'); drawSample(); });
  color.addEventListener('input',()=>{ if (tool === 'erase') setTool('brush'); drawSample(); });
  width.addEventListener('input',()=>{document.querySelector('#width-value').value=width.value;drawSample();});
  alpha?.addEventListener('input',()=>{ document.querySelector('#alpha-value').value = alpha.value + '%'; drawSample(); });
  document.querySelector('#clear')?.addEventListener('click',()=>{if(confirm('Очистить этот холст? Сначала можно скачать рисунок.')){strokes=[];dropped.length=0;storage(draftKey,strokes);sortStrokes();repaint();planSave();}});
  document.querySelector('#download').addEventListener('click',()=>{const a=document.createElement('a');a.download='drawverse.png';a.href=canvas.toDataURL('image/png');a.click();});
  document.querySelector('#invite')?.addEventListener('click',async()=>{try{await navigator.clipboard.writeText(location.href);tell('Ссылка скопирована. Отправь её друзьям!');}catch{prompt('Скопируй ссылку на комнату:',location.href);}});
  async function request(url, options={}) {
    const response=await fetch(url,{...options,signal:AbortSignal.timeout(10000)});
    // Сервер отвечает JSON, но страницы ошибок приходят обычным HTML.
    let body=null;
    try { body=await response.json(); } catch { body=null; }
    if(!response.ok||body===null){ const err=new Error(body?.error||'Не удалось сохранить рисунок.');err.status=response.status;throw err; }
    return body;
  }
  function send(url, payload) {
    const headers = {'X-CSRFToken': csrf};
    if (payload !== undefined) headers['Content-Type'] = 'application/json';
    return request(url, {method:'POST', headers, body: payload === undefined ? undefined : JSON.stringify(payload)});
  }
  // Сервер присылает и убранные штрихи, и возвращённые: у возвращённого есть данные для отрисовки.
  function applyChanges(list) {
    for (const item of list) {
      if (item.hidden) {
        removed.add(item.id);
        strokes = strokes.filter(s => s.id !== item.id);
      } else {
        removed.delete(item.id);
        if (ours(item.client_id)) continue;
        const known = strokes.find(s => s.client_id === item.client_id);
        // Растущий штрих приезжает тем же путём, что и возвращённый, поэтому
        // знакомый обновляем на месте, а не кладём вторым.
        if (known) { known.id = item.id; known.data = item.data; known.layer = item.layer; }
        else {
          strokes.push({id:item.id, client_id:item.client_id, data:item.data, layer:item.layer});
          seen.add(item.client_id);
        }
      }
    }
    sortStrokes();
  }
  // Пока уходит очередь, отмена ждёт: иначе отменённый штрих всё равно уедет на сервер.
  const settle = () => new Promise(resolve => { const tick = () => busy ? setTimeout(tick,100) : resolve(); tick(); });
  async function flush() {
    if (!pending.length) return;
    await settle();
    if (pending.length) { await sync(); await settle(); }
  }
  async function undoLast() {
    if (!api) {
      // Отменяем последнее нарисованное, а не последнее в списке: список
      // отсортирован по слоям, и штрих с нижнего слоя оказался бы в конце.
      let last = -1;
      for (let i = 0; i < strokes.length; i++) if (last < 0 || when(strokes[i]) >= when(strokes[last])) last = i;
      if (last < 0) { hold('Отменять нечего.'); return; }
      dropped.push(strokes.splice(last, 1)[0]);
      storage(draftKey,strokes); sortStrokes(); repaint(); planSave(); return;
    }
    await flush();
    locked = true;
    try {
      if (pending.length) {
        // Связи нет, на сервер штрих не попал: убираем из очереди, возвращать будет нечего.
        pending.pop(); storage(queueKey,pending); repaint();
        hold('Штрих убран из очереди — на сервер он не ушёл.');
        return;
      }
      const body = await send(undoApi);
      applyChanges(body.hidden.map(id => ({id, hidden:true})));
      repaint(); hold('Штрих отменён.'); delay = FAST;
    } catch (error) {
      hold(error.status===404?'Отменять нечего: твоих штрихов на холсте нет.':'Не получилось отменить. Попробуй ещё раз.',true);
    } finally { locked = false; schedule(0); }
  }
  async function redoLast() {
    if (!api) {
      // Отменённое лежит стопкой: возвращаем сверху, как и убирали.
      const back = dropped.pop();
      if (!back) { hold('Возвращать нечего.'); return; }
      // Слой могли успеть убрать — тогда штрих возвращается в основу.
      if (back.layer != null && !layers.some(layer => layer.id === back.layer)) back.layer = null;
      strokes.push(back);
      storage(draftKey,strokes); sortStrokes(); repaint(); planSave(); hold('Штрих возвращён.');
      return;
    }
    await flush();
    locked = true;
    try {
      const body = await send(redoApi);
      applyChanges(body.changes || []);
      repaint();
      // Returned stroke data is applied directly; polling only reconciles the room.
      hold('Штрих возвращён.'); delay = FAST;
    } catch (error) {
      hold(error.status===404?'Возвращать нечего.':'Не получилось вернуть. Попробуй ещё раз.',true);
    } finally { locked = false; schedule(0); }
  }
  async function clearMine() {
    if (!confirm('Убрать с холста все свои штрихи? Чужие останутся на месте.')) return;
    await flush();
    locked = true;
    try {
      const body = await send(clearApi);
      applyChanges(body.hidden.map(id => ({id, hidden:true})));
      repaint(); hold(`Убрано штрихов: ${body.hidden.length}.`); delay = FAST;
    } catch (error) {
      hold(error.status===404?'Твоих штрихов на холсте нет.':'Не получилось убрать. Попробуй ещё раз.',true);
    } finally { locked = false; schedule(0); }
  }
  async function saveName() {
    const value = nameField.value.trim().slice(0,24);
    try {
      const body = await send(nameApi, {name:value});
      nameField.value = body.name;
      try { localStorage.setItem(nameKey, body.name); } catch { /* приватный режим — просто не запомним */ }
      delay = FAST; schedule(0);
    } catch { hold('Имя не сохранилось. Попробуй ещё раз.', true); }
  }
  async function renameRoom() {
    const next = prompt('Как назовём комнату?', titleField.textContent.trim());
    if (next === null) return;
    try {
      const body = await send(titleApi, {title:next});
      titleField.textContent = body.title;
      hold('Комната переименована.');
    } catch (error) {
      hold(error.status===400?'Название не может быть пустым.':'Не получилось переименовать.', true);
    }
  }
  async function callFriend() {
    const username = friendField.value;
    if (!username) return;
    try {
      const body = await send(inviteApi, {username});
      hold(`${body.invited} получит приглашение на странице друзей.`);
    } catch (error) {
      hold(error.message || 'Не получилось позвать. Попробуй ещё раз.', true);
    }
  }
  document.querySelector('#call-friend')?.addEventListener('click',callFriend);
  function rememberLocal() {
    try { localStorage.setItem(localHiddenKey, JSON.stringify([...localHidden])); } catch { /* приватный режим */ }
  }
  function glyph(name) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
    use.setAttribute('href', `#${name}`);
    svg.append(use);
    return svg;
  }
  // Перетаскивание слоя. Слушаем на документе, а не на самой ручке: после
  // каждой перестановки список рисуется заново, и ручка, за которую держались,
  // исчезает вместе со старой строкой.
  let dragging = null;
  function grip() {
    const handle = document.createElement('span');
    handle.className = 'layer-grip';
    handle.append(glyph('tool-grip'));
    return handle;
  }
  // Тянуть можно всю строку, а не только точки сбоку: в них ещё попасть надо,
  // а держат обычно за то, что видят. Кнопкам при этом не мешаем.
  function holdLayer(row, layer) {
    row.addEventListener('pointerdown', event => {
      if (event.button !== 0 || event.target.closest('.layer-button')) return;
      // preventDefault здесь отменил бы и щелчок: выделение текста снимаем стилем.
      // shift — на сколько строка уже уехала перестановками; вычитаем его,
      // чтобы блок оставался ровно под пальцем, а не убегал от него.
      dragging = {id: layer.id, pointer: event.pointerId, from: event.clientY, steps: 0, shift: 0, lift: 0};
    });
  }
  // Строку под курсором ищем по её месту, а не попаданием: так надёжнее, когда
  // палец уходит на поля списка или за его край.
  function rowUnder(y) {
    for (const row of layersBox.querySelectorAll('.layer-row[data-layer]')) {
      // Несомую строку пропускаем: она едет прямо под пальцем и иначе всегда
      // оказывалась бы целью — соседи тогда так и стоят на месте.
      if (row.classList.contains('layer-dragged')) continue;
      const box = row.getBoundingClientRect();
      if (y >= box.top && y <= box.bottom) return row;
    }
    return null;
  }
  // Меняемся местами с ближайшим своим соседом — чужие слои перешагиваем.
  // Так же это делает и сервер, поэтому порядок на экране совпадёт с общим.
  function neighbour(at, step) {
    let to = at + step;
    while (to >= 0 && to < layers.length && !layers[to].mine) to += step;
    return to >= 0 && to < layers.length ? to : -1;
  }
  function dragMove(event) {
    if (!dragging || dragging.pointer !== event.pointerId) return;
    // Пока рука не ушла с места, это ещё нажатие, а не перенос.
    if (!dragging.moved && Math.abs(event.clientY - dragging.from) < 4) return;
    if (!dragging.moved) {
      dragging.moved = true;
      // Захват берём только теперь: взятый сразу, он перехватывал бы и щелчок,
      // и по названию слоя нельзя было бы просто выбрать слой.
      // И вешаем его на список: строка, за которую взялись, исчезнет при первой
      // же перестановке, а вместе с ней ушли бы и события.
      try { layersBox.setPointerCapture(event.pointerId); } catch { /* синтетика без указателя */ }
      layersBox.classList.add('layers-dragging');
      // Перерисовываем сразу: до этого строка ничем не отличалась от соседних,
      // и поднимать было бы нечего.
      drawLayers();
    }
    // Блок едет за рукой и ложится поверх соседей, как лист поверх стопки.
    // Ниже и выше списка ему делать нечего: там его уже не положить.
    const edges = layersBox.getBoundingClientRect();
    const y = Math.max(edges.top, Math.min(edges.bottom, event.clientY));
    dragging.lift = y - dragging.from - dragging.shift;
    const over = rowUnder(y);
    const goal = over ? layers.findIndex(row => String(row.id) === over.dataset.layer) : -1;
    const at = layers.findIndex(row => row.id === dragging.id);
    if (goal < 0 || at < 0 || goal === at || !layers[goal].mine) { lift(); return; }
    const to = neighbour(at, goal > at ? 1 : -1);
    if (to < 0) { lift(); return; }
    // Строка уезжает на высоту той, с которой поменялась: на столько же
    // уменьшаем подъём, иначе блок прыгнул бы из-под пальца.
    const step = layersBox.querySelector(`.layer-row[data-layer="${layers[to].id}"]`);
    const gap = step ? step.getBoundingClientRect().height + 4 : 0;
    dragging.shift += (goal > at ? -1 : 1) * gap;
    dragging.lift = y - dragging.from - dragging.shift;
    [layers[at], layers[to]] = [layers[to], layers[at]];
    dragging.steps += goal > at ? 1 : -1;
    setLayers(layers); repaint(); lift();
  }
  // Подъём ставим стилем, а не классом: величина меняется на каждом движении.
  // Сразу после этого смотрим, не вылез ли блок из списка, и задвигаем обратно:
  // считать это заранее мешают перестановки, а померить готовую строку просто.
  function lift() {
    const row = layersBox.querySelector('.layer-dragged');
    if (!row) return;
    row.style.transform = `translateY(${dragging.lift}px)`;
    const edges = layersBox.getBoundingClientRect(), box = row.getBoundingClientRect();
    const over = Math.max(0, edges.top - box.top) - Math.max(0, box.bottom - edges.bottom);
    if (!over) return;
    dragging.lift += over;
    row.style.transform = `translateY(${dragging.lift}px)`;
  }
  async function dragEnd(event) {
    if (!dragging || dragging.pointer !== event.pointerId) return;
    const drag = dragging;
    dragging = null;
    layersBox.classList.remove('layers-dragging');
    try { layersBox.releasePointerCapture(event.pointerId); } catch { /* уже отпущен */ }
    // Перерисовываем только после настоящего переноса — опустить поднятый блок.
    // Если рука не двигалась, это было нажатие, и перерисовка убила бы строку
    // раньше, чем браузер донесёт до неё щелчок: выбрать слой стало бы нечем.
    if (drag.moved) drawLayers();
    if (!drag.steps) return;
    if (!roomLayers) { storage(draftLayersKey, layers); planSave(); return; }
    // Сервер переставляет по шагу за раз, поэтому столько же раз его и просим.
    const move = drag.steps > 0 ? 'up' : 'down';
    for (let n = 0; n < Math.abs(drag.steps); n++) {
      try { await send(`${layersApi}${drag.id}/`, {move}); }
      catch { hold('Слой не переставился. Попробуй ещё раз.', true); break; }
    }
    delay = FAST; schedule(0);
  }
  document.addEventListener('pointermove', dragMove);
  document.addEventListener('pointerup', dragEnd);
  document.addEventListener('pointercancel', dragEnd);
  function layerButton(name, title, handler) {
    const button = document.createElement('button');
    button.type = 'button'; button.className = 'layer-button'; button.title = title;
    button.setAttribute('aria-label', title);
    button.append(glyph(name));
    button.addEventListener('click', handler);
    return button;
  }
  async function layerCall(url, payload) {
    try { await send(url, payload); delay = FAST; schedule(0); }
    catch (error) { hold(error.message || 'Со слоем не получилось. Попробуй ещё раз.', true); }
  }
  // На личном холсте слои никуда не отправляются: правим список на месте и
  // перерисовываем, а в работу они уедут тем же сохранением, что и штрихи.
  function ownLayers(change) {
    change();
    setLayers(layers); repaint();
    storage(draftLayersKey, layers); planSave();
  }
  function addOwnLayer() {
    if (layers.length >= LAYER_LIMIT) { hold(`Больше ${LAYER_LIMIT} слоёв не даём.`, true); return; }
    const layer = {id: nextLayer++, title: `Слой ${nextLayer}`, hidden: false, mine: true};
    ownLayers(() => { layers.push(layer); });
    active_layer = layer.id;
    drawLayers();
  }
  function dropOwnLayer(layer) {
    if (layers.length <= 1) { hold('Это последний слой — без него рисовать негде.', true); return; }
    ownLayers(() => {
      layers = layers.filter(row => row.id !== layer.id);
      strokes = strokes.filter(stroke => stroke.layer !== layer.id);
    });
    storage(draftKey, strokes);
  }
  function restoreLayers(list) {
    layers = list.map(({id, title, hidden}) => ({id, title, hidden: Boolean(hidden), mine: true}));
    // Следующий номер — за последним занятым, даже если тот слой уже убрали.
    nextLayer = layers.reduce((top, layer) => Math.max(top, layer.id + 1), 0);
    // На личном холсте всё лежит на слоях: отдельного «под всеми» больше нет.
    // Он не переставлялся и не убирался, и это сбивало — проще, когда все
    // строки списка одинаковые. Нарисованное до слоёв переезжает в нижний.
    if (!roomLayers) {
      if (!layers.length) layers.push({id: nextLayer++, title: `Слой ${nextLayer}`, hidden: false, mine: true});
      const bottom = layers[0].id;
      for (const stroke of strokes) if (stroke.layer == null) stroke.layer = bottom;
    }
    // Возвращаемся к работе в верхний слой, а не в основу под ней: там обычно
    // и рисовали, когда закрывали вкладку.
    active_layer = layers.length ? layers[layers.length - 1].id : null;
    setLayers(layers);
  }
  function drawLayers() {
    if (!layersBox) return;
    layersBox.textContent = '';
    // Сверху списка — верхний слой, как в привычных редакторах.
    [...layers].reverse().forEach(layer => {
      const row = document.createElement('div');
      const carried = dragging && dragging.id === layer.id;
      row.className = 'layer-row' + (layer.id === active_layer ? ' layer-active' : '')
        + (carried ? ' layer-dragged' : '');
      row.dataset.layer = layer.id;
      // Список перерисовывается на каждой перестановке, поэтому подъём
      // проставляем сразу: иначе блок на кадр возвращался бы на место.
      if (carried) row.style.transform = `translateY(${dragging.lift}px)`;
      const hidden = layer.hidden || (!layer.mine && localHidden.has(layer.id));
      if (layer.mine) { row.append(grip()); holdLayer(row, layer); }
      row.append(layerButton(hidden ? 'tool-hidden' : 'tool-shown', hidden ? 'Показать' : 'Скрыть', () => {
        if (!roomLayers) return ownLayers(() => { layer.hidden = !layer.hidden; });
        if (layer.mine) return layerCall(`${layersApi}${layer.id}/`, {hidden: !layer.hidden});
        localHidden.has(layer.id) ? localHidden.delete(layer.id) : localHidden.add(layer.id);
        rememberLocal(); setLayers(layers); repaint();
      }));
      const name = document.createElement('button');
      name.type = 'button';
      name.className = 'layer-name' + (layer.mine ? '' : ' layer-foreign');
      name.textContent = layer.title;
      name.title = layer.mine ? 'Рисовать в этом слое' : 'Чужой слой: можно только скрыть у себя';
      row.append(name);
      if (layer.mine) {
        // Нажатие по всей строке, а не только по названию: попасть в него мышью
        // ещё надо, а переключаются между слоями постоянно.
        row.title = 'Рисовать в этом слое';
        row.classList.add('layer-pick');
        row.addEventListener('click', event => {
          if (event.target.closest('.layer-button')) return;
          active_layer = layer.id;
          drawLayers();
        });
      }
      if (layer.mine && layer.id === active_layer) {
        // Кисточка у выбранного слоя: без неё «где я рисую» читалось только
        // по подсветке, а её легко принять за наведение мышью.
        const here = document.createElement('span');
        here.className = 'layer-here';
        here.title = 'Рисуешь здесь';
        here.append(glyph('tool-brush'));
        row.append(here);
      }
      if (layer.mine) {
        // Кнопки едут отдельной строкой: иначе название сжималось до одной буквы.
        const tools = document.createElement('div');
        tools.className = 'layer-tools';
        row.append(tools);
        tools.append(layerButton('tool-rename', 'Переименовать', () => {
          const next = prompt('Название слоя:', layer.title);
          if (next === null) return;
          if (roomLayers) return layerCall(`${layersApi}${layer.id}/`, {title: next});
          const clean = next.trim().slice(0, 40);
          if (!clean) { hold('Название не может быть пустым.', true); return; }
          ownLayers(() => { layer.title = clean; });
        }));
        tools.append(layerButton('tool-remove', 'Убрать слой вместе с рисунком на нём', () => {
          if (!confirm(`Убрать слой «${layer.title}» вместе с тем, что на нём нарисовано?`)) return;
          if (roomLayers) layerCall(`${layersApi}${layer.id}/delete/`);
          else dropOwnLayer(layer);
        }));
      }
      layersBox.append(row);
    });
  }
  document.querySelector('#add-layer')?.addEventListener('click', async () => {
    if (!roomLayers) { addOwnLayer(); return; }
    try {
      const body = await send(layersApi, {});
      // Завёл слой — значит, рисовать хочешь уже в нём.
      active_layer = body.id;
      delay = FAST; schedule(0);
    } catch (error) { hold(error.message || 'Слой не создался. Попробуй ещё раз.', true); }
  });
  document.querySelector('#undo')?.addEventListener('click',undoLast);
  document.querySelector('#redo')?.addEventListener('click',redoLast);
  document.querySelector('#clear-mine')?.addEventListener('click',clearMine);
  nameField?.addEventListener('change',saveName);
  if (titleApi) {
    titleField.addEventListener('click',renameRoom);
    titleField.addEventListener('keydown',event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();renameRoom();}});
  }
  // --- Работы на личном холсте -------------------------------------------
  const worksApi = studio.dataset.works;
  const signedIn = studio.dataset.signed === '1';
  const shelfKey = 'draw-verse-works';
  // Работа может появиться прямо посреди рисования, поэтому не const.
  let workId = new URLSearchParams(location.search).get('work');
  let onServer = workId !== null && /^\d+$/.test(workId);
  let saveTimer = 0, unsaved = false;

  function shelfAll() {
    try { const kept = JSON.parse(localStorage.getItem(shelfKey) || '[]'); return Array.isArray(kept) ? kept : []; }
    catch { return []; }
  }
  function shelfKeep(list) {
    try { localStorage.setItem(shelfKey, JSON.stringify(list)); }
    catch { hold('В браузере кончилось место. Удали лишние работы или войди в аккаунт.', true); }
  }
  // Уменьшенная картинка нужна галерее: иначе список тянул бы все рисунки целиком.
  function preview() {
    const small = document.createElement('canvas');
    small.width = 300; small.height = 200;
    const sheet = small.getContext('2d');
    sheet.fillStyle = '#ffffff'; sheet.fillRect(0, 0, 300, 200);
    sheet.drawImage(canvas, 0, 0, 300, 200);
    return small.toDataURL('image/png');
  }
  // Слой штриха едет вместе с ним: отдельный список не переживёт перестановку.
  const packed = () => strokes.map(item => item.layer == null ? item.data : {...item.data, layer: item.layer});
  const sheets = () => layers.map(({id, title, hidden}) => ({id, title, hidden}));
  async function saveWork(leaving = false) {
    if (!workId) return;
    clearTimeout(saveTimer);
    const picture = packed();
    try {
      if (onServer) {
        // При уходе со страницы обычный запрос успевают оборвать, keepalive — нет.
        const body = JSON.stringify({picture, layers: sheets(), preview: preview()});
        const headers = {'X-CSRFToken': csrf, 'Content-Type': 'application/json'};
        if (leaving) await fetch(`${worksApi}${workId}/`, {method: 'POST', headers, body, keepalive: true});
        else await request(`${worksApi}${workId}/`, {method: 'POST', headers, body});
      } else {
        const list = shelfAll();
        const row = list.find(item => item.id === workId);
        if (!row) return;
        row.picture = picture; row.layers = sheets(); row.preview = preview(); row.updated = new Date().toISOString();
        shelfKeep(list);
      }
      unsaved = false;
      if (!leaving) hold('Работа сохранена.');
    } catch (error) { hold(error.message || 'Не удалось сохранить работу.', true); }
  }
  function planSave() {
    if (!workId) return;
    unsaved = true;
    clearTimeout(saveTimer);
    // Сохраняем не на каждый штрих, а когда рука остановилась.
    saveTimer = setTimeout(saveWork, 2000);
  }
  // Заводит работу из того, что уже нарисовано на пустом холсте. Названия не
  // спрашиваем: окно посреди рисования лишнее, а заголовок и так переименовывается.
  async function startWork() {
    const title = 'Без названия';
    try {
      if (signedIn) {
        const made = await send(worksApi, {title, width: canvas.width, height: canvas.height});
        workId = String(made.id);
        onServer = true;
      } else {
        const list = shelfAll();
        workId = 'l' + Date.now().toString(36) + Math.random().toString(36).slice(2, 7);
        onServer = false;
        list.unshift({id: workId, title, width: canvas.width, height: canvas.height,
                      preview: '', picture: [], updated: new Date().toISOString()});
        shelfKeep(list);
      }
    } catch (error) { hold(error.message || 'Не удалось завести работу.', true); return false; }
    // Адрес меняем без перезагрузки: рисунок на холсте остаётся на месте.
    history.replaceState(null, '', `?work=${encodeURIComponent(workId)}`);
    titleField.textContent = title;
    // Заголовок становится кнопкой переименования, как у открытой работы.
    titleField.title = 'Нажми, чтобы переименовать работу';
    titleField.setAttribute('role', 'button');
    titleField.setAttribute('tabindex', '0');
    titleField.addEventListener('click', renameWork);
    titleField.addEventListener('keydown', event => {
      if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); renameWork(); }
    });
    return true;
  }
  document.querySelector('#save')?.addEventListener('click', async () => {
    const fresh = !workId;
    if (fresh && !await startWork()) return;
    await saveWork();
    if (fresh) hold('Работа в галерее. Имя меняется нажатием на заголовок.');
  });
  // Уходя со страницы, дописываем то, что не успел сохранить таймер.
  function saveOnExit() { if (workId && unsaved) saveWork(true); }
  addEventListener('pagehide', saveOnExit);
  document.addEventListener('visibilitychange', () => { if (document.hidden) saveOnExit(); });
  async function renameWork() {
    const next = prompt('Название работы:', titleField.textContent.trim());
    if (next === null) return;
    const clean = next.trim().slice(0, 60);
    if (!clean) { hold('Название не может быть пустым.', true); return; }
    try {
      if (onServer) await send(`${worksApi}${workId}/`, {title: clean});
      else {
        const list = shelfAll();
        const row = list.find(item => item.id === workId);
        if (row) { row.title = clean; shelfKeep(list); }
      }
      titleField.textContent = clean;
      hold('Работа переименована.');
    } catch (error) { hold(error.message || 'Не удалось переименовать.', true); }
  }
  async function openWork() {
    if (!workId) return false;
    try {
      let row;
      if (onServer) row = await request(`${worksApi}${workId}/`);
      else row = shelfAll().find(item => item.id === workId);
      if (!row) { hold('Такой работы нет. Возможно, её удалили.', true); return false; }
      // Размер задаётся при создании работы: полотна слоёв делаются уже под него.
      canvas.width = row.width || 1200;
      canvas.height = row.height || 800;
      surfaces.clear();
      strokes = (row.picture || []).map((item, index) => {
        const {layer = null, ...data} = item;
        return {data, layer, seq: index};
      });
      seq = strokes.length;
      restoreLayers(row.layers || []);
      if (titleField) {
        titleField.textContent = row.title;
        titleField.title = 'Нажми, чтобы переименовать работу';
        titleField.setAttribute('role', 'button');
        titleField.setAttribute('tabindex', '0');
        titleField.addEventListener('click', renameWork);
        titleField.addEventListener('keydown', event => {
          if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); renameWork(); }
        });
      }
      sortStrokes(); repaint();
      return true;
    } catch (error) { hold(error.message || 'Не удалось открыть работу.', true); return false; }
  }
  function schedule(ms){ clearTimeout(timer); timer=setTimeout(sync,ms); }
  // Живой канал приносит не рисунок, а повод за ним сходить: «в комнате что-то
  // изменилось». Дальше всё идёт прежней дорогой, поэтому потеря канала ничего
  // не ломает — остаётся опрос, только медленнее.
  function nudge() {
    // Невидимой вкладке спешить некуда: она и так не рисует.
    if (stopped || document.hidden) return;
    delay = FAST;
    schedule(Math.max(0, syncedAt + NUDGE_GAP - Date.now()));
  }
  // Канал приносит либо повод сходить за изменениями, либо сам рисунок. Рисунок
  // кладём сразу — ради этого он и заводился: иначе каждый штрих стоил бы
  // запроса каждому, кто в комнате. Но кладём, только если видно, что по дороге
  // ничего не потерялось: у штриха для этого есть номер предыдущего, у
  // изменения — ревизия, растущая по одному. Не сошлось — идём обычным путём.
  function hear(text) {
    if (stopped || document.hidden) return;
    // Круг уже идёт или страница занята своим делом — пусть договаривает сама.
    if (busy || locked) return nudge();
    let word;
    try { word = JSON.parse(text); } catch { return nudge(); }
    if (word.kind === 'stroke' && word.prev === after) {
      const row = word.stroke;
      after = row.id;
      if (!seen.has(row.client_id) && !removed.has(row.id) && !ours(row.client_id)) {
        strokes.push(row); seen.add(row.client_id); sortStrokes();
      }
      repaint(); connected();
      return;
    }
    if (word.kind === 'change' && word.rev === rev + 1) {
      rev = word.rev;
      // Порядок от этого не меняется: дописанный штрих обновляется на месте,
      // а убранный уходит с холста — как и при обычном круге опроса.
      applyChanges([word.change]);
      repaint(); connected();
      return;
    }
    // Слово про то, что мы уже знаем, — не повод никуда идти. Так бывает
    // постоянно: круг опроса приносит перемену первым, а следом приезжает она
    // же по каналу. Раньше каждое такое слово гнало страницу за изменениями
    // заново, и растущая линия у соседа спотыкалась на ровном месте.
    if (word.kind === 'change' && word.rev <= rev) return;
    if (word.kind === 'stroke' && word.stroke?.id <= after) return;
    // Пропуск вперёд: между этим словом и прошлым что-то до нас не доехало.
    // Само изменение всё равно кладём — оно про один конкретный штрих и
    // повторной укладки не боится, — а вот ревизию не двигаем: за пропущенным
    // придётся сходить. Без этого рука соседа замирала на треть секунды
    // каждый раз, когда двое рисуют разом и их куски перемежаются.
    if (word.kind === 'change') { applyChanges([word.change]); repaint(); }
    nudge();
  }
  function live(wait = 1000) {
    if (!livePath || typeof WebSocket !== 'function') return;
    const where = `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}${livePath}`;
    let socket;
    try { socket = new WebSocket(where); } catch { return; }
    socket.addEventListener('open', () => { wait = 1000; SLOW = LIVE_SLOW; });
    socket.addEventListener('message', event => hear(event.data));
    socket.addEventListener('close', event => {
      // Канала нет — опрос снова главный, и ходить он должен как раньше.
      SLOW = POLL_SLOW;
      delay = Math.min(delay, POLL_SLOW);
      // Этим кодом сервер говорит, что комната закрыта для этой вкладки.
      // Стучаться ещё раз незачем: ответ не изменится.
      if (stopped || event.code === 4403) return;
      setTimeout(() => live(Math.min(wait * 2, 30000)), wait);
    });
  }
  // Во вкладке, которую не видно, рисовать некому: опрос ждёт возвращения.
  document.addEventListener('visibilitychange',()=>{if(!document.hidden&&api){delay=FAST;schedule(0);}});
  async function sync() {
    if(busy||stopped)return;
    if(locked){schedule(200);return;}
    if(document.hidden&&!pending.length){
      // Рисовать в невидимой вкладке некому, но из комнаты человек не выходил:
      // отметку присутствия шлём отдельно, иначе соседи увидят, что он ушёл.
      if(beatApi)send(beatApi).catch(()=>{});
      schedule(BEAT);return;
    }
    busy=true; let soon=false, sent=false;
    try {
      for(let n=0;n<10&&pending.length;n++) {
        const item=pending[0];
        await request(api,{method:'POST',headers:{'Content-Type':'application/json','X-CSRFToken':csrf},body:JSON.stringify(item)});
        if(pending[0]===item)pending.shift();
        sent=true;
        if(!seen.has(item.client_id)){strokes.push(item);seen.add(item.client_id);}
        // Отправленный штрих уже ушёл из очереди, но в разложенном по слоям виде
        // его ещё нет — а рисовать холст умеет только по нему. Раскладываем сразу,
        // а не после всей очереди: пока уходит следующий штрих, рука ведёт линию и
        // перерисовывает холст, и отправленное пропадало на глазах до конца очереди.
        sortStrokes();
        storage(queueKey,pending);
      }
      const body=await request(`${api}?after=${after}&rev=${rev}`);
      for(const item of body.strokes){after=Math.max(after,item.id);if(!seen.has(item.client_id)&&!removed.has(item.id)&&!ours(item.client_id)){strokes.push(item);seen.add(item.client_id);}}
      // Database order is authoritative, including overlapping brush strokes.
      const order=new Map(body.strokes.map(s=>[s.client_id,s.id]));
      let renumbered=false;
      for(const s of strokes)if(order.has(s.client_id)&&s.id!==order.get(s.client_id)){s.id=order.get(s.client_id);renumbered=true;}
      applyChanges(body.changes||[]);
      // Номера расставляет база, и порядок внутри слоя считается по ним:
      // получив их, раскладываем заново, иначе он останется вчерашним.
      if(renumbered||body.strokes.length)sortStrokes();
      rev=Math.max(rev,body.rev??0); online=body.online??1; names=body.names||[]; soon=Boolean(body.more);
      drawPeople(body.people || []);
      if (body.layers) setLayers(body.layers);
      if(titleField&&body.title&&titleField.textContent!==body.title)titleField.textContent=body.title;
      const moved=sent||body.strokes.length||(body.changes||[]).length;
      delay=moved?FAST:Math.min(SLOW,delay+FAST);
      repaint();connected();
    } catch(error) {
      // Повторять есть смысл только при обрыве связи: на эти ответы холст не оживёт.
      if(error.status===409){stopped=true;tell(error.message,true);}
      else if(error.status===404){stopped=true;tell('Такой комнаты нет: возможно, ссылка устарела. Создай новую комнату.',true);}
      else if(error.status===403){stopped=true;tell('Доступ к комнате потерян. Открой ссылку на комнату заново.',true);}
      else tell('Связь прервалась. Штрихи сохранены в браузере, пробуем снова…',true);
    } finally {busy=false;syncedAt=Date.now();if(!stopped)schedule(soon?0:delay);}
  }
  try {
    const saved=(!api && workId) ? [] : JSON.parse(localStorage.getItem(api?queueKey:draftKey)||'[]');
    if(Array.isArray(saved)){const safe=saved.filter(s=>s&&s.data&&Array.isArray(s.data.points)&&s.data.points.every(p=>Array.isArray(p)&&p.length===2&&p.every(Number.isFinite)));if(api)pending=safe;else{strokes=safe;strokes.forEach((stroke,index)=>{stroke.seq=index;});seq=strokes.length;}}
  } catch {tell('Не удалось прочитать черновик. Можно начать новый рисунок.',true);}
  // Слои черновика лежат отдельно от штрихов: штрихи хранит своя строка, и
  // переписывать её целиком ради переименования слоя было бы расточительно.
  if (!api && !workId) {
    let kept = [];
    try {
      const saved = JSON.parse(localStorage.getItem(draftLayersKey) || '[]');
      if (Array.isArray(saved)) kept = saved.filter(row => row && Number.isInteger(row.id) && typeof row.title === 'string');
    } catch { /* приватный режим — начнём с чистого листа */ }
    restoreLayers(kept);
  }
  try {
    const kept = JSON.parse(localStorage.getItem(localHiddenKey) || '[]');
    if (Array.isArray(kept)) kept.forEach(id => localHidden.add(id));
  } catch { /* приватный режим */ }
  if (nameField) {
    try { nameField.value = localStorage.getItem(nameKey) || ''; } catch { /* приватный режим */ }
    // Имя из прошлого раза сразу показываем остальным, не дожидаясь правки поля.
    if (nameField.value) saveName();
  } else if (api && studio.dataset.account) {
    // У вошедшего имя берётся из аккаунта: спрашивать его ещё раз незачем.
    send(nameApi, {name: studio.dataset.account}).catch(() => {});
  }
  sortStrokes();
  markColour();
  drawSample();
  if (workId) openWork(); else repaint();
  if (api) { live(); sync(); }
})();
