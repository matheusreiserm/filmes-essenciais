#!/usr/bin/env python3
"""
Acha cópias dos filmes em domínio público no Brasil, para tocar na própria ficha do catálogo.

No Brasil, a obra audiovisual fica protegida por 70 anos contados de 1º de janeiro do ano seguinte ao
da divulgação (Lei 9.610/98, art. 44): em 2026 estão em domínio público os filmes lançados até 1955.
A busca já inclui os do ano que entra em domínio público no próximo 1º de janeiro; a página só
oferece o vídeo quando esse dia chega.

Fontes:
1. Wikidata: o vídeo do filme no Wikimedia Commons (P10) e o item do Internet Archive (P724);
2. busca no Internet Archive pelo título original e pelo título em inglês.

Cada cópia passa por um filtro: arquivo que o navegador toca (MP4, WebM ou HLS), duração perto da do
TMDB (com folga maior no cinema mudo, que roda em velocidades diferentes), nada de trailer, trecho ou
versão colorizada de filme em preto e branco e, na busca, título e ano (ou diretor) coerentes. Fica a
de maior resolução, com o Wikidata desempatando; as outras viram reservas.

Tudo vai para dominio_publico.json, que o gerar_catalogo.py lê. A conferência é visual, em folhas com
um frame do catálogo ao lado de dois quadros do vídeo escolhido:

    python buscar_dominio_publico.py                      # todos os acervos (pula os já buscados)
    python buscar_dominio_publico.py --acervos vg,de --refazer
    python buscar_dominio_publico.py --folha              # folhas das escolhidas ainda não conferidas
    python buscar_dominio_publico.py --recusar vg/074     # recusa a escolhida; entra a reserva seguinte
    python buscar_dominio_publico.py --conferido vg,de    # marca as escolhidas como conferidas
"""

from __future__ import annotations

import argparse
import difflib
import io
import json
import re
import sys
import time
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

from buscar_frames_extras import conf_por_id, latino, normalizar
from gerar_catalogo import COLECOES
from gerar_livro_cinema_frances import BASE_DIR, carregar_dados_acervo, collect_local_frames

REGISTRO = BASE_DIR / "dominio_publico.json"
PASTA_FOLHAS = BASE_DIR / "revisao_dominio_publico"
UA = "FilmesEssenciais/1.0 (catalogo pessoal de filmes)"
IA = "https://archive.org"
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
# Formatos do Internet Archive que o navegador toca, do preferido ao último recurso
FORMATOS_IA = {"h.264 IA": 5, "h.264": 4, "MPEG4": 3, "WebM": 2, "512Kb MPEG4": 1}
TIPOS_COMMONS = ("video/webm", "video/mp4", "application/vnd.apple.mpegurl")
RESERVAS = 3
ITENS_POR_FILME = 6
# Palavras que, no título ou na descrição da cópia (fora do título do filme), indicam que não é o filme inteiro
NAO_E_O_FILME = re.compile(
    r"\b(trailers?|teasers?|clips?|excerpts?|excertos?|trechos?|fragments?|highlights?|preview|remix|parod(?:y|ia)|"
    r"tribute|homage|making of|behind the scenes|reaction|review|analysis|ensaio|video essay|scenes?)\b")
COLORIZADO = re.compile(r"\b(colori[sz]ed|colou?ri[sz]ation|coloured version|colorizad[oa]|colorisee?|in colou?r)\b")


def ultimo_ano_buscado(hoje: date | None = None) -> int:
    """Os filmes em domínio público hoje e os que entram no próximo 1º de janeiro."""
    return (hoje or date.today()).year - 70


def texto(v: Any) -> str:
    if isinstance(v, list):
        return " ".join(texto(x) for x in v)
    return "" if v is None else str(v)


def segundos(v: Any) -> float | None:
    s = texto(v).strip()
    if not s:
        return None
    try:
        if ":" in s:
            total = 0.0
            for parte in s.split(":"):
                total = total * 60 + float(parte)
            return total
        return float(s)
    except ValueError:
        return None


def duracao_bate(seg: float, runtime: int | None, ano: int) -> bool:
    if not runtime:
        return seg >= 60
    alvo = runtime * 60
    # O mudo roda a 16-24 quadros por segundo, conforme a cópia: a mesma obra varia bastante
    lo, hi = (0.6, 1.6) if ano <= 1929 else (0.8, 1.25)
    folga = min(180, alvo * 0.5)
    return lo * alvo - folga <= seg <= hi * alvo + folga


def duracao_alvo(filme: dict[str, Any], c: dict[str, Any]) -> int | None:
    """A duração que a cópia deve ter: a do TMDB ou, de filme que só sobreviveu em parte
    ("duracao_copia_min" no JSON, como os 26 min de L'Uomo meccanico), a do que restou."""
    return filme.get("duracao_copia_min") or c.get("runtime") or None


def sobrenome(diretor: str) -> str:
    partes = normalizar(re.split(r",| e | & |/", diretor or "")[0]).split()
    return partes[-1] if partes else ""


