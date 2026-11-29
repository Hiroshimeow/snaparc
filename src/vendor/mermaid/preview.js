(() => {
  'use strict';
  const blocked = () => Promise.reject(new Error('network disabled'));
  try { window.fetch = blocked; } catch (_) {}
  try { window.open = () => null; } catch (_) {}
  try { window.WebSocket = function(){ throw new Error('network disabled'); }; } catch (_) {}
  try { window.EventSource = function(){ throw new Error('network disabled'); }; } catch (_) {}

  function cleanSvg(svgText) {
    const doc = new DOMParser().parseFromString(svgText, 'image/svg+xml');
    for (const bad of Array.from(doc.querySelectorAll('script,foreignObject,iframe,object,embed,image'))) bad.remove();
    for (const anchor of Array.from(doc.querySelectorAll('a'))) {
      const parent = anchor.parentNode;
      while (anchor.firstChild) parent.insertBefore(anchor.firstChild, anchor);
      anchor.remove();
    }
    for (const el of Array.from(doc.querySelectorAll('*'))) {
      for (const attr of Array.from(el.attributes)) {
        const name = attr.name.toLowerCase();
        const value = attr.value || '';
        if (name.startsWith('on') || name === 'href' || name.endsWith(':href') ||
            (/url\s*\(/i.test(value) && !/url\(\s*#/i.test(value))) {
          el.removeAttribute(attr.name);
        }
      }
    }
    return new XMLSerializer().serializeToString(doc.documentElement);
  }

  async function rasterize(source) {
    mermaid.initialize({
      startOnLoad: false,
      securityLevel: 'strict',
      theme: 'dark',
      flowchart: { htmlLabels: false },
      maxTextSize: 50000
    });
    const rendered = await mermaid.render('snaparc_preview_' + Date.now().toString(36), source);
    const svg = cleanSvg(rendered.svg);
    const blob = new Blob([svg], {type: 'image/svg+xml'});
    const url = URL.createObjectURL(blob);
    try {
      const image = new Image();
      await new Promise((resolve, reject) => {
        image.onload = resolve;
        image.onerror = () => reject(new Error('SVG rasterization failed'));
        image.src = url;
      });
      const canvas = document.createElement('canvas');
      canvas.width = Math.max(1, Math.ceil(image.naturalWidth || 1));
      canvas.height = Math.max(1, Math.ceil(image.naturalHeight || 1));
      const ctx = canvas.getContext('2d', {alpha: false});
      ctx.fillStyle = '#1f222b';
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(image, 0, 0);
      return canvas.toDataURL('image/png');
    } finally {
      URL.revokeObjectURL(url);
    }
  }

  window.addEventListener('DOMContentLoaded', async () => {
    const source = document.querySelector('pre.mermaid-source');
    if (!source) return;
    try {
      const data = await rasterize(source.textContent || '');
      const image = document.createElement('img');
      image.alt = 'Mermaid diagram preview';
      image.src = data;
      image.className = 'mermaid-preview-image';
      source.replaceWith(image);
    } catch (error) {
      const status = document.createElement('div');
      status.className = 'mermaid-error';
      status.textContent = 'Mermaid preview failed: ' + String(error && (error.message || error));
      source.before(status);
    }
  });
})();