#!/usr/bin/env python3
"""
Gerador de livro editorial (HTML + PDF) para os 250 Filmes Essenciais do Cinema Radical do Oriente Médio, Cáucaso & África (1953–2024).

Funcionalidades:
- Lê `filmes_oriente_africa_250.json`
- Consulta a API do TMDB com busca otimizada para Irã, Turquia, Cáucaso, Ásia Central, Mundo Árabe e África:
  * busca em cascata usando `en-US` (essencial para títulos originalmente em escrita persa, árabe, georgiana,
    armênia, cirílica, hebraica e amárica no TMDB) + locale regional (`fa-IR`, `tr-TR`, `ka-GE`, `hy-AM`,
    `kk-KZ`, `ru-RU`, `ar-EG`, `ar-MA`, `ar-TN`, `ar-SA`, `he-IL`, `fr-FR`, `en-ZA`, `en-NG`) e `pt-BR`
  * suporte a múltiplos idiomas originais da região (`fa`, `tr`, `ku`, `ka`, `hy`, `az`, `kk`, `ru`, `uz`,
    `ky`, `tg`, `ar`, `he`, `wo`, `bm`, `yo`, `ig`, `sw`, `am`, `af`, `zu`, `xh`, `lg`, `fr`, `en`, `xx`)
  * validação robusta de diretores incluindo duplas, coletivos e variações de transliteração
    (Parajanov/Paradjanov, Shengelaia/Shengelaya, Beyzaie/Beizai, Shahid-Saless, Khudojnazarov,
    Sembène/Sembene, Mambéty/Mambety, Nabwana I.G.G., Tarzan & Arab Nasser, Keshales & Papushado, etc.)
  * `include_adult=true` para não filtrar obras provocadoras, eróticas ou de terror extremo
- Baixa até 3 frames (backdrops sem texto) em alta resolução por filme em `frames_oriente_africa/<slug>/`
- Mantém cache local em `cache_tmdb_oriente_africa.json`
- Permite completar ou substituir frames manualmente colocando imagens em `frames_oriente_africa/<slug>/` ou `frames_manuais` no JSON
- Gera relatório `relatorio_faltantes.md` e `relatorio_faltantes.json` para filmes com menos de 3 frames no TMDB
- Monta um livro diagramado em HTML com identidade visual Açafrão, Terracota & Noite do Saara e exporta para PDF
- Traz a sinopse do TMDB (pt-BR, senão pt-PT, francês ou inglês); um campo `sinopse` no JSON tem prioridade

O cliente do TMDB, o cache, os downloads, as sinopses e a exportação do PDF vêm do
gerar_livro_cinema_frances.py, que precisa estar na mesma pasta. Aqui ficam a busca adaptada
a este acervo e o projeto gráfico do volume.

Requisitos:
    pip install requests
    (PDF: usa o WeasyPrint se estiver instalado; senão, o Edge ou o Chrome em modo headless)

Autenticação TMDB: a mesma chave dos outros livros, no arquivo `.env` ao lado deste script
(linha TMDB_API_KEY=...).

Exemplos de uso:
    python gerar_livro_cinema_oriente_africa.py --limit 5
    python gerar_livro_cinema_oriente_africa.py
    python gerar_livro_cinema_oriente_africa.py --skip-download --layout single
    python gerar_livro_cinema_oriente_africa.py --page-size book --image-size original
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import unicodedata
from collections import defaultdict
from pathlib import Path
from typing import Any

from gerar_livro_cinema_frances import (
    BASE_DIR,
    CACHE_TMDB,
    CATALOGO_FILMES,
    carregar_dados_acervo,
    TMDBClient as TMDBClientBase,
    clean_overview,
    director_latin_names,
    export_pdf,
    image_to_src,
    sync_movie_assets,
    write_missing_reports,
)


REGION_LANGS = {
    "fa", "tr", "ku", "ka", "hy", "az", "kk", "ru", "uz", "ky", "tg",
    "ar", "he", "wo", "bm", "yo", "ig", "sw", "am", "af", "zu", "xh",
    "lg", "fr", "en", "xx",
}
COPROD_LANGS = {"de", "it", "es", "nl", "sv", "da", "pl", "pt", "ja"}

DIRECTOR_ALIASES: dict[str, list[str]] = {
    "beyzaie": ["beyzaie", "beizai", "beyzai"],
    "saless": ["saless", "shahid", "shahidsaless"],
    "shahid": ["shahid", "saless", "shahidsaless"],
    "taghvai": ["taghvai", "taqvai"],
    "panahi": ["panahi", "mirtahmasb", "partovi"],
    "asgari": ["asgari", "khatami"],
    "khatami": ["khatami", "asgari"],
    "moghadam": ["moghadam", "sanaeeha"],
    "sanaeeha": ["sanaeeha", "moghadam"],
    "guney": ["guney", "goren"],
    "goren": ["goren", "guney"],
    "taylan": ["taylan", "yagmur", "durul"],
    "parajanov": ["parajanov", "paradjanov", "paradzhanov", "abashidze"],
    "abashidze": ["abashidze", "parajanov", "paradjanov"],
    "shengelaia": ["shengelaia", "shengelaya"],
    "daneliya": ["daneliya", "danelia"],
    "iosseliani": ["iosseliani", "ioseliani"],
    "djordjadze": ["djordjadze", "jorjadze"],
    "khudojnazarov": ["khudojnazarov", "khudoinazarov"],
    "omirbayev": ["omirbayev", "omirbaev"],
    "kubat": ["kubat", "arym", "abdykalykov"],
    "ekvtimishvili": ["ekvtimishvili", "gross"],
    "gross": ["gross", "ekvtimishvili"],
    "chahine": ["chahine", "shahin"],
    "sayed": ["sayed", "abdel"],
    "nasser": ["nasser", "tarzan", "arab"],
    "zohairy": ["zohairy", "elzohairy"],
    "sembene": ["sembene", "ousmane"],
    "mambety": ["mambety", "diop"],
    "ngangura": ["ngangura", "lamy"],
    "lamy": ["lamy", "ngangura"],
    "nabwana": ["nabwana", "igg", "isaac"],
    "igg": ["igg", "nabwana", "isaac"],
    "munga": ["munga", "tunda"],
    "gitonga": ["gitonga", "tosh"],
    "williams": ["williams", "uzeyman"],
    "uzeyman": ["uzeyman", "williams"],
    "khachikian": ["khachikian", "sarvari"],
    "sarvari": ["sarvari", "khachikian"],
    "keshales": ["keshales", "papushado"],
    "papushado": ["papushado", "keshales"],
    "musoqov": ["musoqov", "musakov"],
    "el-mihi": ["mihi", "elmihi"],
    "mihi": ["mihi", "elmihi"],
    "obasi": ["obasi", "cj"],
}


def strip_diacritics(text: str) -> str:
    repl = {
        "ñ": "n", "Ñ": "N", "ç": "c", "Ç": "C", "ß": "ss",
        "ğ": "g", "Ğ": "G", "ş": "s", "Ş": "S", "ı": "i", "İ": "I",
        "ö": "o", "Ö": "O", "ü": "u", "Ü": "U", "ə": "e", "Ə": "E",
        "đ": "d", "Đ": "D",
    }
    out = text or ""
    for k, v in repl.items():
        out = out.replace(k, v)
    return unicodedata.normalize("NFKD", out).encode("ascii", "ignore").decode("ascii")


def normalize_text(text: str) -> str:
    ascii_text = strip_diacritics(text)
    return re.sub(r"[^a-z0-9]+", " ", ascii_text.lower()).strip()


def director_match_tokens(director_str: str) -> set[str]:
    """Gera sobrenomes e aliases para validar cineastas do Oriente Médio, Cáucaso, Ásia Central e África."""
    parts = re.split(r"\s+e\s+|,|/|&", director_str)
    stopwords = {"de", "da", "do", "el", "al", "wa", "bin", "ben", "abu", "abdel"}
    tokens: set[str] = set()
    for part in parts:
        cleaned = re.sub(r"\b(?:sr|jr)\.?\b", "", part, flags=re.IGNORECASE).strip()
        if not cleaned:
            continue
        words = [w for w in normalize_text(cleaned).split() if len(w) > 1]
        if not words:
            continue
        surname = words[-1]
        tokens.add(surname)
        for alias in DIRECTOR_ALIASES.get(surname, []):
            tokens.add(alias)
        for i, w in enumerate(words):
            if w not in stopwords and len(w) >= 2:
                tokens.add(w)
                for alias in DIRECTOR_ALIASES.get(w, []):
                    tokens.add(alias)
            if i + 1 < len(words):
                tokens.add(w + words[i + 1])
    return tokens


def preferred_tmdb_locale(pais: str) -> str:
    p = normalize_text(pais)
    if p.startswith("ira"):
        return "fa-IR"
    if p.startswith("turquia"):
        return "tr-TR"
    if "georgia" in p:
        return "ka-GE"
    if "armenia" in p:
        return "hy-AM"
    if "cazaquistao" in p:
        return "kk-KZ"
    if any(k in p for k in ("urss", "uzbequistao", "tajiquistao", "quirguistao", "azerbaijao")):
        return "ru-RU"
    if p.startswith("egito"):
        return "ar-EG"
    if p.startswith("marrocos"):
        return "fr-FR"
    if p.startswith(("tunisia", "argelia", "senegal", "mali", "costa do marfim", "camaroes", "mauritania", "niger", "benim", "rd congo", "libano", "franca", "belgica")):
        return "fr-FR"
    if p.startswith(("palestina", "jordania", "siria", "arabia saudita", "emirados")):
        return "ar-SA"
    if p.startswith("israel"):
        return "he-IL"
    if p.startswith("africa do sul"):
        return "en-ZA"
    if p.startswith("nigeria"):
        return "en-NG"
    return "en-US"


class TMDBClient(TMDBClientBase):
    """Cliente do TMDB ajustado a este acervo: a busca inclui filmes adultos (obras eróticas e
    transgressoras estão na lista), filtra pelo ano de lançamento original e aceita imagens
    marcadas nos idiomas do acervo."""

    def __init__(self, api_key: str | None, bearer_token: str | None, delay: float = 0.20) -> None:
        super().__init__(api_key, bearer_token, delay)
        self.session.headers["User-Agent"] = "MECAfricaCinemaBookBuilder/1.0"

    def search_movie(self, query: str, year: int | None = None, language: str = "en-US") -> list[dict[str, Any]]:
        params: dict[str, Any] = {"query": query, "include_adult": "true", "language": language}
        if year is not None:
            params["primary_release_year"] = year
        data = self._get("/search/movie", params=params)
        return data.get("results", [])

    def get_images(self, movie_id: int) -> dict[str, Any]:
        return self._get(
            f"/movie/{movie_id}/images",
            params={"include_image_language": "null,fa,tr,ka,hy,kk,ru,ar,he,fr,en,pt"},
        )


def resolve_tmdb_movie(client: TMDBClient, filme: dict[str, Any]) -> dict[str, Any] | None:
    """Encontra e valida filmes do Oriente Médio, Cáucaso, Ásia Central e África no TMDB."""
    pinned_id = filme.get("tmdb_id")
    if pinned_id:
        return client.get_details(int(pinned_id))

    titulo_orig = filme["titulo_original"].strip()
    titulo_en = (filme.get("titulo_en") or "").strip()
    titulo_pt = filme["titulo_pt"].strip()
    target_year = int(filme["ano"])
    target_dir_tokens = director_match_tokens(filme["diretor"])
    regional_lang = preferred_tmdb_locale(filme.get("pais", ""))

    target_orig_norm = normalize_text(titulo_orig)
    target_en_norm = normalize_text(titulo_en)
    target_pt_norm = normalize_text(titulo_pt)

    # Prioriza en-US (essencial para escrita não-latina) + título original no locale regional
    searches: list[tuple[str, int | None, str]] = []
    if regional_lang in {"tr-TR", "fr-FR", "en-ZA", "en-NG"}:
        searches.append((titulo_orig, target_year, regional_lang))
        searches.append((titulo_orig, None, regional_lang))
        if titulo_en and target_en_norm != target_orig_norm:
            searches.append((titulo_en, target_year, "en-US"))
            searches.append((titulo_en, None, "en-US"))
    else:
        if titulo_en:
            searches.append((titulo_en, target_year, "en-US"))
            searches.append((titulo_en, None, "en-US"))
        if target_orig_norm != target_en_norm:
            searches.append((titulo_orig, target_year, regional_lang))
            searches.append((titulo_orig, None, "en-US"))

    if target_pt_norm not in {target_orig_norm, target_en_norm}:
        searches.append((titulo_pt, target_year, "pt-BR"))

    candidates_by_id: dict[int, dict[str, Any]] = {}
    for query, year, lang in searches:
        results = client.search_movie(query, year=year, language=lang)
        for item in results:
            mid = item.get("id")
            if mid and mid not in candidates_by_id:
                candidates_by_id[mid] = item

        if year is not None and results:
            for item in results[:3]:
                rdate = item.get("release_date") or ""
                iy = int(rdate[:4]) if len(rdate) >= 4 and rdate[:4].isdigit() else 0
                if item.get("original_language") in (REGION_LANGS | COPROD_LANGS) and iy == target_year:
                    if normalize_text(item.get("title", "")) in {target_en_norm, target_orig_norm}:
                        break
            else:
                continue
            break

    if not candidates_by_id:
        return None

    scored: list[tuple[float, dict[str, Any]]] = []
    for item in candidates_by_id.values():
        score = 0.0
        orig_n = normalize_text(item.get("original_title", ""))
        title_n = normalize_text(item.get("title", ""))
        rdate = item.get("release_date") or ""
        item_year = int(rdate[:4]) if len(rdate) >= 4 and rdate[:4].isdigit() else 0

        if title_n and title_n in {target_en_norm, target_orig_norm, target_pt_norm}:
            score += 48
        elif orig_n and orig_n in {target_orig_norm, target_en_norm}:
            score += 44
        elif target_en_norm and title_n and (target_en_norm in title_n or title_n in target_en_norm):
            score += 24
        elif target_orig_norm and orig_n and (target_orig_norm in orig_n or orig_n in target_orig_norm):
            score += 22

        if item_year:
            diff = abs(item_year - target_year)
            if diff == 0:
                score += 36
            elif diff == 1:
                score += 24
            elif diff == 2:
                score += 12
            elif diff <= 3 and filme.get("slug", "").startswith(("121-",)):
                # Repentance (1984/1987)
                score += 18
            else:
                score -= min(45, diff * 4)

        orig_lang = item.get("original_language")
        if orig_lang in REGION_LANGS:
            score += 26
        elif orig_lang in COPROD_LANGS:
            score += 12
        else:
            score -= 10

        score += min(10.0, float(item.get("popularity", 0)) * 0.20)
        scored.append((score, item))

    scored.sort(key=lambda x: x[0], reverse=True)

    best_details: dict[str, Any] | None = None
    best_final_score = -999.0

    for base_score, cand in scored[:6]:
        details = client.get_details(int(cand["id"]))
        crew = (details.get("credits") or {}).get("crew") or []
        directors_norm = [
            normalize_text(name)
            for person in crew
            if person.get("job") == "Director"
            for name in director_latin_names(client, person)
        ]
        # Sem nenhuma grafia latina, o diretor não conta a favor nem contra
        directors_norm = [d for d in directors_norm if d]
        dir_words: set[str] = set()
        for d in directors_norm:
            ws = [w for w in d.split() if len(w) > 1]
            dir_words.update(ws)
            for i in range(len(ws) - 1):
                dir_words.add(ws[i] + ws[i + 1])

        matched_dir = bool(target_dir_tokens & dir_words)

        director_bonus = 78.0 if matched_dir else (-25.0 if directors_norm else 0.0)
        final_score = base_score + director_bonus

        if final_score > best_final_score:
            best_final_score = final_score
            best_details = details

        if matched_dir and base_score >= 58:
            break

    return best_details


def build_css(page_size: str, layout: str, running_header: str) -> str:
    page_dim = "170mm 240mm" if page_size == "book" else "A4"
    entry_break = "page-break-before: always; break-before: page;" if layout == "single" else "break-inside: avoid; margin-bottom: 14mm;"
    hero_height = "84mm" if layout == "single" else "52mm"
    sub_height = "48mm" if layout == "single" else "31mm"

    return f"""
