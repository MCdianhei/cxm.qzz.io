// Service worker: instant cached app shell with short-timeout network freshness,
// immutable versioned assets (cache-first), and stale-while-revalidate for the rest.
const CACHE = 'cxm-shell-6652d719c88c';
const NAV_TIMEOUT = 2200;
const CORE = [
  '/index.html',
  '/assets/style.css?v=df30379112',
  '/assets/config.js?v=898196f443',
  '/assets/i18n.js?v=210facc14f',
  '/assets/logo.svg',
  '/assets/favicon.svg',
  '/manifest.webmanifest'
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE)
      .then((cache) => cache.addAll(CORE))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

async function cacheShell(response) {
  try {
    if (!response || !response.ok) return;
    const ct = response.headers.get('content-type') || '';
    if (ct.indexOf('text/html') < 0) return;
    const cache = await caches.open(CACHE);
    await cache.put('/index.html', response.clone());
  } catch (_) {}
}

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;
  let url;
  try { url = new URL(req.url); } catch (_) { return; }
  if (url.origin !== self.location.origin) return;
  if (url.pathname === '/monitor' || url.pathname.startsWith('/monitor/')) return;
  if (url.pathname === '/sw.js') return;

  if (req.mode === 'navigate') {
    event.respondWith((async () => {
      const cache = await caches.open(CACHE);
      const cached = await cache.match('/index.html');
      if (!cached) {
        try {
          const fresh = await fetch(req);
          await cacheShell(fresh);
          return fresh;
        } catch (_) {
          return new Response('<!doctype html><meta charset="utf-8"><title>离线</title><p>当前无法连接网络，请稍后重试。</p>', {
            status: 503, headers: { 'Content-Type': 'text/html; charset=utf-8' }
          });
        }
      }
      const networkPromise = fetch(req).then(async (resp) => {
        if (resp && resp.ok) await cacheShell(resp);
        return resp;
      });
      const raced = networkPromise.catch(() => null);
      const timeoutPromise = new Promise((resolve) => setTimeout(() => resolve(null), NAV_TIMEOUT));
      const winner = await Promise.race([raced, timeoutPromise]);
      if (winner && winner.ok) return winner;
      // 网络超时/失败：立即返回缓存外壳，后台继续更新缓存供下次使用
      networkPromise.catch(() => {});
      return cached;
    })());
    return;
  }

  // 带 ?v= 版本号的资源内容不可变：直接命中缓存，未命中再走网络
  if (url.searchParams.has('v')) {
    event.respondWith(
      caches.match(req).then((cached) => {
        if (cached) return cached;
        return fetch(req).then((resp) => {
          if (resp && resp.ok) {
            const copy = resp.clone();
            caches.open(CACHE).then((cache) => cache.put(req, copy)).catch(() => {});
          }
          return resp;
        });
      })
    );
    return;
  }

  // 其他同源静态资源：stale-while-revalidate
  event.respondWith(
    caches.match(req).then((cached) => {
      const network = fetch(req).then((resp) => {
        if (resp && resp.ok) {
          const copy = resp.clone();
          caches.open(CACHE).then((cache) => cache.put(req, copy)).catch(() => {});
        }
        return resp;
      }).catch(() => cached);
      return cached || network;
    })
  );
});
