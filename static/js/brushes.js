// Мастерская кистей: ползунки собирают рецепт, лист показывает, что вышло.
(() => {
  'use strict';
  const page = document.querySelector('.workshop');
  if (!page) return;
  const api = page.dataset.api;
  const signed = page.dataset.signed === '1';
  const csrf = document.querySelector('[name=csrfmiddlewaretoken]').value;
  const sheet = document.querySelector('#sheet');
  const paper = sheet.getContext('2d', {willReadFrequently: true});
  const note = document.querySelector('#workshop-note');
  const titleField = document.querySelector('#brush-title');
  const color = document.querySelector('#color');
  const width = document.querySelector('#width');
  const angleCell = document.querySelector('#angle-cell');
  const list = document.querySelector('#my-list');
  const emptyNote = document.querySelector('#empty-note');
  const limit = Number(page.dataset.limit) || 12;

  // Заготовки — не копии готовых кистей, а близкая родня: с них удобно начать,
  // а дальше числа всё равно свои.
  const STARTS = {
    soft: {tip: 'round', size: 1, passes: 1, shake: 0, grain: 0, fade: 1, angle: 135},
    marker: {tip: 'square', size: 1.25, passes: 1, shake: 0, grain: 0, fade: 0.55, angle: 135},
    dry: {tip: 'round', size: 0.45, passes: 3, shake: 0.5, grain: 0, fade: 0.35, angle: 135},
    pen: {tip: 'flat', size: 1, passes: 1, shake: 0, grain: 0, fade: 1, angle: 135},
    dust: {tip: 'round', size: 1, passes: 1, shake: 0, grain: 1, fade: 0.5, angle: 135},
    wash: {tip: 'round', size: 1.4, passes: 3, shake: 0.3, grain: 0, fade: 0.22, angle: 135},
  };
  Object.assign(STARTS, {
    ink: {...STARTS.soft,size:.7,fade:.9},
    chalk: {...STARTS.dry,size:.9,passes:4,shake:.3,grain:.15,fade:.45},
    mist: {...STARTS.dust,size:2,fade:.15},
    ribbon: {...STARTS.pen,size:1.7,angle:45,fade:.65},
    rough: {...STARTS.dry,size:.25,passes:4,shake:1,fade:.6},
    fine: {...STARTS.pen,size:.3,angle:90},
  });
  function maskOf(canvas, photo=false) {
    const pixels=canvas.getContext('2d').getImageData(0,0,32,32).data;
    let bytes='';
    for(let i=0;i<1024;i++) {
      const at=i*4,alpha=pixels[at+3];
      bytes+=String.fromCharCode(Math.round(alpha*(photo?1-(pixels[at]*.2126+pixels[at+1]*.7152+pixels[at+2]*.0722)/255:1)));
    }
    return btoa(bytes);
  }
  for(const name of ['star','heart','leaf','spark']) {
    const canvas=document.createElement('canvas');canvas.width=canvas.height=32;
    const ctx=canvas.getContext('2d');ctx.fillStyle='#000';ctx.beginPath();
    if(name==='heart'){ctx.moveTo(16,28);ctx.bezierCurveTo(-9,12,7,-2,16,9);ctx.bezierCurveTo(25,-2,41,12,16,28);}
    else if(name==='leaf'){ctx.moveTo(4,28);ctx.quadraticCurveTo(-2,3,28,4);ctx.quadraticCurveTo(29,30,4,28);}
    else {const count=name==='star'?10:8;for(let i=0;i<count;i++){const r=i%2?(name==='star'?6:3):14,a=i/count*Math.PI*2-Math.PI/2;ctx.lineTo(16+Math.cos(a)*r,16+Math.sin(a)*r);}ctx.closePath();}
    ctx.fill();STARTS[name]={...STARTS.soft,stamp:maskOf(canvas),spacing:1.2,scatter:0,count:1,rotation:0};
  }
  BrushPicker.attach(document.querySelector('#start-from'), STARTS, true);
  // Ползунки в процентах, рецепт — в долях: людям понятнее проценты, а числу
  // от нуля до единицы незачем быть в двух видах.
  const PARTS = ['shake', 'grain', 'fade'];
  const WHOLE = ['size', 'passes', 'angle'];
  const field = name => document.querySelector(`#${name}`);
  let tip = 'round';
  let stamp = null;
  const STAMP_FIELDS=['spacing','scatter','count','rotation'];
  function useStamp(kind) {
    stamp=kind?.stamp||null;
    for(const name of STAMP_FIELDS)field(name).value=kind?.[name]??({spacing:1,scatter:0,count:1,rotation:0}[name]);
    for(const name of STAMP_FIELDS)field(name).dispatchEvent(new Event('input',{bubbles:true}));
  }

  function recipe() {
    const out = {tip};
    for (const name of WHOLE) out[name] = Number(field(name).value);
    for (const name of PARTS) out[name] = Number(field(name).value) / 100;
    if(stamp){out.stamp=stamp;for(const name of STAMP_FIELDS)out[name]=Number(field(name).value);}
    return Paint.recipe(out);
  }
  function showNumbers() {
    document.querySelector('#size-value').value = `×${Number(field('size').value).toFixed(1)}`;
    document.querySelector('#passes-value').value = field('passes').value;
    document.querySelector('#angle-value').value = `${field('angle').value}°`;
    for (const name of PARTS) document.querySelector(`#${name}-value`).value = `${field(name).value}%`;
    document.querySelector('#width-value').value = width.value;
    // Наклон есть только у плоского кончика: у круглого он ничего не меняет,
    // и ползунок, который ни на что не влияет, хуже, чем его отсутствие.
    angleCell.hidden = tip !== 'flat' && !stamp;
    document.querySelector('#stamp-settings').hidden=!stamp;
    document.querySelector('#stamp-remove').hidden=!stamp;
    for(const name of ['passes','shake','grain'])field(name).closest('.deck-cell').hidden=Boolean(stamp);
    document.querySelector('.tip-row').closest('.deck-cell').hidden=Boolean(stamp);
    for(const name of STAMP_FIELDS)document.querySelector(`#${name}-value`).value=name==='count'?field(name).value:name==='rotation'?`${field(name).value}°`:`${Math.round(Number(field(name).value)*100)}%`;
  }

  // --- лист -----------------------------------------------------------------
  // Нарисованное держим списком, а не картинкой: рецепт меняется ползунками, и
  // весь лист должен тут же перерисоваться новой кистью.
  let drawn = [], active = null;
  const SAMPLE = [];
  for (let step = 0; step <= 64; step++) {
    const along = step / 64;
    SAMPLE.push([0.06 + 0.88 * along, 0.22 + 0.12 * Math.sin(along * Math.PI * 3)]);
  }
  function strokeOf(points) {
    return {color: color.value, width: Number(width.value), brush: Paint.CUSTOM,
            recipe: recipe(), alpha: 1, points};
  }
  function repaint() {
    paper.fillStyle = '#ffffff';
    paper.fillRect(0, 0, sheet.width, sheet.height);
    const all = [strokeOf(SAMPLE), ...drawn.map(item => strokeOf(item))];
    if (active) all.push(strokeOf(active));
    for (const item of all) Paint.stroke(paper, item, sheet.width, sheet.height);
  }
  sheet.addEventListener('pointerdown', event => {
    if (active || event.button !== 0) return;
    event.preventDefault();
    // Захват — удобство, а не условие: без него штрих обрывается за краем
    // листа. Синтетическому указателю его не выдают, и это не повод падать.
    try { sheet.setPointerCapture(event.pointerId); } catch { /* указателя нет */ }
    active = [Paint.spot(sheet, event)];
    active.pointerId = event.pointerId;
    repaint();
  });
  sheet.addEventListener('pointermove', event => {
    if (!active || active.pointerId !== event.pointerId) return;
    active.push(Paint.spot(sheet, event));
    repaint();
  });
  for (const name of ['pointerup', 'pointercancel', 'lostpointercapture']) {
    sheet.addEventListener(name, event => {
      if (!active || active.pointerId !== event.pointerId) return;
      drawn.push(active.slice());
      active = null;
      repaint();
    });
  }
  document.querySelector('#wipe').addEventListener('click', () => { drawn = []; active = null; repaint(); });

  for (const input of document.querySelectorAll('.workshop input[type=range], #color')) {
    input.addEventListener('input', () => { showNumbers(); repaint(); });
  }
  document.querySelectorAll('[data-tip]').forEach(button => {
    button.addEventListener('click', () => {
      tip = button.dataset.tip;
      document.querySelectorAll('[data-tip]').forEach(other => {
        other.setAttribute('aria-pressed', String(other === button));
      });
      showNumbers();
      repaint();
    });
  });
  document.querySelector('#start-from').addEventListener('change', event => {
    const start = STARTS[event.target.value];
    if (!start) return;
    useStamp(start);
    tip = start.tip;
    document.querySelectorAll('[data-tip]').forEach(button => {
      button.setAttribute('aria-pressed', String(button.dataset.tip === tip));
    });
    for (const name of WHOLE) field(name).value = start[name];
    for (const name of PARTS) field(name).value = Math.round(start[name] * 100);
    // Ползунки сами не знают, что их подвинули не рукой: закрашенную часть
    // дорожки рисует скрипт по событию input.
    for (const name of [...WHOLE, ...PARTS]) field(name).dispatchEvent(new Event('input', {bubbles: true}));
  });

  // --- мои кисти ------------------------------------------------------------
  let mine = [];
  try { mine = JSON.parse(document.querySelector('#my-brushes').textContent) || []; } catch { mine = []; }

  function tell(text, error = false) {
    note.textContent = text;
    note.dataset.error = error;
  }
  function card(item) {
    const box = document.createElement('div');
    box.className = 'brush-choice brush-mine-card';
    const take = document.createElement('button');
    take.type = 'button';
    take.className = 'brush-mine-take';
    take.title = 'Взять за основу';
    const shot = document.createElement('canvas');
    shot.width = 300; shot.height = 88;
    shot.setAttribute('aria-hidden', 'true');
    const wave = [];
    for (let step = 0; step <= 48; step++) {
      const along = step / 48;
      wave.push([0.08 + 0.84 * along, 0.5 + 0.19 * Math.sin(along * Math.PI * 2)]);
    }
    // Мазок рисуется тем же кодом и в том же виде, что и у заготовок: рядом
    // они стоят в одной сетке, и разный мазок читался бы как разная кисть.
    Paint.stroke(shot.getContext('2d'), {color: '#33312b', width: 9, alpha: 1,
                                         brush: Paint.CUSTOM, recipe: item.recipe, points: wave},
                 shot.width, shot.height);
    const name = document.createElement('span');
    name.textContent = item.title;
    take.append(shot, name);
    take.addEventListener('click', () => wear(item));
    const away = document.createElement('button');
    away.type = 'button';
    away.className = 'brush-mine-drop';
    away.textContent = '✕';
    away.title = 'Удалить кисть';
    // Крестик — значок, и голосом он читается «икс». Поэтому имя целиком.
    away.setAttribute('aria-label', `Удалить кисть «${item.title}»`);
    away.addEventListener('click', () => remove(item));
    box.append(take, away);
    return box;
  }
  function wear(item) {
    const kind = Paint.recipe(item.recipe);
    useStamp(kind);
    tip = kind.tip;
    document.querySelectorAll('[data-tip]').forEach(button => {
      button.setAttribute('aria-pressed', String(button.dataset.tip === tip));
    });
    for (const name of WHOLE) field(name).value = kind[name];
    for (const name of PARTS) field(name).value = Math.round(kind[name] * 100);
    for (const name of [...WHOLE, ...PARTS]) field(name).dispatchEvent(new Event('input', {bubbles: true}));
    titleField.value = item.title;
  }
  function show() {
    list.textContent = '';
    for (const item of mine) list.append(card(item));
    emptyNote.hidden = mine.length > 0;
  }
  async function send(url, payload) {
    const answer = await fetch(url, {
      method: 'POST',
      headers: {'X-CSRFToken': csrf, 'Content-Type': 'application/json'},
      body: JSON.stringify(payload || {}),
      signal: AbortSignal.timeout(15000),
    });
    let body = null;
    try { body = await answer.json(); } catch { body = null; }
    if (!answer.ok || body === null) throw new Error(body?.error || 'Не получилось. Попробуй ещё раз.');
    return body;
  }
  const keepButton = document.querySelector('#keep');
  keepButton.addEventListener('click', async () => {
    if (!signed) { tell('Сначала войди — кисти живут в аккаунте.', true); return; }
    const title = titleField.value.trim();
    if (!title) { tell('Назови кисть — по имени её и выбирают.', true); return; }
    keepButton.disabled = true;
    try {
      const saved = await send(api, {title, recipe: recipe()});
      const known = mine.findIndex(item => item.id === saved.id);
      if (known >= 0) mine[known] = saved; else mine.push(saved);
      show();
      tell(saved.made ? `Кисть «${saved.title}» готова — она уже в списке на холсте.`
                      : `Кисть «${saved.title}» обновлена.`);
    } catch (error) {
      tell(error.message, true);
    } finally {
      keepButton.disabled = false;
    }
  });
  async function remove(item) {
    if (!confirm(`Удалить кисть «${item.title}»? Нарисованное ею останется как есть.`)) return;
    try {
      await send(`${api}${item.id}/delete/`);
      mine = mine.filter(other => other.id !== item.id);
      show();
      tell(`Кисть «${item.title}» удалена. Осталось мест: ${limit - mine.length}.`);
    } catch (error) {
      tell(error.message, true);
    }
  }

  let uploadVersion=0;
  const upload=document.querySelector('#stamp-file'),uploadNote=document.querySelector('#stamp-message');
  document.querySelector('#stamp-remove').addEventListener('click',()=>{
    uploadVersion++;stamp=null;upload.value='';uploadNote.textContent='';showNumbers();repaint();
  });
  upload.addEventListener('change',async()=>{
    const file=upload.files[0],version=++uploadVersion;
    if(!file)return;
    if(!['image/png','image/jpeg','image/webp'].includes(file.type)||file.size>5*1024*1024){uploadNote.textContent='Нужен PNG, JPG или WebP до 5 МБ.';return;}
    uploadNote.textContent='Готовим штамп…';
    let bitmap;
    try {
      bitmap=await createImageBitmap(file);
      if(bitmap.width*bitmap.height>24000000)throw new Error('large');
      if(version!==uploadVersion)return;
      const canvas=document.createElement('canvas');canvas.width=canvas.height=32;
      const ctx=canvas.getContext('2d'),scale=30/Math.max(bitmap.width,bitmap.height),w=bitmap.width*scale,h=bitmap.height*scale;
      ctx.drawImage(bitmap,(32-w)/2,(32-h)/2,w,h);
      const sample=document.createElement('canvas');sample.width=sample.height=32;
      const sx=sample.getContext('2d');sx.drawImage(bitmap,0,0,32,32);
      const pixels=sx.getImageData(0,0,32,32).data;
      let transparent=false;for(let i=3;i<pixels.length;i+=4)if(pixels[i]<240){transparent=true;break;}
      const mask=maskOf(canvas,!transparent);
      if(![...atob(mask)].some(v=>v.charCodeAt(0)>10))throw new Error('empty');
      useStamp({...STARTS.soft,stamp:mask,spacing:1,scatter:0,count:1,rotation:0});
      uploadNote.textContent=`Штамп готов: ${file.name}`;
      if(!titleField.value)titleField.value=file.name.replace(/\.[^.]+$/,'').slice(0,40);
      showNumbers();repaint();
    } catch {if(version===uploadVersion)uploadNote.textContent='Не удалось прочитать рисунок. Попробуй небольшой PNG с заметным силуэтом.';}
    finally {bitmap?.close();}
  });
  showNumbers();
  repaint();
  show();
})();
