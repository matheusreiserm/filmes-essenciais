#!/usr/bin/env python3
"""
Gerador de livro editorial (HTML + PDF) a partir de uma lista de filmes franceses em JSON.

Funcionalidades:
- Lê `filmes_franceses_250.json` (ou outro JSON com a mesma estrutura, via --input)
- Consulta a API do TMDB com desambiguação inteligente (título original + ano ±1 + diretor)
- Baixa até 3 frames (backdrops sem texto) em alta resolução por filme em `frames/<slug>/`
- Traz a sinopse do TMDB (pt-BR, senão pt-PT, francês ou inglês); um campo `sinopse` no JSON tem prioridade
- Mantém cache local em `cache_tmdb.json` (execuções futuras são rápidas e determinísticas)
- Permite sobrescrever/completar frames manualmente colocando imagens em `frames/<slug>/` ou `frames_manuais` no JSON
- Gera relatório `relatorio_faltantes.md` e `relatorio_faltantes.json` para filmes com menos de 3 frames no TMDB
- Monta um livro diagramado em HTML editorial e exporta para PDF via WeasyPrint

Requisitos:
    pip install requests
    (PDF: usa o WeasyPrint se estiver instalado; senão, o Edge ou o Chrome em modo headless)

Autenticação TMDB: cole a chave no arquivo `.env` ao lado deste script, na linha
    TMDB_API_KEY=...
Serve tanto a "API Key" (32 caracteres) quanto o "API Read Access Token" (começa com eyJ);
o script reconhece qual das duas é. TMDB_BEARER_TOKEN também é aceito.

Exemplos de uso:
    python gerar_livro_cinema_frances.py --limit 5
    python gerar_livro_cinema_frances.py
    python gerar_livro_cinema_frances.py --skip-download --layout single
    python gerar_livro_cinema_frances.py --page-size book --image-size original
"""

from __future__ import annotations

import argparse
import base64
import html
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
from collections import defaultdict
from pathlib import Path
from typing import Any

TMDB_API_BASE = "https://api.themoviedb.org/3"
TMDB_IMG_BASE = "https://image.tmdb.org/t/p"
VALID_IMG_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
# Arquivos de entrada e saída ficam ao lado do script, de onde quer que ele seja chamado
BASE_DIR = Path(__file__).resolve().parent
CATALOGO_FILMES = BASE_DIR / "catalogo_filmes.json"
CACHE_TMDB = BASE_DIR / "cache_tmdb.json"
_CATALOGO_CACHE: dict[tuple[Path, int], dict[str, Any]] = {}
_CACHE_TMDB_MEM: dict[tuple[Path, int], dict[str, Any]] = {}


def carregar_dados_acervo(caminho: Path, acervo_id: str | None = None) -> dict[str, Any]:
    """Lê os dados de um acervo (`livro` e `filmes`) do catálogo unificado
    (`catalogo_filmes.json`, via `acervos[acervo_id]`) ou de um JSON avulso de um único acervo."""
    caminho_res = caminho.resolve()
    chave = (caminho_res, caminho_res.stat().st_mtime_ns)
    bruto = _CATALOGO_CACHE.get(chave)
    if bruto is None:
        bruto = json.loads(caminho_res.read_text(encoding="utf-8"))
        _CATALOGO_CACHE.clear()
        _CATALOGO_CACHE[chave] = bruto
    if isinstance(bruto, dict) and "acervos" in bruto:
        if not acervo_id:
            raise SystemExit(f"{caminho.name} é um catálogo unificado; informe o id do acervo.")
        acervos = bruto["acervos"]
        if acervo_id not in acervos:
            raise SystemExit(f"Acervo '{acervo_id}' não encontrado em {caminho.name}.")
        return acervos[acervo_id]
    return bruto


def carregar_cache_tmdb(caminho: Path, acervo_id: str | None = None) -> dict[str, Any]:
    """Lê o cache TMDB de um acervo a partir do `cache_tmdb.json` unificado (`acervos[acervo_id]`)
    ou de um arquivo de cache avulso de acervo único."""
    if not caminho.exists():
        return {}
    caminho_res = caminho.resolve()
    chave = (caminho_res, caminho_res.stat().st_mtime_ns)
    bruto = _CACHE_TMDB_MEM.get(chave)
    if bruto is None:
        bruto = json.loads(caminho_res.read_text(encoding="utf-8"))
        _CACHE_TMDB_MEM.clear()
        _CACHE_TMDB_MEM[chave] = bruto
    if isinstance(bruto, dict) and "acervos" in bruto:
        if not acervo_id:
            raise SystemExit(f"{caminho.name} é um cache TMDB unificado; informe o id do acervo.")
        return dict(bruto["acervos"].get(acervo_id) or {})
    return dict(bruto) if isinstance(bruto, dict) else {}


