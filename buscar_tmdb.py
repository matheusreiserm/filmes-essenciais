#!/usr/bin/env python3
"""
Busca no TMDB os filmes do catalogo_filmes.json que ainda não estão no cache_tmdb.json: dados, sinopse e
até 3 frames, baixados em frames_<acervo>/<slug>/ como 01.jpg, 02.jpg e 03.jpg (a posição de cada um no
cache; frame recusado fica no cache com "file_path": null e não volta).

O filme é casado com o TMDB, nesta ordem, pelo:
1. "tmdb_id" posto no filme ("tmdb_tipo": "tv" se for minissérie de TV);
2. "imdb_id" posto no filme (tt0012345, ou o link da página do IMDb), procurado no TMDB;
3. título original, em inglês ou em português, com o ano, conferindo o diretor.
"sem_tmdb": true, com o "imdb_id", marca filme que não existe no TMDB; "duracao_min" corrige a duração.
Um tmdb_id ou imdb_id posto num filme já casado troca o casamento (os frames do errado vão para
_recusados). O resumo do fim aponta os casamentos com outro diretor ou outro ano, para conferir, e os
filmes sem casamento, que são buscados de novo na próxima vez.

    python buscar_tmdb.py                          # o que falta, em todos os acervos
    python buscar_tmdb.py --acervos mu vg          # só nestes acervos
    python buscar_tmdb.py --filmes mu/025 de/182   # refaz dados e frames que faltam destes, no mesmo casamento
    python buscar_tmdb.py --sem-frames             # só os dados, sem baixar imagens

A chave do TMDB fica no .env (TMDB_API_KEY=..., a API Key ou o Read Access Token).
"""

from __future__ import annotations

import argparse
import difflib
import io
import itertools
import json
import os
import re
import sys
import time
import unicodedata
from pathlib import Path
from typing import Any

from gerar_catalogo import (
    CACHE_TMDB,
    CATALOGO_FILMES,
    COLECOES,
    collect_local_frames,
    id_imdb,
    load_dotenv_file,
)

API = "https://api.themoviedb.org/3"
IMAGENS = "https://image.tmdb.org/t/p/w1280"
UA = "FilmesEssenciais/1.0 (catalogo pessoal de filmes)"
# Letras que o NFKD não decompõe
LETRAS = str.maketrans({"ø": "o", "Ø": "O", "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE", "ł": "l", "Ł": "L",
                        "đ": "d", "Đ": "D", "ß": "ss", "ı": "i"})
# Fim de nome que não é sobrenome
SOBRA = {"jr", "sr", "filho", "neto"}


def normalizar(texto: str | None) -> str:
    t = unicodedata.normalize("NFKD", (texto or "").translate(LETRAS)).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", " ", t.lower()).strip()


