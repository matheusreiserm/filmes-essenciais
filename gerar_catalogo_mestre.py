#!/usr/bin/env python3
"""
Gerador de Catálogo-Mestre Pesquisável (HTML) para a Coleção de Livros de Cinema.

Lê automaticamente todos os arquivos `filmes_*.json` presentes na pasta (ex.:
`filmes_frances_250.json`, `filmes_japones_250.json`, `filmes_italiano_250.json`,
`filmes_leste_250.json`, `filmes_alemao_250.json`, `filmes_nordico_250.json`,
`filmes_latam_250.json`, `filmes_iberico_250.json`, etc.) e gera um índice cruzado
100% offline e interativo em `catalogo_mestre_cinema.html`.

Recursos do HTML gerado:
- Busca instantânea sem acentos (título PT, original, inglês, diretor, país, capítulo e resenha)
- Filtros combináveis por Volume, País (incluindo coproduções), Década, Diretor, Fotografia (P&B / Cores) e Capítulo
- Ordenação por Volume/#, Ano (crescente/decrescente), Título (A–Z) e Diretor (A–Z)
- Alternância entre visualização em Cartões (com preview do frame 01 se já baixado) e Tabela Compacta
- Roleta ("Sortear Filme") respeitando exatamente os filtros ativos
- Exportação dos resultados filtrados em CSV diretamente pelo navegador
- Detecção automática de frames locais (`frames_<vol>/<slug>/`) e links para o HTML do volume (`dist_<vol>/`)

Uso (zero dependências externas — apenas biblioteca padrão do Python 3.10+):
    python gerar_catalogo_mestre.py
    python gerar_catalogo_mestre.py --dir ./minha_colecao --output catalogo_mestre.html
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import unicodedata
from collections import defaultdict
from pathlib import Path
from typing import Any

VALID_IMG_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
# JSONs, frames e livros ficam ao lado do script, de onde quer que ele seja chamado
BASE_DIR = Path(__file__).resolve().parent

# Mapeamento amigável de rótulos e países padrão caso algum JSON mais antigo não tenha o campo `pais`
VOLUME_HINTS: dict[str, dict[str, str]] = {
    # Nomes reais dos JSONs desta pasta (filmes_franceses_250.json etc.) e suas pastas de frames e livros
    "franceses": {"label": "Vol. I — Cinema Francês", "default_country": "França", "frames_dir": "frames", "dist_dir": "dist"},
    "japoneses": {"label": "Vol. II — Cinema Japonês", "default_country": "Japão", "frames_dir": "frames_japones", "dist_dir": "dist_japones"},
    "italianos": {"label": "Vol. III — Cinema Italiano", "default_country": "Itália", "frames_dir": "frames_italiano", "dist_dir": "dist_italiano"},
    "leste_europeu": {"label": "Vol. IV — Leste Europeu & URSS", "default_country": "Leste Europeu / URSS", "frames_dir": "frames_leste_europeu", "dist_dir": "dist_leste_europeu"},
    "frances": {"label": "Vol. I — Cinema Francês", "default_country": "França", "frames_dir": "frames_frances", "dist_dir": "dist_frances"},
    "franca": {"label": "Vol. I — Cinema Francês", "default_country": "França", "frames_dir": "frames_franca", "dist_dir": "dist_franca"},
    "japones": {"label": "Vol. II — Cinema Japonês", "default_country": "Japão", "frames_dir": "frames_japones", "dist_dir": "dist_japones"},
    "japao": {"label": "Vol. II — Cinema Japonês", "default_country": "Japão", "frames_dir": "frames_japao", "dist_dir": "dist_japao"},
    "italiano": {"label": "Vol. III — Cinema Italiano", "default_country": "Itália", "frames_dir": "frames_italiano", "dist_dir": "dist_italiano"},
    "italia": {"label": "Vol. III — Cinema Italiano", "default_country": "Itália", "frames_dir": "frames_italia", "dist_dir": "dist_italia"},
    "leste": {"label": "Vol. IV — Leste Europeu & URSS", "default_country": "Leste Europeu / URSS", "frames_dir": "frames_leste", "dist_dir": "dist_leste"},
    "sovietico": {"label": "Vol. IV — Leste Europeu & URSS", "default_country": "Leste Europeu / URSS", "frames_dir": "frames_leste", "dist_dir": "dist_leste"},
    "alemao": {"label": "Vol. V — Língua Alemã", "default_country": "Alemanha", "frames_dir": "frames_alemao", "dist_dir": "dist_alemao"},
    "nordico": {"label": "Vol. VI — Cinema Nórdico", "default_country": "Países Nórdicos", "frames_dir": "frames_nordico", "dist_dir": "dist_nordico"},
    "latam": {"label": "Vol. VII — América Latina Radical", "default_country": "América Latina", "frames_dir": "frames_latam", "dist_dir": "dist_latam"},
    "iberico": {"label": "Vol. VIII — Ibérico & Mediterrâneo", "default_country": "Ibérico / Mediterrâneo", "frames_dir": "frames_iberico", "dist_dir": "dist_iberico"},
    "asia": {"label": "Vol. IX — Cinema Asiático (Além do Japão)", "default_country": "Ásia", "frames_dir": "frames_asia", "dist_dir": "dist_asia"},
    "eua": {"label": "Vol. X — EUA & Canadá Subterrâneo", "default_country": "EUA", "frames_dir": "frames_eua", "dist_dir": "dist_eua"},
    "britanico": {"label": "Vol. XI — Ilhas Britânicas & Antípodas", "default_country": "Reino Unido", "frames_dir": "frames_britanico", "dist_dir": "dist_britanico"},
    # Nome real do JSON (filmes_britanico_antipodas_250.json) e das pastas do script
    "britanico_antipodas": {"label": "Vol. XI — Ilhas Britânicas & Antípodas", "default_country": "Reino Unido", "frames_dir": "frames_britanico_antipodas", "dist_dir": "dist_britanico_antipodas"},
    # Nome real do JSON (filmes_oriente_africa_250.json) e das pastas do script
    "oriente_africa": {"label": "Vol. XII — Oriente Médio, Cáucaso & África", "default_country": "África / Oriente Médio", "frames_dir": "frames_oriente_africa", "dist_dir": "dist_oriente_africa"},
    "africa": {"label": "Oriente Médio & África Radical", "default_country": "África / Oriente Médio", "frames_dir": "frames_africa", "dist_dir": "dist_africa"},
    "vanguarda_europeia": {"label": "Vol. XIII — Vanguardas Históricas & Europeias", "default_country": "Europa", "frames_dir": "frames_vanguarda_europeia", "dist_dir": "dist_vanguarda_europeia"},
    "era_muda": {"label": "Vol. XIV — Era Muda Sombria & Surreal", "default_country": "Vários", "frames_dir": "frames_era_muda", "dist_dir": "dist_era_muda"},
}


def strip_diacritics(text: str) -> str:
    repl = {"å": "a", "ä": "a", "ö": "o", "æ": "ae", "ø": "o", "þ": "th", "ð": "d", "ß": "ss", "ñ": "n", "ç": "c"}
    out = (text or "").lower()
    for k, v in repl.items():
        out = out.replace(k, v)
    return unicodedata.normalize("NFKD", out).encode("ascii", "ignore").decode("ascii")


def norm_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", strip_diacritics(text)).strip()


def infer_volume_key(json_path: Path) -> str:
    stem = json_path.stem.lower()
    # Aceita sublinhado no nome do volume (filmes_leste_europeu_250 -> leste_europeu)
    m = re.match(r"filmes_([a-z0-9_-]+?)(?:_\d+)?$", stem)
    if m:
        return m.group(1)
    return stem


def split_countries(pais_raw: str) -> list[str]:
    if not pais_raw:
        return []
    parts = [p.strip() for p in re.split(r"\s*/\s*|\s*,\s*", pais_raw) if p.strip()]
    cleaned: list[str] = []
    for p in parts:
        # Remove sufixos editoriais como "DEFA" se já houver país na mesma string
        if p.upper() == "DEFA" and any("alemanha" in x.lower() for x in parts):
            continue
        if p not in cleaned:
            cleaned.append(p)
    return cleaned


def split_directors(dir_raw: str) -> list[str]:
    if not dir_raw:
        return []
    # Evita quebrar nomes como "Walter Lima Jr." e separa co-direções com " e ", ", ", " & "
    parts = [p.strip() for p in re.split(r"\s+e\s+|,\s*|\s*&\s*|\s*/\s*", dir_raw) if p.strip()]
    out: list[str] = []
    for p in parts:
        if p.lower() == "coletivo":
            continue
        if p not in out:
            out.append(p)
    return out


def classify_photo(foto_raw: str) -> str:
    f = norm_key(foto_raw)
    if not f:
        return "Não informado"
    has_pb = ("p b" in f) or ("pb" in f) or ("preto" in f)
    has_cor = ("cor" in f) or ("sepia" in f)
    if has_pb and has_cor:
        return "Misto (P&B e Cores)"
    if has_pb:
        return "P&B"
    if has_cor:
        return "Cores"
    return foto_raw.strip()


def find_local_thumb(base_dir: Path, vol_key: str, slug: str, out_html_dir: Path) -> str | None:
    candidate_dirs = [
        base_dir / f"frames_{vol_key}" / slug,
        base_dir / "frames" / slug,
    ]
    hint = VOLUME_HINTS.get(vol_key)
    if hint:
        candidate_dirs.insert(0, base_dir / hint["frames_dir"] / slug)

    for folder in candidate_dirs:
        if folder.exists() and folder.is_dir():
            imgs = sorted(
                [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in VALID_IMG_EXTS],
                key=lambda p: p.name.lower(),
            )
            if imgs:
                rel = os.path.relpath(imgs[0].resolve(), out_html_dir.resolve())
                return Path(rel).as_posix()
    return None


def find_volume_html_link(base_dir: Path, vol_key: str, total_in_vol: int, out_html_dir: Path) -> str | None:
    candidate_dirs = [base_dir / f"dist_{vol_key}", base_dir / "dist"]
    hint = VOLUME_HINTS.get(vol_key)
    if hint:
        candidate_dirs.insert(0, base_dir / hint["dist_dir"])

    for d in candidate_dirs:
        if not d.exists() or not d.is_dir():
            continue
        preferred = d / f"livro_{total_in_vol}_filmes_{vol_key}.html"
        if preferred.exists():
            return Path(os.path.relpath(preferred.resolve(), out_html_dir.resolve())).as_posix()
        htmls = sorted(d.glob("livro_*.html"))
        if htmls:
            return Path(os.path.relpath(htmls[0].resolve(), out_html_dir.resolve())).as_posix()
    return None


def discover_volume_jsons(base_dir: Path, explicit_inputs: list[Path] | None) -> list[Path]:
    if explicit_inputs:
        return [p for p in explicit_inputs if p.exists()]
    unificado = base_dir / "catalogo_filmes.json"
    if unificado.is_file():
        return [unificado]
    candidates = sorted(base_dir.glob("filmes_*.json"))
    candidates = [
        p for p in candidates
        if not p.name.startswith(("cache_", "relatorio_")) and p.is_file()
    ]
    # Dois JSONs do mesmo volume (filmes_franceses_104 e _250): fica o que tem mais filmes
    por_volume: dict[str, tuple[int, Path]] = {}
    for p in candidates:
        try:
            total = len(json.loads(p.read_text(encoding="utf-8")).get("filmes") or [])
        except (OSError, ValueError):
            continue
        key = infer_volume_key(p)
        if key not in por_volume or total > por_volume[key][0]:
            por_volume[key] = (total, p)
    return sorted(p for _, p in por_volume.values())


def load_catalog(json_paths: list[Path], base_dir: Path, out_html_dir: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[tuple[str, int, list[str]]]]:
    volumes_meta: list[dict[str, Any]] = []
    all_movies: list[dict[str, Any]] = []
    dup_tracker: dict[tuple[str, int], list[str]] = defaultdict(list)

    order_priority = [
        "frances", "franceses", "franca", "japones", "japoneses", "japao", "italiano", "italianos", "italia",
        "leste", "leste_europeu", "sovietico", "alemao", "nordico", "latam", "iberico",
        "asia", "eua", "britanico", "britanico_antipodas", "oriente_africa", "africa", "vanguarda_europeia",
        "era_muda",
    ]

    # Expande tanto o catálogo unificado (catalogo_filmes.json) quanto JSONs avulsos
    entries: list[tuple[str, str, str, dict[str, Any]]] = []
    for jp in json_paths:
        raw = json.loads(jp.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and "acervos" in raw:
            for aid, acervo in raw["acervos"].items():
                vol_key = acervo.get("volume_key") or aid
                entries.append((vol_key, f"{jp.name}#{aid}", aid, acervo))
        else:
            entries.append((infer_volume_key(jp), jp.name, jp.stem, raw))

    def sort_key(item: tuple[str, str, str, dict[str, Any]]) -> tuple[int, str]:
        k, fname, _, _ = item
        idx = order_priority.index(k) if k in order_priority else 999
        return (idx, fname)

    for vol_idx, (vol_key, file_label, fallback_stem, data) in enumerate(sorted(entries, key=sort_key), start=1):
        livro = data.get("livro") or {}
        filmes = data.get("filmes") or []
        hint = VOLUME_HINTS.get(vol_key, {})

        vol_title = livro.get("titulo") or hint.get("label") or fallback_stem
        vol_short = hint.get("label") or vol_title
        vol_html = find_volume_html_link(base_dir, vol_key, len(filmes), out_html_dir)

        volumes_meta.append({
            "key": vol_key,
            "order": vol_idx,
            "file": file_label,
            "titulo": vol_title,
            "label": vol_short,
            "total": len(filmes),
            "html_link": vol_html,
        })

        for f in filmes:
            ano = int(f.get("ano") or 0)
            decada = f"{(ano // 10) * 10}s" if ano >= 1880 else "Sem ano"
            pais_str = (f.get("pais") or hint.get("default_country") or "Não informado").strip()
            paises = split_countries(pais_str)
            diretor_str = (f.get("diretor") or "Não informado").strip()
            diretores = split_directors(diretor_str)
            foto_raw = (f.get("fotografia") or "").strip()
            foto_cat = classify_photo(foto_raw)
            slug = f.get("slug") or f"{int(f.get('id', 0)):03d}"
            thumb = find_local_thumb(base_dir, vol_key, slug, out_html_dir)

            titulo_pt = (f.get("titulo_pt") or f.get("titulo_original") or "").strip()
            titulo_orig = (f.get("titulo_original") or titulo_pt).strip()
            titulo_en = (f.get("titulo_en") or "").strip()
            secao_titulo = (f.get("secao_titulo") or f.get("secao_id") or "").strip()
            parte = (f.get("parte") or "").strip()
            resenha = (f.get("resenha") or "").strip()
            fid = int(f.get("id") or 0)

            search_blob = norm_key(
                f"{titulo_pt} {titulo_orig} {titulo_en} {diretor_str} {pais_str} {ano} {secao_titulo} {parte} {resenha}"
            )

            dup_tracker[(norm_key(titulo_orig), ano)].append(f"{vol_short} (#{fid:03d})")

            all_movies.append({
                "gid": len(all_movies) + 1,
                "vol_key": vol_key,
                "vol_order": vol_idx,
                "vol_label": vol_short,
                "vol_html": f"{vol_html}#filme-{fid:03d}" if vol_html else None,
                "id": fid,
                "slug": slug,
                "parte": parte,
                "capitulo": secao_titulo,
                "titulo_pt": titulo_pt,
                "titulo_original": titulo_orig,
                "titulo_en": titulo_en,
                "ano": ano,
                "decada": decada,
                "pais": pais_str,
                "paises": paises,
                "diretor": diretor_str,
                "diretores": diretores,
                "fotografia": foto_raw or "Não informado",
                "foto_cat": foto_cat,
                "resenha": resenha,
                "thumb": thumb,
                "q": search_blob,
            })

    duplicates = [
        (title_k, yr, locs)
        for (title_k, yr), locs in sorted(dup_tracker.items())
        if len(locs) > 1
    ]
    return volumes_meta, all_movies, duplicates


def build_master_html(volumes_meta: list[dict[str, Any]], movies: list[dict[str, Any]]) -> str:
    years = [m["ano"] for m in movies if m["ano"] > 0]
    span = f"{min(years)}–{max(years)}" if years else ""

    unique_countries = sorted({p for m in movies for p in m["paises"]})
    unique_directors = sorted({d for m in movies for d in m["diretores"]})

    # Serializa os dados para JSON seguro dentro de <script>
    payload_json = json.dumps(
        {"volumes": volumes_meta, "movies": movies},
        ensure_ascii=False,
        separators=(",", ":"),
    ).replace("</", "<\\/")

    return f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Catálogo-Mestre de Cinema ({len(movies)} filmes)</title>
  <style>
    :root {{
      --bg: #0d0f13;
      --surface: #151820;
      --surface-2: #1c202b;
      --border: #2a3040;
      --text: #eceae4;
      --muted: #9aa3b5;
      --accent: #e09f3e;
      --accent-soft: rgba(224, 159, 62, 0.14);
      --danger: #d9534f;
      --radius: 8px;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      background: var(--bg);
      color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
      line-height: 1.5;
    }}
    header.hero {{
      background: linear-gradient(135deg, #0b0d11 0%, #171b24 60%, #1f1912 100%);
      border-bottom: 1px solid var(--border);
      padding: 28px 24px 22px;
    }}
    .wrap {{
      max-width: 1380px;
      margin: 0 auto;
    }}
    .hero-top {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: flex-end;
      gap: 16px;
    }}
    .kicker {{
      font-size: 11px;
      text-transform: uppercase;
      letter-spacing: 0.22em;
      color: var(--accent);
      margin-bottom: 6px;
      font-weight: 700;
    }}
    h1 {{
      margin: 0;
      font-family: Georgia, "Palatino Linotype", serif;
      font-size: clamp(24px, 3vw, 34px);
      font-weight: 700;
      letter-spacing: -0.01em;
    }}
    .stats-strip {{
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      margin-top: 14px;
    }}
    .stat-pill {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 999px;
      padding: 5px 13px;
      font-size: 12.5px;
      color: var(--muted);
    }}
    .stat-pill strong {{ color: var(--text); }}

    /* Barra de filtros */
    .controls {{
      position: sticky;
      top: 0;
      z-index: 40;
      background: rgba(13, 15, 19, 0.96);
      backdrop-filter: blur(8px);
      border-bottom: 1px solid var(--border);
      padding: 14px 24px;
    }}
    .search-row {{
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      margin-bottom: 10px;
    }}
    .search-input {{
      flex: 1 1 320px;
      background: var(--surface);
      border: 1px solid var(--border);
      color: var(--text);
      padding: 10px 14px;
      border-radius: var(--radius);
      font-size: 14.5px;
      outline: none;
    }}
    .search-input:focus, select:focus, .dir-input:focus {{
      border-color: var(--accent);
    }}
    .filters-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
      gap: 8px;
    }}
    select, .dir-input {{
      width: 100%;
      background: var(--surface);
      border: 1px solid var(--border);
      color: var(--text);
      padding: 8px 10px;
      border-radius: var(--radius);
      font-size: 13px;
      outline: none;
    }}
    .btn {{
      background: var(--surface-2);
      color: var(--text);
      border: 1px solid var(--border);
      padding: 9px 13px;
      border-radius: var(--radius);
      font-size: 13px;
      font-weight: 600;
      cursor: pointer;
      white-space: nowrap;
      transition: border-color 0.15s, background 0.15s;
    }}
    .btn:hover {{ border-color: var(--accent); }}
    .btn.primary {{
      background: var(--accent);
      color: #111;
      border-color: var(--accent);
    }}
    .btn.active {{
      background: var(--accent-soft);
      border-color: var(--accent);
      color: var(--accent);
    }}

    /* Toolbar de resultados */
    main {{
      padding: 18px 24px 48px;
    }}
    .toolbar {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      margin-bottom: 16px;
      font-size: 13.5px;
      color: var(--muted);
    }}
    .toolbar-right {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px;
    }}
    .toolbar select {{ width: auto; }}

    /* Cartões */
    .cards-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(330px, 1fr));
      gap: 16px;
    }}
    .card {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      overflow: hidden;
      display: flex;
      flex-direction: column;
      transition: transform 0.15s, border-color 0.15s;
    }}
    .card:hover {{
      border-color: #4b556b;
      transform: translateY(-2px);
    }}
    .card-thumb {{
      width: 100%;
      height: 170px;
      background: #0a0c10;
      overflow: hidden;
      border-bottom: 1px solid var(--border);
    }}
    .card-thumb img {{
      width: 100%;
      height: 100%;
      object-fit: cover;
      display: block;
    }}
    .card-body {{
      padding: 14px 16px 16px;
      display: flex;
      flex-direction: column;
      flex: 1;
    }}
    .card-top {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      font-size: 11px;
      text-transform: uppercase;
      letter-spacing: 0.08em;
      color: var(--accent);
      margin-bottom: 6px;
    }}
    .card-title {{
      margin: 0;
      font-family: Georgia, serif;
      font-size: 18px;
      line-height: 1.2;
      color: var(--text);
    }}
    .card-orig {{
      font-size: 12.5px;
      font-style: italic;
      color: var(--muted);
      margin-top: 3px;
    }}
    .card-meta {{
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      margin: 10px 0;
      font-size: 12px;
    }}
    .badge {{
      display: inline-block;
      padding: 2px 7px;
      border-radius: 4px;
      background: var(--surface-2);
      border: 1px solid var(--border);
      color: var(--text);
      font-size: 11.5px;
    }}
    .badge.pb {{
      background: #000;
      color: #f3f3f3;
      border-color: #555;
    }}
    .badge.clickable {{
      cursor: pointer;
    }}
    .badge.clickable:hover {{
      border-color: var(--accent);
      color: var(--accent);
    }}
    .card-review {{
      margin: 0;
      font-size: 13px;
      color: #d0d4dc;
      line-height: 1.55;
      flex: 1;
    }}
    .card-footer {{
      margin-top: 12px;
      padding-top: 9px;
      border-top: 1px solid var(--border);
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      font-size: 11.5px;
      color: var(--muted);
    }}
    .card-footer a {{
      color: var(--accent);
      text-decoration: none;
      font-weight: 600;
    }}

    /* Tabela compacta */
    .table-wrap {{
      overflow-x: auto;
      border: 1px solid var(--border);
      border-radius: var(--radius);
      background: var(--surface);
    }}
    table {{
      width: 100%;
      border-collapse: collapse;
      font-size: 13px;
    }}
    th, td {{
      padding: 9px 11px;
      text-align: left;
      border-bottom: 1px solid var(--border);
      vertical-align: top;
    }}
    th {{
      background: var(--surface-2);
      color: var(--accent);
      font-size: 11.5px;
      text-transform: uppercase;
      letter-spacing: 0.08em;
      white-space: nowrap;
    }}
    tr:hover td {{ background: rgba(255, 255, 255, 0.025); }}
    .row-title {{ font-family: Georgia, serif; font-weight: 700; font-size: 14px; cursor: pointer; }}
    .row-title:hover {{ color: var(--accent); }}
    .row-orig {{ font-size: 11.5px; color: var(--muted); font-style: italic; }}

    /* Paginação */
    .pager {{
      display: flex;
      justify-content: center;
      align-items: center;
      gap: 10px;
      margin-top: 24px;
    }}

    /* Modal (Roleta & Detalhes) */
    .modal-backdrop {{
      position: fixed;
      inset: 0;
      background: rgba(5, 7, 10, 0.82);
      display: none;
      align-items: center;
      justify-content: center;
      padding: 20px;
      z-index: 100;
    }}
    .modal-backdrop.open {{ display: flex; }}
    .modal {{
      background: var(--surface);
      border: 1px solid var(--accent);
      border-radius: 10px;
      max-width: 680px;
      width: 100%;
      max-height: 90vh;
      overflow-y: auto;
      padding: 22px 24px;
      box-shadow: 0 24px 70px rgba(0, 0, 0, 0.65);
    }}
    .modal-header {{
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 14px;
      margin-bottom: 12px;
    }}
    .modal img {{
      width: 100%;
      max-height: 300px;
      object-fit: cover;
      border-radius: 6px;
      margin-bottom: 14px;
    }}
    .empty {{
      text-align: center;
      padding: 60px 20px;
      color: var(--muted);
      border: 1px dashed var(--border);
      border-radius: var(--radius);
    }}
  </style>
</head>
<body>
  <header class="hero">
    <div class="wrap">
      <div class="hero-top">
        <div>
          <div class="kicker">Coleção Unificada de Cinema Mundial</div>
          <h1>Catálogo-Mestre Pesquisável</h1>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;">
          <button class="btn primary" id="btnRandom">🎲 Sortear Filme</button>
          <button class="btn" id="btnExportCsv">⬇ Exportar CSV</button>
          <button class="btn" id="btnReset">Limpar Filtros</button>
        </div>
      </div>
      <div class="stats-strip">
        <span class="stat-pill"><strong>{len(volumes_meta)}</strong> volume(s) carregado(s)</span>
        <span class="stat-pill"><strong>{len(movies)}</strong> filmes</span>
        <span class="stat-pill"><strong>{len(unique_directors)}</strong> diretores</span>
        <span class="stat-pill"><strong>{len(unique_countries)}</strong> países/territórios</span>
        <span class="stat-pill">Recorte: <strong>{html.escape(span)}</strong></span>
      </div>
    </div>
  </header>

  <section class="controls">
    <div class="wrap">
      <div class="search-row">
        <input type="search" id="q" class="search-input" placeholder="Buscar por título (PT, original ou inglês), diretor, país, tema ou palavra na resenha...">
      </div>
      <div class="filters-grid">
        <select id="fVolume"><option value="">Todos os volumes</option></select>
        <select id="fCountry"><option value="">Todos os países</option></select>
        <select id="fDecade"><option value="">Todas as décadas</option></select>
        <input type="text" id="fDirector" class="dir-input" list="directorsList" placeholder="Filtrar diretor...">
        <datalist id="directorsList"></datalist>
        <select id="fPhoto">
          <option value="">P&amp;B e Cores (todos)</option>
          <option value="P&amp;B">Somente P&amp;B</option>
          <option value="Cores">Somente Cores</option>
          <option value="Misto (P&amp;B e Cores)">Misto (P&amp;B e Cores)</option>
        </select>
        <select id="fChapter"><option value="">Todos os capítulos</option></select>
      </div>
    </div>
  </section>

  <main>
    <div class="wrap">
      <div class="toolbar">
        <div id="resultCount">Carregando...</div>
        <div class="toolbar-right">
          <label for="sortBy">Ordenar:</label>
          <select id="sortBy">
            <option value="vol">Volume / Ordem do Livro</option>
            <option value="year_asc">Ano (mais antigo → recente)</option>
            <option value="year_desc">Ano (mais recente → antigo)</option>
            <option value="title_asc">Título (A–Z)</option>
            <option value="dir_asc">Diretor (A–Z)</option>
          </select>
          <button class="btn active" id="viewCards">Cartões</button>
          <button class="btn" id="viewTable">Tabela</button>
        </div>
      </div>

      <div id="results"></div>
      <div class="pager" id="pager"></div>
    </div>
  </main>

  <div class="modal-backdrop" id="modalBackdrop">
    <div class="modal" id="modalContent"></div>
  </div>

  <script id="catalog-data" type="application/json">{payload_json}</script>
  <script>
    const DATA = JSON.parse(document.getElementById("catalog-data").textContent);
    const MOVIES = DATA.movies;
    const VOLUMES = DATA.volumes;
    const PAGE_SIZE = 60;

    let state = {{
      q: "",
      volume: "",
      country: "",
      decade: "",
      director: "",
      photo: "",
      chapter: "",
      sort: "vol",
      view: "cards",
      page: 1,
    }};

    const els = {{
      q: document.getElementById("q"),
      fVolume: document.getElementById("fVolume"),
      fCountry: document.getElementById("fCountry"),
      fDecade: document.getElementById("fDecade"),
      fDirector: document.getElementById("fDirector"),
      directorsList: document.getElementById("directorsList"),
      fPhoto: document.getElementById("fPhoto"),
      fChapter: document.getElementById("fChapter"),
      sortBy: document.getElementById("sortBy"),
      viewCards: document.getElementById("viewCards"),
      viewTable: document.getElementById("viewTable"),
      results: document.getElementById("results"),
      resultCount: document.getElementById("resultCount"),
      pager: document.getElementById("pager"),
      modalBackdrop: document.getElementById("modalBackdrop"),
      modalContent: document.getElementById("modalContent"),
      btnRandom: document.getElementById("btnRandom"),
      btnExportCsv: document.getElementById("btnExportCsv"),
      btnReset: document.getElementById("btnReset"),
    }};

    function stripAccents(s) {{
      return (s || "")
        .toLowerCase()
        .replace(/æ/g, "ae").replace(/ø/g, "o").replace(/å/g, "a")
        .replace(/þ/g, "th").replace(/ð/g, "d").replace(/ß/g, "ss")
        .normalize("NFD").replace(/[\\u0300-\\u036f]/g, "");
    }}

    function esc(s) {{
      return String(s || "")
        .replace(/&/g, "&amp;").replace(/</g, "&lt;")
        .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
    }}

    function initFilters() {{
      // Volumes
      for (const v of VOLUMES) {{
        const opt = document.createElement("option");
        opt.value = v.key;
        opt.textContent = `${{v.label}} (${{v.total}})`;
        els.fVolume.appendChild(opt);
      }}

      // Países
      const cCounts = new Map();
      for (const m of MOVIES) {{
        for (const p of m.paises) cCounts.set(p, (cCounts.get(p) || 0) + 1);
      }}
      [...cCounts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], "pt")).forEach(([p, c]) => {{
        const opt = document.createElement("option");
        opt.value = p;
        opt.textContent = `${{p}} (${{c}})`;
        els.fCountry.appendChild(opt);
      }});

      // Décadas
      const dCounts = new Map();
      for (const m of MOVIES) dCounts.set(m.decada, (dCounts.get(m.decada) || 0) + 1);
      [...dCounts.entries()].sort((a, b) => a[0].localeCompare(b[0])).forEach(([d, c]) => {{
        const opt = document.createElement("option");
        opt.value = d;
        opt.textContent = `${{d}} (${{c}})`;
        els.fDecade.appendChild(opt);
      }});

      // Diretores (datalist ordenado por quantidade e nome)
      const dirCounts = new Map();
      for (const m of MOVIES) {{
        for (const d of m.diretores) dirCounts.set(d, (dirCounts.get(d) || 0) + 1);
      }}
      [...dirCounts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], "pt")).forEach(([d, c]) => {{
        const opt = document.createElement("option");
        opt.value = d;
        opt.label = `${{d}} (${{c}})`;
        els.directorsList.appendChild(opt);
      }});

      rebuildChapters();
    }}

    function rebuildChapters() {{
      const prev = state.chapter;
      els.fChapter.innerHTML = '<option value="">Todos os capítulos</option>';
      const seen = new Map();
      for (const m of MOVIES) {{
        if (state.volume && m.vol_key !== state.volume) continue;
        const key = `${{m.vol_key}}::${{m.capitulo}}`;
        if (!seen.has(key)) {{
          seen.set(key, {{ label: state.volume ? m.capitulo : `[${{m.vol_label}}] ${{m.capitulo}}`, count: 0 }});
        }}
        seen.get(key).count++;
      }}
      for (const [key, info] of seen.entries()) {{
        const opt = document.createElement("option");
        opt.value = key;
        opt.textContent = `${{info.label}} (${{info.count}})`;
        els.fChapter.appendChild(opt);
      }}
      if ([...seen.keys()].includes(prev)) {{
        els.fChapter.value = prev;
      }} else {{
        state.chapter = "";
      }}
    }}

    function getFiltered() {{
      const terms = stripAccents(state.q).trim().split(/\\s+/).filter(Boolean);
      const dirNorm = stripAccents(state.director).trim();

      const out = MOVIES.filter((m) => {{
        if (state.volume && m.vol_key !== state.volume) return false;
        if (state.country && !m.paises.includes(state.country)) return false;
        if (state.decade && m.decada !== state.decade) return false;
        if (state.photo && m.foto_cat !== state.photo) return false;
        if (state.chapter && `${{m.vol_key}}::${{m.capitulo}}` !== state.chapter) return false;
        if (dirNorm && !stripAccents(m.diretor).includes(dirNorm)) return false;
        if (terms.length) {{
          for (const t of terms) {{
            if (!m.q.includes(t)) return false;
          }}
        }}
        return true;
      }});

      out.sort((a, b) => {{
        switch (state.sort) {{
          case "year_asc": return (a.ano - b.ano) || a.titulo_pt.localeCompare(b.titulo_pt, "pt");
          case "year_desc": return (b.ano - a.ano) || a.titulo_pt.localeCompare(b.titulo_pt, "pt");
          case "title_asc": return a.titulo_pt.localeCompare(b.titulo_pt, "pt");
          case "dir_asc": return a.diretor.localeCompare(b.diretor, "pt") || (a.ano - b.ano);
          default: return (a.vol_order - b.vol_order) || (a.id - b.id);
        }}
      }});
      return out;
    }}

    function render() {{
      const filtered = getFiltered();
      const total = filtered.length;
      const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
      if (state.page > totalPages) state.page = 1;

      const start = (state.page - 1) * PAGE_SIZE;
      const slice = filtered.slice(start, start + PAGE_SIZE);

      els.resultCount.innerHTML = `Exibindo <strong>${{slice.length}}</strong> de <strong>${{total}}</strong> filme(s) filtrado(s) (coleção: ${{MOVIES.length}})`;

      if (!total) {{
        els.results.innerHTML = '<div class="empty">Nenhum filme encontrado com essa combinação de filtros.</div>';
        els.pager.innerHTML = "";
        return;
      }}

      if (state.view === "cards") {{
        els.results.innerHTML = `<div class="cards-grid">${{slice.map(renderCard).join("")}}</div>`;
      }} else {{
        els.results.innerHTML = `
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Vol / #</th>
                  <th>Filme</th>
                  <th>Ano</th>
                  <th>Direção</th>
                  <th>País</th>
                  <th>Foto</th>
                  <th>Capítulo</th>
                </tr>
              </thead>
              <tbody>${{slice.map(renderRow).join("")}}</tbody>
            </table>
          </div>`;
      }}

      renderPager(totalPages);
    }}

    function renderCard(m) {{
      const thumbHtml = m.thumb ? `<div class="card-thumb"><img src="${{esc(m.thumb)}}" alt="${{esc(m.titulo_pt)}}" loading="lazy"></div>` : "";
      const origLine = m.titulo_original && m.titulo_original !== m.titulo_pt
        ? `<div class="card-orig">${{esc(m.titulo_original)}}${{m.titulo_en && m.titulo_en !== m.titulo_original && m.titulo_en !== m.titulo_pt ? " &bull; " + esc(m.titulo_en) : ""}}</div>`
        : "";
      const pbCls = m.foto_cat === "P&B" ? "badge pb" : "badge";
      const linkHtml = m.vol_html ? `<a href="${{esc(m.vol_html)}}" target="_blank">Abrir no livro ↗</a>` : `<span>${{esc(m.capitulo)}}</span>`;

      return `
        <article class="card">
          ${{thumbHtml}}
          <div class="card-body">
            <div class="card-top">
              <span>${{esc(m.vol_label)}}</span>
              <span>#${{String(m.id).padStart(3, "0")}}</span>
            </div>
            <h3 class="card-title">${{esc(m.titulo_pt)}}</h3>
            ${{origLine}}
            <div class="card-meta">
              <span class="badge">${{m.ano}}</span>
              <span class="badge clickable" data-dir="${{esc(m.diretores[0] || m.diretor)}}">${{esc(m.diretor)}}</span>
              <span class="badge">${{esc(m.pais)}}</span>
              <span class="${{pbCls}}">${{esc(m.fotografia)}}</span>
            </div>
            <p class="card-review">${{esc(m.resenha)}}</p>
            <div class="card-footer">
              <span>${{esc(m.capitulo.split("—")[0].trim())}}</span>
              ${{linkHtml}}
            </div>
          </div>
        </article>`;
    }}

    function renderRow(m) {{
      const orig = m.titulo_original && m.titulo_original !== m.titulo_pt ? `<div class="row-orig">${{esc(m.titulo_original)}}</div>` : "";
      const pbCls = m.foto_cat === "P&B" ? "badge pb" : "badge";
      return `
        <tr>
          <td style="white-space:nowrap;">${{esc(m.vol_label.split("—")[0].trim())}} #${{String(m.id).padStart(3, "0")}}</td>
          <td><div class="row-title" data-gid="${{m.gid}}">${{esc(m.titulo_pt)}}</div>${{orig}}</td>
          <td>${{m.ano}}</td>
          <td><span class="badge clickable" data-dir="${{esc(m.diretores[0] || m.diretor)}}">${{esc(m.diretor)}}</span></td>
          <td>${{esc(m.pais)}}</td>
          <td><span class="${{pbCls}}">${{esc(m.fotografia)}}</span></td>
          <td style="color:var(--muted);font-size:12px;">${{esc(m.capitulo)}}</td>
        </tr>`;
    }}

    function renderPager(totalPages) {{
      if (totalPages <= 1) {{ els.pager.innerHTML = ""; return; }}
      els.pager.innerHTML = `
        <button class="btn" ${{state.page <= 1 ? "disabled" : ""}} id="pgPrev">← Anterior</button>
        <span style="color:var(--muted);font-size:13px;">Página <strong>${{state.page}}</strong> de <strong>${{totalPages}}</strong></span>
        <button class="btn" ${{state.page >= totalPages ? "disabled" : ""}} id="pgNext">Próxima →</button>
      `;
      const prev = document.getElementById("pgPrev");
      const next = document.getElementById("pgNext");
      if (prev) prev.onclick = () => {{ state.page--; render(); window.scrollTo({{ top: 0, behavior: "smooth" }}); }};
      if (next) next.onclick = () => {{ state.page++; render(); window.scrollTo({{ top: 0, behavior: "smooth" }}); }};
    }}

    function openModal(m, badgeLabel = "Detalhes do Filme") {{
      const img = m.thumb ? `<img src="${{esc(m.thumb)}}" alt="${{esc(m.titulo_pt)}}">` : "";
      const linkBtn = m.vol_html ? `<a class="btn primary" style="text-decoration:none;" href="${{esc(m.vol_html)}}" target="_blank">Abrir página no livro ↗</a>` : "";
      els.modalContent.innerHTML = `
        <div class="modal-header">
          <div>
            <div class="kicker">${{esc(badgeLabel)}} &bull; ${{esc(m.vol_label)}} #${{String(m.id).padStart(3, "0")}}</div>
            <h2 style="margin:0;font-family:Georgia,serif;">${{esc(m.titulo_pt)}} (${{m.ano}})</h2>
            <div class="card-orig">${{esc(m.titulo_original)}}${{m.titulo_en && m.titulo_en !== m.titulo_original ? " &bull; " + esc(m.titulo_en) : ""}}</div>
          </div>
          <button class="btn" id="closeModal">✕</button>
        </div>
        ${{img}}
        <div class="card-meta">
          <span class="badge">Direção: ${{esc(m.diretor)}}</span>
          <span class="badge">${{esc(m.pais)}}</span>
          <span class="badge">${{esc(m.fotografia)}}</span>
        </div>
        <p style="font-size:12.5px;color:var(--muted);margin:6px 0 10px;">${{esc(m.parte)}}<br>${{esc(m.capitulo)}}</p>
        <p style="font-size:14.5px;line-height:1.65;color:var(--text);">${{esc(m.resenha)}}</p>
        <div style="margin-top:16px;display:flex;gap:10px;justify-content:flex-end;">
          <button class="btn" id="rerollModal">🎲 Sortear outro</button>
          ${{linkBtn}}
        </div>`;
      els.modalBackdrop.classList.add("open");
      document.getElementById("closeModal").onclick = () => els.modalBackdrop.classList.remove("open");
      document.getElementById("rerollModal").onclick = pickRandom;
    }}

    function pickRandom() {{
      const list = getFiltered();
      if (!list.length) return;
      const chosen = list[Math.floor(Math.random() * list.length)];
      openModal(chosen, "Sorteado pela Roleta");
    }}

    function exportCsv() {{
      const list = getFiltered();
      const headers = ["Volume", "ID", "Titulo_PT", "Titulo_Original", "Titulo_EN", "Ano", "Diretor", "Pais", "Fotografia", "Capitulo", "Resenha"];
      const csvEscape = (v) => `"${{String(v ?? "").replace(/"/g, '""')}}"`;
      const rows = [headers.join(",")].concat(
        list.map((m) => [m.vol_label, m.id, m.titulo_pt, m.titulo_original, m.titulo_en, m.ano, m.diretor, m.pais, m.fotografia, m.capitulo, m.resenha].map(csvEscape).join(","))
      );
      const blob = new Blob(["\\uFEFF" + rows.join("\\n")], {{ type: "text/csv;charset=utf-8;" }});
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `catalogo_cinema_filtrado_${{list.length}}.csv`;
      a.click();
      URL.revokeObjectURL(url);
    }}

    // Eventos
    els.q.addEventListener("input", () => {{ state.q = els.q.value; state.page = 1; render(); }});
    els.fVolume.addEventListener("change", () => {{ state.volume = els.fVolume.value; state.page = 1; rebuildChapters(); render(); }});
    els.fCountry.addEventListener("change", () => {{ state.country = els.fCountry.value; state.page = 1; render(); }});
    els.fDecade.addEventListener("change", () => {{ state.decade = els.fDecade.value; state.page = 1; render(); }});
    els.fDirector.addEventListener("input", () => {{ state.director = els.fDirector.value; state.page = 1; render(); }});
    els.fPhoto.addEventListener("change", () => {{ state.photo = els.fPhoto.value; state.page = 1; render(); }});
    els.fChapter.addEventListener("change", () => {{ state.chapter = els.fChapter.value; state.page = 1; render(); }});
    els.sortBy.addEventListener("change", () => {{ state.sort = els.sortBy.value; state.page = 1; render(); }});

    els.viewCards.onclick = () => {{ state.view = "cards"; els.viewCards.classList.add("active"); els.viewTable.classList.remove("active"); render(); }};
    els.viewTable.onclick = () => {{ state.view = "table"; els.viewTable.classList.add("active"); els.viewCards.classList.remove("active"); render(); }};
    els.btnRandom.onclick = pickRandom;
    els.btnExportCsv.onclick = exportCsv;
    els.btnReset.onclick = () => {{
      state = {{ ...state, q: "", volume: "", country: "", decade: "", director: "", photo: "", chapter: "", page: 1 }};
      els.q.value = ""; els.fVolume.value = ""; els.fCountry.value = ""; els.fDecade.value = "";
      els.fDirector.value = ""; els.fPhoto.value = ""; els.fChapter.value = "";
      rebuildChapters();
      render();
    }};

    els.results.addEventListener("click", (ev) => {{
      const dirEl = ev.target.closest("[data-dir]");
      if (dirEl) {{
        state.director = dirEl.getAttribute("data-dir");
        els.fDirector.value = state.director;
        state.page = 1;
        render();
        return;
      }}
      const titleEl = ev.target.closest("[data-gid]");
      if (titleEl) {{
        const gid = Number(titleEl.getAttribute("data-gid"));
        const movie = MOVIES.find((x) => x.gid === gid);
        if (movie) openModal(movie);
      }}
    }});

    els.modalBackdrop.addEventListener("click", (ev) => {{
      if (ev.target === els.modalBackdrop) els.modalBackdrop.classList.remove("open");
    }});
    document.addEventListener("keydown", (ev) => {{
      if (ev.key === "Escape") els.modalBackdrop.classList.remove("open");
    }});

    initFilters();
    render();
  </script>
</body>
</html>
"""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Gera um catálogo-mestre pesquisável em HTML unificando todos os arquivos filmes_*.json da coleção."
    )
    parser.add_argument("--dir", type=Path, default=BASE_DIR, help="Diretório onde ficam os arquivos filmes_*.json (padrão: a pasta do script).")
    parser.add_argument("--inputs", type=Path, nargs="*", default=None, help="Lista explícita de arquivos JSON (opcional).")
    parser.add_argument("--output", type=Path, default=BASE_DIR / "catalogo_mestre_cinema.html", help="Caminho do HTML de saída.")
    return parser.parse_args()


