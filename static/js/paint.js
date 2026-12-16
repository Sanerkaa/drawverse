// Рисование штрихов на canvas: одно и то же нужно и в мастерской, и в игре.
window.Paint = (() => {
  'use strict';
  // crypto.randomUUID() браузеры дают только по https, а сайт может открываться и по http.
  function uuid() {
    if (crypto.randomUUID) return crypto.randomUUID();
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 0x0f) | 0x40; bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = [...bytes].map(b => b.toString(16).padStart(2, '0')).join('');
    return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
  }
  // Координаты в долях стороны: холст одинаково выглядит на любом экране.
  // Округляем до четырёх знаков — на холсте в 1200 точек это одна восьмая
  // пикселя, глазу невидимо. Полная разрядность давала «0.19281249999999997»:
  // тридцать шесть байт на точку, и всё это уезжает соседям по нескольку раз в
  // секунду, пока линию ведут, и ложится в базу.
  const ROUND = 10000;
  const part = value => Math.round(Math.max(0, Math.min(1, value)) * ROUND) / ROUND;
  function spot(canvas, event) {
    const rect = canvas.getBoundingClientRect();
    return [
      part((event.clientX - rect.left) / rect.width),
      part((event.clientY - rect.top) / rect.height),
    ];
  }

  // Кисти. Имя едет со штрихом, поэтому рисунок выглядит одинаково у всех и
  // после перезагрузки. Порядок тот же, что и в списке на панели.
  const BRUSHES = [
    {id: 'brush', label: 'Кисть'},
    {id: 'marker', label: 'Маркер'},
    {id: 'pencil', label: 'Карандаш'},
    {id: 'calligraphy', label: 'Перо'},
    {id: 'spray', label: 'Распылитель'},
    {id: 'watercolor', label: 'Акварель'},
  ];
  const KNOWN = new Set(BRUSHES.map(item => item.id));
  // Своя кисть. Имя у неё одно на всех — «custom», а разница в числах, которые
  // едут в самом штрихе. Иначе сосед, у которого этой кисти нет, нарисовал бы
  // её след обычной линией: что за кисть, знает только её хозяин.
  const CUSTOM = 'custom';
  const TIPS = ['round', 'square', 'flat'];
  // Предел, низ и значение по умолчанию у каждого числа. Те же пределы
  // проверяет сервер — они сверены тестом, иначе мастерская позволяла бы
  // собрать кисть, которую потом не примут.
  const RECIPE = {
    size: [0.2, 2, 1],
    passes: [1, 4, 1],
    shake: [0, 1, 0],
    grain: [0, 1, 0],
    fade: [0.05, 1, 1],
    angle: [0, 180, 135],
  };
  function recipe(value) {
    const out = {tip: TIPS.includes(value?.tip) ? value.tip : 'round'};
    for (const name of Object.keys(RECIPE)) {
      const [low, high, fallback] = RECIPE[name];
      const number = Number(value?.[name]);
      out[name] = Number.isFinite(number) ? Math.min(high, Math.max(low, number)) : fallback;
    }
    out.passes = Math.round(out.passes);
    if (typeof value?.stamp === 'string' && /^[A-Za-z0-9+/]{1366}==$/.test(value.stamp)) {
      out.stamp=value.stamp;
      for(const [name,low,high,fallback] of [['spacing',.2,4,1],['scatter',0,2,0],['count',1,5,1],['rotation',0,180,0]]) {
        const n=Number(value[name]);out[name]=Number.isFinite(n)?Math.min(high,Math.max(low,n)):fallback;
      }
      out.count=Math.round(out.count);
    }
    return out;
  }

  const stampCache = new Map();
  function stampSheet(mask, color) {
    const key=mask+color;
    if(stampCache.has(key))return stampCache.get(key);
    const sheet=document.createElement('canvas');sheet.width=sheet.height=32;
    const ctx=sheet.getContext('2d'),image=ctx.createImageData(32,32),bytes=atob(mask);
    const rgb=[1,3,5].map(i=>parseInt(color.slice(i,i+2),16));
    for(let i=0;i<1024;i++){image.data.set(rgb,i*4);image.data[i*4+3]=bytes.charCodeAt(i);}
    ctx.putImageData(image,0,0);
    if(stampCache.size>=64)stampCache.delete(stampCache.keys().next().value);
    stampCache.set(key,sheet);return sheet;
  }
  function stamps(target,points,size,data,kind) {
    const sheet=stampSheet(kind.stamp,data.color),diameter=Math.max(2,size*kind.size*4);
    const step=Math.max(2,diameter*kind.spacing);
    // Seed independent of the growing path: existing stamps stay still during live drawing.
    const random=rng(Math.round(points[0][0]*997+points[0][1]*7919));
    let budget=1200,remaining=step;
    const put=(x,y)=>{
      for(let i=0;i<kind.count&&budget>0;i++,budget--){
        target.save();target.translate(x+(random()-.5)*diameter*kind.scatter,y+(random()-.5)*diameter*kind.scatter);
        target.rotate((kind.angle-135+(random()-.5)*2*kind.rotation)*Math.PI/180);
        target.globalAlpha*=kind.fade;target.drawImage(sheet,-diameter/2,-diameter/2,diameter,diameter);target.restore();
      }
    };
    put(...points[0]);
    for(let i=1;i<points.length&&budget>0;i++){
      const a=points[i-1],b=points[i],dx=b[0]-a[0],dy=b[1]-a[1],length=Math.hypot(dx,dy);
      if(!length)continue;
      let along=remaining;
      for(;along<=length&&budget>0;along+=step)put(a[0]+dx*along/length,a[1]+dy*along/length);
      remaining=along-length;
    }
  }

  // Зернистым кистям нужна случайность, но одна и та же: штрих перерисовывается
  // на каждом кадре, и настоящий Math.random заставил бы рисунок мерцать.
  // Поэтому зёрна считаются от самих точек штриха — те же точки, те же зёрна.
  function seedOf(points) {
    let hash = 2166136261;
    for (const [x, y] of points) {
      hash = Math.imul(hash ^ Math.round(x * 100000), 16777619);
      hash = Math.imul(hash ^ Math.round(y * 100000), 16777619);
    }
    return hash >>> 0 || 1;
  }
  function rng(seed) {
    let state = seed;
    return () => {
      state = state + 0x6D2B79F5 | 0;
      let t = Math.imul(state ^ state >>> 15, 1 | state);
      t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t;
      return ((t ^ t >>> 14) >>> 0) / 4294967296;
    };
  }
  // Проходим по линии ровными шажками: зерно должно ложиться по всей длине,
  // а не гуще там, где рука вела медленнее и точек оказалось больше.
  function walk(points, step, visit) {
    if (points.length === 1) { visit(points[0][0], points[0][1], 0); return; }
    for (let i = 1; i < points.length; i++) {
      const [x0, y0] = points[i - 1], [x1, y1] = points[i];
      const span = Math.hypot(x1 - x0, y1 - y0);
      const steps = Math.max(1, Math.ceil(span / step));
      for (let k = i === 1 ? 0 : 1; k <= steps; k++) {
        visit(x0 + (x1 - x0) * k / steps, y0 + (y1 - y0) * k / steps, Math.atan2(y1 - y0, x1 - x0));
      }
    }
  }
  // Плоский кончик: поперёк наклона — широкий след, вдоль — тонкий. Отсюда
  // вся каллиграфия, и этим же живёт своя кисть с плоским кончиком.
  function nib(target, points, thickness, tilt) {
    if (points.length === 1) {
      line(target, points, Math.max(1, thickness * 0.35));
      return;
    }
    for (let i = 1; i < points.length; i++) {
      const [x0, y0] = points[i - 1], [x1, y1] = points[i];
      const thin = Math.abs(Math.cos(Math.atan2(y1 - y0, x1 - x0) - tilt));
      line(target, [[x0, y0], [x1, y1]], Math.max(0.8, thickness * (0.15 + 0.85 * (1 - thin))));
    }
  }
  // Зерно: облако точек вокруг линии. Радиус считается от толщины, поэтому
  // крупная кисть пылит шире мелкой, а не одинаково.
  function scatter(target, points, thickness, spread, random) {
    const radius = thickness * 1.1 * spread;
    walk(points, Math.max(1, thickness * 0.35), (x, y) => {
      for (let n = 0; n < 6; n++) {
        const angle = random() * Math.PI * 2;
        const away = Math.sqrt(random()) * radius;
        target.beginPath();
        target.arc(x + Math.cos(angle) * away, y + Math.sin(angle) * away, Math.max(0.5, thickness * 0.09), 0, Math.PI * 2);
        target.fill();
      }
    });
  }
  function line(target, points, thickness) {
    target.lineWidth = thickness;
    target.beginPath();
    target.moveTo(points[0][0], points[0][1]);
    for (const p of points.slice(1)) target.lineTo(p[0], p[1]);
    target.stroke();
    if (points.length === 1) {
      target.beginPath();
      target.arc(points[0][0], points[0][1], thickness / 2, 0, Math.PI * 2);
      target.fill();
    }
  }

  const PAINTERS = {
    brush(target, points, size) {
      target.lineCap = 'round'; target.lineJoin = 'round';
      line(target, points, size);
    },
    // Маркер — плоский и прозрачный: пересечения видны, как у настоящего.
    marker(target, points, size, data) {
      target.lineCap = 'square'; target.lineJoin = 'round';
      target.globalAlpha *= 0.55;
      line(target, points, size * 1.25);
    },
    // Карандаш — тонкая линия, положенная несколько раз с дрожью: так появляется
    // зернистость, которой у ровной линии быть не может.
    pencil(target, points, size, data) {
      const random = rng(seedOf(data.points));
      target.lineCap = 'round'; target.lineJoin = 'round';
      const base = target.globalAlpha;
      for (let pass = 0; pass < 3; pass++) {
        target.globalAlpha = base * 0.34;
        const shaky = points.map(([x, y]) => [x + (random() - 0.5) * size * 0.5, y + (random() - 0.5) * size * 0.5]);
        line(target, shaky, Math.max(0.6, size * 0.45));
      }
      target.globalAlpha = base;
    },
    // Перо: ширина зависит от того, куда ведут руку. Поперёк наклона пера —
    // широкий след, вдоль — тонкий, отсюда и вся каллиграфия.
    calligraphy(target, points, size, data) {
      target.lineCap = 'butt'; target.lineJoin = 'round';
      nib(target, points, size, -Math.PI / 4);
    },
    // Распылитель: облако точек вокруг линии, плотнее к середине.
    spray(target, points, size, data) {
      const base = target.globalAlpha;
      target.globalAlpha = base * 0.5;
      scatter(target, points, size, 1, rng(seedOf(data.points)));
      target.globalAlpha = base;
    },
    // Своя кисть из мастерской: те же приёмы, что и у готовых, только числа
    // к ним подбирает человек. Порядок такой же — проход за проходом, каждый
    // со своей дрожью, — поэтому и выглядит она сородичем, а не чужаком.
    custom(target, points, size, data) {
      const kind = recipe(data.recipe);
      if(kind.stamp){stamps(target,points,size,data,kind);return;}
      const random = rng(seedOf(data.points));
      const base = target.globalAlpha;
      const thick = Math.max(0.5, size * kind.size);
      target.lineCap = kind.tip === 'square' ? 'square' : kind.tip === 'flat' ? 'butt' : 'round';
      target.lineJoin = 'round';
      for (let pass = 0; pass < kind.passes; pass++) {
        target.globalAlpha = base * kind.fade;
        const away = thick * kind.shake;
        const drift = away === 0 ? points
          : points.map(([x, y]) => [x + (random() - 0.5) * away, y + (random() - 0.5) * away]);
        // Зерно старше кончика: у россыпи точек формы нет, и плоской она не бывает.
        if (kind.grain > 0) scatter(target, drift, thick, kind.grain, random);
        else if (kind.tip === 'flat') nib(target, drift, thick, kind.angle * Math.PI / 180);
        else line(target, drift, thick);
      }
      target.globalAlpha = base;
    },
    // Акварель: несколько широких полупрозрачных проходов, слегка разъехавшихся.
    watercolor(target, points, size, data) {
      const random = rng(seedOf(data.points));
      target.lineCap = 'round'; target.lineJoin = 'round';
      const base = target.globalAlpha;
      for (let pass = 0; pass < 3; pass++) {
        target.globalAlpha = base * 0.22;
        const drift = size * 0.28;
        const wet = points.map(([x, y]) => [x + (random() - 0.5) * drift, y + (random() - 0.5) * drift]);
        line(target, wet, size * (1.1 + pass * 0.35));
      }
      target.globalAlpha = base;
    },
  };

  function rgbOf(color) {
    const value = parseInt(color.slice(1), 16);
    return [value >> 16 & 255, value >> 8 & 255, value & 255];
  }
  // Заливка. Работает по пикселям своего слоя — как в привычном редакторе:
  // на пустом слое заливается всё, внутри замкнутого контура — только он.
  function flood(target, data, width, height) {
    const TOLERANCE = 40;
    const sx = Math.max(0, Math.min(width - 1, Math.round(data.points[0][0] * width)));
    const sy = Math.max(0, Math.min(height - 1, Math.round(data.points[0][1] * height)));
    const image = target.getImageData(0, 0, width, height);
    const px = image.data;
    const start = (sy * width + sx) * 4;
    const was = [px[start], px[start + 1], px[start + 2], px[start + 3]];
    const [r, g, b] = rgbOf(data.color);
    const a = Math.round(255 * (typeof data.alpha === 'number' ? data.alpha : 1));
    // Заливать тем же цветом нечего, а разливаться она при этом будет долго.
    if (Math.abs(was[0] - r) + Math.abs(was[1] - g) + Math.abs(was[2] - b) + Math.abs(was[3] - a) <= 4) return;
    const fits = at => (
      Math.abs(px[at] - was[0]) <= TOLERANCE && Math.abs(px[at + 1] - was[1]) <= TOLERANCE
      && Math.abs(px[at + 2] - was[2]) <= TOLERANCE && Math.abs(px[at + 3] - was[3]) <= TOLERANCE
    );
    // Разливаем строками: так на каждый пиксель приходится одна проверка,
    // а в очередь попадают только начала новых строк.
    const queue = [[sx, sy]];
    const done = new Uint8Array(width * height);
    while (queue.length) {
      const [seedX, y] = queue.pop();
      if (done[y * width + seedX] || !fits((y * width + seedX) * 4)) continue;
      let left = seedX, right = seedX;
      while (left > 0 && !done[y * width + left - 1] && fits((y * width + left - 1) * 4)) left--;
      while (right < width - 1 && !done[y * width + right + 1] && fits((y * width + right + 1) * 4)) right++;
      for (let x = left; x <= right; x++) {
        const at = (y * width + x) * 4;
        px[at] = r; px[at + 1] = g; px[at + 2] = b; px[at + 3] = a;
        done[y * width + x] = 1;
      }
      for (const next of [y - 1, y + 1]) {
        if (next < 0 || next >= height) continue;
        let run = false;
        for (let x = left; x <= right; x++) {
          const inside = !done[next * width + x] && fits((next * width + x) * 4);
          if (inside && !run) queue.push([x, next]);
          run = inside;
        }
      }
    }
    target.putImageData(image, 0, 0);
  }

  function stroke(target, data, width, height) {
    const points = data.points;
    if (!points?.length) return;
    if (data.fill && !data.erase) { flood(target, data, width, height); return; }
    // Ластик вырезает нарисованное, а не замазывает белым: под ним может лежать чужой рисунок.
    target.globalCompositeOperation = data.erase ? 'destination-out' : 'source-over';
    target.globalAlpha = typeof data.alpha === 'number' ? data.alpha : 1;
    target.strokeStyle = data.color; target.fillStyle = data.color;
    const flat = points.map(p => [p[0] * width, p[1] * height]);
    // Ластик стирает начисто, каким бы кончиком ни рисовали до него.
    const own = data.brush === CUSTOM && data.recipe;
    const kind = data.erase ? 'brush' : own ? CUSTOM : KNOWN.has(data.brush) ? data.brush : 'brush';
    PAINTERS[kind](target, flat, data.width, data);
    target.globalCompositeOperation = 'source-over';
    target.globalAlpha = 1;
    target.lineCap = 'round'; target.lineJoin = 'round';
  }
  // Плоский рисунок без слоёв собирается на отдельном листе, иначе ластик
  // выгрызал бы дырки в самой бумаге вместо того, что на ней нарисовано.
  function flatten(list, width, height) {
    const sheet = document.createElement('canvas');
    sheet.width = width; sheet.height = height;
    const layer = sheet.getContext('2d', {willReadFrequently: true});
    for (const data of list) stroke(layer, data, width, height);
    return sheet;
  }
  // Рисунок на своей бумаге: белый холст под штрихами.
  function picture(ctx, list, width, height) {
    ctx.fillStyle = '#ffffff'; ctx.fillRect(0, 0, width, height);
    ctx.drawImage(flatten(list, width, height), 0, 0);
  }
  // Рисунок в чужой рамке: фон не трогаем, пусть просвечивает то, на чём лежит.
  function sketch(ctx, list, width, height) {
    ctx.clearRect(0, 0, width, height);
    ctx.drawImage(flatten(list, width, height), 0, 0);
  }
  const SHAPES = ['line','rect','ellipse','triangle','diamond','arrow','star'];
  function shape(tool, a, b) {
    const [x,y]=a,[u,v]=b,mx=(x+u)/2,my=(y+v)/2,rx=Math.abs(u-x)/2,ry=Math.abs(v-y)/2;
    if(tool==='line')return [a,b];
    if(tool==='rect')return [a,[u,y],b,[x,v],a];
    if(tool==='triangle')return [[mx,y],[u,v],[x,v],[mx,y]];
    if(tool==='diamond')return [[mx,y],[u,my],[mx,v],[x,my],[mx,y]];
    if(tool==='arrow') {
      const dx=u-x,dy=v-y;
      const clamp=p=>p.map(n=>Math.max(0,Math.min(1,n)));
      return [a,b,clamp([u-dx*.25-dy*.15,v-dy*.25+dx*.15]),b,clamp([u-dx*.25+dy*.15,v-dy*.25-dx*.15])];
    }
    const count=tool==='star'?10:40;
    return Array.from({length:count+1},(_,i)=>{
      const angle=i/count*Math.PI*2-Math.PI/2,r=tool==='star'&&i%2?.45:1;
      return [mx+rx*Math.cos(angle)*r,my+ry*Math.sin(angle)*r];
    });
  }
  return {uuid, spot, stroke, picture, sketch, BRUSHES, SHAPES, shape, CUSTOM, TIPS, RECIPE, recipe};
})();

