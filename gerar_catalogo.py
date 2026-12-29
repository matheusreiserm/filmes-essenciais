#!/usr/bin/env python3
"""
Gera o catálogo interativo dos filmes, a partir dos mesmos JSONs, caches e frames dos livros.
Cada acervo (França, Japão, Itália, Leste Europeu, Língua Alemã, Nórdico, América Latina, Ibérico &
Mediterrâneo, Ásia, EUA & Canadá, Britânico & Antípodas, Oriente Médio & África, Vanguardas Europeias,
Era Muda) vira uma coleção da mesma página, com troca no topo.

Duas saídas:
- catalogo_local/: o catálogo inteiro, sem cifra, para abrir direto do disco (funciona sem
  internet; as fontes caem para as do sistema). index.html com os dados embutidos;
  <pasta do acervo>/<id>.webp com os frames de cada filme (3 vagas de 960x540 empilhadas);
  <pasta do acervo>/miniaturas.webp com as miniaturas da grade, todas numa só imagem.
- site/: o que vai ao Firebase Hosting (https://filmes-essenciais.firebaseapp.com). Os dados
  (dados.bin) e as imagens (<pasta>/<id>.bin) vão cifrados com AES-256-GCM; a página pede o login
  Google e busca a chave no Firestore, que só a conta do dono lê (firestore.rules). A chave fica
  no .env (CHAVE_SITE); na primeira publicação o script a cria e a grava no Firestore.
  A cifra é determinística: imagem que não mudou sai igual e o deploy não a envia de novo.

As marcações "visto" e "quero ver" ficam guardadas no navegador; os botões Exportar e Importar
levam as marcações de um aparelho para outro.

Só as imagens de filmes cujos frames mudaram são refeitas (manifestos em .catalogo_manifestos/).
Rode antes os geradores dos livros, que buscam os dados no TMDB e baixam os frames, e, se quiser,
buscar_frames_extras.py, que completa os frames que faltam no TMDB.

    python gerar_catalogo.py
    python gerar_catalogo.py --refazer-imagens
    python gerar_catalogo.py --publicar          # gera, cifra e publica no Firebase Hosting
    python gerar_catalogo.py --gravar-chave      # grava de novo no Firestore a chave do .env
"""

from __future__ import annotations

import argparse
import base64
import copy
import gzip
import hashlib
import hmac
import html
import json
import math
import os
import re
import secrets
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
VALID_IMG_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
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


