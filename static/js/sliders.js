// Пройденная часть ползунка. Стандартного способа покрасить её нет: у webkit
// дорожка одна на всю ширину, и закрашенный кусок приходится рисовать
// градиентом. Его ширину знает только значение ползунка — отсюда и скрипт.
(() => {
  'use strict';
  function fill(slider) {
    const span = Number(slider.max || 100) - Number(slider.min || 0) || 1;
    const part = (Number(slider.value) - Number(slider.min || 0)) / span;
    slider.style.setProperty('--fill', `${(part * 100).toFixed(1)}%`);
  }
  for (const slider of document.querySelectorAll('input[type=range]')) {
    fill(slider);
    slider.addEventListener('input', () => fill(slider));
  }
})();