def main() -> None:
    # Títulos com macron ou cirílico quebram o print quando a saída vai para arquivo em cp1252
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = parse_args()
    json_paths = discover_volume_jsons(args.dir, args.inputs)
    if not json_paths:
        raise SystemExit(f"Nenhum arquivo 'filmes_*.json' encontrado em: {args.dir.resolve()}")

    args.output.parent.mkdir(parents=True, exist_ok=True)
    volumes_meta, movies, duplicates = load_catalog(json_paths, args.dir, args.output.parent)
    html_text = build_master_html(volumes_meta, movies)
    args.output.write_text(html_text, encoding="utf-8")

    print(f"Catálogo-mestre gerado: {args.output}")
    print(f"Volumes incluídos ({len(volumes_meta)}):")
    for v in volumes_meta:
        print(f"  - {v['file']:28s} -> {v['label']} ({v['total']} filmes)")
    print(f"Total unificado: {len(movies)} filmes")

    if duplicates:
        print(f"\n[Aviso] {len(duplicates)} título(s) aparecem em mais de um volume:")
        for tk, yr, locs in duplicates:
            print(f"  * {tk} ({yr}): {', '.join(locs)}")
    else:
        print("Verificação cruzada: 0 duplicatas entre os volumes carregados.")


if __name__ == "__main__":
    main()