def clean_overview(text: str) -> str:
    """Tira resíduos comuns das sinopses do TMDB, como a classificação etária "(e 16 - Estimado 16 Anos)"
    ou "(e Livre - Estimado Livre)"."""
    text = re.sub(r"\s*\(\s*e\s+[^()]*?-\s*Estimado\b[^()]*\)\.?\s*$", "", text, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", text).strip()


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

FRAME = (960, 540)
MINIATURA = (320, 180)
VAGAS = 3
COLUNAS_MINI = 10
MODELO = BASE_DIR / "catalogo_modelo.html"
ACESSO = BASE_DIR / "catalogo_acesso.html"
PWA = BASE_DIR / "pwa"
LOCAL = BASE_DIR / "catalogo_local"
SITE = BASE_DIR / "site"
MANIFESTOS = BASE_DIR / ".catalogo_manifestos"
MARCA_CHAVE = MANIFESTOS / "chave_no_firestore"
DOMINIO_PUBLICO = BASE_DIR / "dominio_publico.json"
TITULO_PAGINA = "Filmes Essenciais"

FIREBASE_PROJETO = "filmes-essenciais"
FIREBASE_TOOLS = "firebase-tools@16.0.1"
FIREBASE_SDK = "13.5.1"
# Configuração web do Firebase: é pública por natureza; o que protege a chave são as regras do Firestore
FIREBASE_CONFIG = {
    "apiKey": "AIzaSyAxnhA4LVU_GHv9GiJfrR7QxvnsdEwUOUg",
    "authDomain": "filmes-essenciais.firebaseapp.com",
    "projectId": FIREBASE_PROJETO,
    "appId": "1:89371605238:web:d21844d060fccd407294d7",
}
ENTRADA_LOCAL = ('<script>iniciarCatalogo(JSON.parse(document.getElementById("dados").textContent), '
                 "(u) => Promise.resolve(u));</script>\n")

# Um acervo por livro (todos unificados em catalogo_filmes.json e cache_tmdb.json).
# `prefixo` entra na chave das marcações; `ancora`, no link direto (#f055, #j055).
# O acervo francês usa prefixo vazio para manter as marcações já feitas.
COLECOES = [
    {
        "id": "fr", "nome": "França", "pasta": "f", "prefixo": "", "ancora": "f",
        "input": CATALOGO_FILMES,
        "cache": CACHE_TMDB,
        "frames": BASE_DIR / "frames",
    },
    {
        "id": "ja", "nome": "Japão", "pasta": "j", "prefixo": "ja-", "ancora": "j",
        "input": CATALOGO_FILMES,
        "cache": CACHE_TMDB,
        "frames": BASE_DIR / "frames_japones",
    },
    {
        "id": "it", "nome": "Itália", "pasta": "i", "prefixo": "it-", "ancora": "i",
        "input": CATALOGO_FILMES,
        "cache": CACHE_TMDB,
        "frames": BASE_DIR / "frames_italiano",
    },
    {
        "id": "le", "nome": "Leste Europeu", "pasta": "l", "prefixo": "le-", "ancora": "l",
        "input": CATALOGO_FILMES,
        "cache": CACHE_TMDB,
        "frames": BASE_DIR / "frames_leste_europeu",
    },
    {
        "id": "de", "nome": "Língua Alemã", "pasta": "a", "prefixo": "de-", "ancora": "a",
        "input": CATALOGO_FILMES,
        "cache": CACHE_TMDB,
        "frames": BASE_DIR / "frames_alemao",
    },
    {
        "id": "no", "nome": "Nórdico", "pasta": "n", "prefixo": "no-", "ancora": "n",
        "input": CATALOGO_FILMES,
        "cache": CACHE_TMDB,
        "frames": BASE_DIR / "frames_nordico",
    },
    {
        "id": "la", "nome": "América Latina", "pasta": "t", "prefixo": "la-", "ancora": "t",
        "input": CATALOGO_FILMES,
        "cache": CACHE_TMDB,
        "frames": BASE_DIR / "frames_latam",
    },
    {
        "id": "ib", "nome": "Ibérico & Mediterrâneo", "pasta": "b", "prefixo": "ib-", "ancora": "b",
        "input": CATALOGO_FILMES,
        "cache": CACHE_TMDB,
        "frames": BASE_DIR / "frames_iberico",
    },
    {
        "id": "as", "nome": "Ásia", "pasta": "s", "prefixo": "as-", "ancora": "s",
        "input": CATALOGO_FILMES,
        "cache": CACHE_TMDB,
        "frames": BASE_DIR / "frames_asia",
    },
    {
        "id": "us", "nome": "EUA & Canadá", "pasta": "u", "prefixo": "us-", "ancora": "u",
        "input": CATALOGO_FILMES,
        "cache": CACHE_TMDB,
        "frames": BASE_DIR / "frames_eua",
    },
    {
        "id": "uk", "nome": "Britânico & Antípodas", "pasta": "k", "prefixo": "uk-", "ancora": "k",
        "input": CATALOGO_FILMES,
        "cache": CACHE_TMDB,
        "frames": BASE_DIR / "frames_britanico_antipodas",
    },
    {
        "id": "oa", "nome": "Oriente Médio & África", "pasta": "o", "prefixo": "oa-", "ancora": "o",
        "input": CATALOGO_FILMES,
        "cache": CACHE_TMDB,
        "frames": BASE_DIR / "frames_oriente_africa",
    },
    {
        "id": "vg", "nome": "Vanguardas Europeias", "pasta": "v", "prefixo": "vg-", "ancora": "v",
        "input": CATALOGO_FILMES,
        "cache": CACHE_TMDB,
        "frames": BASE_DIR / "frames_vanguarda_europeia",
    },
    {
        "id": "mu", "nome": "Era Muda", "pasta": "m", "prefixo": "mu-", "ancora": "m",
        "input": CATALOGO_FILMES,
        "cache": CACHE_TMDB,
        "frames": BASE_DIR / "frames_era_muda",
    },
]

CJK_CIRILICO = re.compile(r"[Ѐ-ӿႠ-ჿ԰-֏぀-ヿ㐀-鿿가-힯]")


def recorte_16_9(img):
    w, h = img.size
    alvo = 16 / 9
    if w / h > alvo:
        nw = round(h * alvo)
        x = (w - nw) // 2
        return img.crop((x, 0, x + nw, h))
    nh = round(w / alvo)
    y = (h - nh) // 2
    return img.crop((0, y, w, y + nh))


def abrir_frame(path: Path, tamanho: tuple[int, int]):
    from PIL import Image, ImageOps

    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        return recorte_16_9(im).resize(tamanho, Image.LANCZOS)


def assinatura(caminhos: list[Path]) -> list[list[Any]]:
    return [[str(p), int(p.stat().st_mtime)] for p in caminhos]


def gravar_frames(frames: list[Path], destino: Path) -> None:
    """Os frames de um filme, 3 vagas de 960x540 empilhadas; vaga sem frame fica preta."""
    from PIL import Image

    folha = Image.new("RGB", (FRAME[0], FRAME[1] * VAGAS))
    for k, p in enumerate(frames[:VAGAS]):
        folha.paste(abrir_frame(p, FRAME), (0, FRAME[1] * k))
    folha.save(destino, "WEBP", quality=76, method=5)


def gravar_miniaturas(primeiros: list[Path | None], destino: Path) -> None:
    from PIL import Image

    linhas = math.ceil(len(primeiros) / COLUNAS_MINI)
    folha = Image.new("RGB", (MINIATURA[0] * COLUNAS_MINI, MINIATURA[1] * linhas), (40, 44, 56))
    for i, p in enumerate(primeiros):
        if p is not None:
            folha.paste(abrir_frame(p, MINIATURA), (MINIATURA[0] * (i % COLUNAS_MINI), MINIATURA[1] * (i // COLUNAS_MINI)))
    folha.save(destino, "WEBP", quality=70, method=5)


def grupo_foto(foto: str) -> str:
    """'P&B / sépia' e 'P&B / Tingido' -> 'P&B'; 'P&B / inserções em cores', 'P&B / Colorido à mão' e
    'P&B / Technicolor' (sequências em cor) -> 'Mista'."""
    t = foto.lower()
    pb, cor = "p&b" in t, "cor" in t or "color" in t
    if pb and cor:
        return "Mista"
    return "P&B" if pb else ("Cores" if cor else "")


def videos_em_dominio_publico() -> dict[str, dict[str, Any]]:
    """As cópias escolhidas e já conferidas em dominio_publico.json (buscar_dominio_publico.py), por
    "acervo/slug". A página só mostra o vídeo quando o filme está em domínio público no dia."""
    if not DOMINIO_PUBLICO.exists():
        return {}
    saida = {}
    for chave, entrada in json.loads(DOMINIO_PUBLICO.read_text(encoding="utf-8")).items():
        e = next((c for c in entrada.get("candidatas", []) if c["status"] == "aceita"), None)
        if not e or not e.get("conferida"):
            continue
        saida[chave] = {
            "fonte": "Internet Archive" if e["fonte"] == "archive" else "Wikimedia Commons",
            "pagina": e["pagina"],
            "duracao": e["duracao"],
            "fontes": [{"src": s["src"], "type": s["type"], "altura": s["altura"]} for s in e["fontes"]],
        }
        # Seriado em episódios ou longa em rolos: a página toca uma parte depois da outra
        if e.get("partes"):
            saida[chave]["partes"] = [
                {"duracao": p["duracao"], "fontes": [{"src": s["src"], "type": s["type"], "altura": s["altura"]} for s in p["fontes"]]}
                for p in e["partes"]
            ]
    return saida


def json_para_script(obj: Any) -> str:
    """JSON seguro dentro de <script type="application/json">."""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")


def montar_colecao(conf: dict[str, Any], pasta_saida: Path, refazer: bool) -> dict[str, Any]:
    data = carregar_dados_acervo(conf["input"], conf["id"])
    cache = carregar_cache_tmdb(conf["cache"], conf["id"])
    livro = data["livro"]
    pasta_img = pasta_saida / conf["pasta"]
    pasta_img.mkdir(parents=True, exist_ok=True)
    # Fora do site: o manifesto guarda caminhos locais dos frames, que não precisam ir a público
    manifesto_path = MANIFESTOS / f"{conf['pasta']}.json"
    manifesto_path.parent.mkdir(exist_ok=True)
    manifesto = {} if refazer or not manifesto_path.exists() else json.loads(manifesto_path.read_text(encoding="utf-8"))
    novo_manifesto: dict[str, Any] = {}

    frames_por_filme = [collect_local_frames(f, conf["frames"]) for f in data["filmes"]]

    # Uma imagem por filme com frames
    esperados = {"miniaturas.webp"}
    refeitas = 0
    for filme, frames in zip(data["filmes"], frames_por_filme):
        if not frames:
            continue
        nome = f"{int(filme['id']):03d}.webp"
        esperados.add(nome)
        sig = assinatura(frames[:VAGAS])
        novo_manifesto[nome] = sig
        if manifesto.get(nome) != sig or not (pasta_img / nome).exists():
            gravar_frames(frames, pasta_img / nome)
            refeitas += 1
    print(f"  {conf['nome']}: {len(esperados) - 1} imagens de filmes ({refeitas} refeitas)")

    primeiros = [fr[0] if fr else None for fr in frames_por_filme]
    sig = [[str(p), int(p.stat().st_mtime)] if p else None for p in primeiros]
    novo_manifesto["miniaturas.webp"] = sig
    if manifesto.get("miniaturas.webp") != sig or not (pasta_img / "miniaturas.webp").exists():
        gravar_miniaturas(primeiros, pasta_img / "miniaturas.webp")

    # Tira imagens que não fazem mais parte do acervo (inclusive os pacotes de vários filmes de antes)
    for velho in pasta_img.glob("*.webp"):
        if velho.name not in esperados:
            velho.unlink()
    manifesto_path.write_text(json.dumps(novo_manifesto), encoding="utf-8")

    videos = videos_em_dominio_publico()
    # Os filmes em domínio público hoje e os que entram no próximo 1º de janeiro
    ultimo_ano_livre = date.today().year - 70
    filmes: list[dict[str, Any]] = []
    for i, (filme, frames) in enumerate(zip(data["filmes"], frames_por_filme)):
        c = cache.get(filme["slug"]) or {}
        sinopse = (filme.get("sinopse") or "").strip()
        idioma = ""
        if not sinopse:
            sinopse = clean_overview(c.get("sinopse") or "")
            idioma = str(c.get("sinopse_idioma") or "")[:2]
            idioma = "" if idioma == "pt" else idioma
        nativo = (c.get("tmdb_original_title") or "").strip()
        foto = filme.get("fotografia") or ""
        tmdb_raw = filme.get("tmdb_id") if filme.get("tmdb_id") is not None else c.get("tmdb_id")
        if filme.get("sem_tmdb") and filme.get("tmdb_id") is None:
            tmdb_raw = None
        tmdb_id = int(tmdb_raw) if tmdb_raw not in (None, "") else None
        filmes.append({
            "id": int(filme["id"]),
            "titulo": filme["titulo_pt"],
            "original": filme["titulo_original"],
            "ingles": filme.get("titulo_en") or "",
            # Título na escrita original (kanji, cirílico, georgiano), quando o TMDB tem
            "nativo": nativo if CJK_CIRILICO.search(nativo) else "",
            "ano": int(filme["ano"]),
            "diretor": filme["diretor"],
            "pais": filme.get("pais") or "",
            "secao": filme["secao_id"],
            "foto": foto,
            "fotoGrupo": grupo_foto(foto),
            "resenha": filme.get("resenha") or "",
            "sinopse": sinopse,
            "sinopseIdioma": idioma,
            "duracao": c.get("runtime") or None,
            "tmdb": tmdb_id,
            "tmdb_id": tmdb_id,
            # Minisséries de TV (Welt am Draht) ficam em /tv/ no TMDB
            "tmdbTipo": filme.get("tmdb_tipo") or c.get("tmdb_tipo") or "",
            "imdb": c.get("imdb_id"),
            "frames": min(len(frames), VAGAS),
            "mini": i if frames else -1,
        })
        video = videos.get(f"{conf['id']}/{filme['slug']}")
        if video and int(filme["ano"]) <= ultimo_ano_livre:
            filmes[-1]["video"] = video

    return {
        "id": conf["id"],
        "nome": conf["nome"],
        "pasta": conf["pasta"],
        "prefixo": conf["prefixo"],
        "ancora": conf["ancora"],
        "titulo": livro["titulo"],
        "subtitulo": livro.get("subtitulo") or "",
        "secoes": [{"id": s["id"], "parte": s["parte"], "titulo": s["titulo"]} for s in livro["secoes"]],
        "miniaturas": {"colunas": COLUNAS_MINI, "linhas": math.ceil(len(filmes) / COLUNAS_MINI)},
        "mini": f"{conf['pasta']}/miniaturas.webp",
        "vagas": VAGAS,
        "filmes": filmes,
    }


def escrever_pagina(
    destino: Path, primeira: dict[str, Any], dados: str, entrada: str, pwa: bool = False
) -> None:
    """index.html a partir do modelo; `dados` (o JSON embutido) entra por último, por ser o maior."""
    texto = (
        MODELO.read_text(encoding="utf-8")
        .replace("__TITULO__", html.escape(TITULO_PAGINA))
        .replace("__H1__", html.escape(primeira["titulo"]))
        .replace("__SUBTITULO__", html.escape(primeira["subtitulo"]))
        .replace("__ENTRADA__", entrada)
        .replace("__DADOS__", dados)
    )
    meta_pwa = ""
    if pwa:
        meta_pwa = (
            '<link rel="manifest" href="/manifest.webmanifest">\n'
            '<link rel="icon" type="image/png" sizes="32x32" href="/favicon-32.png">\n'
            '<link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png">\n'
            '<meta name="theme-color" content="#f1f2f5" media="(prefers-color-scheme: light)">\n'
            '<meta name="theme-color" content="#0c101b" media="(prefers-color-scheme: dark)">\n'
            '<meta name="apple-mobile-web-app-capable" content="yes">\n'
            '<meta name="mobile-web-app-capable" content="yes">\n'
            '<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">\n'
            '<meta name="apple-mobile-web-app-title" content="Filmes">\n'
        )
    cabeca, corpo = texto.split("<!--CORPO-->", 1)
    destino.write_text(
        '<!doctype html>\n<html lang="pt-BR">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">\n'
        '<meta name="robots" content="noindex, nofollow">\n'
        + meta_pwa
        + cabeca + "</head>\n<body>\n" + corpo + "</body>\n</html>\n",
        encoding="utf-8",
    )


def montar(pasta_saida: Path, refazer: bool) -> list[dict[str, Any]]:
    """A cópia local, sem cifra: index.html com os dados embutidos e as imagens em .webp."""
    colecoes: list[dict[str, Any]] = []
    for conf in COLECOES:
        if not conf["input"].exists():
            print(f"  {conf['nome']}: {conf['input'].name} não encontrado; acervo fica de fora.")
            continue
        colecoes.append(montar_colecao(conf, pasta_saida, refazer))
    if not colecoes:
        raise SystemExit("Nenhum JSON de filmes encontrado.")

    pagina = pasta_saida / "index.html"
    dados = f'<script type="application/json" id="dados">{json_para_script({"colecoes": colecoes})}</script>'
    escrever_pagina(pagina, colecoes[0], dados, ENTRADA_LOCAL)

    total, volume = 0, 0
    for c in colecoes:
        arquivos = sorted((pasta_saida / c["pasta"]).glob("*.webp"))
        total += len(arquivos)
        volume += sum(p.stat().st_size for p in arquivos)
        print(f"{c['nome']}: {len(c['filmes'])} filmes, {len(arquivos)} imagens "
              f"({sum(p.stat().st_size for p in arquivos) / 1e6:.1f} MB)")
    print(f"\nCópia local: {pagina} ({pagina.stat().st_size / 1e6:.1f} MB)")
    print(f"Imagens: {total} arquivos, {volume / 1e6:.1f} MB")
    return colecoes


def chave_do_site() -> bytes:
    """A chave AES-256 do site publicado (CHAVE_SITE no .env); cria uma se não houver."""
    load_dotenv_file()
    valor = os.environ.get("CHAVE_SITE", "").strip()
    if valor:
        chave = base64.b64decode(valor)
        if len(chave) != 32:
            raise SystemExit("CHAVE_SITE, no .env, não tem 32 bytes.")
        return chave
    chave = secrets.token_bytes(32)
    texto = base64.b64encode(chave).decode()
    env = BASE_DIR / ".env"
    antes = env.read_bytes() if env.exists() else b""
    with env.open("ab") as fh:
        if antes and not antes.endswith(b"\n"):
            fh.write(b"\n")
        fh.write("\n# Chave AES-256 do catálogo publicado; a cópia que o navegador usa fica no Firestore\n"
                 f"CHAVE_SITE={texto}\n".encode())
    os.environ["CHAVE_SITE"] = texto
    print("Chave nova do site criada no .env (CHAVE_SITE); vai ao Firestore na publicação.")
    return chave


def impressao(chave: bytes) -> str:
    """Identifica a chave sem revelá-la (para saber qual delas já está no Firestore)."""
    return hmac.new(chave, b"filmes-essenciais/impressao", hashlib.sha256).hexdigest()[:16]


def cifrar_site(colecoes: list[dict[str, Any]], origem: Path, destino: Path, chave: bytes) -> None:
    """O site publicado: dados e imagens da cópia local cifrados com AES-256-GCM. Cada arquivo é o
    nonce (12 bytes) seguido do texto cifrado, com o caminho do arquivo como dado associado. O nonce
    sai de um HMAC do caminho e do conteúdo: conteúdo igual dá arquivo igual, e conteúdo diferente,
    nonce diferente."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if (destino / ".git").exists():
        raise SystemExit(f"{destino} ainda é um worktree do git; o site publicado agora é só a pasta cifrada.")
    destino.mkdir(parents=True, exist_ok=True)
    aes = AESGCM(chave)
    chave_nonce = hmac.new(chave, b"filmes-essenciais/nonce", hashlib.sha256).digest()
    gravados = 0

    def cifrar(caminho: str, dados: bytes) -> str:
        """Grava destino/caminho cifrado e devolve a versão (começo do nonce), que vai no endereço."""
        nonlocal gravados
        nonce = hmac.new(chave_nonce, caminho.encode() + b"\0" + dados, hashlib.sha256).digest()[:12]
        alvo = destino / caminho
        igual = False
        if alvo.exists() and alvo.stat().st_size == len(nonce) + len(dados) + 16:
            with alvo.open("rb") as fh:
                igual = fh.read(len(nonce)) == nonce
        if not igual:
            alvo.parent.mkdir(parents=True, exist_ok=True)
            alvo.write_bytes(nonce + aes.encrypt(nonce, dados, caminho.encode()))
            gravados += 1
        return nonce[:6].hex()

    publicas = copy.deepcopy(colecoes)
    esperados = {"index.html", "dados.bin"}
    for c in publicas:
        pasta = c["pasta"]
        esperados.add(pasta)
        nomes = {"miniaturas.bin"}
        mini = f"{pasta}/miniaturas.bin"
        c["mini"] = f"{mini}?v={cifrar(mini, (origem / pasta / 'miniaturas.webp').read_bytes())}"
        for f in c["filmes"]:
            if f["frames"] > 0:
                nome = f"{int(f['id']):03d}.bin"
                versao = cifrar(f"{pasta}/{nome}", (origem / pasta / f"{int(f['id']):03d}.webp").read_bytes())
                f["img"] = f"{pasta}/{nome}?v={versao}"
                nomes.add(nome)
        for velho in (destino / pasta).iterdir():
            if velho.is_file() and velho.name not in nomes:
                velho.unlink()

    json_publico = json.dumps({"colecoes": publicas}, ensure_ascii=False, separators=(",", ":"))
    cifrar("dados.bin", gzip.compress(json_publico.encode("utf-8"), compresslevel=9, mtime=0))
    entrada = (
        ACESSO.read_text(encoding="utf-8")
        .replace("__AUTH_DOMAIN__", FIREBASE_CONFIG["authDomain"])
        .replace("__SDK__", FIREBASE_SDK)
        .replace("__FIREBASE__", json.dumps(FIREBASE_CONFIG))
    )
    escrever_pagina(destino / "index.html", publicas[0], "", entrada, pwa=True)

    # Copia os arquivos do PWA (manifesto, service worker e ícones) sem regravar se iguais
    if PWA.is_dir():
        for arq in sorted(PWA.iterdir()):
            if not arq.is_file():
                continue
            esperados.add(arq.name)
            alvo = destino / arq.name
            conteudo = arq.read_bytes()
            if not alvo.exists() or alvo.read_bytes() != conteudo:
                alvo.write_bytes(conteudo)
                gravados += 1

    # Tira o que sobrou de acervos ou publicações antigas
    for velho in destino.iterdir():
        if velho.name in esperados:
            continue
        if velho.is_dir() and re.fullmatch(r"[a-z]", velho.name):
            shutil.rmtree(velho)
        elif velho.is_file():
            velho.unlink()

    arquivos = [p for p in destino.rglob("*") if p.is_file()]
    print(f"Site cifrado: {destino} ({len(arquivos)} arquivos, {sum(p.stat().st_size for p in arquivos) / 1e6:.1f} MB; "
          f"{gravados} gravados agora)")


def npx(*args: str) -> None:
    exe = shutil.which("npx.cmd") or shutil.which("npx") or "npx"
    subprocess.run([exe, "--yes", *args], cwd=BASE_DIR, check=True)


def gravar_chave(chave: bytes) -> None:
    """Grava a chave do .env no Firestore (acesso/chave), com o login do Firebase CLI."""
    npx("-p", FIREBASE_TOOLS, "node", str(BASE_DIR / "gravar_chave_firestore.js"), FIREBASE_PROJETO)
    MARCA_CHAVE.parent.mkdir(exist_ok=True)
    MARCA_CHAVE.write_text(impressao(chave), encoding="utf-8")


def publicar() -> None:
    npx(FIREBASE_TOOLS, "deploy", "--only", "hosting", "--project", FIREBASE_PROJETO, "--non-interactive")
    print(f"Publicado em https://{FIREBASE_CONFIG['authDomain']}/")


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Gera o catálogo interativo (cópia local e site cifrado).")
    parser.add_argument("--refazer-imagens", action="store_true", help="Refaz todas as imagens do catálogo.")
    parser.add_argument("--publicar", action="store_true", help="Depois de gerar, publica o site no Firebase Hosting.")
    parser.add_argument("--gravar-chave", action="store_true", help="Grava de novo no Firestore a chave do .env.")
    args = parser.parse_args()
    LOCAL.mkdir(parents=True, exist_ok=True)
    colecoes = montar(LOCAL, args.refazer_imagens)
    chave = chave_do_site()
    cifrar_site(colecoes, LOCAL, SITE, chave)
    gravada = MARCA_CHAVE.exists() and MARCA_CHAVE.read_text(encoding="utf-8").strip() == impressao(chave)
    if args.publicar:
        publicar()
    # A chave vai ao Firestore depois do deploy, para o site no ar nunca ficar com uma chave que não o abre
    if args.gravar_chave or (args.publicar and not gravada):
        gravar_chave(chave)
    elif not gravada:
        print("A chave do .env ainda não está no Firestore: ela vai na próxima publicação (--publicar).")


if __name__ == "__main__":
    main()
