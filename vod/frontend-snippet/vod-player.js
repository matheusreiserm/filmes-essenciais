/**
 * Player do servidor próprio de vídeo (pipeline em vod/) para qualquer página do site no Firebase.
 * O catálogo (catalogo_modelo.html) tem a mesma lógica embutida; este módulo serve a outras páginas.
 *
 *   import { abrirVideo } from "./vod-player.js";
 *   const player = await abrirVideo({ video: document.querySelector("video"), db, auth, slug: "le-samourai-1967" });
 *   player.audios();          // [{ id, nome, idioma }]
 *   player.escolherAudio(1);
 *   player.destruir();        // hls.js, legendas, progresso e download param aqui
 *
 * Lê videos/<slug> no Firestore, troca o ID token do Firebase por um token de mídia na borda
 * (/auth/session), toca o master.m3u8 com hls.js (ou com o HLS nativo do Safari) e põe as legendas .vtt
 * como <track>. O progresso vai para o localStorage (progress:local:<slug>) a cada 5 s, e o vídeo
 * continua de onde parou quando o ponto salvo fica entre 10 s e 95% do filme.
 */
import Hls from "https://cdn.jsdelivr.net/npm/hls.js@1.7.5/dist/hls.mjs";
import { doc, getDoc } from "https://www.gstatic.com/firebasejs/13.5.1/firebase-firestore.js";

export const COLECAO = "videos";
const SALVAR_A_CADA_MS = 5000;

/** O documento do vídeo no Firestore, ou null se ele não existe. */
export async function carregarVideo(db, slug, colecao = COLECAO) {
  const snap = await getDoc(doc(db, colecao, slug));
  return snap.exists() ? { slug, ...snap.data() } : null;
}

const chaveProgresso = (slug) => `progress:local:${slug}`;

function lerProgresso(slug) {
  try {
    const p = JSON.parse(localStorage.getItem(chaveProgresso(slug)) || "null");
    return p && Number.isFinite(p.currentTime) && Number.isFinite(p.duration) ? p : null;
  } catch {
    return null;
  }
}

function gravarProgresso(slug, video) {
  if (!(video.currentTime > 0) || !Number.isFinite(video.duration)) return;
  try {
    localStorage.setItem(chaveProgresso(slug), JSON.stringify({ currentTime: video.currentTime, duration: video.duration, savedAt: Date.now() }));
  } catch { /* sem armazenamento */ }
}

const retomavel = (p) => p && p.currentTime > 10 && p.duration > 0 && p.currentTime < 0.95 * p.duration;

/** Pede à borda um token de mídia para o slug, com o ID token do usuário logado. */
async function tokenDeMidia(auth, hlsUrl, slug) {
  const usuario = auth?.currentUser;
  if (!usuario) throw new Error("Entre com a conta Google para assistir.");
  const idToken = await usuario.getIdToken();
  let r;
  try {
    r = await fetch(`${new URL(hlsUrl).origin}/auth/session?scope=${encodeURIComponent(slug)}`, {
      headers: { Authorization: `Bearer ${idToken}` },
    });
  } catch {
    throw new Error("O servidor de vídeo não respondeu.");
  }
  if (!r.ok) throw new Error(`O servidor de vídeo recusou o acesso (HTTP ${r.status}).`);
  return r.json();
}

/** /<slug>/... na borda vira /s/<token>/<slug>/...: os endereços relativos da playlist herdam o token. */
const comToken = (url, token) => {
  const u = new URL(url);
  return `${u.origin}/s/${token}${u.pathname}`;
};

/**
 * Toca o vídeo descrito pelo documento do Firestore no elemento <video>.
 * aoTerminar é chamado quando o filme chega ao fim (por exemplo, para marcá-lo como visto).
 */