@page {{
  size: {page_dim};
  margin: 16mm 15mm 18mm 15mm;
  @top-left {{
    content: "{running_header}";
    font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
    font-size: 7.5pt;
    letter-spacing: 0.14em;
    color: #57534e;
  }}
  @top-right {{
    content: string(chapter-title);
    font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
    font-size: 7.5pt;
    color: #57534e;
  }}
  @bottom-center {{
    content: counter(page);
    font-family: Georgia, "Times New Roman", serif;
    font-size: 9pt;
    color: #1c1917;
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
  background: #e7e2da;
  color: #1c1917;
  font-family: Georgia, "Palatino Linotype", "Book Antiqua", serif;
  line-height: 1.56;
  -webkit-font-smoothing: antialiased;
}}

.book-shell {{
  max-width: 920px;
  margin: 0 auto;
  background: #fbf8f3;
  box-shadow: 0 22px 65px rgba(24, 13, 10, 0.22);
}}

@media print {{
  body {{ background: #ffffff; }}
  .book-shell {{ max-width: none; box-shadow: none; background: #ffffff; }}
  .screen-only {{ display: none !important; }}
}}

/* Capa — estética Açafrão, Terracota & Noite do Saara */
.cover {{
  min-height: 100vh;
  background: linear-gradient(148deg, #120c18 0%, #241322 48%, #3c180e 100%);
  color: #fef3c7;
  padding: 24mm 18mm;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  position: relative;
  break-after: page;
}}

.sahara-mark {{
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 22px;
}}

.sm-sun {{
  width: 13px;
  height: 13px;
  border-radius: 50%;
  background: #f59e0b;
  display: inline-block;
}}

.sm-tile {{
  width: 11px;
  height: 11px;
  border: 2px solid #ea580c;
  transform: rotate(45deg);
  display: inline-block;
}}

.sm-rule {{
  width: 68px;
  height: 1px;
  background: rgba(251, 191, 36, 0.55);
  display: inline-block;
}}

.cover-kicker {{
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
  text-transform: uppercase;
  letter-spacing: 0.25em;
  font-size: 8.8pt;
  color: #fbbf24;
}}

.cover-title {{
  font-size: 34.5pt;
  line-height: 1.07;
  font-weight: 700;
  margin: 14px 0 18px 0;
  letter-spacing: -0.02em;
  color: #fffbeb;
}}

.cover-subtitle {{
  font-size: 12.2pt;
  line-height: 1.48;
  color: #fed7aa;
  max-width: 590px;
  font-style: italic;
}}

.cover-meta {{
  border-top: 2px solid #ea580c;
  padding-top: 16px;
  display: flex;
  justify-content: space-between;
  gap: 20px;
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
  font-size: 8.5pt;
  color: #fde68a;
  letter-spacing: 0.08em;
}}

/* Sumário */
.toc-page {{
  padding: 18mm 16mm;
  break-after: page;
}}

.section-label {{
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
  text-transform: uppercase;
  letter-spacing: 0.22em;
  font-size: 8pt;
  color: #c2410c;
  margin-bottom: 6px;
}}

.toc-title {{
  font-size: 24pt;
  margin: 0 0 18px 0;
  padding-bottom: 10px;
  border-bottom: 2px solid #29141b;
}}

.toc-part {{
  margin-top: 15px;
  margin-bottom: 6px;
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
  font-size: 9pt;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.09em;
  color: #29141b;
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
  border-bottom: 1px dotted #d6d3d1;
  padding: 5px 0;
  font-size: 10pt;
}}

.toc-item a {{
  color: #1c1917;
  text-decoration: none;
}}

.toc-count {{
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
  font-size: 8.3pt;
  color: #78716c;
  white-space: nowrap;
  margin-left: 12px;
}}

/* Abertura de capítulo */
.chapter-opener {{
  page: chapter;
  break-before: page;
  break-after: page;
  min-height: 100vh;
  background: linear-gradient(155deg, #160e1c 0%, #2e1518 100%);
  color: #fffbeb;
  padding: 28mm 18mm;
  display: flex;
  flex-direction: column;
  justify-content: center;
  border-left: 9px solid #ea580c;
}}

.chapter-opener h2 {{
  string-set: chapter-title content();
  font-size: 24.5pt;
  line-height: 1.18;
  margin: 10px 0 14px 0;
}}

.chapter-part {{
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
  font-size: 8.5pt;
  text-transform: uppercase;
  letter-spacing: 0.22em;
  color: #fbbf24;
}}

.chapter-desc {{
  font-size: 11.8pt;
  line-height: 1.62;
  color: #fed7aa;
  max-width: 515px;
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
  border-bottom: 2px solid #29141b;
  padding-bottom: 8px;
  margin-bottom: 10px;
}}

.entry-topline {{
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
  font-size: 7.8pt;
  text-transform: uppercase;
  letter-spacing: 0.14em;
  color: #78716c;
  margin-bottom: 4px;
}}

.entry-stamp {{
  display: inline-block;
  font-weight: 700;
  background: #29141b;
  color: #fde68a;
  padding: 1px 7px;
  font-size: 8.8pt;
  letter-spacing: 0.08em;
}}

.entry-title {{
  font-size: 20pt;
  line-height: 1.12;
  margin: 4px 0 0 0;
  color: #120c18;
}}

.entry-original {{
  font-size: 10.8pt;
  font-style: italic;
  color: #57534e;
  margin-top: 3px;
}}

.entry-meta {{
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 14px;
  margin: 8px 0 12px 0;
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
  font-size: 8.9pt;
  color: #44403c;
}}

.entry-meta strong {{
  color: #120c18;
}}

.country-badge {{
  display: inline-block;
  padding: 1px 7px;
  border-radius: 2px;
  font-size: 7.3pt;
  font-weight: 700;
  letter-spacing: 0.06em;
  text-transform: uppercase;
  border: 1px solid #fdba74;
  background: #fff7ed;
  color: #9a3412;
}}

.photo-badge {{
  display: inline-block;
  padding: 1px 7px;
  border-radius: 2px;
  font-size: 7.3pt;
  font-weight: 700;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  border: 1px solid #d6d3d1;
  background: #f5f5f4;
  color: #44403c;
}}

.photo-badge.pb {{
  background: #120c18;
  color: #fffbeb;
  border-color: #120c18;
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
  background: #120c18;
  border-radius: 1px;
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
  background: #120c18;
  border-radius: 1px;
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
    #f5f5f4,
    #f5f5f4 8px,
    #e7e5e4 8px,
    #e7e5e4 16px
  );
  color: #57534e;
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
  font-size: 8pt;
  text-align: center;
  padding: 8px;
  border: 1px dashed #a8a29e;
}}

.frame-placeholder code {{
  font-size: 7pt;
  margin-top: 4px;
  color: #1c1917;
}}

.entry-review {{
  font-size: 10.7pt;
  line-height: 1.62;
  text-align: justify;
  color: #292524;
  margin: 0;
  padding-left: 11px;
  border-left: 3px solid #c2410c;
}}

.entry-synopsis {{
  margin-top: 12px;
  padding-left: 14px;
}}

.synopsis-label {{
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
  font-size: 7.5pt;
  text-transform: uppercase;
  letter-spacing: 0.16em;
  color: #78716c;
  margin-bottom: 3px;
}}

.entry-synopsis p {{
  margin: 0;
  font-size: 9.8pt;
  line-height: 1.55;
  text-align: justify;
  color: #44403c;
}}

.credits {{
  margin-top: 10mm;
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
  font-size: 7.5pt;
  color: #78716c;
}}

/* Índice Remissivo */
.index-page {{
  padding: 14mm 14mm;
  break-before: page;
}}

.index-columns {{
  column-count: 2;
  column-gap: 10mm;
  font-size: 8.4pt;
  line-height: 1.46;
}}

.index-entry {{
  break-inside: avoid;
  margin-bottom: 4px;
}}

.index-entry a {{
  color: #1c1917;
  text-decoration: none;
}}

.index-meta {{
  color: #78716c;
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
  font-size: 7.5pt;
}}

/* Barra utilitária só para tela */
.screen-bar {{
  position: sticky;
  top: 0;
  z-index: 50;
  background: rgba(18, 12, 24, 0.96);
  color: #fffbeb;
  padding: 10px 18px;
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
  font-size: 13px;
  border-bottom: 2px solid #ea580c;
}}

.screen-bar button {{
  background: #ea580c;
  color: #fffbeb;
  border: none;
  padding: 7px 14px;
  border-radius: 3px;
  cursor: pointer;
  font-weight: 700;
}}
"""


def render_frame_box(
    frame_path: Path | None,
    slot_num: int,
    slug: str,
    frames_dir_name: str,
    title: str,
    html_dir: Path,
    embed: bool,
    css_class: str,
) -> str:
    if frame_path is not None and frame_path.exists():
        src = html.escape(image_to_src(frame_path, html_dir, embed))
        alt = html.escape(f"{title} — Frame {slot_num}")
        return f'<div class="{css_class}"><img src="{src}" alt="{alt}"></div>'
    return (
        f'<div class="{css_class}"><div class="frame-placeholder">'
        f'<span>Frame {slot_num:02d} pendente</span>'
        f'<code>{html.escape(frames_dir_name)}/{html.escape(slug)}/{slot_num:02d}.jpg</code>'
        f'</div></div>'
    )


def build_book_html(
    data: dict[str, Any],
    filmes: list[dict[str, Any]],
    cache: dict[str, Any],
    frames_by_slug: dict[str, list[Path]],
    frames_dir_name: str,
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

    body_blocks: list[str] = []
    for sec in secoes:
        sec_filmes = filmes_por_secao.get(sec["id"], [])
        if not sec_filmes:
            continue
        body_blocks.append(f"""
        <section class="chapter-opener" id="sec-{html.escape(sec['id'])}">
          <div class="sahara-mark"><span class="sm-sun"></span><span class="sm-tile"></span><span class="sm-rule"></span></div>
          <div class="chapter-part">{html.escape(sec['parte'])}</div>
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

            pais = filme.get("pais")
            pais_html = f'<span class="country-badge">{html.escape(pais)}</span>' if pais else ""

            fotografia = filme.get("fotografia")
            if fotografia:
                badge_cls = "photo-badge pb" if "p&b" in fotografia.lower() else "photo-badge"
                foto_html = f'<span class="{badge_cls}">{html.escape(fotografia)}</span>'
            else:
                foto_html = ""

            subtitle_parts: list[str] = []
            if normalize_text(filme["titulo_original"]) != normalize_text(filme["titulo_pt"]):
                subtitle_parts.append(filme["titulo_original"].strip())
            en_title = (filme.get("titulo_en") or "").strip()
            if en_title and normalize_text(en_title) not in {
                normalize_text(filme["titulo_pt"]),
                normalize_text(filme["titulo_original"]),
            }:
                subtitle_parts.append(en_title)

            orig_line = (
                f'<div class="entry-original">{" &bull; ".join(html.escape(p) for p in subtitle_parts)}</div>'
                if subtitle_parts
                else ""
            )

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

            hero_box = render_frame_box(f1, 1, slug, frames_dir_name, filme["titulo_pt"], html_path.parent, embed_images, "frame-hero")
            sub_box_2 = render_frame_box(f2, 2, slug, frames_dir_name, filme["titulo_pt"], html_path.parent, embed_images, "frame-sub")
            sub_box_3 = render_frame_box(f3, 3, slug, frames_dir_name, filme["titulo_pt"], html_path.parent, embed_images, "frame-sub")

            body_blocks.append(f"""
            <article class="movie-entry" id="filme-{filme['id']:03d}">
              <header class="entry-header">
                <div class="entry-topline">
                  <span class="entry-stamp">#{filme['id']:03d}</span>
                  <span>{html.escape(sec['titulo'])}</span>
                </div>
                <h3 class="entry-title">{html.escape(filme['titulo_pt'])}</h3>
                {orig_line}
              </header>

              <div class="entry-meta">
                <span><strong>Ano:</strong> {filme['ano']}</span>
                <span><strong>Direção:</strong> {html.escape(filme['diretor'])}</span>
                {runtime_html}
                {pais_html}
                {foto_html}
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

    sorted_by_title = sorted(filmes, key=lambda x: normalize_text(x["titulo_pt"]))
    index_items = [
        f'<div class="index-entry">'
        f'<a href="#filme-{f["id"]:03d}"><strong>{html.escape(f["titulo_pt"])}</strong></a> '
        f'<span class="index-meta">({f["ano"]}, {html.escape(f["diretor"])}) — #{f["id"]:03d}</span>'
        f'</div>'
        for f in sorted_by_title
    ]

    running_header = livro["titulo"].upper().replace('"', "")
    years = [int(f["ano"]) for f in filmes if f.get("ano")]
    year_span = f"{min(years)} – {max(years)}" if years else ""
    css = build_css(page_size=page_size, layout=layout, running_header=running_header)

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
        <div class="sahara-mark"><span class="sm-sun"></span><span class="sm-tile"></span><span class="sm-rule"></span></div>
        <div class="cover-kicker">Guia Ilustrado de Cinema Radical do Oriente Médio, Cáucaso &amp; África</div>
        <h1 class="cover-title">{html.escape(livro['titulo'])}</h1>
        <p class="cover-subtitle">{html.escape(livro['subtitulo'])}</p>
      </div>
      <div class="cover-meta">
        <span>{len(filmes)} FILMES &bull; 3 FRAMES POR OBRA</span>
        <span>{year_span}</span>
      </div>
    </section>

    <section class="toc-page">
      <div class="section-label">Arquitetura Editorial</div>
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


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Baixa 3 frames por filme via TMDB e monta o livro dos 250 Filmes do Cinema Radical do Oriente Médio, Cáucaso & África em HTML e PDF."
    )
    parser.add_argument("--input", type=Path, default=CATALOGO_FILMES, help="Arquivo JSON dos filmes.")
    parser.add_argument("--output-dir", type=Path, default=BASE_DIR / "dist_oriente_africa", help="Pasta de saída para HTML, PDF e relatórios.")
    parser.add_argument("--frames-dir", type=Path, default=BASE_DIR / "frames_oriente_africa", help="Pasta local para armazenar os frames.")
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
    parser.add_argument("--refresh-cache", action="store_true", help="Ignora cache_tmdb_oriente_africa.json e reconsulta o TMDB.")
    parser.add_argument("--strict-textless", action="store_true", help="Aceita apenas backdrops sem texto (iso_639_1 == null).")
    parser.add_argument("--embed-images", action="store_true", help="Embute as imagens em Base64 dentro do HTML (arquivo único portátil).")
    parser.add_argument("--no-pdf", action="store_true", help="Gera apenas o HTML e os relatórios (pula a etapa de PDF).")
    parser.add_argument("--limit", type=int, default=None, help="Processa apenas os N primeiros filmes (útil para testes).")
    return parser.parse_args()


def main() -> None:
    # Nomes com diacríticos quebram o print quando a saída vai para arquivo em cp1252
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = parse_args()
    if not args.input.exists():
        raise SystemExit(f"Arquivo não encontrado: {args.input}")

    data = carregar_dados_acervo(args.input, "oa")
    filmes = data["filmes"]
    if args.limit is not None:
        filmes = filmes[: args.limit]

    args.output_dir.mkdir(parents=True, exist_ok=True)
    args.frames_dir.mkdir(parents=True, exist_ok=True)

    cache, frames_by_slug, missing_report = sync_movie_assets(
        filmes=filmes,
        frames_dir=args.frames_dir,
        cache_path=args.cache,
        acervo_id="oa",
        image_size=args.image_size,
        skip_download=args.skip_download,
        force_download=args.force_download,
        refresh_cache=args.refresh_cache,
        strict_textless=args.strict_textless,
        resolver=resolve_tmdb_movie,
        client_class=TMDBClient,
    )

    total_n = len(filmes)
    html_path = args.output_dir / f"livro_{total_n}_filmes_oriente_africa.html"
    pdf_path = args.output_dir / f"livro_{total_n}_filmes_oriente_africa.pdf"

    html_content = build_book_html(
        data=data,
        filmes=filmes,
        cache=cache,
        frames_by_slug=frames_by_slug,
        frames_dir_name=args.frames_dir.name,
        html_path=html_path,
        page_size=args.page_size,
        layout=args.layout,
        embed_images=args.embed_images,
    )
    html_path.write_text(html_content, encoding="utf-8")
    write_missing_reports(missing_report, args.output_dir, heading="Relatório de Frames Faltantes — Oriente Médio, Cáucaso & África")

    print(f"\nHTML gerado: {html_path}")
    print(f"Relatório de faltantes: {args.output_dir / 'relatorio_faltantes.md'} ({len(missing_report)} filme(s) com < 3 frames)")

    if not args.no_pdf:
        ok = export_pdf(html_path, pdf_path)
        if ok:
            print(f"PDF gerado: {pdf_path}")


if __name__ == "__main__":
    main()
