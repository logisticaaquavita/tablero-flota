/* Guarda la página para que abra sin internet. Los datos los guarda indicadores.html, siempre encriptados. */
const CACHE = 'indicadores-1';
const PAGINA = './indicadores.html';
self.addEventListener('install', e => e.waitUntil(
  caches.open(CACHE)
    .then(c => c.addAll([PAGINA, './indicadores.webmanifest', './indicadores-180.png', './indicadores-512.png'].map(u => new Request(u, {cache: 'reload'}))))
    .then(() => self.skipWaiting())));
self.addEventListener('activate', e => e.waitUntil(
  caches.keys().then(ks => Promise.all(ks.filter(k => k.startsWith('indicadores-') && k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim())));
self.addEventListener('fetch', e => {
  if (e.request.method !== 'GET' || new URL(e.request.url).origin !== location.origin) return;
  if (e.request.mode === 'navigate') e.respondWith(pagina());
  else if (!e.request.url.includes('.enc')) e.respondWith(caches.match(e.request).then(r => r || fetch(e.request)));
});
async function pagina() {
  const c = await caches.open(CACHE), guardada = await c.match(PAGINA);
  const red = fetch(PAGINA, {cache: 'no-cache'}).then(async r => { if (!r.ok) throw 0; await c.put(PAGINA, r.clone()); return r; });
  if (!guardada) return red;
  red.catch(() => {});
  // Con señal mala no se espera: a los 2,5 segundos abre la guardada.
  return Promise.race([red, new Promise(ok => setTimeout(ok, 2500, guardada.clone()))]).catch(() => guardada);
}