def titulos_do_filme(filme: dict[str, Any]) -> list[str]:
    vistos, saida = set(), []
    for t in (filme.get("titulo_original"), filme.get("titulo_en")):
        n = normalizar(t or "")
        if n and latino(t) and n not in vistos:
            vistos.add(n)
            saida.append(n)
    return saida


def radical_arquivo(nome: str) -> str:
    """O nome do vídeo original, sem extensão nem o sufixo das versões que o Archive deriva dele."""
    return re.sub(r"(\.ia|_512kb)$", "", Path(nome).stem)


def ordem_natural(nome: str) -> list[Any]:
    """Chave de ordenação em que 'parte 2' vem antes de 'parte 10'."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", nome)]


def nota_nome(nome: str, filme: dict[str, Any]) -> int:
    n = normalizar(radical_arquivo(nome).rsplit("/", 1)[-1])
    return 2 * (str(filme["ano"]) in n.split()) + any(t in n for t in titulos_do_filme(filme))


def fora_do_titulo(texto_item: str, filme: dict[str, Any]) -> str:
    """O texto da cópia sem as palavras do título do filme (Fragment of an Empire tem 'fragment' no título)."""
    palavras = set(" ".join(titulos_do_filme(filme) + [normalizar(filme.get("titulo_pt") or "")]).split())
    return " ".join(w for w in normalizar(texto_item).split() if w not in palavras)


# --------------------------------------------------------------------------------------------
# Fontes


class Fontes:
    def __init__(self) -> None:
        import requests

        self.requests = requests
        self.s = requests.Session()
        self.s.headers["User-Agent"] = UA

    def json(self, url: str, **params: Any) -> Any:
        for tentativa in range(5):
            try:
                r = self.s.get(url, params=params or None, timeout=60)
                if r.status_code in (429, 500, 502, 503, 504):
                    time.sleep(4 * (tentativa + 1))
                    continue
                if r.status_code >= 400:
                    return {}
                return r.json()
            except (self.requests.ConnectionError, self.requests.Timeout, ValueError):
                time.sleep(4 * (tentativa + 1))
        raise RuntimeError(f"sem resposta de {url}")

    def wikidata(self, imdbs: list[str]) -> dict[str, dict[str, list[str]]]:
        achados: dict[str, dict[str, list[str]]] = {}
        for i in range(0, len(imdbs), 100):
            lote = " ".join(f'"{v}"' for v in imdbs[i:i + 100])
            q = (f"SELECT ?imdb ?ia ?video WHERE {{ VALUES ?imdb {{ {lote} }} ?item wdt:P345 ?imdb. "
                 "OPTIONAL { ?item wdt:P724 ?ia } OPTIONAL { ?item wdt:P10 ?video } }")
            r = self.s.post("https://query.wikidata.org/sparql", data={"query": q, "format": "json"}, timeout=120)
            r.raise_for_status()
            for b in r.json()["results"]["bindings"]:
                d = achados.setdefault(b["imdb"]["value"], {"ia": [], "video": []})
                for campo in ("ia", "video"):
                    v = b.get(campo, {}).get("value")
                    if v and v not in d[campo]:
                        d[campo].append(v)
            time.sleep(1)
        return achados

    def commons(self, arquivos: list[str]) -> dict[str, dict[str, Any]]:
        """videoinfo de arquivos do Commons ('File:...'), pelo nome pedido."""
        saida: dict[str, dict[str, Any]] = {}
        for i in range(0, len(arquivos), 40):
            lote = arquivos[i:i + 40]
            j = self.json(COMMONS_API, action="query", titles="|".join(lote), prop="videoinfo",
                          viprop="url|size|mime|derivatives", format="json", formatversion=2)
            q = j.get("query") or {}
            nomes = {n["to"]: n["from"] for n in q.get("normalized", [])}
            for p in q.get("pages", []):
                vi = (p.get("videoinfo") or [None])[0]
                if vi:
                    saida[nomes.get(p["title"], p["title"])] = vi
            time.sleep(1)
        return saida

    def metadados_ia(self, ident: str) -> dict[str, Any]:
        time.sleep(0.4)
        return self.json(f"{IA}/metadata/{quote(ident)}") or {}

    def buscar_ia(self, filme: dict[str, Any]) -> list[dict[str, Any]]:
        docs: dict[str, dict[str, Any]] = {}
        consultas = []
        sob = sobrenome(filme["diretor"])
        for titulo in titulos_do_filme(filme):
            palavras = [w for w in titulo.split() if len(w) > 2] or titulo.split()
            termo = " AND ".join(palavras) if len(palavras) > 1 or len(palavras[0]) > 2 else f'"{titulo}"'
            consultas.append(f"title:({termo}) AND mediatype:(movies)")
            # Título genérico (Fireworks, Faust) se perde entre milhares de itens: com o diretor, sobe
            if len(sob) >= 3:
                consultas.append(f"title:({termo}) AND (creator:({sob}) OR description:({sob})) AND mediatype:(movies)")
        for q in consultas:
            j = self.json(f"{IA}/advancedsearch.php", q=q,
                          **{"fl[]": ["identifier", "title", "year", "date", "creator", "downloads", "description"]},
                          rows=25, **{"sort[]": "downloads desc"}, output="json")
            for d in (j.get("response") or {}).get("docs", []):
                docs.setdefault(d["identifier"], d)
            time.sleep(0.4)
        notas = [(nota_item(d, filme), int(d.get("downloads") or 0), i) for i, d in docs.items()]
        return [{"id": i, "nota": n} for n, _, i in sorted(notas, reverse=True) if n >= 4][:ITENS_POR_FILME]


def nota_item(doc: dict[str, Any], filme: dict[str, Any]) -> int:
    """Quanto o item da busca parece ser o filme: título (3), ano (2) e diretor (2)."""
    titulo = normalizar(texto(doc.get("title")))
    alvos = titulos_do_filme(filme)
    if not alvos or not titulo:
        return -9
    if any(a in titulo for a in alvos):
        nota = 3
    elif max(difflib.SequenceMatcher(None, a, titulo).ratio() for a in alvos) >= 0.8:
        nota = 2
    else:
        return -9
    anos = {int(x) for x in re.findall(r"\b(1[89]\d\d)\b", f"{texto(doc.get('year'))} {texto(doc.get('date'))[:4]} {texto(doc.get('title'))}")}
    if anos:
        perto = min(abs(a - int(filme["ano"])) for a in anos)
        nota += 2 if perto <= 1 else (0 if perto <= 3 else -3)
    sob = sobrenome(filme["diretor"])
    if len(sob) >= 3 and sob in normalizar(f"{texto(doc.get('creator'))} {texto(doc.get('title'))} {texto(doc.get('description'))[:600]}").split():
        nota += 2
    return nota


# --------------------------------------------------------------------------------------------
# Candidatas


def candidata_ia(fontes: Fontes, ident: str, filme: dict[str, Any], runtime: int | None, origem: str) -> tuple[dict[str, Any] | None, str]:
    meta = fontes.metadados_ia(ident)
    md = meta.get("metadata") or {}
    if not meta.get("files"):
        return None, "item vazio ou fora do ar"
    if md.get("mediatype") != "movies":
        return None, f"não é vídeo ({md.get('mediatype')})"
    if texto(md.get("access-restricted-item")).lower() == "true" or meta.get("is_dark"):
        return None, "acesso restrito"
    titulo = texto(md.get("title"))
    resto = fora_do_titulo(f"{titulo} {texto(md.get('subject'))}", filme)
    if NAO_E_O_FILME.search(resto):
        return None, f"não é o filme inteiro ({titulo[:60]})"
    if "P&B" in (filme.get("fotografia") or "") and "cor" not in (filme.get("fotografia") or "").lower() \
            and COLORIZADO.search(normalizar(f"{titulo} {texto(md.get('description'))[:800]}")):
        return None, "versão colorizada"
    arquivos = []
    for f in meta["files"]:
        nome = f.get("name", "")
        formato = f.get("format", "")
        seg = segundos(f.get("length"))
        if formato not in FORMATOS_IA or not nome.lower().endswith((".mp4", ".m4v", ".webm")) or not seg:
            continue
        if texto(f.get("private")).lower() == "true":
            continue
        arquivos.append({"arquivo": nome, "formato": formato, "duracao": seg, "altura": int(float(f.get("height") or 0)),
                         "largura": int(float(f.get("width") or 0)), "tamanho": int(f.get("size") or 0), "rank": FORMATOS_IA[formato]})
    if not arquivos:
        return None, "sem arquivo que o navegador toque"
    bons = [a for a in arquivos if duracao_bate(a["duracao"], runtime, int(filme["ano"]))]
    if len({radical_arquivo(a["arquivo"]) for a in bons}) > 1:
        # Vários vídeos do item cabem na duração (coleção, como a dos 36 Godzillas): vale o que tem
        # no nome o ano e o título do filme
        notas = {id(a): nota_nome(a["arquivo"], filme) for a in bons}
        melhor = max(notas.values())
        if melhor == 0:
            return None, "vários vídeos com a duração do filme e nenhum com o nome dele"
        bons = [a for a in bons if notas[id(a)] == melhor]
        # Com título e ano no nome, são versões do mesmo filme (720p e 480p, com e sem legendas): fica a
        # melhor. Só com um dos dois, não dá para saber qual é o filme
        if melhor < 3 and len({radical_arquivo(a["arquivo"]) for a in bons}) > 1:
            return None, "vários vídeos com a duração do filme e nomes que não decidem"
    base = {"fonte": "archive", "id": ident, "origem": origem, "titulo": titulo[:160],
            "pagina": f"{IA}/details/{quote(ident)}", "idioma": texto(md.get("language"))[:30]}
    if not bons:
        # Seriado em episódios ou longa em rolos: um vídeo por parte, que somados dão a duração do filme
        partes = partes_do_item(ident, meta, arquivos, runtime, filme)
        if partes:
            primeira = partes[0]
            meio = partes[len(partes) // 2]
            quadros = quadros_do_video(meta, primeira["radical"], primeira["duracao"], (0.5,)) + \
                quadros_do_video(meta, meio["radical"], meio["duracao"], (0.5,))
            return {
                **base, "fontes": primeira["fontes"], "duracao": round(sum(p["duracao"] for p in partes)),
                # A cópia vale pela pior parte
                "altura": min(p["altura"] for p in partes), "largura": min(p["largura"] for p in partes),
                "rank": min(p["rank"] for p in partes),
                "partes": [{"nome": p["nome"], "duracao": round(p["duracao"]), "fontes": p["fontes"]} for p in partes],
                "quadros": [f"{IA}/download/{quote(ident)}/{quote(q)}" for q in quadros],
            }, ""
        maior = max(a["duracao"] for a in arquivos)
        soma = sum(a["duracao"] for a in arquivos if a["rank"] == max(x["rank"] for x in arquivos))
        if duracao_bate(soma, runtime, int(filme["ano"])) and len({a["arquivo"] for a in arquivos}) > 1:
            return None, f"em partes que não deu para ordenar ({len(arquivos)} arquivos)"
        return None, f"duração {maior / 60:.0f} min (TMDB {runtime} min)"
    principal = max(bons, key=lambda a: (a["altura"], a["rank"]))
    quadros = quadros_do_video(meta, radical_arquivo(principal["arquivo"]), principal["duracao"], (0.25, 0.6))
    return {
        **base, "fontes": fontes_por_altura(ident, bons, principal),
        "duracao": round(principal["duracao"]), "altura": principal["altura"], "largura": principal["largura"],
        "rank": principal["rank"],
        "quadros": [f"{IA}/download/{quote(ident)}/{quote(q)}" for q in quadros],
    }, ""


def fontes_por_altura(ident: str, versoes: list[dict[str, Any]], principal: dict[str, Any]) -> list[dict[str, Any]]:
    """Uma fonte por altura (a de formato preferido), da maior para a menor, entre as versões com a
    duração da principal (o Archive deriva H.264 e 512Kb do vídeo enviado)."""
    por_altura: dict[int, dict[str, Any]] = {}
    for a in sorted(versoes, key=lambda a: -a["rank"]):
        if abs(a["duracao"] - principal["duracao"]) <= 5:
            por_altura.setdefault(a["altura"], a)
    tipos = {".webm": "video/webm"}
    return [{"src": f"{IA}/download/{quote(ident)}/{quote(a['arquivo'])}",
             "type": tipos.get(Path(a["arquivo"]).suffix.lower(), "video/mp4"), "altura": a["altura"]}
            for a in sorted(por_altura.values(), key=lambda a: -a["altura"])]


def quadros_do_video(meta: dict[str, Any], radical: str, duracao: float, fracs: tuple[float, ...]) -> list[str]:
    """Quadros do próprio vídeo (o Archive tira um a cada minuto, mais ou menos), para a revisão."""
    nome_base = Path(radical).name
    todos = []
    for f in meta["files"]:
        nome = Path(f.get("name", "")).name
        m = re.search(r"_(\d{6})\.jpg$", nome)
        if f.get("format") == "Thumbnail" and m:
            do_video = nome.startswith(nome_base) and re.fullmatch(r"(\.ia|_512kb)?_\d{6}\.jpg", nome[len(nome_base):])
            todos.append((int(m.group(1)), f["name"], bool(do_video)))
    quadros = [(t, nome) for t, nome, do_video in todos if do_video] or [(t, nome) for t, nome, _ in todos]
    return [min(quadros, key=lambda q: abs(q[0] - duracao * frac))[1] for frac in fracs if quadros]


def partes_do_item(ident: str, meta: dict[str, Any], arquivos: list[dict[str, Any]], runtime: int | None,
                   filme: dict[str, Any]) -> list[dict[str, Any]] | None:
    """As partes do filme num item com um vídeo por episódio ou rolo, na ordem dos nomes dos arquivos,
    se a soma bate com a duração do TMDB. Trailer, trecho e vinheta curta não contam como parte."""
    grupos: dict[str, list[dict[str, Any]]] = {}
    for a in arquivos:
        radical = radical_arquivo(a["arquivo"])
        if NAO_E_O_FILME.search(fora_do_titulo(Path(radical).name.replace("_", " "), filme)):
            continue
        grupos.setdefault(radical, []).append(a)
    if not 2 <= len(grupos) <= 30:
        return None
    partes = []
    for radical in sorted(grupos, key=ordem_natural):
        versoes = grupos[radical]
        principal = max(versoes, key=lambda a: (a["altura"], a["rank"]))
        partes.append({"radical": radical, "nome": Path(radical).name, "duracao": principal["duracao"],
                       "altura": principal["altura"], "largura": principal["largura"], "rank": principal["rank"],
                       "fontes": fontes_por_altura(ident, versoes, principal)})
    mediana = sorted(p["duracao"] for p in partes)[len(partes) // 2]
    partes = [p for p in partes if p["duracao"] >= min(120, 0.1 * mediana)]
    if len(partes) < 2 or not duracao_bate(sum(p["duracao"] for p in partes), runtime, int(filme["ano"])):
        return None
    return partes


def candidata_commons(titulo: str, vi: dict[str, Any], filme: dict[str, Any], runtime: int | None) -> tuple[dict[str, Any] | None, str]:
    seg = float(vi.get("duration") or 0)
    if not duracao_bate(seg, runtime, int(filme["ano"])):
        return None, f"duração {seg / 60:.0f} min (TMDB {runtime} min)"
    vistos, lista = set(), []
    for d in vi.get("derivatives") or []:
        tipo = d.get("type") or ""
        src = (d.get("src") or "").split("?")[0]
        if not src or not tipo.startswith(TIPOS_COMMONS):
            continue
        chave = (tipo.split(";")[0], d.get("height"))
        if chave in vistos:
            continue
        vistos.add(chave)
        lista.append({"src": src, "type": tipo, "altura": int(d.get("height") or 0)})
    if not lista:
        return None, f"formato {vi.get('mime')} que o navegador não toca"
    # HLS (adaptativo, o do Safari) primeiro; depois as alturas, da maior para a menor
    lista.sort(key=lambda s: (not s["type"].startswith("application/vnd.apple.mpegurl"), -s["altura"]))
    original = (vi.get("url") or "").split("?")[0]
    caminho = original.split("/wikipedia/commons/", 1)[-1]  # a/ab/Nome.webm
    nome = caminho.rsplit("/", 1)[-1]
    quadros = [f"https://upload.wikimedia.org/wikipedia/commons/thumb/{caminho}/500px-seek%3D{int(seg * frac)}-{nome}.jpg"
               for frac in (0.25, 0.6)]
    return {
        "fonte": "commons", "id": titulo, "origem": "wikidata", "titulo": titulo.removeprefix("File:")[:160],
        "pagina": vi.get("descriptionurl"), "fontes": lista, "duracao": round(seg),
        "altura": int(vi.get("height") or 0), "largura": int(vi.get("width") or 0), "idioma": "", "rank": 4,
        "quadros": quadros,
    }, ""


def preferencia(c: dict[str, Any]) -> tuple:
    alt = c.get("altura") or 0
    faixa = 3 if alt >= 1000 else 2 if alt >= 700 else 1 if alt >= 400 else 0
    return (faixa, c["origem"] == "wikidata", c.get("rank", 0), alt)


# --------------------------------------------------------------------------------------------
# Registro


def ler_registro() -> dict[str, Any]:
    return json.loads(REGISTRO.read_text(encoding="utf-8")) if REGISTRO.exists() else {}


def gravar_registro(reg: dict[str, Any]) -> None:
    tmp = REGISTRO.with_suffix(".tmp")
    tmp.write_text(json.dumps(reg, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(REGISTRO)


def chave_candidata(c: dict[str, Any]) -> str:
    return f"{c['fonte']}:{c['id']}"


def escolhida(entrada: dict[str, Any] | None) -> dict[str, Any] | None:
    return next((c for c in (entrada or {}).get("candidatas", []) if c["status"] == "aceita"), None)


# --------------------------------------------------------------------------------------------
# Busca


def buscar_acervo(conf: dict[str, Any], fontes: Fontes, reg: dict[str, Any], refazer: bool, sem_copia: bool = False,
                  filmes: set[str] | None = None) -> None:
    data = carregar_dados_acervo(conf["input"], conf["id"])
    cache = json.loads(conf["cache"].read_text(encoding="utf-8")) if conf["cache"].exists() else {}
    limite = ultimo_ano_buscado()

    def buscar(f: dict[str, Any]) -> bool:
        chave = f"{conf['id']}/{f['slug']}"
        if filmes is not None:
            return f"{conf['id']}/{int(f['id']):03d}" in filmes
        if sem_copia:
            return not escolhida(reg.get(chave))
        return refazer or chave not in reg

    alvos = [f for f in data["filmes"] if int(f["ano"]) <= limite and buscar(f)]
    print(f"\n{conf['nome']}: {len(alvos)} filmes até {limite} para buscar")
    if not alvos:
        return
    imdbs = sorted({(cache.get(f["slug"]) or {}).get("imdb_id") for f in alvos} - {None, ""})
    try:
        wd_todos = fontes.wikidata(imdbs) if imdbs else {}
    except Exception as exc:  # noqa: BLE001
        print(f"  ! Wikidata indisponível ({exc}); sigo só com a busca no Archive", file=sys.stderr)
        wd_todos = {}
    videos = sorted({"File:" + unquote(v.rsplit("/", 1)[-1]) for d in wd_todos.values() for v in d["video"]})
    info_commons = fontes.commons(videos) if videos else {}

    achados = 0
    for f in alvos:
        chave = f"{conf['id']}/{f['slug']}"
        c = cache.get(f["slug"]) or {}
        runtime = duracao_alvo(f, c)
        wd = wd_todos.get(c.get("imdb_id") or "", {"ia": [], "video": []})
        antiga = reg.get(chave) or {}
        recusadas = [x for x in antiga.get("candidatas", []) if x["status"] == "recusada"]
        ja_recusadas = {chave_candidata(x) for x in recusadas}
        candidatas, descartadas = [], []

        for v in wd["video"]:
            nome = "File:" + unquote(v.rsplit("/", 1)[-1])
            vi = info_commons.get(nome)
            if not vi or f"commons:{nome}" in ja_recusadas:
                continue
            cand, motivo = candidata_commons(nome, vi, f, runtime)
            (candidatas.append(cand) if cand else descartadas.append({"id": nome, "motivo": motivo}))
        tentados = set()
        for ident in wd["ia"]:
            tentados.add(ident)
            if f"archive:{ident}" in ja_recusadas:
                continue
            cand, motivo = candidata_ia(fontes, ident, f, runtime, "wikidata")
            (candidatas.append(cand) if cand else descartadas.append({"id": ident, "motivo": motivo}))
        for item in fontes.buscar_ia(f):
            if item["id"] in tentados or f"archive:{item['id']}" in ja_recusadas:
                continue
            tentados.add(item["id"])
            cand, motivo = candidata_ia(fontes, item["id"], f, runtime, "busca")
            (candidatas.append(cand) if cand else descartadas.append({"id": item["id"], "motivo": motivo}))

        candidatas.sort(key=preferencia, reverse=True)
        for k, cand in enumerate(candidatas[:1 + RESERVAS]):
            cand["status"] = "aceita" if k == 0 else "reserva"
            cand["conferida"] = False
        reg[chave] = {
            "candidatas": candidatas[:1 + RESERVAS] + recusadas,
            "descartadas": descartadas[:10],
            "buscado": date.today().isoformat(),
        }
        if candidatas:
            achados += 1
            e = candidatas[0]
            print(f"  {f['id']:03d} {f['titulo_original'][:38]:38} {e['fonte']:8} {e['altura']:>4}p "
                  f"{e['duracao'] / 60:5.0f} min ({runtime or '?'}) {e['origem']}")
        else:
            print(f"  {f['id']:03d} {f['titulo_original'][:38]:38} -- nada ({len(descartadas)} descartadas)")
        gravar_registro(reg)
    print(f"  {achados} de {len(alvos)} com cópia")


def revalidar(acervos: list[str], reg: dict[str, Any], fontes: Fontes) -> None:
    """Refaz, com as regras atuais, a escolha do arquivo nas cópias do Internet Archive já
    escolhidas ou de reserva (sem nova busca). A conferência vale enquanto a escolhida não muda."""
    for acervo in acervos:
        conf = conf_por_id(acervo)
        data = carregar_dados_acervo(conf["input"], conf["id"])
        cache = json.loads(conf["cache"].read_text(encoding="utf-8")) if conf["cache"].exists() else {}
        mudaram = 0
        for f in data["filmes"]:
            chave = f"{acervo}/{f['slug']}"
            entrada = reg.get(chave)
            if not entrada:
                continue
            antes = escolhida(entrada)
            runtime = duracao_alvo(f, cache.get(f["slug"]) or {})
            vivas, outras = [], []
            for c in entrada["candidatas"]:
                if c["status"] not in ("aceita", "reserva"):
                    outras.append(c)
                    continue
                if c["fonte"] != "archive":
                    vivas.append(c)
                    continue
                nova, motivo = candidata_ia(fontes, c["id"], f, runtime, c["origem"])
                if nova:
                    vivas.append(nova)
                else:
                    entrada.setdefault("descartadas", []).append({"id": c["id"], "motivo": motivo})
            vivas.sort(key=preferencia, reverse=True)
            for k, c in enumerate(vivas):
                c["status"] = "aceita" if k == 0 else "reserva"
                mesma = bool(antes) and chave_candidata(c) == chave_candidata(antes) and c["fontes"] == antes["fontes"] \
                    and c.get("partes") == antes.get("partes")
                c["conferida"] = bool(k == 0 and mesma and antes.get("conferida"))
            entrada["candidatas"] = vivas + outras
            depois = escolhida(entrada)
            if (antes and depois and (chave_candidata(antes), antes["fontes"]) != (chave_candidata(depois), depois["fontes"])) \
                    or bool(antes) != bool(depois):
                mudaram += 1
                print(f"  {chave}: {antes and antes['fontes'][0]['src'].rsplit('/', 1)[-1]} -> "
                      f"{depois and depois['fontes'][0]['src'].rsplit('/', 1)[-1]}")
            gravar_registro(reg)
        print(f"{conf['nome']}: {mudaram} escolhas mudaram")


# --------------------------------------------------------------------------------------------
# Conferência


def folhas(acervos: list[str], reg: dict[str, Any], fontes: Fontes) -> None:
    from PIL import Image, ImageDraw, ImageFont

    PASTA_FOLHAS.mkdir(exist_ok=True)
    for velho in PASTA_FOLHAS.glob("*.jpg"):
        velho.unlink()
    try:
        fonte = ImageFont.truetype("arial.ttf", 15)
        fonte_p = ImageFont.truetype("arial.ttf", 13)
    except OSError:
        fonte = fonte_p = ImageFont.load_default()
    cel_w, cel_h, rot_w, rot_h, por_folha = 330, 186, 300, 18, 10
    for acervo in acervos:
        conf = conf_por_id(acervo)
        data = carregar_dados_acervo(conf["input"], conf["id"])
        cache = json.loads(conf["cache"].read_text(encoding="utf-8")) if conf["cache"].exists() else {}
        linhas = []
        for f in data["filmes"]:
            e = escolhida(reg.get(f"{acervo}/{f['slug']}"))
            if e and not e.get("conferida"):
                linhas.append((f, e))
        for n in range(0, len(linhas), por_folha):
            bloco = linhas[n:n + por_folha]
            folha = Image.new("RGB", (rot_w + 3 * cel_w, len(bloco) * (cel_h + rot_h + 8)), (24, 24, 28))
            d = ImageDraw.Draw(folha)
            for i, (f, e) in enumerate(bloco):
                y = i * (cel_h + rot_h + 8)
                c = cache.get(f["slug"]) or {}
                estreia = str(c.get("release_date") or "")[:4]
                linhas_txt = [
                    (f"{acervo}/{f['id']:03d} {f['titulo_original']}"[:38], fonte, (255, 255, 255)),
                    (f"{f['ano']} · {f.get('fotografia', '')} · {f.get('pais', '')}"[:44], fonte_p, (200, 200, 200)),
                    (f"{f['diretor']}"[:44], fonte_p, (200, 200, 200)),
                    (f"TMDB {c.get('runtime') or '?'} min · estreia {estreia or '?'}", fonte_p, (160, 160, 160)),
                    (f"{e['fonte']} · {e['origem']} · {e['duracao'] / 60:.0f} min · {e['largura']}x{e['altura']}"
                     + (f" · {len(e['partes'])} partes" if e.get("partes") else ""), fonte_p, (255, 220, 0)),
                    (f"idioma: {e.get('idioma') or '-'}", fonte_p, (255, 220, 0)),
                    (e["titulo"][:44], fonte_p, (255, 220, 0)),
                    (e["titulo"][44:88], fonte_p, (255, 220, 0)),
                ]
                for k, (t, fo, cor) in enumerate(linhas_txt):
                    d.text((8, y + 6 + k * 21), t, font=fo, fill=cor)
                frames = collect_local_frames(f, conf["frames"])
                imagens: list[tuple[Any, str]] = [(frames[0] if frames else None, "catálogo")]
                for url in e.get("quadros", [])[:2]:
                    imagens.append((url, "vídeo"))
                for k, (fonte_img, rotulo) in enumerate(imagens):
                    x0 = rot_w + k * cel_w
                    try:
                        if isinstance(fonte_img, str):
                            # O Wikimedia responde 429 a quem pede miniaturas em sequência: espera e tenta de novo
                            for tentativa in range(4):
                                if "wikimedia.org" in fonte_img:
                                    time.sleep(2 + 6 * tentativa)
                                r = fontes.s.get(fonte_img, timeout=60)
                                if r.status_code != 429:
                                    break
                            r.raise_for_status()
                            im = Image.open(io.BytesIO(r.content))
                        elif fonte_img is not None:
                            im = Image.open(fonte_img)
                        else:
                            continue
                        im = im.convert("RGB")
                        im.thumbnail((cel_w - 8, cel_h))
                        folha.paste(im, (x0 + (cel_w - im.width) // 2, y + rot_h + (cel_h - im.height) // 2))
                    except Exception:  # noqa: BLE001
                        rotulo += " (sem imagem)"
                    d.text((x0 + 4, y + 2), rotulo, font=fonte_p, fill=(150, 150, 150))
            destino = PASTA_FOLHAS / f"{acervo}_{n // por_folha + 1:02d}.jpg"
            folha.save(destino, "JPEG", quality=82)
            print(destino)


def igualar(reg: dict[str, Any]) -> None:
    """O mesmo filme em mais de um acervo (mesmo tmdb_id) fica com a mesma cópia: a melhor entre as
    escolhidas e conferidas deles. O que foi recusado num acervo vale para todos."""
    import copy

    grupos: dict[int, list[str]] = {}
    for conf in COLECOES:
        if not conf["input"].exists():
            continue
        data = carregar_dados_acervo(conf["input"], conf["id"])
        cache = json.loads(conf["cache"].read_text(encoding="utf-8")) if conf["cache"].exists() else {}
        for f in data["filmes"]:
            chave = f"{conf['id']}/{f['slug']}"
            tid = (cache.get(f["slug"]) or {}).get("tmdb_id")
            if chave in reg and tid:
                grupos.setdefault(int(tid), []).append(chave)
    mudaram = 0
    for chaves in grupos.values():
        if len(chaves) < 2:
            continue
        recusadas = {chave_candidata(c) for k in chaves for c in reg[k]["candidatas"] if c["status"] == "recusada"}
        boas = [c for k in chaves for c in reg[k]["candidatas"]
                if c["status"] == "aceita" and c.get("conferida") and chave_candidata(c) not in recusadas]
        if not boas:
            continue
        melhor = max(boas, key=preferencia)
        for k in chaves:
            entrada = reg[k]
            atual = escolhida(entrada)
            if atual and chave_candidata(atual) == chave_candidata(melhor) and atual["fontes"] == melhor["fontes"]:
                continue
            for c in entrada["candidatas"]:
                if c["status"] in ("aceita", "reserva") and chave_candidata(c) in recusadas:
                    c["status"] = "recusada"
                elif c["status"] == "aceita":
                    c["status"] = "reserva"
            entrada["candidatas"] = [c for c in entrada["candidatas"] if chave_candidata(c) != chave_candidata(melhor)]
            entrada["candidatas"].insert(0, {**copy.deepcopy(melhor), "status": "aceita", "conferida": True})
            mudaram += 1
            print(f"  {k}: {atual and atual['id']} -> {melhor['id']} ({melhor['altura']}p)")
    gravar_registro(reg)
    print(f"{mudaram} filmes repetidos passaram a usar a mesma cópia")


def achar_chave(alvo: str, reg: dict[str, Any]) -> str | None:
    acervo, filme = alvo.strip("/").split("/")[:2]
    if filme.isdigit():
        achados = [k for k in reg if k.startswith(f"{acervo}/{int(filme):03d}-")]
        return achados[0] if len(achados) == 1 else None
    return f"{acervo}/{filme}" if f"{acervo}/{filme}" in reg else None


def recusar(alvos: list[str], reg: dict[str, Any]) -> None:
    for alvo in alvos:
        chave = achar_chave(alvo, reg)
        e = escolhida(reg.get(chave)) if chave else None
        if not e:
            print(f"  ! {alvo}: sem cópia escolhida no registro")
            continue
        e.update(status="recusada", conferida=True)
        proxima = next((c for c in reg[chave]["candidatas"] if c["status"] == "reserva"), None)
        if proxima:
            proxima.update(status="aceita", conferida=False)
        print(f"  recusada: {chave} {e['id']}" + (f"; entra {proxima['id']}" if proxima else "; sem reserva"))
    gravar_registro(reg)


def marcar_conferidas(acervos: list[str], reg: dict[str, Any], exceto: list[str] | None = None) -> None:
    fora = {achar_chave(a, reg) for a in exceto or []}
    n = 0
    for chave, entrada in reg.items():
        e = escolhida(entrada)
        if chave.split("/")[0] in acervos and chave not in fora and e and not e.get("conferida"):
            e["conferida"] = True
            n += 1
    gravar_registro(reg)
    print(f"{n} cópias marcadas como conferidas" + (f" ({len(fora)} deixadas de fora)" if fora else ""))


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Acha cópias dos filmes em domínio público no Brasil.")
    ap.add_argument("--acervos", default=",".join(c["id"] for c in COLECOES), help="Ids separados por vírgula (padrão: todos).")
    ap.add_argument("--refazer", action="store_true", help="Busca de novo os filmes já buscados (as recusadas continuam recusadas).")
    ap.add_argument("--sem-copia", action="store_true", help="Busca de novo só os filmes que ficaram sem cópia escolhida.")
    ap.add_argument("--revalidar", action="store_true", help="Refaz a escolha do arquivo nas cópias do Archive já achadas, sem nova busca.")
    ap.add_argument("--filmes", nargs="+", metavar="ACERVO/NÚMERO", help="Busca de novo só estes filmes (as recusadas continuam recusadas).")
    ap.add_argument("--folha", action="store_true", help="Monta folhas de conferência das escolhidas ainda não conferidas.")
    ap.add_argument("--recusar", nargs="+", metavar="ACERVO/NÚMERO", help="Recusa a cópia escolhida; entra a reserva seguinte.")
    ap.add_argument("--conferido", action="store_true", help="Marca as escolhidas dos acervos como conferidas.")
    ap.add_argument("--exceto", nargs="+", metavar="ACERVO/NÚMERO", help="Com --conferido: filmes que ficam de fora.")
    ap.add_argument("--igualar", action="store_true", help="Dá a filmes repetidos entre acervos a melhor cópia conferida entre eles.")
    args = ap.parse_args()
    acervos = [a.strip() for a in args.acervos.split(",") if a.strip()]
    reg = ler_registro()

    if args.recusar:
        recusar(args.recusar, reg)
        return
    if args.conferido:
        marcar_conferidas(acervos, reg, args.exceto)
        return
    if args.igualar:
        igualar(reg)
        return
    fontes = Fontes()
    if args.folha:
        folhas(acervos, reg, fontes)
        return
    if args.revalidar:
        revalidar(acervos, reg, fontes)
        return
    if args.filmes:
        filmes = {f"{a.split('/')[0]}/{int(a.split('/')[1]):03d}" for a in args.filmes}
        acervos = [a for a in acervos if any(f.startswith(a + "/") for f in filmes)]
        for acervo in acervos:
            buscar_acervo(conf_por_id(acervo), fontes, reg, True, filmes=filmes)
        return
    for acervo in acervos:
        buscar_acervo(conf_por_id(acervo), fontes, reg, args.refazer, args.sem_copia)


if __name__ == "__main__":
    main()