// Show the eraser footprint without intercepting drawing events.
(() => {
  const canvas = document.querySelector('#canvas');
  const width = document.querySelector('#width');
  const wrap = canvas?.closest('.canvas-wrap');
  if (!canvas || !width || !wrap) return;
  const ring = document.createElement('span');
  ring.className = 'eraser-footprint';
  ring.hidden = true;
  document.body.append(ring);
  let pointer = null;
  function update() {
    const erasing = wrap.classList.contains('canvas-erase');
    ring.hidden = !pointer || !erasing;
    canvas.style.cursor = erasing ? 'none' : '';
    if (ring.hidden) return;
    const bounds = canvas.getBoundingClientRect();
    ring.style.width = `${Number(width.value) * bounds.width / canvas.width}px`;
    ring.style.height = `${Number(width.value) * bounds.height / canvas.height}px`;
    ring.style.left = `${pointer.clientX}px`;
    ring.style.top = `${pointer.clientY}px`;
  }
  canvas.addEventListener('pointermove', event => { pointer = event; update(); });
  canvas.addEventListener('pointerenter', event => { pointer = event; update(); });
  const hide = () => { pointer = null; update(); };
  canvas.addEventListener('pointerleave', hide);
  canvas.addEventListener('pointercancel', hide);
  window.addEventListener('blur', hide);
  window.addEventListener('scroll', hide, true);
  window.addEventListener('resize', hide);
  width.addEventListener('input', update);
  new MutationObserver(update).observe(wrap, {attributes: true, attributeFilter: ['class']});
})();