def salvar_cache_tmdb(caminho: Path, cache: dict[str, Any], acervo_id: str | None = None) -> None:
    """Grava o cache TMDB de forma atômica, preservando os demais acervos no `cache_tmdb.json` unificado."""
    caminho.parent.mkdir(parents=True, exist_ok=True)
    existente: dict[str, Any] | None = None
    if caminho.exists():
        try:
            existente = json.loads(caminho.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            existente = None
    eh_unificado = bool(
        acervo_id and (
            (isinstance(existente, dict) and "acervos" in existente)
            or (existente is None and caminho.name == CACHE_TMDB.name)
        )
    )
    if eh_unificado:
        bruto = existente if isinstance(existente, dict) and "acervos" in existente else {"versao": 1, "acervos": {}}
        bruto["acervos"][acervo_id] = cache
        payload = bruto
    else:
        payload = cache
    tmp = caminho.with_name(caminho.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(caminho)
    _CACHE_TMDB_MEM.clear()


def load_dotenv_file(dotenv_path: Path = BASE_DIR / ".env") -> None:
    """Carrega variáveis simples de um arquivo .env sem dependências externas."""
    if not dotenv_path.exists():
        return
    # utf-8-sig: o Bloco de Notas pode gravar o .env com BOM
    for raw_line in dotenv_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()
    return text


def director_surnames(director_str: str) -> list[str]:
    parts = re.split(r"\s+e\s+|,|/|&", director_str)
    surnames = []
    for part in parts:
        tokens = [t for t in normalize_text(part).split() if len(t) > 1]
        if tokens:
            surnames.append(tokens[-1])
    return surnames


class TMDBClient:
    def __init__(self, api_key: str | None, bearer_token: str | None, delay: float = 0.20) -> None:
        try:
            import requests
        except ImportError as exc:
            raise SystemExit(
                "Erro: a biblioteca 'requests' não está instalada. Instale com: pip install requests"
            ) from exc

        api_key = (api_key or "").strip() or None
        bearer_token = (bearer_token or "").strip() or None
        # O Read Access Token é um JWT (começa com "eyJ"); se foi colado como API Key, vira Bearer
        if api_key and not bearer_token and api_key.startswith("eyJ"):
            api_key, bearer_token = None, api_key

        if not api_key and not bearer_token:
            raise SystemExit(
                f"Erro: chave do TMDB não encontrada. Cole-a em {BASE_DIR / '.env'}, na linha TMDB_API_KEY=...\n"
                "A chave fica em: https://www.themoviedb.org/settings/api"
            )

        self.requests = requests
        self.api_key = api_key
        self.bearer_token = bearer_token
        self.delay = delay
        self.session = requests.Session()
        self.session.headers.update({"Accept": "application/json", "User-Agent": "FrenchCinemaBookBuilder/1.0"})
        if bearer_token:
            self.session.headers.update({"Authorization": f"Bearer {bearer_token}"})

    def _get(self, path: str, params: dict[str, Any] | None = None, max_retries: int = 4) -> dict[str, Any]:
        url = f"{TMDB_API_BASE}{path}"
        query = dict(params or {})
        if self.api_key and not self.bearer_token:
            query["api_key"] = self.api_key

        for attempt in range(1, max_retries + 1):
            time.sleep(self.delay)
            try:
                resp = self.session.get(url, params=query, timeout=25)
            except self.requests.RequestException as exc:
                if attempt == max_retries:
                    raise
                print(f"  [rede] {type(exc).__name__}; nova tentativa em {attempt * 3}s...", file=sys.stderr)
                time.sleep(attempt * 3)
                continue
            if resp.status_code == 401:
                raise SystemExit(
                    "Erro: o TMDB recusou a chave (401). Confira o valor colado em "
                    f"{BASE_DIR / '.env'} (sem espaços nem aspas sobrando)."
                )
            if resp.status_code == 429:
                wait = int(resp.headers.get("Retry-After", attempt * 2))
                print(f"  [TMDB 429] Aguardando {wait}s...", file=sys.stderr)
                time.sleep(wait)
                continue
            if resp.status_code >= 500 and attempt < max_retries:
                time.sleep(attempt * 1.5)
                continue
            resp.raise_for_status()
            return resp.json()
        raise RuntimeError(f"Falha ao consultar TMDB após {max_retries} tentativas: {path}")

    def search_movie(self, query: str, year: int | None = None, language: str = "fr-FR") -> list[dict[str, Any]]:
        params: dict[str, Any] = {"query": query, "include_adult": "false", "language": language}
        if year is not None:
            params["year"] = year
        data = self._get("/search/movie", params=params)
        return data.get("results", [])

    def get_details(self, movie_id: int) -> dict[str, Any]:
        return self._get(
            f"/movie/{movie_id}",
            params={"language": "pt-BR", "append_to_response": "credits,translations"},
        )

    def get_images(self, movie_id: int) -> dict[str, Any]:
        return self._get(
            f"/movie/{movie_id}/images",
            params={"include_image_language": "null,fr,en,it"},
        )

    def download_image(self, file_path: str, dest: Path, size: str = "w1280", max_retries: int = 3) -> Path:
        url = f"{TMDB_IMG_BASE}/{size}{file_path}"
        for attempt in range(1, max_retries + 1):
            try:
                resp = self.session.get(url, timeout=40)
                resp.raise_for_status()
                break
            except self.requests.RequestException:
                if attempt == max_retries:
                    raise
                time.sleep(attempt * 3)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(resp.content)
        return dest


def resolve_tmdb_movie(client: TMDBClient, filme: dict[str, Any]) -> dict[str, Any] | None:
    """Encontra e valida o filme correto no TMDB usando título original, ano e diretor."""
    pinned_id = filme.get("tmdb_id")
    if pinned_id:
        details = client.get_details(int(pinned_id))
        return details

    target_orig = normalize_text(filme["titulo_original"])
    target_pt = normalize_text(filme["titulo_pt"])
    target_year = int(filme["ano"])
    target_surnames = director_surnames(filme["diretor"])

    # Coleta candidatos com várias estratégias de busca
    candidates_by_id: dict[int, dict[str, Any]] = {}
    # Reticências no fim ("..." no JSON, "…" no TMDB) fazem a busca não achar nada
    query_orig = re.sub(r"\s*(\.{2,}|…)\s*$", "", filme["titulo_original"]).strip() or filme["titulo_original"]
    searches = [
        (query_orig, target_year, "fr-FR"),
        (query_orig, None, "fr-FR"),
    ]
    if normalize_text(filme["titulo_pt"]) != target_orig:
        searches.append((filme["titulo_pt"], target_year, "pt-BR"))

    for query, year, lang in searches:
        for item in client.search_movie(query, year=year, language=lang):
            mid = item.get("id")
            if mid and mid not in candidates_by_id:
                candidates_by_id[mid] = item
        # Se já há um candidato excelente na primeira busca, economiza chamadas
        if year is not None and any(
            normalize_text(item.get("original_title", "")) == target_orig
            and (item.get("release_date") or "")[:4] == str(target_year)
            for item in candidates_by_id.values()
        ):
            break

    if not candidates_by_id:
        # A busca do TMDB falha com títulos longos cheios de vírgulas: tenta o começo do título
        parts = query_orig.split(",")
        for i in range(len(parts) - 1, 0, -1):
            prefix = ",".join(parts[:i]).strip()
            if len(prefix) < 8:
                break
            results = client.search_movie(prefix, year=None, language="fr-FR")
            for item in results:
                if item.get("id"):
                    candidates_by_id.setdefault(item["id"], item)
            if results:
                break

    if not candidates_by_id:
        return None

    # Pré-pontuação antes de checar créditos
    scored: list[tuple[float, dict[str, Any]]] = []
    for item in candidates_by_id.values():
        score = 0.0
        orig = normalize_text(item.get("original_title", ""))
        title = normalize_text(item.get("title", ""))
        rdate = item.get("release_date") or ""
        item_year = int(rdate[:4]) if len(rdate) >= 4 and rdate[:4].isdigit() else 0

        if orig == target_orig or title == target_orig:
            score += 45
        elif orig and (target_orig in orig or orig in target_orig):
            score += 20
        elif title == target_pt:
            score += 25

        if item_year:
            diff = abs(item_year - target_year)
            if diff == 0:
                score += 35
            elif diff == 1:
                score += 24
            elif diff == 2:
                score += 10
            else:
                score -= min(40, diff * 3)

        if item.get("original_language") == "fr":
            score += 15
        elif item.get("original_language") in {"it", "en", "de"}:
            score += 4

        score += min(10.0, float(item.get("popularity", 0)) * 0.25)
        scored.append((score, item))

    scored.sort(key=lambda x: x[0], reverse=True)

    # Validação de diretor nos top 4 candidatos
    best_details: dict[str, Any] | None = None
    best_final_score = -999.0

    for base_score, cand in scored[:4]:
        details = client.get_details(int(cand["id"]))
        crew = (details.get("credits") or {}).get("crew") or []
        directors = [
            normalize_text(person.get("name", ""))
            for person in crew
            if person.get("job") == "Director"
        ]
        director_bonus = 0.0
        if any(sn in d for sn in target_surnames for d in directors):
            director_bonus = 70.0
        elif directors:
            director_bonus = -25.0

        final_score = base_score + director_bonus
        if final_score > best_final_score:
            best_final_score = final_score
            best_details = details

        # Match inequívoco
        if director_bonus > 0 and base_score >= 65:
            break

    return best_details


def pick_overview(details: dict[str, Any]) -> tuple[str, str | None]:
    """Sinopse do TMDB: pt-BR (o overview já vem nesse idioma), depois pt-PT, francês e inglês."""
    overview = (details.get("overview") or "").strip()
    if overview:
        return overview, "pt-BR"
    by_lang: dict[str, str] = {}
    for tr in (details.get("translations") or {}).get("translations") or []:
        text = ((tr.get("data") or {}).get("overview") or "").strip()
        if text:
            by_lang.setdefault(f"{tr.get('iso_639_1')}-{tr.get('iso_3166_1')}", text)
    for code in ("pt-BR", "pt-PT", "fr-FR", "en-US"):
        if code in by_lang:
            return by_lang[code], code
    for prefix in ("pt-", "fr-", "en-"):
        for code, text in by_lang.items():
            if code.startswith(prefix):
                return text, code
    return "", None


_LATIN_NAMES: dict[int, list[str]] = {}


def director_latin_names(client: TMDBClient, person: dict[str, Any]) -> list[str]:
    """Nomes do diretor em letras latinas. Quando o TMDB só tem o nome em outra escrita
    (衣笠貞之助, Андрей Тарковский), busca as outras grafias da pessoa (also_known_as),
    onde costuma estar a transliteração."""
    name = person.get("name") or ""
    if normalize_text(name):
        return [name]
    pid = person.get("id")
    if not pid:
        return []
    if pid not in _LATIN_NAMES:
        try:
            data = client._get(f"/person/{int(pid)}")
        except client.requests.RequestException:
            return []
        _LATIN_NAMES[pid] = [n for n in (data.get("also_known_as") or []) if normalize_text(n)]
    return _LATIN_NAMES[pid]


def clean_overview(text: str) -> str:
    """Tira resíduos comuns das sinopses do TMDB, como a classificação etária "(e 16 - Estimado 16 Anos)"
    ou "(e Livre - Estimado Livre)"."""
    text = re.sub(r"\s*\(\s*e\s+[^()]*?-\s*Estimado\b[^()]*\)\.?\s*$", "", text, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", text).strip()


def pick_best_backdrops(
    images_payload: dict[str, Any],
    count: int = 3,
    strict_textless: bool = False,
) -> list[dict[str, Any]]:
    """Seleciona os melhores frames (backdrops) priorizando imagens limpas sem texto."""
    backdrops = images_payload.get("backdrops") or []
    if not backdrops:
        return []

    def quality_key(img: dict[str, Any]) -> tuple[int, int, float, int]:
        is_textless = 1 if img.get("iso_639_1") is None else 0
        width = int(img.get("width") or 0)
        aspect = float(img.get("aspect_ratio") or 0.0)
        good_aspect = 1 if 1.30 <= aspect <= 2.70 else 0
        votes = int(img.get("vote_count") or 0)
        avg = float(img.get("vote_average") or 0.0)
        return (is_textless, good_aspect, avg * (1 + min(votes, 15) * 0.05) + (width / 1000.0), width)

    filtered = [b for b in backdrops if int(b.get("width") or 0) >= 600]
    if not filtered:
        filtered = list(backdrops)

    textless = [b for b in filtered if b.get("iso_639_1") is None]
    tagged = [b for b in filtered if b.get("iso_639_1") is not None]

    textless.sort(key=quality_key, reverse=True)
    tagged.sort(key=quality_key, reverse=True)

    pool = textless if strict_textless else (textless + tagged)

    selected: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for img in pool:
        fp = img.get("file_path")
        if fp and fp not in seen_paths:
            seen_paths.add(fp)
            selected.append(img)
            if len(selected) >= count:
                break
    return selected


def collect_local_frames(filme: dict[str, Any], frames_dir: Path) -> list[Path]:
    """Recolhe frames manuais declarados no JSON ou presentes em frames/<slug>/."""
    found: list[Path] = []

    for manual_path in filme.get("frames_manuais") or []:
        p = Path(manual_path)
        if p.exists() and p.is_file():
            found.append(p)

    slug_dir = frames_dir / filme["slug"]
    if slug_dir.exists() and slug_dir.is_dir():
        disk_imgs = sorted(
            [p for p in slug_dir.iterdir() if p.is_file() and p.suffix.lower() in VALID_IMG_EXTS],
            key=lambda p: p.name.lower(),
        )
        for p in disk_imgs:
            if p not in found:
                found.append(p)

    return found[:3]


def sync_movie_assets(
    filmes: list[dict[str, Any]],
    frames_dir: Path,
    cache_path: Path,
    image_size: str,
    skip_download: bool,
    force_download: bool,
    refresh_cache: bool,
    strict_textless: bool,
    resolver=None,
    client_class=None,
    acervo_id: str | None = None,
) -> tuple[dict[str, Any], dict[str, list[Path]], list[dict[str, Any]]]:
    """Sincroniza metadados do TMDB e baixa até 3 frames por filme.

    `resolver` e `client_class` permitem a outro acervo (o japonês) usar sua própria busca
    e seu próprio cliente do TMDB com este mesmo motor."""
    resolver = resolver or resolve_tmdb_movie
    client_class = client_class or TMDBClient
    cache: dict[str, Any] = {}
    if cache_path.exists() and not refresh_cache:
        cache = carregar_cache_tmdb(cache_path, acervo_id)

    client: TMDBClient | None = None
    if not skip_download:
        load_dotenv_file()
        client = client_class(
            api_key=os.environ.get("TMDB_API_KEY"),
            bearer_token=os.environ.get("TMDB_BEARER_TOKEN"),
        )

    frames_by_slug: dict[str, list[Path]] = {}
    missing_report: list[dict[str, Any]] = []

    total = len(filmes)
    for idx, filme in enumerate(filmes, start=1):
        slug = filme["slug"]
        local_frames = collect_local_frames(filme, frames_dir)
        cached_entry = cache.get(slug)

        if not skip_download and client is not None:
            # Filme que não existe no TMDB ("sem_tmdb": true no JSON, com o "imdb_id" dele): não é buscado,
            # senão casa com outro (Le Mort qui tue casava com o seriado Fantômas inteiro)
            if filme.get("sem_tmdb") and (cached_entry is None or cached_entry.get("tmdb_id")):
                cached_entry = {"tmdb_id": None, "imdb_id": filme.get("imdb_id"), "backdrops": []}
                cache[slug] = cached_entry
                salvar_cache_tmdb(cache_path, cache, acervo_id)
            # Um tmdb_id fixado à mão no JSON corrige um casamento errado já gravado no cache
            pinned_id = filme.get("tmdb_id")
            id_changed = bool(
                pinned_id and cached_entry is not None and cached_entry.get("tmdb_id") != int(pinned_id)
            )
            # Filme gravado como "não encontrado" é buscado de novo a cada execução
            not_found = cached_entry is not None and not cached_entry.get("tmdb_id") and not filme.get("sem_tmdb")
            need_metadata = cached_entry is None or refresh_cache or id_changed or not_found
            if filme.get("sem_tmdb"):
                need_metadata = False
            redownload = force_download or id_changed
            need_frames = redownload or len(local_frames) < 3

            if need_metadata:
                print(f"[{idx:03d}/{total:03d}] Buscando no TMDB: {filme['titulo_original']} ({filme['ano']})...")
                try:
                    details = resolver(client, filme)
                    images_payload = client.get_images(int(details["id"])) if details else None
                except client.requests.RequestException as exc:
                    # Falha de rede ou do TMDB: não grava no cache, para tentar de novo na próxima execução
                    print(f"  ! Falha ao consultar o TMDB ({exc}); filme pulado nesta execução.", file=sys.stderr)
                    frames_by_slug[slug] = local_frames
                    missing_report.append(missing_entry(filme, frames_dir, local_frames, cached_entry))
                    continue
                if details:
                    tmdb_id = int(details["id"])
                    picked = pick_best_backdrops(images_payload, count=3, strict_textless=strict_textless)
                    crew = (details.get("credits") or {}).get("crew") or []
                    tmdb_directors = [p.get("name") for p in crew if p.get("job") == "Director"]
                    sinopse, sinopse_idioma = pick_overview(details)
                    cached_entry = {
                        "tmdb_id": tmdb_id,
                        "imdb_id": details.get("imdb_id"),
                        "tmdb_title": details.get("title"),
                        "tmdb_original_title": details.get("original_title"),
                        "original_language": details.get("original_language"),
                        "release_date": details.get("release_date"),
                        "runtime": details.get("runtime"),
                        "tmdb_directors": tmdb_directors,
                        "sinopse": sinopse,
                        "sinopse_idioma": sinopse_idioma,
                        "backdrops": [
                            {
                                "file_path": b.get("file_path"),
                                "width": b.get("width"),
                                "height": b.get("height"),
                                "iso_639_1": b.get("iso_639_1"),
                            }
                            for b in picked
                        ],
                    }
                else:
                    print(f"  ! Não encontrado no TMDB: {filme['titulo_original']} ({filme['ano']})", file=sys.stderr)
                    cached_entry = {"tmdb_id": None, "backdrops": []}

                cache[slug] = cached_entry
                salvar_cache_tmdb(cache_path, cache, acervo_id)

            elif cached_entry.get("tmdb_id") and "sinopse" not in cached_entry:
                # Cache gravado antes das sinopses: completa só a sinopse, sem refazer a busca
                print(f"[{idx:03d}/{total:03d}] Sinopse no TMDB: {filme['titulo_original']} ({filme['ano']})...")
                try:
                    details = client.get_details(int(cached_entry["tmdb_id"]))
                except client.requests.RequestException as exc:
                    print(f"  ! Falha ao buscar a sinopse ({exc}); fica para a próxima execução.", file=sys.stderr)
                else:
                    cached_entry["sinopse"], cached_entry["sinopse_idioma"] = pick_overview(details)
                    salvar_cache_tmdb(cache_path, cache, acervo_id)

            if need_frames and cached_entry and cached_entry.get("backdrops"):
                slug_dir = frames_dir / slug
                slug_dir.mkdir(parents=True, exist_ok=True)
                backdrops = cached_entry["backdrops"]
                for frame_idx, bd in enumerate(backdrops[:3], start=1):
                    fp = bd.get("file_path")
                    if not fp:
                        continue
                    ext = Path(fp).suffix.lower() or ".jpg"
                    dest = slug_dir / f"{frame_idx:02d}{ext}"
                    if dest.exists() and not redownload:
                        continue
                    try:
                        client.download_image(fp, dest, size=image_size)
                    except Exception as exc:
                        print(f"  ! Erro ao baixar frame {frame_idx} de {slug}: {exc}", file=sys.stderr)
                local_frames = collect_local_frames(filme, frames_dir)

        # Duração corrigida à mão ("duracao_min" no JSON): o TMDB às vezes soma o seriado inteiro numa
        # entrada só (Fantômas, 339 min) ou não tem duração. O livro, o catálogo e a busca de cópias em
        # domínio público leem a do cache
        if cached_entry is not None and filme.get("duracao_min") and cached_entry.get("runtime") != int(filme["duracao_min"]):
            cached_entry["runtime"] = int(filme["duracao_min"])
            cache[slug] = cached_entry
            salvar_cache_tmdb(cache_path, cache, acervo_id)

        frames_by_slug[slug] = local_frames

        if len(local_frames) < 3:
            missing_report.append(missing_entry(filme, frames_dir, local_frames, cached_entry))

    return cache, frames_by_slug, missing_report


def missing_entry(
    filme: dict[str, Any],
    frames_dir: Path,
    local_frames: list[Path],
    cached_entry: dict[str, Any] | None,
) -> dict[str, Any]:
    tmdb_id = (cached_entry or {}).get("tmdb_id")
    imdb_id = (cached_entry or {}).get("imdb_id")
    entry = {
        "id": filme["id"],
        "slug": filme["slug"],
        "titulo_pt": filme["titulo_pt"],
        "titulo_original": filme["titulo_original"],
    }
    if filme.get("titulo_en"):
        entry["titulo_en"] = filme["titulo_en"]
    return entry | {
        "ano": filme["ano"],
        "diretor": filme["diretor"],
        "frames_encontrados": len(local_frames),
        "frames_faltantes": 3 - len(local_frames),
        "pasta_local": str((frames_dir / filme["slug"]).as_posix()),
        "tmdb_url": f"https://www.themoviedb.org/movie/{tmdb_id}" if tmdb_id else None,
        "imdb_url": f"https://www.imdb.com/title/{imdb_id}/" if imdb_id else None,
    }


def image_to_src(img_path: Path, html_dir: Path, embed: bool) -> str:
    if embed:
        mime, _ = mimetypes.guess_type(str(img_path))
        mime = mime or "image/jpeg"
        b64 = base64.b64encode(img_path.read_bytes()).decode("ascii")
        return f"data:{mime};base64,{b64}"
    rel = os.path.relpath(img_path.resolve(), html_dir.resolve())
    return Path(rel).as_posix()


def build_css(page_size: str, layout: str, running_title: str) -> str:
    running_title = running_title.upper().replace("\\", "\\\\").replace('"', '\\"')
    page_dim = "170mm 240mm" if page_size == "book" else "A4"
    entry_break = "page-break-before: always; break-before: page;" if layout == "single" else "break-inside: avoid; margin-bottom: 14mm;"
    hero_height = "84mm" if layout == "single" else "52mm"
    sub_height = "48mm" if layout == "single" else "31mm"

    return f"""
@page {{
  size: {page_dim};
  margin: 16mm 15mm 18mm 15mm;
  @top-left {{
    content: "{running_title}";
    font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
    font-size: 7.5pt;
    letter-spacing: 0.14em;
    color: #64748b;
  }}
  @top-right {{
    content: string(chapter-title);
    font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
    font-size: 7.5pt;
    color: #64748b;
  }}
  @bottom-center {{
    content: counter(page);
    font-family: Georgia, "Times New Roman", serif;
    font-size: 9pt;
    color: #334155;
  }}
}}

@page :first {{
  margin: 0;
  @top-left {{ content: none; }}
  @top-right {{ content: none; }}
  @bottom-center {{ content: none; }}
}}

@page chapter {{
  margin: 0;
  @top-left {{ content: none; }}
  @top-right {{ content: none; }}
  @bottom-center {{ content: none; }}
}}

* {{
  box-sizing: border-box;
  /* Edge/Chrome omitem fundos na impressão sem isto */
  -webkit-print-color-adjust: exact;
  print-color-adjust: exact;
}}

body {{
  margin: 0;
  padding: 0;
  background: #f5f2eb;
  color: #16181d;
  font-family: Georgia, "Palatino Linotype", "Book Antiqua", serif;
  line-height: 1.55;
  -webkit-font-smoothing: antialiased;
}}

.book-shell {{
  max-width: 920px;
  margin: 0 auto;
  background: #ffffff;
  box-shadow: 0 20px 60px rgba(15, 23, 42, 0.12);
}}

@media print {{
  body {{ background: #ffffff; }}
  .book-shell {{ max-width: none; box-shadow: none; }}
  .screen-only {{ display: none !important; }}
}}

/* Capa */
.cover {{
  min-height: 100vh;
  background: linear-gradient(155deg, #0d1321 0%, #172033 55%, #1e1318 100%);
  color: #f8f5ee;
  padding: 24mm 18mm;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  position: relative;
  break-after: page;
}}

.tricolor {{
  display: flex;
  height: 4px;
  width: 90px;
  margin-bottom: 18px;
}}
.tricolor span:nth-child(1) {{ flex: 1; background: #2563eb; }}
.tricolor span:nth-child(2) {{ flex: 1; background: #f8fafc; }}
.tricolor span:nth-child(3) {{ flex: 1; background: #dc2626; }}

.cover-kicker {{
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
  text-transform: uppercase;
  letter-spacing: 0.24em;
  font-size: 9pt;
  color: #cbd5e1;
}}

.cover-title {{
  font-size: 38pt;
  line-height: 1.06;
  font-weight: 700;
  margin: 14px 0 18px 0;
  letter-spacing: -0.02em;
}}

.cover-subtitle {{
  font-size: 14pt;
  line-height: 1.45;
  color: #dbe4f0;
  max-width: 520px;
  font-style: italic;
}}

.cover-meta {{
  border-top: 1px solid rgba(248, 245, 238, 0.22);
  padding-top: 16px;
  display: flex;
  justify-content: space-between;
  gap: 20px;
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
  font-size: 8.5pt;
  color: #cbd5e1;
  letter-spacing: 0.06em;
}}

/* Sumário */
.toc-page {{
  padding: 18mm 16mm;
  break-after: page;
}}

.section-label {{
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
  text-transform: uppercase;
  letter-spacing: 0.2em;
  font-size: 8pt;
  color: #991b1b;
  margin-bottom: 6px;
}}

.toc-title {{
  font-size: 24pt;
  margin: 0 0 18px 0;
  padding-bottom: 10px;
  border-bottom: 2px solid #0f172a;
}}

.toc-part {{
  margin-top: 16px;
  margin-bottom: 8px;
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
  font-size: 9.5pt;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.1em;
  color: #1e293b;
}}

.toc-list {{
  list-style: none;
  margin: 0;
  padding: 0;
}}

.toc-item {{
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  border-bottom: 1px dotted #cbd5e1;
  padding: 6px 0;
  font-size: 10.5pt;
}}

.toc-item a {{
  color: #0f172a;
  text-decoration: none;
}}

.toc-count {{
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
  font-size: 8.5pt;
  color: #64748b;
  white-space: nowrap;
  margin-left: 12px;
}}

/* Abertura de capítulo */
.chapter-opener {{
  page: chapter;
  break-before: page;
  break-after: page;
  min-height: 100vh;
  background: #141923;
  color: #f8f5ee;
  padding: 28mm 18mm;
  display: flex;
  flex-direction: column;
  justify-content: center;
}}

.chapter-opener h2 {{
  string-set: chapter-title content();
  font-size: 26pt;
  line-height: 1.18;
  margin: 10px 0 14px 0;
}}

.chapter-part {{
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
  font-size: 8.5pt;
  text-transform: uppercase;
  letter-spacing: 0.22em;
  color: #93c5fd;
}}

.chapter-desc {{
  font-size: 12pt;
  line-height: 1.6;
  color: #cbd5e1;
  max-width: 480px;
  font-style: italic;
}}

/* Verbete de filme */
.movie-entry {{
  padding: 10mm 14mm;
  {entry_break}
}}

@media print {{
  .movie-entry {{
    padding: 0;
  }}
}}

.entry-header {{
  border-bottom: 2px solid #0f172a;
  padding-bottom: 8px;
  margin-bottom: 10px;
}}

.entry-topline {{
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
  font-size: 8pt;
  text-transform: uppercase;
  letter-spacing: 0.14em;
  color: #64748b;
  margin-bottom: 4px;
}}

.entry-number {{
  font-weight: 700;
  color: #991b1b;
  font-size: 10pt;
}}

.entry-title {{
  font-size: 20pt;
  line-height: 1.12;
  margin: 0;
  color: #0f172a;
}}

.entry-original {{
  font-size: 11.5pt;
  font-style: italic;
  color: #475569;
  margin-top: 3px;
}}

.entry-meta {{
  display: flex;
  flex-wrap: wrap;
  gap: 6px 16px;
  margin: 8px 0 12px 0;
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
  font-size: 9pt;
  color: #334155;
}}

.entry-meta strong {{
  color: #0f172a;
}}

/* Grade editorial de 3 frames */
.frames-grid {{
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-bottom: 12px;
}}

.frame-hero {{
  width: 100%;
  height: {hero_height};
  overflow: hidden;
  background: #0f172a;
  border-radius: 2px;
  position: relative;
}}

.frames-row {{
  display: flex;
  gap: 6px;
}}

.frame-sub {{
  flex: 1;
  height: {sub_height};
  overflow: hidden;
  background: #0f172a;
  border-radius: 2px;
  position: relative;
}}

.frame-hero img,
.frame-sub img {{
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}}

.frame-placeholder {{
  width: 100%;
  height: 100%;
  display: flex;
  flex-direction: column;
  justify-content: center;
  align-items: center;
  background: repeating-linear-gradient(
    -45deg,
    #f1f5f9,
    #f1f5f9 8px,
    #e2e8f0 8px,
    #e2e8f0 16px
  );
  color: #475569;
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
  font-size: 8pt;
  text-align: center;
  padding: 8px;
  border: 1px dashed #94a3b8;
}}

.frame-placeholder code {{
  font-size: 7pt;
  margin-top: 4px;
  color: #0f172a;
}}

.entry-review {{
  font-size: 10.8pt;
  line-height: 1.62;
  text-align: justify;
  color: #1e293b;
  margin: 0;
  padding-left: 10px;
  border-left: 3px solid #991b1b;
}}

.entry-synopsis {{
  margin-top: 12px;
  padding-left: 13px;
}}

.synopsis-label {{
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
  font-size: 7.5pt;
  text-transform: uppercase;
  letter-spacing: 0.16em;
  color: #64748b;
  margin-bottom: 3px;
}}

.entry-synopsis p {{
  margin: 0;
  font-size: 9.8pt;
  line-height: 1.55;
  text-align: justify;
  color: #334155;
}}

.credits {{
  margin-top: 10mm;
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
  font-size: 7.5pt;
  color: #64748b;
}}

/* Índice Remissivo */
.index-page {{
  padding: 14mm 14mm;
  break-before: page;
}}

.index-columns {{
  column-count: 2;
  column-gap: 10mm;
  font-size: 8.6pt;
  line-height: 1.48;
}}

.index-entry {{
  break-inside: avoid;
  margin-bottom: 4px;
}}

.index-entry a {{
  color: #0f172a;
  text-decoration: none;
}}

.index-meta {{
  color: #64748b;
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
  font-size: 7.8pt;
}}

/* Barra utilitária só para tela */
.screen-bar {{
  position: sticky;
  top: 0;
  z-index: 50;
  background: rgba(13, 19, 33, 0.94);
  color: #f8fafc;
  padding: 10px 18px;
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
  font-size: 13px;
}}

.screen-bar button {{
  background: #dc2626;
  color: #ffffff;
  border: none;
  padding: 7px 14px;
  border-radius: 4px;
  cursor: pointer;
  font-weight: 600;
}}
"""


def render_frame_box(
    frame_path: Path | None,
    slot_num: int,
    slug: str,
    title: str,
    html_dir: Path,
    embed: bool,
    css_class: str,
) -> str:
    if frame_path is not None and frame_path.exists():
        src = html.escape(image_to_src(frame_path, html_dir, embed))
        alt = html.escape(f"{title} — Frame {slot_num}")
        # Sem loading="lazy": o Edge/Chrome em headless pode imprimir o PDF antes de carregar as imagens
        return f'<div class="{css_class}"><img src="{src}" alt="{alt}"></div>'
    return (
        f'<div class="{css_class}"><div class="frame-placeholder">'
        f'<span>Frame {slot_num:02d} pendente</span>'
        f'<code>frames/{html.escape(slug)}/{slot_num:02d}.jpg</code>'
        f'</div></div>'
    )


def build_book_html(
    data: dict[str, Any],
    filmes: list[dict[str, Any]],
    cache: dict[str, Any],
    frames_by_slug: dict[str, list[Path]],
    html_path: Path,
    page_size: str,
    layout: str,
    embed_images: bool,
) -> str:
    livro = data["livro"]
    secoes = livro["secoes"]

    filmes_por_secao: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for f in filmes:
        filmes_por_secao[f["secao_id"]].append(f)

    # Sumário agrupado por parte
    parts_order: list[str] = []
    secoes_por_parte: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for sec in secoes:
        if not filmes_por_secao.get(sec["id"]):
            continue
        if sec["parte"] not in parts_order:
            parts_order.append(sec["parte"])
        secoes_por_parte[sec["parte"]].append(sec)

    toc_html_parts = []
    for parte in parts_order:
        toc_html_parts.append(f'<div class="toc-part">{html.escape(parte)}</div><ul class="toc-list">')
        for sec in secoes_por_parte[parte]:
            count = len(filmes_por_secao[sec["id"]])
            toc_html_parts.append(
                f'<li class="toc-item">'
                f'<a href="#sec-{html.escape(sec["id"])}">{html.escape(sec["titulo"])}</a>'
                f'<span class="toc-count">{count} filmes</span>'
                f'</li>'
            )
        toc_html_parts.append("</ul>")

    # Capítulos e verbetes
    body_blocks: list[str] = []
    chapter_num = 0
    for sec in secoes:
        sec_filmes = filmes_por_secao.get(sec["id"], [])
        if not sec_filmes:
            continue
        chapter_num += 1
        body_blocks.append(f"""
        <section class="chapter-opener" id="sec-{html.escape(sec['id'])}">
          <div class="tricolor"><span></span><span></span><span></span></div>
          <div class="chapter-part">{html.escape(sec['parte'])} &bull; Capítulo {chapter_num:02d}</div>
          <h2>{html.escape(sec['titulo'])}</h2>
          <p class="chapter-desc">{html.escape(sec['descricao'])}</p>
        </section>
        """)

        for filme in sec_filmes:
            slug = filme["slug"]
            frames = frames_by_slug.get(slug, [])
            f1 = frames[0] if len(frames) >= 1 else None
            f2 = frames[1] if len(frames) >= 2 else None
            f3 = frames[2] if len(frames) >= 3 else None

            meta_cached = cache.get(slug) or {}
            runtime = meta_cached.get("runtime")
            runtime_html = f'<span><strong>Duração:</strong> {runtime} min</span>' if runtime else ""

            orig_line = ""
            if filme["titulo_original"].strip().lower() != filme["titulo_pt"].strip().lower():
                orig_line = f'<div class="entry-original">{html.escape(filme["titulo_original"])}</div>'

            # A sinopse escrita no JSON tem prioridade sobre a do TMDB
            sinopse = (filme.get("sinopse") or "").strip()
            sinopse_idioma = "pt-BR"
            if not sinopse:
                sinopse = clean_overview(meta_cached.get("sinopse") or "")
                sinopse_idioma = meta_cached.get("sinopse_idioma") or ""
            synopsis_html = ""
            if sinopse:
                label = "Sinopse"
                lang_label = {"fr": "em francês", "en": "em inglês"}.get(sinopse_idioma[:2])
                if lang_label:
                    label += f" ({lang_label})"
                synopsis_html = (
                    f'<div class="entry-synopsis"><div class="synopsis-label">{label}</div>'
                    f'<p>{html.escape(sinopse)}</p></div>'
                )

            hero_box = render_frame_box(f1, 1, slug, filme["titulo_pt"], html_path.parent, embed_images, "frame-hero")
            sub_box_2 = render_frame_box(f2, 2, slug, filme["titulo_pt"], html_path.parent, embed_images, "frame-sub")
            sub_box_3 = render_frame_box(f3, 3, slug, filme["titulo_pt"], html_path.parent, embed_images, "frame-sub")

            body_blocks.append(f"""
            <article class="movie-entry" id="filme-{filme['id']:03d}">
              <header class="entry-header">
                <div class="entry-topline">
                  <span class="entry-number">#{filme['id']:03d}</span>
                  <span>{html.escape(sec['titulo'])}</span>
                </div>
                <h3 class="entry-title">{html.escape(filme['titulo_pt'])}</h3>
                {orig_line}
              </header>

              <div class="entry-meta">
                <span><strong>Ano:</strong> {filme['ano']}</span>
                <span><strong>Direção:</strong> {html.escape(filme['diretor'])}</span>
                {runtime_html}
                {f'<span><strong>Fotografia:</strong> {html.escape(filme["fotografia"])}</span>' if filme.get("fotografia") else ""}
              </div>

              <div class="frames-grid">
                {hero_box}
                <div class="frames-row">
                  {sub_box_2}
                  {sub_box_3}
                </div>
              </div>

              <p class="entry-review">{html.escape(filme['resenha'])}</p>
              {synopsis_html}
            </article>
            """)

    # Índice alfabético por título
    sorted_by_title = sorted(filmes, key=lambda x: normalize_text(x["titulo_pt"]))
    index_items = [
        f'<div class="index-entry">'
        f'<a href="#filme-{f["id"]:03d}"><strong>{html.escape(f["titulo_pt"])}</strong></a> '
        f'<span class="index-meta">({f["ano"]}, {html.escape(f["diretor"])}) — #{f["id"]:03d}</span>'
        f'</div>'
        for f in sorted_by_title
    ]

    css = build_css(page_size=page_size, layout=layout, running_title=livro["titulo"])
    anos = [int(f["ano"]) for f in filmes]

    return f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(livro['titulo'])}</title>
  <style>{css}</style>
</head>
<body>
  <div class="screen-bar screen-only">
    <span>{html.escape(livro['titulo'])} ({len(filmes)} filmes)</span>
    <button onclick="window.print()">Imprimir / Salvar em PDF</button>
  </div>

  <main class="book-shell">
    <section class="cover">
      <div>
        <div class="tricolor"><span></span><span></span><span></span></div>
        <div class="cover-kicker">Guia Ilustrado de Cinema Francês</div>
        <h1 class="cover-title">{html.escape(livro['titulo'])}</h1>
        <p class="cover-subtitle">{html.escape(livro['subtitulo'])}</p>
      </div>
      <div class="cover-meta">
        <span>{len(filmes)} FILMES &bull; 3 FRAMES POR OBRA</span>
        <span>{min(anos)} – {max(anos)}</span>
      </div>
    </section>

    <section class="toc-page">
      <div class="section-label">Navegação Editorial</div>
      <h2 class="toc-title">Sumário</h2>
      {''.join(toc_html_parts)}
    </section>

    {''.join(body_blocks)}

    <section class="index-page">
      <div class="section-label">Referência Rápida</div>
      <h2 class="toc-title">Índice Alfabético</h2>
      <div class="index-columns">
        {''.join(index_items)}
      </div>
      <p class="credits">Sinopses, frames e dados técnicos: The Movie Database (TMDB).
        Este livro usa a API do TMDB, mas não é endossado nem certificado pelo TMDB.</p>
    </section>
  </main>
</body>
</html>
"""


def write_missing_reports(
    missing_report: list[dict[str, Any]],
    output_dir: Path,
    heading: str = "Relatório de Frames Faltantes",
) -> None:
    json_out = output_dir / "relatorio_faltantes.json"
    md_out = output_dir / "relatorio_faltantes.md"

    json_out.write_text(json.dumps(missing_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    lines = [
        f"# {heading}",
        "",
        f"Total de filmes com menos de 3 frames: **{len(missing_report)}**",
        "",
        "Para completar manualmente, salve imagens como `01.jpg`, `02.jpg` ou `03.jpg` dentro da pasta indicada e rode novamente com `--skip-download`.",
        "",
    ]
    if not missing_report:
        lines.append("Todos os filmes possuem 3 frames completos.")
    else:
        lines.append("| # | Filme | Ano | Encontrados | Pasta local | Links |")
        lines.append("|---:|---|---:|---:|---|---|")
        for item in missing_report:
            links = []
            if item["tmdb_url"]:
                links.append(f"[TMDB]({item['tmdb_url']})")
            if item["imdb_url"]:
                links.append(f"[IMDb]({item['imdb_url']})")
            link_str = " / ".join(links) if links else "—"
            lines.append(
                f"| {item['id']:03d} | {item['titulo_pt']} (*{item['titulo_original']}*) "
                f"| {item['ano']} | {item['frames_encontrados']}/3 "
                f"| `{item['pasta_local']}` | {link_str} |"
            )

    md_out.write_text("\n".join(lines) + "\n", encoding="utf-8")


def find_chromium() -> Path | None:
    """Localiza o Edge ou o Chrome para imprimir o PDF quando o WeasyPrint não está disponível."""
    candidates = [
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
    ]
    for name in ("msedge", "chrome", "google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))
    return next((c for c in candidates if c.is_file()), None)


def export_pdf_chromium(browser: Path, html_path: Path, pdf_path: Path) -> bool:
    print(f"Gerando PDF com {browser.stem} em {pdf_path} (pode levar alguns minutos com 300+ imagens)...")
    pdf_path.unlink(missing_ok=True)
    # Perfil temporário: não interfere com o navegador aberto
    profile = tempfile.mkdtemp(prefix="livro_pdf_")
    cmd = [
        str(browser),
        "--headless",
        "--disable-gpu",
        "--disable-extensions",
        f"--user-data-dir={profile}",
        "--no-pdf-header-footer",
        "--print-to-pdf-no-header",
        "--virtual-time-budget=120000",
        f"--print-to-pdf={pdf_path.resolve()}",
        html_path.resolve().as_uri(),
    ]
    subprocess.run(cmd, check=False, capture_output=True)
    # O msedge.exe devolve o controle na hora e imprime num processo filho:
    # espera o arquivo aparecer e o tamanho parar de mudar
    deadline = time.monotonic() + 900
    last_size, stable_since = -1, 0.0
    while time.monotonic() < deadline:
        size = pdf_path.stat().st_size if pdf_path.exists() else -1
        if size > 0 and size == last_size:
            if time.monotonic() - stable_since >= 3:
                break
        else:
            last_size, stable_since = size, time.monotonic()
        time.sleep(1)
    shutil.rmtree(profile, ignore_errors=True)
    if pdf_path.exists() and pdf_path.stat().st_size > 0:
        return True
    print("[Aviso] O navegador não gerou o PDF em 15 minutos.", file=sys.stderr)
    return False


def export_pdf(html_path: Path, pdf_path: Path) -> bool:
    try:
        from weasyprint import HTML
    except (ImportError, OSError):
        # OSError: WeasyPrint instalado sem as bibliotecas GTK/Pango (caso comum no Windows)
        HTML = None

    if HTML is not None:
        print(f"Gerando PDF editorial em {pdf_path} (pode levar alguns segundos com 300+ imagens)...")
        HTML(filename=str(html_path)).write_pdf(str(pdf_path))
        return True

    browser = find_chromium()
    if browser is not None:
        return export_pdf_chromium(browser, html_path, pdf_path)

    print(
        "\n[Aviso] Nem WeasyPrint nem Edge/Chrome encontrados; PDF não gerado automaticamente.\n"
        "Abra o HTML gerado no navegador e use Imprimir -> Salvar como PDF (com gráficos de fundo ativados).",
        file=sys.stderr,
    )
    return False


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Baixa 3 frames por filme via TMDB e monta o livro dos filmes franceses em HTML e PDF."
    )
    parser.add_argument("--input", type=Path, default=CATALOGO_FILMES, help="Arquivo JSON do catálogo unificado ou de um acervo.")
    parser.add_argument("--output-dir", type=Path, default=BASE_DIR / "dist", help="Pasta de saída para HTML, PDF e relatórios.")
    parser.add_argument("--frames-dir", type=Path, default=BASE_DIR / "frames", help="Pasta local para armazenar os frames.")
    parser.add_argument("--cache", type=Path, default=CACHE_TMDB, help="Arquivo de cache de metadados TMDB.")
    parser.add_argument(
        "--image-size",
        default="w1280",
        choices=["w780", "w1280", "original"],
        help="Resolução dos frames baixados do TMDB (padrão: w1280).",
    )
    parser.add_argument(
        "--page-size",
        default="A4",
        choices=["A4", "book"],
        help="Formato da página do PDF: A4 ou book (170x240mm).",
    )
    parser.add_argument(
        "--layout",
        default="single",
        choices=["single", "compact"],
        help="single = 1 filme por página (estilo livro de arte); compact = fluxo contínuo.",
    )
    parser.add_argument("--skip-download", action="store_true", help="Não chama o TMDB; monta o livro só com os arquivos locais.")
    parser.add_argument("--force-download", action="store_true", help="Baixa novamente os frames mesmo se já existirem no disco.")
    parser.add_argument("--refresh-cache", action="store_true", help="Ignora cache_tmdb.json e reconsulta o TMDB.")
    parser.add_argument("--strict-textless", action="store_true", help="Aceita apenas backdrops sem texto (iso_639_1 == null).")
    parser.add_argument("--embed-images", action="store_true", help="Embute as imagens em Base64 dentro do HTML (arquivo único portátil).")
    parser.add_argument("--no-pdf", action="store_true", help="Gera apenas o HTML e os relatórios (pula a etapa de PDF).")
    parser.add_argument("--limit", type=int, default=None, help="Processa apenas os N primeiros filmes (útil para testes).")
    return parser.parse_args()


def main() -> None:
    # Títulos como "Żuławski" quebram o print quando a saída vai para arquivo em cp1252
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = parse_args()
    if not args.input.exists():
        raise SystemExit(f"Arquivo não encontrado: {args.input}")

    data = carregar_dados_acervo(args.input, "fr")
    filmes = data["filmes"]
    if args.limit is not None:
        filmes = filmes[: args.limit]

    args.output_dir.mkdir(parents=True, exist_ok=True)
    args.frames_dir.mkdir(parents=True, exist_ok=True)

    cache, frames_by_slug, missing_report = sync_movie_assets(
        filmes=filmes,
        frames_dir=args.frames_dir,
        cache_path=args.cache,
        image_size=args.image_size,
        skip_download=args.skip_download,
        force_download=args.force_download,
        refresh_cache=args.refresh_cache,
        strict_textless=args.strict_textless,
        acervo_id="fr",
    )

    nome_saida = f"filmes_franceses_{len(data['filmes'])}" if args.input.name == CATALOGO_FILMES.name else args.input.stem
    html_path = args.output_dir / f"livro_{nome_saida}.html"
    pdf_path = args.output_dir / f"livro_{nome_saida}.pdf"

    html_content = build_book_html(
        data=data,
        filmes=filmes,
        cache=cache,
        frames_by_slug=frames_by_slug,
        html_path=html_path,
        page_size=args.page_size,
        layout=args.layout,
        embed_images=args.embed_images,
    )
    html_path.write_text(html_content, encoding="utf-8")
    write_missing_reports(missing_report, args.output_dir)

    print(f"\nHTML gerado: {html_path}")
    print(f"Relatório de faltantes: {args.output_dir / 'relatorio_faltantes.md'} ({len(missing_report)} filme(s) com < 3 frames)")

    if not args.no_pdf:
        ok = export_pdf(html_path, pdf_path)
        if ok:
            print(f"PDF gerado: {pdf_path}")


if __name__ == "__main__":
    main()
