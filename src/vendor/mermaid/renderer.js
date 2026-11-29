(() => {
  'use strict';
  const MAX_DIMENSION = 4096;
  const MAX_PIXELS = 4000000;
  const results = new Map();

  const blocked = () => Promise.reject(new Error('network disabled'));
  try { window.fetch = blocked; } catch (_) {}
  try { window.open = () => null; } catch (_) {}
  try { window.WebSocket = function(){ throw new Error('network disabled'); }; } catch (_) {}
  try { window.EventSource = function(){ throw new Error('network disabled'); }; } catch (_) {}
  try {
    const NativeXHR = window.XMLHttpRequest;
    window.XMLHttpRequest = function() {
      const xhr = new NativeXHR();
      const open = xhr.open.bind(xhr);
      xhr.open = function(method, url) {
        const value = String(url || '');
        if (/^(?:https?:|wss?:|ftp:|file:)/i.test(value)) throw new Error('network disabled');
        return open.apply(xhr, arguments);
      };
      return xhr;
    };
  } catch (_) {}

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

  async function rasterize(source, theme) {
    mermaid.initialize({
      startOnLoad: false,
      securityLevel: 'strict',
      theme: theme === 'light' ? 'default' : 'dark',
      flowchart: { htmlLabels: false },
      maxTextSize: 50000
    });
    const id = 'snaparc_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2);
    const rendered = await mermaid.render(id, source);
    const svg = cleanSvg(rendered.svg);
    const blob = new Blob([svg], {type: 'image/svg+xml'});
    const url = URL.createObjectURL(blob);
    try {
      const image = new Image();
      const loaded = new Promise((resolve, reject) => {
        image.onload = resolve;
        image.onerror = () => reject(new Error('SVG rasterization failed'));
      });
      image.src = url;
      await loaded;
      const width = Math.max(1, Math.ceil(image.naturalWidth || 1));
      const height = Math.max(1, Math.ceil(image.naturalHeight || 1));
      if (width > MAX_DIMENSION || height > MAX_DIMENSION || width * height > MAX_PIXELS) {
        throw new Error('diagram raster bounds exceeded');
      }
      const canvas = document.createElement('canvas');
      canvas.width = width;
      canvas.height = height;
      const ctx = canvas.getContext('2d', {alpha: false});
      ctx.fillStyle = theme === 'light' ? '#ffffff' : '#1f222b';
      ctx.fillRect(0, 0, width, height);
      ctx.drawImage(image, 0, 0, width, height);
      return {ok: true, width, height, png: canvas.toDataURL('image/png').split(',', 2)[1]};
    } finally {
      URL.revokeObjectURL(url);
    }
  }

  window.snaparcMermaidStart = function(requestId, source, theme) {
    results.delete(requestId);
    Promise.resolve()
      .then(() => rasterize(String(source || ''), theme === 'light' ? 'light' : 'dark'))
      .then((value) => results.set(requestId, value))
      .catch((error) => results.set(requestId, {
        ok: false,
        error: String(error && (error.message || error.stack || error))
      }));
    return true;
  };

  window.snaparcMermaidTake = function(requestId) {
    if (!results.has(requestId)) return null;
    const value = results.get(requestId);
    results.delete(requestId);
    return value;
  };
})();