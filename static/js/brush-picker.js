// Visual choices use the same renderer and recipes as the drawing canvas.
window.BrushPicker = (() => {
  function attach(select, recipes = {}, expanded = false) {
    if (!select) return;
    const panel = document.createElement('details');
    panel.className = 'brush-picker';
    panel.open = expanded;
    const summary = document.createElement('summary');
    const heading = document.createElement('span');
    summary.append(heading);
    const grid = document.createElement('div');
    grid.className = 'brush-choices';
    grid.setAttribute('role', 'group');
    grid.setAttribute('aria-label', select.getAttribute('aria-label') || 'Выбор кисти');
    panel.append(summary, grid);
    const cards = [];
    for (const option of select.options) {
      if (!option.value) continue;
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'brush-choice';
      button.title = option.textContent;
      const shot = document.createElement('canvas');
      shot.width = 300; shot.height = 88;
      shot.setAttribute('aria-hidden', 'true');
      const label = document.createElement('span');
      label.textContent = option.textContent;
      button.append(shot, label);
      button.addEventListener('click', () => {
        select.value = option.value;
        select.dispatchEvent(new Event('change', {bubbles: true}));
      });
      grid.append(button);
      cards.push({button, shot, option});
    }
    function update() {
      heading.textContent = select.selectedOptions[0]?.textContent || 'Выбрать кисть';
      for (const {button, option} of cards) button.setAttribute('aria-pressed', String(select.value === option.value));
    }
    function paint() {
      const color = document.querySelector('#color')?.value || '#5350b9';
      const width = Number(document.querySelector('#width')?.value || 10);
      const alpha = Number(document.querySelector('#alpha')?.value || 100) / 100;
      for (const {shot, option} of cards) {
        const ctx = shot.getContext('2d');
        ctx.clearRect(0, 0, shot.width, shot.height);
        const points = Array.from({length:49}, (_,i) => [0.08+i/48*0.84, 0.5+Math.sin(i/48*Math.PI*2)*0.19]);
        const own = recipes[option.value];
        Paint.stroke(ctx, {color, width, alpha, points, brush:own ? Paint.CUSTOM : option.value, ...(own ? {recipe:own} : {})}, shot.width, shot.height);
      }
    }
    let frame = 0;
    const refresh = () => { cancelAnimationFrame(frame); frame=requestAnimationFrame(paint); };
    for (const input of document.querySelectorAll('#color,#width,#alpha')) input.addEventListener('input', refresh);
    document.querySelectorAll('[data-color]').forEach(button => button.addEventListener('click', refresh));
    select.addEventListener('change', update);
    select.after(panel);
    select.hidden = true;
    const originalLabel = document.querySelector(`label[for="${select.id}"]`);
    if (originalLabel) {
      summary.id = `${select.id}-choice`;
      originalLabel.removeAttribute('for');
      originalLabel.addEventListener('click', () => { panel.open=true; summary.focus(); });
    }
    update(); paint();
  }
  const recipes = {};
  try {
    for (const item of JSON.parse(document.querySelector('#my-brushes')?.textContent || '[]')) recipes[`custom:${item.id}`] = item.recipe;
  } catch { /* Keep the built-in brushes available. */ }
  attach(document.querySelector('#brush'), recipes);
  return {attach};
})();