class TMDB:
    def __init__(self) -> None:
        import requests  # só aqui: sem nada a buscar, o script roda sem a chave

        load_dotenv_file()
        chave = (os.environ.get("TMDB_API_KEY") or "").strip()
        token = (os.environ.get("TMDB_BEARER_TOKEN") or "").strip()
        # O Read Access Token (começa com "eyJ") vai no cabeçalho; a API Key, na URL
        if chave.startswith("eyJ") and not token:
            chave, token = "", chave
        if not chave and not token:
            raise SystemExit("Chave do TMDB não encontrada: ponha TMDB_API_KEY=... no .env")
        self.requests = requests
        self.s = requests.Session()
        self.s.headers.update({"Accept": "application/json", "User-Agent": UA})
        if token:
            self.s.headers["Authorization"] = f"Bearer {token}"
        self.chave = "" if token else chave
        self.nomes: dict[int, list[str]] = {}

    def get(self, caminho: str, **params: Any) -> dict[str, Any]:
        # Os erros não citam a URL, que leva a chave quando ela é a API Key
        if self.chave:
            params["api_key"] = self.chave
        for tentativa in range(1, 5):
            time.sleep(0.2)
            try:
                r = self.s.get(API + caminho, params=params, timeout=25)
            except self.requests.RequestException as exc:
                if tentativa == 4:
                    raise RuntimeError(f"o TMDB não respondeu ({type(exc).__name__}) em {caminho}") from None
                time.sleep(tentativa * 3)
                continue
            if r.status_code == 401:
                raise SystemExit("O TMDB recusou a chave (401): confira a linha TMDB_API_KEY do .env.")
            if r.status_code == 404:
                raise LookupError(f"{caminho} não existe no TMDB")
            if r.status_code == 429 or r.status_code >= 500:
                espera = r.headers.get("Retry-After", "")
                time.sleep(int(espera) if espera.isdigit() else tentativa * 2)
                continue
            if not r.ok:
                raise RuntimeError(f"o TMDB respondeu {r.status_code} em {caminho}")
            return r.json()
        raise RuntimeError(f"o TMDB não respondeu em {caminho}")

    def buscar(self, titulo: str, ano: int | None, idioma: str) -> list[dict[str, Any]]:
        # include_adult: há obras eróticas e transgressoras nos acervos
        params: dict[str, Any] = {"query": titulo, "include_adult": "true", "language": idioma}
        if ano:
            params["year"] = ano
        return self.get("/search/movie", **params).get("results") or []

    def detalhes(self, tipo: str, tmdb_id: int) -> dict[str, Any]:
        extras = "credits,translations" + (",external_ids" if tipo == "tv" else "")
        return self.get(f"/{tipo}/{tmdb_id}", language="pt-BR", append_to_response=extras)

    def por_imdb(self, imdb: str) -> tuple[str, int] | None:
        achados = self.get(f"/find/{imdb}", external_source="imdb_id")
        for tipo in ("movie", "tv"):
            if achados.get(f"{tipo}_results"):
                return tipo, int(achados[f"{tipo}_results"][0]["id"])
        return None

    def frames(self, tipo: str, tmdb_id: int, idioma: str | None) -> list[dict[str, Any]]:
        idiomas = ",".join(dict.fromkeys(["null", "en", idioma or "en", "pt"]))
        return self.get(f"/{tipo}/{tmdb_id}/images", include_image_language=idiomas).get("backdrops") or []

    def nomes_latinos(self, pessoa: dict[str, Any]) -> list[str]:
        """O nome em letras latinas. Quando o TMDB só tem o nome em outra escrita (衣笠貞之助), as outras
        grafias da pessoa, onde costuma estar a transliteração."""
        nome = pessoa.get("name") or ""
        if normalizar(nome) or not pessoa.get("id"):
            return [nome]
        pid = int(pessoa["id"])
        if pid not in self.nomes:
            try:
                outros = self.get(f"/person/{pid}").get("also_known_as") or []
            except (LookupError, RuntimeError):
                outros = []
            self.nomes[pid] = [n for n in outros if normalizar(n)]
        return self.nomes[pid]

    def baixar(self, caminho: str, destino: Path) -> None:
        # O servidor de imagens é público: o pedido vai sem a chave
        for tentativa in range(1, 4):
            try:
                r = self.requests.get(IMAGENS + caminho, headers={"User-Agent": UA}, timeout=40)
                r.raise_for_status()
                break
            except self.requests.RequestException:
                if tentativa == 3:
                    raise
                time.sleep(tentativa * 3)
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_bytes(r.content)


def ano_de(item: dict[str, Any]) -> int:
    data = item.get("release_date") or item.get("first_air_date") or ""
    return int(data[:4]) if data[:4].isdigit() else 0


def diretores(det: dict[str, Any]) -> list[dict[str, Any]]:
    equipe = [p for p in (det.get("credits") or {}).get("crew") or [] if p.get("job") == "Director"]
    # Minissérie de TV: os créditos gerais nem sempre trazem a direção; os criadores, sim
    return equipe or list(det.get("created_by") or [])


