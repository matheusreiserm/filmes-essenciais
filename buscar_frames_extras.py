#!/usr/bin/env python3
"""
Completa os frames dos filmes que ficaram com menos de 3 imagens do TMDB, buscando em outras fontes:

1. TMDB de novo, agora sem filtro de idioma: o acervo de imagens do site cresce com o tempo;
2. Wikidata: a imagem do verbete (P18) e a categoria do filme no Wikimedia Commons (P373);
3. MUBI: o still principal do filme, quando o Wikidata traz o número dele na MUBI (P7299);
4. busca de imagens do Tavily (opcional; 1 crédito por filme, chave em TAVILY_API_KEY ou ~/.tavily).

Cada candidata passa por um filtro: imagem horizontal, ao menos 500 px de largura depois de tirar
bordas lisas, diferente das que o filme já tem e coerente com a fotografia do JSON (P&B ou cores).
As aceitas vão para frames_<acervo>/<slug>/ como x1-<fonte>.jpg, depois dos frames do TMDB
(01, 02, 03), e entram no livro e no catálogo como qualquer outro frame.

Tudo fica registrado em frames_extras.json, inclusive as candidatas que sobraram (reservas) e as
recusadas, que não voltam a ser baixadas. Uma recusa abre a vaga para a reserva seguinte sem
gastar outra busca.

    python buscar_frames_extras.py --acervos de,no             # só as fontes gratuitas
    python buscar_frames_extras.py --acervos de,no --tavily    # e também o Tavily
    python buscar_frames_extras.py --tavily --ate 1            # Tavily só para quem tem 0 ou 1 frame
    python buscar_frames_extras.py --folha                     # folhas para conferir as aceitas
    python buscar_frames_extras.py --recusar de/129/x1-tavily.jpg  # acervo/número (ou slug)/arquivo
    python buscar_frames_extras.py --conferido de,no           # marca as aceitas como conferidas
"""

from __future__ import annotations

import argparse
import io
import json
import math
import os
import re
import shutil
import sys
import time
import unicodedata
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from gerar_catalogo import COLECOES, grupo_foto
from gerar_livro_cinema_frances import BASE_DIR, carregar_dados_acervo, collect_local_frames, load_dotenv_file

REGISTRO = BASE_DIR / "frames_extras.json"
PASTA_FOLHAS = BASE_DIR / "revisao_frames"
UA = "FilmesEssenciais/1.0 (catalogo pessoal de filmes)"
LARGURA_MIN = 500
LARGURA_MAX = 1280
NOTA_MIN_TAVILY = 4

# Bancos de imagens que carimbam marca-d'água por cima da foto
BLOQUEADOS = (
    "alamy.com", "shutterstock.com", "gettyimages", "dreamstime.com", "depositphotos.com", "istockphoto.com",
    "123rf.com", "imago-images", "agefotostock", "bridgemanimages",
)
# Limiares de cópia, calibrados na revisão de 22/12/2026 (40 cópias e 365 imagens boas): dHash até 16
# não recusou nenhuma boa; o ORB (pontos que casam por homografia) passa de 100 nas cópias recortadas,
# recoloridas ou em outra escala, e fica abaixo de 10 em quase todas as imagens diferentes
DHASH_COPIA = 16
ORB_COPIA = 120
# Filme P&B tingido ou virado em sépia: o frame vem numa cor só, e a medida de cor não serve
TINGIDO = re.compile(r"ting|tintad|s[ée]pia", re.IGNORECASE)

# Sites que publicam stills de verdade (e não só pôsteres) de cinema de arte
CONFIAVEIS = (
    "mubicdn.net", "media-amazon.com", "filmportal.de", "austrianfilms.com", "dfi.dk", "svenskfilmdatabas.se",
    "filmaffinity.com", "doubanio.com", "kinopoisk", "yandex.net", "criterion.com", "bfi.org.uk", "wikimedia.org",
    "cinematheque", "cinemateca", "tmdb.org", "filmarchiv", "festival", "berlinale", "swissfilms",
)


# --------------------------------------------------------------------------------------------
# Texto


