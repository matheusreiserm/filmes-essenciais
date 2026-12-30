// Service worker mínimo do PWA Filmes Essenciais.
// Não intercepta Firebase Auth (/__/auth/*), APIs externas, dados.bin nem vídeos em domínio público,
// preservando o login no Safari do iPhone e evitando estourar a cota de armazenamento com .bin.
const CACHE = "filmes-essenciais-shell-v2";
const SHELL = [
  "/",
  "/index.html",
  "/manifest.webmanifest",
  "/apple-touch-icon.png",
  "/icon-192.png",
  "/icon-512.png",
  "/icon-maskable-512.png",
  "/favicon-32.png"
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE)
      .then((cache) => cache.addAll(SHELL))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((chaves) => Promise.all(chaves.filter((c) => c !== CACHE).map((c) => caches.delete(c))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/__/")) return;
  if (url.pathname.endsWith(".bin")) return;

  // Páginas HTML: sempre tenta a rede primeiro para receber atualizações imediatamente
  if (req.mode === "navigate" || url.pathname === "/" || url.pathname === "/index.html") {
    event.respondWith(
      fetch(req)
        .then((res) => {
          if (res && res.ok) {
            const copia = res.clone();
            caches.open(CACHE).then((cache) => cache.put("/index.html", copia));
          }
          return res;
        })
        .catch(() => caches.match("/index.html"))
    );
    return;
  }

  // Ícones e manifesto: cache-first com atualização em segundo plano
  if (SHELL.includes(url.pathname)) {
    event.respondWith(
      caches.match(req).then((guardado) => {
        const rede = fetch(req)
          .then((res) => {
            if (res && res.ok) {
              const copia = res.clone();
              caches.open(CACHE).then((cache) => cache.put(req, copia));
            }
            return res;
          })
          .catch(() => guardado);
        return guardado || rede;
      })
    );
  }
});