def descrever(det: dict[str, Any]) -> str:
    titulo = det.get("title") or det.get("name") or "?"
    original = det.get("original_title") or det.get("original_name") or ""
    outro = f" / {original}" if original and original != titulo else ""
    nomes = ", ".join(p.get("name") or "?" for p in diretores(det)) or "sem diretor"
    return f"TMDB {det['id']}: {titulo}{outro} ({ano_de(det) or '?'}), {nomes}"


def sobrenomes(diretor: str) -> set[str]:
    """Os sobrenomes do campo diretor ("Buster Keaton e Edward F. Cline"), e as duas últimas palavras
    juntas, para os compostos ("Guy-Blaché"). Casam com qualquer palavra do nome no TMDB, o que pega também
    a ordem oriental ("Kinugasa Teinosuke")."""
    fichas: set[str] = set()
    for nome in re.split(r"\s+e\s+|,|/|&", diretor or ""):
        palavras = [p for p in normalizar(nome).split() if p not in SOBRA]
        if palavras:
            fichas.add(palavras[-1])
        if len(palavras) > 1:
            fichas.add(palavras[-2] + palavras[-1])
    return {f for f in fichas if len(f) > 1}


def palavras(nomes: list[str]) -> set[str]:
    todas: set[str] = set()
    for nome in nomes:
        ws = normalizar(nome).split()
        todas.update(ws)
        todas.update(a + b for a, b in itertools.pairwise(ws))
    return todas


def casa_diretor(fichas: set[str], nomes: list[str]) -> bool:
    """Algum sobrenome do JSON está no nome do diretor no TMDB, também em outra transliteração
    (Panayotopoulos e Panagiotopoulos)."""
    ws = palavras(nomes)
    return bool(fichas & ws) or any(
        len(f) >= 5 and difflib.SequenceMatcher(None, f, w).ratio() >= 0.85 for f in fichas for w in ws)


def consultas(filme: dict[str, Any]) -> list[tuple[str, str]]:
    """Título original, em inglês e em português, cada um com o idioma em que o TMDB devolve o título
    comparável (o original vem sempre em original_title)."""
    vistos: set[str] = set()
    saida = []
    for campo, idioma in (("titulo_original", "en-US"), ("titulo_en", "en-US"), ("titulo_pt", "pt-BR")):
        # Reticências no fim ("..." no JSON, "…" no TMDB) fazem a busca não achar nada
        titulo = re.sub(r"\s*(\.{2,}|…)\s*$", "", (filme.get(campo) or "").strip())
        if titulo and normalizar(titulo) not in vistos:
            vistos.add(normalizar(titulo))
            saida.append((titulo, idioma))
    return saida


def nota(item: dict[str, Any], alvos: set[str], ano: int) -> tuple[float, int]:
    """Pontos pelo título e pelo ano, antes de olhar o diretor, e o quanto o título bate com um dos do JSON:
    2 igual, 1 parecido (um dentro do outro, ou quase igual: "We Are, Our Mountains"), 0 diferente."""
    titulos = {normalizar(item.get("original_title")), normalizar(item.get("title"))} - {""}
    if titulos & alvos:
        nivel = 2
    elif any(len(a) > 3 and len(t) > 3 and (f" {a} " in f" {t} " or f" {t} " in f" {a} "
                                             or difflib.SequenceMatcher(None, a, t).ratio() >= 0.8)
             for a in alvos for t in titulos):
        nivel = 1
    else:
        nivel = 0
    pontos = (0.0, 20.0, 45.0)[nivel]
    if ano_de(item):
        dif = abs(ano_de(item) - ano)
        pontos += {0: 38, 1: 28, 2: 14}.get(dif, -min(45, dif * 4))
    return pontos + min(10.0, float(item.get("popularity") or 0) * 0.2), nivel