def normalizar(texto: str) -> str:
    t = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def latino(texto: str) -> bool:
    return all(ord(c) < 0x250 or not c.isalpha() for c in texto)


# --------------------------------------------------------------------------------------------
# Imagem


def dhash(im, lado: int = 8) -> int:
    import numpy as np
    from PIL import Image

    a = np.asarray(im.convert("L").resize((lado + 1, lado), Image.LANCZOS), dtype=np.int16)
    bits = 0
    for v in (a[:, :-1] > a[:, 1:]).flatten():
        bits = (bits << 1) | int(v)
    return bits


def distancia(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def colorido(im) -> float:
    """Medida de Hasler e Süsstrunk: perto de 0 em P&B, acima de 30 numa imagem bem colorida."""
    import numpy as np

    a = np.asarray(im.convert("RGB").resize((160, 90)), dtype=np.float32)
    rg = a[..., 0] - a[..., 1]
    yb = 0.5 * (a[..., 0] + a[..., 1]) - a[..., 2]
    return float(math.hypot(rg.std(), yb.std()) + 0.3 * math.hypot(rg.mean(), yb.mean()))


def pontos_orb(im):
    """Pontos característicos ORB de uma imagem (para reconhecer a mesma foto recortada ou recolorida)."""
    import cv2
    import numpy as np

    g = np.asarray(im.convert("L"))
    escala = 640 / max(g.shape)
    if escala < 1:
        g = cv2.resize(g, None, fx=escala, fy=escala, interpolation=cv2.INTER_AREA)
    return cv2.ORB_create(nfeatures=1500).detectAndCompute(cv2.equalizeHist(g), None)


def pontos_em_comum(a, b) -> int:
    """Quantos pontos de `a` e `b` casam sob uma mesma homografia (RANSAC)."""
    import cv2
    import numpy as np

    (ka, da), (kb, db) = a, b
    if da is None or db is None or len(ka) < 8 or len(kb) < 8:
        return 0
    pares = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(da, db, k=2)
    bons = [m for m, n in (p for p in pares if len(p) == 2) if m.distance < 0.75 * n.distance]
    if len(bons) < 8:
        return len(bons)
    src = np.float32([ka[m.queryIdx].pt for m in bons]).reshape(-1, 1, 2)
    dst = np.float32([kb[m.trainIdx].pt for m in bons]).reshape(-1, 1, 2)
    _, mascara = cv2.findHomography(src, dst, cv2.RANSAC, 5.0)
    return int(mascara.sum()) if mascara is not None else 0


def aparar_bordas(im):
    """Tira faixas lisas pretas ou brancas nas bordas (letterbox, moldura de foto escaneada)."""
    import numpy as np

    a = np.asarray(im.convert("L"), dtype=np.float32)
    h, w = a.shape

    def lisa(linha) -> bool:
        return linha.std() < 8 and (linha.mean() < 28 or linha.mean() > 228)

    top, bottom, left, right = 0, h, 0, w
    while top < h * 0.18 and lisa(a[top]):
        top += 1
    while bottom > h * 0.82 and lisa(a[bottom - 1]):
        bottom -= 1
    while left < w * 0.18 and lisa(a[:, left]):
        left += 1
    while right > w * 0.82 and lisa(a[:, right - 1]):
        right -= 1
    if (top, bottom, left, right) != (0, h, 0, w):
        im = im.crop((left, top, right, bottom))
    return im


# --------------------------------------------------------------------------------------------
# Fontes


class Fontes:
    def __init__(self, usar_tavily: bool) -> None:
        import requests

        load_dotenv_file(BASE_DIR / ".env")
        self.s = requests.Session()
        self.s.headers["User-Agent"] = UA
        self.wikimedia_pausa_ate = 0.0
        self.tmdb_key = os.environ.get("TMDB_API_KEY")
        self.tavily_key = self._chave_tavily() if usar_tavily else None
        if usar_tavily and not self.tavily_key:
            raise SystemExit("Sem chave do Tavily (TAVILY_API_KEY ou ~/.tavily/config.json).")

    @staticmethod
    def _chave_tavily() -> str | None:
        chave = os.environ.get("TAVILY_API_KEY")
        cfg = Path.home() / ".tavily" / "config.json"
        if not chave and cfg.exists():
            dados = json.loads(cfg.read_text(encoding="utf-8"))
            chave = dados.get("apiKey") or dados.get("api_key")
        return chave

    def tmdb(self, tipo: str, tmdb_id: int, ja_baixados: set[str]) -> list[dict[str, Any]]:
        if not self.tmdb_key or not tmdb_id:
            return []
        r = self.s.get(f"https://api.themoviedb.org/3/{tipo}/{tmdb_id}/images",
                       params={"api_key": self.tmdb_key}, timeout=30)
        if not r.ok:
            return []
        saida = []
        for b in r.json().get("backdrops") or []:
            fp = b.get("file_path")
            if not fp or fp in ja_baixados:
                continue
            sem_texto = b.get("iso_639_1") is None
            saida.append({
                "fonte": "tmdb", "url": f"https://image.tmdb.org/t/p/w1280{fp}",
                "nota": 6 if sem_texto else 3, "desc": "" if sem_texto else f"backdrop marcado {b.get('iso_639_1')}",
            })
        return saida

    def wikidata(self, imdbs: list[str]) -> dict[str, dict[str, list[str]]]:
        achados: dict[str, dict[str, list[str]]] = {}
        for i in range(0, len(imdbs), 120):
            lote = " ".join(f'"{v}"' for v in imdbs[i:i + 120])
            q = (f"SELECT ?imdb ?img ?cat ?mubi WHERE {{ VALUES ?imdb {{ {lote} }} ?item wdt:P345 ?imdb. "
                 "OPTIONAL { ?item wdt:P18 ?img } OPTIONAL { ?item wdt:P373 ?cat } OPTIONAL { ?item wdt:P7299 ?mubi } }")
            r = self.s.post("https://query.wikidata.org/sparql", data={"query": q, "format": "json"}, timeout=120)
            r.raise_for_status()
            for b in r.json()["results"]["bindings"]:
                d = achados.setdefault(b["imdb"]["value"], {"img": [], "cat": [], "mubi": []})
                for campo in ("img", "cat", "mubi"):
                    v = b.get(campo, {}).get("value")
                    if v and v not in d[campo]:
                        d[campo].append(v)
            time.sleep(1)
        return achados

    def commons(self, wd: dict[str, list[str]]) -> list[dict[str, Any]]:
        saida = []
        for url in wd.get("img", []):
            if url.lower().endswith(".svg"):
                continue
            saida.append({"fonte": "commons", "url": url.replace("http://", "https://") + "?width=1280", "nota": 4, "desc": "imagem do verbete"})
        for cat in wd.get("cat", [])[:1]:
            r = self.s.get("https://commons.wikimedia.org/w/api.php", params={
                "action": "query", "generator": "categorymembers", "gcmtitle": f"Category:{cat}", "gcmtype": "file",
                "gcmlimit": 25, "prop": "imageinfo", "iiprop": "url|mime", "iiurlwidth": 1280, "format": "json",
            }, timeout=30)
            if not r.ok:
                continue
            for p in (r.json().get("query") or {}).get("pages", {}).values():
                info = (p.get("imageinfo") or [{}])[0]
                if info.get("mime") in ("image/jpeg", "image/png", "image/webp"):
                    saida.append({"fonte": "commons", "url": info.get("thumburl") or info["url"], "nota": 4, "desc": p.get("title", "")})
        return saida

    @staticmethod
    def mubi(wd: dict[str, list[str]]) -> list[dict[str, Any]]:
        return [{"fonte": "mubi", "url": f"https://assets.mubicdn.net/images/film/{m}/image-w1280.jpg", "nota": 6, "desc": f"MUBI {m}"}
                for m in wd.get("mubi", []) if m.isdigit()]

    def tavily(self, filme: dict[str, Any]) -> list[dict[str, Any]]:
        titulo = filme["titulo_original"] if latino(filme["titulo_original"]) else (filme.get("titulo_en") or filme["titulo_original"])
        consulta = f"{titulo} {filme['ano']} {filme['diretor']} film still"
        r = self.s.post("https://api.tavily.com/search", json={
            "query": consulta, "include_images": True, "include_image_descriptions": True,
            "max_results": 5, "search_depth": "basic",
        }, headers={"Authorization": f"Bearer {self.tavily_key}"}, timeout=60)
        r.raise_for_status()
        saida = []
        for img in r.json().get("images") or []:
            url = img["url"] if isinstance(img, dict) else img
            desc = (img.get("description") or "") if isinstance(img, dict) else ""
            saida.append({"fonte": "tavily", "url": url, "nota": nota_tavily(filme, url, desc), "desc": desc[:300]})
        return saida

    def baixar(self, url: str):
        from PIL import Image

        wikimedia = "wikimedia.org" in urlparse(url).netloc
        if wikimedia:
            # O Wikimedia responde 429 a quem baixa em sequência rápida e diz quanto esperar (Retry-After):
            # pausa de segundos, espera e tenta de novo; pausa longa (em geral 10 min) vale para a rodada
            # inteira, porque insistir antes disso só prolonga o bloqueio
            if time.time() < self.wikimedia_pausa_ate:
                raise ValueError("HTTP 429 (Wikimedia em pausa nesta rodada)")
            time.sleep(3)
        for _ in range(3):
            r = self.s.get(url, timeout=30, stream=True)
            if not (wikimedia and r.status_code == 429):
                break
            espera = r.headers.get("retry-after") or ""
            segundos = int(espera) if espera.isdigit() else 600
            if segundos > 30:
                self.wikimedia_pausa_ate = time.time() + segundos
                print(f"  ! Wikimedia pediu pausa de {segundos} s; as imagens de lá ficam para a próxima rodada", file=sys.stderr)
                break
            time.sleep(segundos + 2)
        if not r.ok:
            raise ValueError(f"HTTP {r.status_code}")
        dados = r.raw.read(15_000_000, decode_content=True)
        im = Image.open(io.BytesIO(dados))
        im.load()
        return im.convert("RGB")


def nota_tavily(filme: dict[str, Any], url: str, desc: str) -> int:
    texto = normalizar(desc + " " + url)
    nota = 2
    titulos = {normalizar(filme["titulo_original"]), normalizar(filme.get("titulo_en") or ""), normalizar(filme["titulo_pt"])}
    if any(len(t) >= 4 and t in texto for t in titulos):
        nota += 3
    sobrenome = normalizar(re.split(r",| e | & ", filme["diretor"])[0]).split()
    if sobrenome and len(sobrenome[-1]) >= 4 and sobrenome[-1] in texto:
        nota += 1
    if str(filme["ano"]) in desc:
        nota += 1
    dominio = urlparse(url).netloc.lower()
    if any(c in dominio for c in CONFIAVEIS):
        nota += 2
    if "ytimg.com" in dominio:
        nota -= 1
    if re.search(r"poster|cartaz|cartel|affiche|cover|capa", url.lower()) or re.search(r"\bposter\b|\bcover\b", desc.lower()):
        nota -= 4
    return nota


# --------------------------------------------------------------------------------------------
# Registro


def ler_registro() -> dict[str, Any]:
    return json.loads(REGISTRO.read_text(encoding="utf-8")) if REGISTRO.exists() else {}


def gravar_registro(reg: dict[str, Any]) -> None:
    tmp = REGISTRO.with_suffix(".tmp")
    tmp.write_text(json.dumps(reg, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    tmp.replace(REGISTRO)


def conf_por_id(acervo: str) -> dict[str, Any]:
    for c in COLECOES:
        if c["id"] == acervo:
            return c
    raise SystemExit(f"Acervo desconhecido: {acervo} (use {', '.join(c['id'] for c in COLECOES)})")


# --------------------------------------------------------------------------------------------
# Busca


def completar_acervo(conf: dict[str, Any], fontes: Fontes, reg: dict[str, Any], usar_tavily: bool,
                     limite_tavily: list[int], ate: int = 2) -> None:
    data = carregar_dados_acervo(conf["input"], conf["id"])
    cache = json.loads(conf["cache"].read_text(encoding="utf-8")) if conf["cache"].exists() else {}
    pendentes = [f for f in data["filmes"] if len(collect_local_frames(f, conf["frames"])) <= min(ate, 2)]
    print(f"\n{conf['nome']}: {len(pendentes)} filmes com até {min(ate, 2)} frame(s)")
    if not pendentes:
        return
    imdbs = sorted({(cache.get(f["slug"]) or {}).get("imdb_id") for f in pendentes} - {None})
    wd_ok = True
    try:
        wd_todos = fontes.wikidata(imdbs) if imdbs else {}
    except Exception as exc:  # noqa: BLE001
        print(f"  ! Wikidata indisponível ({exc}); sigo sem Commons e MUBI", file=sys.stderr)
        wd_todos, wd_ok = {}, False

    ganhos = 0
    for filme in pendentes:
        chave = f"{conf['id']}/{filme['slug']}"
        entrada = reg.setdefault(chave, {"candidatas": [], "consultas": []})
        c = cache.get(filme["slug"]) or {}
        pasta = conf["frames"] / filme["slug"]
        atuais = collect_local_frames(filme, conf["frames"])
        conhecidas = {x["url"] for x in entrada["candidatas"]}

        novas: list[dict[str, Any]] = []
        if "gratuitas" not in entrada["consultas"]:
            ja = {b.get("file_path") for b in c.get("backdrops") or []}
            novas += fontes.tmdb(c.get("tmdb_tipo") or "movie", c.get("tmdb_id"), ja)
            wd = wd_todos.get(c.get("imdb_id") or "", {})
            novas += fontes.mubi(wd)
            novas += fontes.commons(wd)
            if wd_ok:
                entrada["consultas"].append("gratuitas")
        faltam = 3 - len(atuais)
        reservas = [x for x in entrada["candidatas"] if x["status"] == "reserva"]
        if (usar_tavily and "tavily" not in entrada["consultas"] and limite_tavily[0] > 0
                and len([x for x in novas + reservas if x["nota"] >= NOTA_MIN_TAVILY]) < faltam):
            try:
                novas += fontes.tavily(filme)
                entrada["consultas"].append("tavily")
                limite_tavily[0] -= 1
            except Exception as exc:  # noqa: BLE001
                print(f"  ! Tavily falhou em {filme['slug']}: {exc}", file=sys.stderr)
        for x in novas:
            if x["url"] not in conhecidas:
                conhecidas.add(x["url"])
                entrada["candidatas"].append({**x, "status": "reserva"})

        # Assinaturas das imagens que o filme já tem, para não aceitar cópias delas, e das que foram
        # recusadas na revisão, para não aceitar outra versão da mesma imagem ruim
        recusadas_dir = conf["frames"] / "_recusados" / filme["slug"]
        recusadas = sorted(recusadas_dir.glob("*.jpg")) if recusadas_dir.exists() else []
        vistas = []
        for p in [*atuais, *recusadas]:
            try:
                from PIL import Image

                with Image.open(p) as im:
                    im = im.convert("RGB")
                    vistas.append((dhash(im), pontos_orb(im)))
            except OSError:
                pass
        foto = grupo_foto(filme.get("fotografia") or "")
        ordem = sorted((x for x in entrada["candidatas"] if x["status"] == "reserva"), key=lambda x: -x["nota"])
        for cand in ordem:
            if faltam <= 0:
                break
            if cand["fonte"] == "tavily" and cand["nota"] < NOTA_MIN_TAVILY:
                continue
            if any(b in urlparse(cand["url"]).netloc.lower() for b in BLOQUEADOS):
                cand.update(status="descartada", motivo="banco de imagens com marca-d'água")
                continue
            try:
                im = aparar_bordas(fontes.baixar(cand["url"]))
            except Exception as exc:  # noqa: BLE001
                if "429" in str(exc):
                    # Limite de requisições: a imagem pode estar boa, fica na reserva para a próxima rodada
                    cand["motivo"] = "aguardando: HTTP 429"
                    continue
                cand.update(status="descartada", motivo=f"download: {exc}"[:120])
                continue
            w, h = im.size
            motivo = ""
            assinatura = None
            if w < LARGURA_MIN:
                motivo = f"pequena ({w}x{h})"
            elif not 1.2 <= w / h <= 2.8:
                motivo = f"proporção {w / h:.2f}"
            elif foto == "P&B" and not TINGIDO.search(filme.get("fotografia") or "") and colorido(im) > 22:
                motivo = f"colorida num filme P&B ({colorido(im):.0f})"
            else:
                assinatura = (dhash(im), pontos_orb(im))
                for hd, orb in vistas:
                    if distancia(assinatura[0], hd) <= DHASH_COPIA or pontos_em_comum(assinatura[1], orb) >= ORB_COPIA:
                        motivo = "cópia de uma imagem que o filme já tem ou que foi recusada"
                        break
            if motivo:
                cand.update(status="descartada", motivo=motivo)
                continue
            if w > LARGURA_MAX:
                im = im.resize((LARGURA_MAX, round(h * LARGURA_MAX / w)))
            pasta.mkdir(parents=True, exist_ok=True)
            n = 1
            while any(p.name.startswith(f"x{n}-") for p in pasta.iterdir()):
                n += 1
            arquivo = f"x{n}-{cand['fonte']}.jpg"
            im.save(pasta / arquivo, "JPEG", quality=90)
            vistas.append(assinatura)
            cand.update(status="aceita", arquivo=arquivo, conferida=False, tamanho=[im.width, im.height])
            faltam -= 1
            ganhos += 1
        gravar_registro(reg)
    print(f"  {ganhos} frames novos")


# --------------------------------------------------------------------------------------------
# Conferência


def folhas(acervos: list[str], reg: dict[str, Any]) -> None:
    from PIL import Image, ImageDraw, ImageFont

    PASTA_FOLHAS.mkdir(exist_ok=True)
    for velho in PASTA_FOLHAS.glob("*.jpg"):
        velho.unlink()
    try:
        fonte = ImageFont.truetype("arial.ttf", 15)
        fonte_p = ImageFont.truetype("arial.ttf", 13)
    except OSError:
        fonte = fonte_p = ImageFont.load_default()
    cel_w, cel_h, rot_w, rot_h = 330, 186, 250, 18
    for acervo in acervos:
        conf = conf_por_id(acervo)
        data = carregar_dados_acervo(conf["input"], conf["id"])
        linhas = []
        for f in data["filmes"]:
            entrada = reg.get(f"{acervo}/{f['slug']}")
            novas = [x for x in (entrada or {}).get("candidatas", []) if x["status"] == "aceita" and not x.get("conferida")]
            if novas:
                linhas.append((f, novas))
        for n in range(0, len(linhas), 12):
            bloco = linhas[n:n + 12]
            folha = Image.new("RGB", (rot_w + 3 * cel_w, len(bloco) * (cel_h + rot_h + 8)), (24, 24, 28))
            d = ImageDraw.Draw(folha)
            for i, (f, novas) in enumerate(bloco):
                y = i * (cel_h + rot_h + 8)
                d.text((8, y + 8), f["slug"][:30], font=fonte, fill=(255, 255, 255))
                d.text((8, y + 30), f"{f['ano']} · {f.get('fotografia', '')}"[:34], font=fonte_p, fill=(200, 200, 200))
                d.text((8, y + 48), f["diretor"][:34], font=fonte_p, fill=(200, 200, 200))
                d.text((8, y + 66), f.get("pais", "")[:34], font=fonte_p, fill=(160, 160, 160))
                pasta = conf["frames"] / f["slug"]
                velhas = [p for p in collect_local_frames(f, conf["frames"]) if not p.name.startswith("x")]
                # Todos os frames que o filme já tinha: uma cópia de 02 ou 03 também precisa aparecer
                itens = [(p, f"TMDB {p.stem}", (150, 150, 150)) for p in velhas] + [
                    (pasta / x["arquivo"], f"{x['arquivo']} · {x['nota']} · {urlparse(x['url']).netloc.removeprefix('www.')[:24]}", (255, 220, 0))
                    for x in novas
                ]
                for k, (p, rotulo, cor) in enumerate(itens[:3]):
                    x0 = rot_w + k * cel_w
                    try:
                        with Image.open(p) as im:
                            im = im.convert("RGB")
                            im.thumbnail((cel_w - 8, cel_h))
                            folha.paste(im, (x0 + (cel_w - im.width) // 2, y + rot_h + (cel_h - im.height) // 2))
                    except OSError:
                        pass
                    d.text((x0 + 4, y + 2), rotulo, font=fonte_p, fill=cor)
            destino = PASTA_FOLHAS / f"{acervo}_{n // 12 + 1:02d}.jpg"
            folha.save(destino, "JPEG", quality=82)
            print(destino)


def recusar(alvos: list[str], reg: dict[str, Any]) -> None:
    for alvo in alvos:
        acervo, slug, arquivo = alvo.strip("/").split("/")
        if slug.isdigit():
            # Só o número do filme (de/129/x1-tavily.jpg): procura o slug no registro
            achados = [k.split("/", 1)[1] for k in reg if k.startswith(f"{acervo}/{int(slug):03d}-")]
            if len(achados) != 1:
                print(f"  ! {alvo}: número de filme não encontrado no registro")
                continue
            slug = achados[0]
        conf = conf_por_id(acervo)
        entrada = reg.get(f"{acervo}/{slug}") or {}
        cand = next((x for x in entrada.get("candidatas", []) if x.get("arquivo") == arquivo and x["status"] == "aceita"), None)
        if cand is None:
            print(f"  ! {alvo}: não está entre as aceitas")
            continue
        origem = conf["frames"] / slug / arquivo
        destino = conf["frames"] / "_recusados" / slug / arquivo
        destino.parent.mkdir(parents=True, exist_ok=True)
        if origem.exists():
            shutil.move(origem, destino)
        cand.update(status="recusada", arquivo=None)
        print(f"  recusada: {alvo}")
    gravar_registro(reg)


def marcar_conferidas(acervos: list[str], reg: dict[str, Any]) -> None:
    n = 0
    for chave, entrada in reg.items():
        if chave.split("/")[0] in acervos:
            for x in entrada["candidatas"]:
                if x["status"] == "aceita" and not x.get("conferida"):
                    x["conferida"] = True
                    n += 1
    gravar_registro(reg)
    print(f"{n} frames marcados como conferidos")


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Completa frames faltantes com outras fontes além do TMDB.")
    ap.add_argument("--acervos", default=",".join(c["id"] for c in COLECOES), help="Ids separados por vírgula (padrão: todos).")
    ap.add_argument("--tavily", action="store_true", help="Usa também a busca de imagens do Tavily (1 crédito por filme).")
    ap.add_argument("--max-tavily", type=int, default=400, help="Limite de buscas no Tavily nesta rodada.")
    ap.add_argument("--ate", type=int, default=2, help="Só filmes com até N frames (padrão 2: todos os incompletos).")
    ap.add_argument("--folha", action="store_true", help="Monta folhas de conferência das aceitas ainda não conferidas.")
    ap.add_argument("--recusar", nargs="+", metavar="ACERVO/SLUG/ARQUIVO", help="Recusa frames aceitos (vão para _recusados).")
    ap.add_argument("--conferido", action="store_true", help="Marca as aceitas dos acervos como conferidas.")
    args = ap.parse_args()
    acervos = [a.strip() for a in args.acervos.split(",") if a.strip()]
    reg = ler_registro()

    if args.recusar:
        recusar(args.recusar, reg)
        return
    if args.conferido:
        marcar_conferidas(acervos, reg)
        return
    if args.folha:
        folhas(acervos, reg)
        return

    fontes = Fontes(args.tavily)
    limite = [args.max_tavily]
    for acervo in acervos:
        completar_acervo(conf_por_id(acervo), fontes, reg, args.tavily, limite, args.ate)
    if args.tavily:
        print(f"\nBuscas no Tavily nesta rodada: {args.max_tavily - limite[0]}")


if __name__ == "__main__":
    main()