export async function tocarVideo(video, dados, { auth, aoTerminar, aoErro } = {}) {
  let sessao = await tokenDeMidia(auth, dados.hlsUrl, dados.slug);
  let hls = null;
  let renovando = null;
  let renovacoes = 0;
  let ultimaRenovacao = 0;
  let recuperacoes = 0;
  let desistiu = false;
  const salvo = lerProgresso(dados.slug);
  const inicio = retomavel(salvo) ? salvo.currentTime : 0;
  const desistir = (erro) => {
    desistiu = true;
    aoErro?.(erro);
  };

  // Legendas e vídeo vêm de outra origem (a borda): o <video> pede tudo em modo CORS. Quem liga a legenda é
  // o atributo default (impor o modo "showing" ao anexar faz o Chrome ligar outra junto); ao renovar o token,
  // as faixas voltam com o endereço novo e a que estava na tela continua.
  video.crossOrigin = "anonymous";
  const legendas = () => {
    const antes = Array.from(video.querySelectorAll("track[data-vod]"));
    const naTela = antes.length ? antes.findIndex((t) => t.track.mode === "showing")
      : (dados.subtitles || []).findIndex((s) => s.default);
    for (const t of antes) t.remove();
    (dados.subtitles || []).forEach((s, i) => {
      const t = document.createElement("track");
      t.kind = "subtitles";
      t.label = s.label;
      t.srclang = s.lang;
      t.src = comToken(s.url, sessao.token);
      t.dataset.vod = "1";
      if (i === naTela) t.default = true;
      video.append(t);
    });
  };

  const montar = (desde) => {
    const fonte = comToken(dados.hlsUrl, sessao.token);
    legendas();
    if (Hls.isSupported()) {
      hls = new Hls({ startPosition: desde > 0 ? desde : -1, maxBufferLength: 60 });
      hls.on(Hls.Events.ERROR, (_evento, d) => {
        const codigo = d.response?.code;
        if (codigo === 401 || codigo === 403) {
          renovar();
        } else if (!d.fatal || desistiu) {
          // o hls.js já tenta de novo sozinho
        } else if (d.type === Hls.ErrorTypes.MEDIA_ERROR && recuperacoes < 2) {
          recuperacoes++;
          hls.recoverMediaError();
        } else if (d.type === Hls.ErrorTypes.NETWORK_ERROR && !String(d.details).startsWith("manifest") && recuperacoes < 3) {
          recuperacoes++;
          hls.startLoad();
        } else {
          desistir(d);
        }
      });
      hls.loadSource(fonte);
      hls.attachMedia(video);
    } else if (video.canPlayType("application/vnd.apple.mpegurl")) {
      video.src = fonte;
      if (desde > 0) video.addEventListener("loadedmetadata", () => { video.currentTime = desde; }, { once: true });
    } else {
      throw new Error("Este navegador não toca HLS.");
    }
    video.play().catch(() => { /* o navegador pode pedir um clique no próprio vídeo */ });
  };

  // Token vencido no meio do filme: pede outro e continua do mesmo ponto. Mais de três seguidos, sem cinco
  // minutos de filme entre eles, é recusa de verdade.
  const renovar = () => {
    if (renovando || desistiu) return;
    if (Date.now() - ultimaRenovacao > 300000) renovacoes = 0;
    if (++renovacoes > 3) {
      desistir(new Error("O servidor de vídeo recusou o acesso."));
      return;
    }
    ultimaRenovacao = Date.now();
    renovando = (async () => {
      const ponto = video.currentTime > 0 ? video.currentTime : inicio;
      try {
        sessao = await tokenDeMidia(auth, dados.hlsUrl, dados.slug);
        hls?.destroy();
        hls = null;
        montar(ponto);
      } catch (e) {
        desistir(e);
      } finally {
        renovando = null;
      }
    })();
  };
  // No HLS nativo (Safari) não vem o código HTTP: erro de rede ou de fonte pode ser o token vencido
  const aoErroNativo = () => {
    if (hls || !video.getAttribute("src")) return;
    const codigo = video.error?.code;
    if (codigo === MediaError.MEDIA_ERR_NETWORK || codigo === MediaError.MEDIA_ERR_SRC_NOT_SUPPORTED) renovar();
    else desistir(video.error);
  };
  const aoTocar = () => { recuperacoes = 0; };
  video.addEventListener("error", aoErroNativo);
  video.addEventListener("playing", aoTocar);

  const salvar = () => gravarProgresso(dados.slug, video);
  const timer = setInterval(salvar, SALVAR_A_CADA_MS);
  const aoPausar = () => salvar();
  const aoFim = () => {
    try { localStorage.removeItem(chaveProgresso(dados.slug)); } catch { /* sem armazenamento */ }
    aoTerminar?.(dados);
  };
  video.addEventListener("pause", aoPausar);
  video.addEventListener("ended", aoFim);
  montar(inicio);

  return {
    audios() {
      if (hls) return hls.audioTracks.map((a, i) => ({ id: i, nome: a.name, idioma: a.lang }));
      return Array.from(video.audioTracks || [], (a, i) => ({ id: i, nome: a.label, idioma: a.language }));
    },
    escolherAudio(id) {
      if (hls) hls.audioTrack = id;
      else Array.from(video.audioTracks || []).forEach((a, i) => { a.enabled = i === id; });
    },
    destruir() {
      salvar();
      desistiu = true;
      clearInterval(timer);
      video.removeEventListener("pause", aoPausar);
      video.removeEventListener("ended", aoFim);
      video.removeEventListener("error", aoErroNativo);
      video.removeEventListener("playing", aoTocar);
      hls?.destroy();
      hls = null;
      for (const t of video.querySelectorAll("track[data-vod]")) t.remove();
      video.removeAttribute("src");
      video.load();
    },
  };
}

/** Atalho: lê o documento e toca. Devolve null quando o vídeo não está no servidor próprio. */
export async function abrirVideo({ video, db, auth, slug, colecao = COLECAO, aoTerminar, aoErro }) {
  const dados = await carregarVideo(db, slug, colecao);
  return dados?.hlsUrl ? tocarVideo(video, dados, { auth, aoTerminar, aoErro }) : null;
}