def procurar(tmdb: TMDB, filme: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str], dict[str, Any] | None]:
    """Busca pelo título. Devolve os detalhes do filme casado e o que conferir nele; sem casamento seguro,
    None e os detalhes do melhor candidato, como sugestão."""
    ano = int(filme["ano"])
    buscas = consultas(filme)
    alvos = {normalizar(t) for t, _ in buscas} - {""}
    achados: dict[int, dict[str, Any]] = {}
    # Com o ano primeiro; sem ele (o TMDB pode ter outra data de lançamento) só se nada bateu
    for titulo, com_ano, idioma in [(t, True, i) for t, i in buscas] + [(t, False, i) for t, i in buscas]:
        for item in tmdb.buscar(titulo, ano if com_ano else None, idioma):
            achados.setdefault(int(item["id"]), item)
        if any(nota(i, alvos, ano)[1] == 2 and ano_de(i) == ano for i in achados.values()):
            break

    fichas = sobrenomes(filme["diretor"])
    melhor: tuple[float, bool, str, int, dict[str, Any], dict[str, Any]] | None = None
    candidatos = sorted(((*nota(i, alvos, ano), i) for i in achados.values()), key=lambda c: -c[0])
    for base, nivel, item in candidatos[:6]:
        det = tmdb.detalhes("movie", int(item["id"]))
        pessoas = diretores(det)
        nomes = [n for p in pessoas for n in tmdb.nomes_latinos(p) if normalizar(n)]
        casou = casa_diretor(fichas, nomes)
        # Diretor que o TMDB só tem em outra escrita (増村保造, Кіра Муратова) não conta a favor nem contra
        final = base + (82 if casou else -25 if nomes else 0)
        if melhor is None or final > melhor[0]:
            diretor = "latino" if nomes else "outra escrita" if pessoas else "nenhum"
            melhor = (final, casou, diretor, nivel, item, det)
        if casou and base >= 58:
            break
    if melhor is None:
        return None, [], None
    _, casou, diretor, nivel, item, det = melhor
    dif = abs(ano_de(item) - ano) if ano_de(item) else 99
    titulo_latino = any(normalizar(item.get(k)) for k in ("title", "original_title"))
    if casou:
        return det, ["outro ano"] if dif > 1 else [], None
    # Outro diretor no TMDB: só a sugestão, mesmo com o título igual (Spirtokouto e o Matchbox australiano)
    if diretor == "latino":
        return None, [], det
    if nivel == 2 and dif <= 1:
        return det, ["sem diretor no TMDB"] if diretor == "nenhum" else [], None
    if diretor == "outra escrita" and dif == 0 and (nivel == 1 or not titulo_latino):
        # Diretor só em outra escrita no TMDB (armênio, árabe) e título que não é igual: fica o ano, com aviso
        return det, ["título parecido" if titulo_latino else "título em outra escrita",
                     "diretor só em outra escrita no TMDB"], None
    return None, [], det


def casar(tmdb: TMDB, filme: dict[str, Any], antiga: dict[str, Any] | None) -> tuple[
        str, dict[str, Any] | None, list[str], dict[str, Any] | None]:
    """(tipo, detalhes, o que conferir, sugestão): pelo tmdb_id posto no filme, pelo imdb_id, pelo casamento
    que já está no cache (filme pedido de novo) ou, por fim, pela busca."""
    tid = int(filme["tmdb_id"]) if filme.get("tmdb_id") else None
    imdb = id_imdb(filme.get("imdb_id"))
    if not tid and imdb:
        achado = tmdb.por_imdb(imdb)
        if achado is None:
            return "movie", None, [], None
        return achado[0], tmdb.detalhes(*achado), [], None
    tid = tid or (antiga or {}).get("tmdb_id")
    if tid:
        tipo = filme.get("tmdb_tipo") or ""
        # O tipo "tv" pode estar só no cache (Welt am Draht)
        if not tipo and antiga and antiga.get("tmdb_id") == tid:
            tipo = antiga.get("tmdb_tipo") or ""
        tipo = tipo or "movie"
        return tipo, tmdb.detalhes(tipo, int(tid)), [], None
    det, conferir, sugestao = procurar(tmdb, filme)
    return "movie", det, conferir, sugestao


def escolher(backdrops: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Os 3 melhores frames: sem texto (sem idioma) primeiro, com 600 px ou mais e proporção de cinema, e
    então pelos votos e pela largura."""
    largos = [b for b in backdrops if (b.get("width") or 0) >= 600] or backdrops

    def chave(b: dict[str, Any]) -> tuple[bool, bool, float]:
        votos = float(b.get("vote_average") or 0) * (1 + min(int(b.get("vote_count") or 0), 15) * 0.05)
        return (b.get("iso_639_1") is None, 1.30 <= float(b.get("aspect_ratio") or 0) <= 2.70,
                votos + (b.get("width") or 0) / 1000)

    escolhidos: list[dict[str, Any]] = []
    for b in sorted(largos, key=chave, reverse=True):
        if b.get("file_path") and all(b["file_path"] != e["file_path"] for e in escolhidos):
            escolhidos.append(b)
    return escolhidos[:3]


def sinopse_de(det: dict[str, Any]) -> tuple[str, str | None]:
    """pt-BR (o overview já vem nesse idioma), depois pt-PT, francês e inglês, e então qualquer pt, fr ou en."""
    if (det.get("overview") or "").strip():
        return det["overview"].strip(), "pt-BR"
    por_idioma: dict[str, str] = {}
    for tr in (det.get("translations") or {}).get("translations") or []:
        texto = ((tr.get("data") or {}).get("overview") or "").strip()
        if texto:
            por_idioma.setdefault(f"{tr.get('iso_639_1')}-{tr.get('iso_3166_1')}", texto)
    for codigo in ("pt-BR", "pt-PT", "fr-FR", "en-US"):
        if codigo in por_idioma:
            return por_idioma[codigo], codigo
    for prefixo in ("pt-", "fr-", "en-"):
        for codigo, texto in por_idioma.items():
            if codigo.startswith(prefixo):
                return texto, codigo
    return "", None


def entrada(tmdb: TMDB, tipo: str, det: dict[str, Any], antiga: dict[str, Any] | None,
            imdb: str | None) -> dict[str, Any]:
    tv = tipo == "tv"
    tid = int(det["id"])
    mesma = bool(antiga) and antiga.get("tmdb_id") == tid
    if mesma:
        # O mesmo filme de antes: os frames escolhidos e os recusados ficam, cada um na sua posição
        backdrops = antiga.get("backdrops") or []
    else:
        backdrops = [{k: b.get(k) for k in ("file_path", "width", "height", "iso_639_1")}
                     for b in escolher(tmdb.frames(tipo, tid, det.get("original_language")))]
    if tv:
        episodio = (det.get("episode_run_time") or [0])[0]
        duracao = episodio * (det.get("number_of_episodes") or 1) or None
    else:
        duracao = det.get("runtime") or None
    sinopse, idioma = sinopse_de(det)
    nova = {
        "tmdb_id": tid,
        "imdb_id": imdb or ((det.get("external_ids") or {}).get("imdb_id") if tv else det.get("imdb_id")) or None,
        "tmdb_title": det.get("name" if tv else "title"),
        "tmdb_original_title": det.get("original_name" if tv else "original_title"),
        "original_language": det.get("original_language"),
        "release_date": det.get("first_air_date" if tv else "release_date"),
        "runtime": duracao or (antiga.get("runtime") if mesma else None),
        "tmdb_directors": [p.get("name") for p in diretores(det)],
        "sinopse": sinopse,
        "sinopse_idioma": idioma,
        "backdrops": backdrops,
    }
    if tv:
        nova["tmdb_tipo"] = "tv"
    return nova


def baixar_frames(tmdb: TMDB, filme: dict[str, Any], pasta: Path, nova: dict[str, Any], id_antigo: int | None) -> int:
    """Baixa os frames do cache que faltam no disco e devolve quantos baixou."""
    dir_filme = pasta / filme["slug"]
    recusados = pasta / "_recusados" / filme["slug"]
    if id_antigo and id_antigo != nova["tmdb_id"]:
        # Casamento corrigido: os frames do filme errado vão para _recusados, como os outros recusados
        for velho in sorted(dir_filme.glob("0[1-3].*")):
            recusados.mkdir(parents=True, exist_ok=True)
            velho.replace(recusados / f"tmdb{id_antigo}-{velho.name}")
        if any(dir_filme.glob("x*")):
            print("  ! os frames extras (x1-...) vieram com o casamento antigo: confira")
    elif len(collect_local_frames(filme, pasta)) >= 3:
        return 0
    baixados = 0
    for pos, b in enumerate((nova.get("backdrops") or [])[:3], start=1):
        if not b.get("file_path"):
            continue
        destino = dir_filme / f"{pos:02d}{Path(b['file_path']).suffix.lower() or '.jpg'}"
        # Já no disco, ou recusado à mão (movido para _recusados sem mexer no cache)
        if destino.exists() or any(recusados.glob(f"tmdb-{pos:02d}.*")):
            continue
        try:
            tmdb.baixar(b["file_path"], destino)
            baixados += 1
        except (tmdb.requests.RequestException, OSError) as exc:
            print(f"  ! o frame {pos} não baixou ({type(exc).__name__})", file=sys.stderr)
    return baixados


def gravar(cache: dict[str, Any]) -> None:
    # Arquivo temporário e troca: uma interrupção no meio não estraga o cache inteiro
    temp = CACHE_TMDB.with_name(CACHE_TMDB.name + ".tmp")
    with temp.open("w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(cache, ensure_ascii=False, indent=2) + "\n")
    os.replace(temp, CACHE_TMDB)


def main() -> None:
    # Títulos como "Żuławski" quebram o print quando a saída vai para arquivo em cp1252
    for fluxo in (sys.stdout, sys.stderr):
        if isinstance(fluxo, io.TextIOWrapper):
            fluxo.reconfigure(encoding="utf-8", errors="replace")
    confs: dict[str, dict[str, Any]] = {str(c["id"]): c for c in COLECOES}
    ap = argparse.ArgumentParser(description="Busca no TMDB os filmes que faltam no cache_tmdb.json e baixa os frames.")
    ap.add_argument("--acervos", nargs="+", metavar="ID", help=f"só estes acervos ({', '.join(confs)})")
    ap.add_argument("--filmes", nargs="+", metavar="ACERVO/FILME",
                    help="refaz estes filmes no mesmo casamento, pelo número ou pelo slug (mu/025)")
    ap.add_argument("--sem-frames", action="store_true", help="só os dados, sem baixar imagens")
    args = ap.parse_args()

    pedidos: dict[str, set[str]] = {}
    for pedido in args.filmes or []:
        acervo, _, filme = pedido.partition("/")
        if acervo not in confs or not filme:
            raise SystemExit(f"Filme pedido sem acervo válido: {pedido} (use acervo/número, como mu/025)")
        pedidos.setdefault(acervo, set()).add(filme)
    ids = args.acervos or list(pedidos) or list(confs)
    if invalidos := [a for a in ids if a not in confs]:
        raise SystemExit(f"Acervo desconhecido: {', '.join(invalidos)} (há: {', '.join(confs)})")

    catalogo = json.loads(CATALOGO_FILMES.read_text(encoding="utf-8"))
    cache: dict[str, Any] = (json.loads(CACHE_TMDB.read_text(encoding="utf-8")) if CACHE_TMDB.exists()
                             else {"versao": 1, "acervos": {}})
    tmdb: TMDB | None = None
    mudou = salvo = buscados = baixados = 0
    conferir: list[str] = []
    sem_casamento: list[str] = []
    try:
        for aid in ids:
            cache_ac = cache["acervos"].setdefault(aid, {})
            pedidos_ac = pedidos.get(aid, set())
            vistos: set[str] = set()
            for filme in catalogo["acervos"][aid]["filmes"]:
                slug = filme["slug"]
                num = int(filme["id"])
                rotulo = f"{aid}/{num:03d} {filme['titulo_original']} ({filme['ano']})"
                antiga = cache_ac.get(slug)
                imdb = id_imdb(filme.get("imdb_id"))
                pedido = {slug, str(num), f"{num:03d}"} & pedidos_ac
                vistos |= pedido
                tid = int(filme["tmdb_id"]) if filme.get("tmdb_id") else None
                if filme.get("sem_tmdb"):
                    # Não existe no TMDB: não é buscado, senão casa com outro (Le Mort qui tue casava com o
                    # seriado Fantômas inteiro)
                    if antiga is None or antiga.get("tmdb_id") or antiga.get("imdb_id") != imdb:
                        cache_ac[slug] = {"tmdb_id": None, "imdb_id": imdb, "backdrops": []}
                        mudou += 1
                elif (pedido or antiga is None or not antiga.get("tmdb_id")
                      or (tid and antiga.get("tmdb_id") != tid)
                      or (not tid and imdb and antiga.get("imdb_id") != imdb)):
                    tmdb = tmdb or TMDB()
                    buscados += 1
                    print(f"{rotulo}: buscando no TMDB...")
                    try:
                        tipo, det, avisos, sugestao = casar(tmdb, filme, antiga)
                        nova = entrada(tmdb, tipo, det, antiga, imdb) if det is not None else None
                    except (LookupError, RuntimeError) as exc:
                        print(f"  ! {exc}; fica para a próxima vez", file=sys.stderr)
                        continue
                    if det is None or nova is None:
                        cache_ac[slug] = {"tmdb_id": None, "imdb_id": imdb, "backdrops": []}
                        if imdb:
                            motivo = f"o IMDb {imdb} não está no TMDB (se não estiver mesmo, marque \"sem_tmdb\": true)"
                        elif sugestao:
                            motivo = (f"talvez {descrever(sugestao)}; se for, ponha \"tmdb_id\": {sugestao['id']} "
                                      "no filme")
                        else:
                            motivo = "nada parecido no TMDB; ponha o \"imdb_id\" do filme"
                        print(f"  ! {motivo}")
                        sem_casamento.append(f"{rotulo}: {motivo}")
                    else:
                        cache_ac[slug] = nova
                        print(f"  {descrever(det)}")
                        if avisos:
                            conferir.append(f"{rotulo}, de {filme['diretor']}: {', '.join(avisos)} em {descrever(det)}")
                        if not args.sem_frames:
                            baixados += baixar_frames(tmdb, filme, Path(confs[aid]["frames"]), nova,
                                                      (antiga or {}).get("tmdb_id"))
                    mudou += 1
                atual = cache_ac.get(slug)
                if atual is not None and filme.get("duracao_min") and atual.get("runtime") != int(filme["duracao_min"]):
                    # O TMDB às vezes soma o seriado inteiro numa entrada só (Fantômas, 339 min) ou não tem a duração
                    atual["runtime"] = int(filme["duracao_min"])
                    mudou += 1
                if mudou - salvo >= 10:
                    gravar(cache)
                    salvo = mudou
            if faltam := pedidos_ac - vistos:
                print(f"! Não há em {aid}: {', '.join(sorted(faltam))}", file=sys.stderr)
    finally:
        if mudou > salvo:
            gravar(cache)

    if not buscados:
        print("Nada a buscar: todos os filmes já estão no cache." if not mudou else "Cache atualizado.")
        return
    print(f"\n{buscados} filme(s) buscado(s) no TMDB, {baixados} frame(s) baixado(s).")
    if conferir:
        print("\nPara conferir (se o casamento estiver errado, ponha o imdb_id no filme):")
        for linha in conferir:
            print(f"  {linha}")
    if sem_casamento:
        print("\nSem casamento (buscados de novo na próxima vez):")
        for linha in sem_casamento:
            print(f"  {linha}")


if __name__ == "__main__":
    main()
