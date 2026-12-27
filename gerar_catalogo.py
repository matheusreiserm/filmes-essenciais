#!/usr/bin/env python3
"""
Gera o catálogo interativo dos filmes, a partir dos mesmos JSONs, caches e frames dos livros.
Cada acervo (França, Japão, Itália, Leste Europeu, Língua Alemã, Nórdico, América Latina, Ibérico &
Mediterrâneo, Ásia, EUA & Canadá, Britânico & Antípodas, Oriente Médio & África) vira uma coleção
da mesma página, com troca no topo.

Saída, em site/ (o branch gh-pages do repositório, publicado no GitHub Pages):
- index.html: a página inteira. Abre também direto do disco e funciona sem internet (as fontes
  caem para as do sistema). As marcações "visto" e "quero ver" ficam guardadas no navegador; os
  botões Exportar e Importar levam as marcações de um aparelho para outro.
- <pasta do acervo>/<id>.webp: os frames de cada filme, 3 vagas de 960x540 empilhadas.
- <pasta do acervo>/miniaturas.webp: as miniaturas da grade, todas numa só imagem.

Só as imagens de filmes cujos frames mudaram são refeitas (manifestos em .catalogo_manifestos/).
Rode antes os geradores dos livros, que buscam os dados no TMDB e baixam os frames, e, se quiser,
buscar_frames_extras.py, que completa os frames que faltam no TMDB.

    python gerar_catalogo.py
    python gerar_catalogo.py --refazer-imagens
    python gerar_catalogo.py --publicar          # gera, faz o commit do site e o push do gh-pages
"""

from __future__ import annotations

import argparse
import html
import json
import math
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from gerar_livro_cinema_frances import BASE_DIR, clean_overview, collect_local_frames

FRAME = (960, 540)
MINIATURA = (320, 180)
VAGAS = 3
COLUNAS_MINI = 10
MODELO = BASE_DIR / "catalogo_modelo.html"
SITE = BASE_DIR / "site"
MANIFESTOS = BASE_DIR / ".catalogo_manifestos"
TITULO_PAGINA = "Filmes Essenciais"

# Um acervo por livro. `prefixo` entra na chave das marcações; `ancora`, no link direto (#f055, #j055).
# O acervo francês usa prefixo vazio para manter as marcações já feitas.
COLECOES = [
    {
        "id": "fr", "nome": "França", "pasta": "f", "prefixo": "", "ancora": "f",
        "input": BASE_DIR / "filmes_franceses_250.json",
        "cache": BASE_DIR / "cache_tmdb.json",
        "frames": BASE_DIR / "frames",
    },
    {
        "id": "ja", "nome": "Japão", "pasta": "j", "prefixo": "ja-", "ancora": "j",
        "input": BASE_DIR / "filmes_japoneses_250.json",
        "cache": BASE_DIR / "cache_tmdb_japones.json",
        "frames": BASE_DIR / "frames_japones",
    },
    {
        "id": "it", "nome": "Itália", "pasta": "i", "prefixo": "it-", "ancora": "i",
        "input": BASE_DIR / "filmes_italianos_250.json",
        "cache": BASE_DIR / "cache_tmdb_italiano.json",
        "frames": BASE_DIR / "frames_italiano",
    },
    {
        "id": "le", "nome": "Leste Europeu", "pasta": "l", "prefixo": "le-", "ancora": "l",
        "input": BASE_DIR / "filmes_leste_europeu_250.json",
        "cache": BASE_DIR / "cache_tmdb_leste_europeu.json",
        "frames": BASE_DIR / "frames_leste_europeu",
    },
    {
        "id": "de", "nome": "Língua Alemã", "pasta": "a", "prefixo": "de-", "ancora": "a",
        "input": BASE_DIR / "filmes_alemao_250.json",
        "cache": BASE_DIR / "cache_tmdb_alemao.json",
        "frames": BASE_DIR / "frames_alemao",
    },
    {
        "id": "no", "nome": "Nórdico", "pasta": "n", "prefixo": "no-", "ancora": "n",
        "input": BASE_DIR / "filmes_nordico_250.json",
        "cache": BASE_DIR / "cache_tmdb_nordico.json",
        "frames": BASE_DIR / "frames_nordico",
    },
    {
        "id": "la", "nome": "América Latina", "pasta": "t", "prefixo": "la-", "ancora": "t",
        "input": BASE_DIR / "filmes_latam_250.json",
        "cache": BASE_DIR / "cache_tmdb_latam.json",
        "frames": BASE_DIR / "frames_latam",
    },
    {
        "id": "ib", "nome": "Ibérico & Mediterrâneo", "pasta": "b", "prefixo": "ib-", "ancora": "b",
        "input": BASE_DIR / "filmes_iberico_250.json",
        "cache": BASE_DIR / "cache_tmdb_iberico.json",
        "frames": BASE_DIR / "frames_iberico",
    },
    {
        "id": "as", "nome": "Ásia", "pasta": "s", "prefixo": "as-", "ancora": "s",
        "input": BASE_DIR / "filmes_asia_250.json",
        "cache": BASE_DIR / "cache_tmdb_asia.json",
        "frames": BASE_DIR / "frames_asia",
    },
    {
        "id": "us", "nome": "EUA & Canadá", "pasta": "u", "prefixo": "us-", "ancora": "u",
        "input": BASE_DIR / "filmes_eua_250.json",
        "cache": BASE_DIR / "cache_tmdb_eua.json",
        "frames": BASE_DIR / "frames_eua",
    },
    {
        "id": "uk", "nome": "Britânico & Antípodas", "pasta": "k", "prefixo": "uk-", "ancora": "k",
        "input": BASE_DIR / "filmes_britanico_antipodas_250.json",
        "cache": BASE_DIR / "cache_tmdb_britanico_antipodas.json",
        "frames": BASE_DIR / "frames_britanico_antipodas",
    },
    {
        "id": "oa", "nome": "Oriente Médio & África", "pasta": "o", "prefixo": "oa-", "ancora": "o",
        "input": BASE_DIR / "filmes_oriente_africa_250.json",
        "cache": BASE_DIR / "cache_tmdb_oriente_africa.json",
        "frames": BASE_DIR / "frames_oriente_africa",
    },
    {
        "id": "vg", "nome": "Vanguardas Europeias", "pasta": "v", "prefixo": "vg-", "ancora": "v",
        "input": BASE_DIR / "filmes_vanguarda_europeia_250.json",
        "cache": BASE_DIR / "cache_tmdb_vanguarda_europeia.json",
        "frames": BASE_DIR / "frames_vanguarda_europeia",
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
    """'P&B / sépia' -> 'P&B'; 'P&B / inserções em cores' -> 'Mista'."""
    t = foto.lower()
    pb, cor = "p&b" in t, "cor" in t
    if pb and cor:
        return "Mista"
    return "P&B" if pb else ("Cores" if cor else "")


def json_para_script(obj: Any) -> str:
    """JSON seguro dentro de <script type="application/json">."""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")


def montar_colecao(conf: dict[str, Any], pasta_saida: Path, refazer: bool) -> dict[str, Any]:
    data = json.loads(conf["input"].read_text(encoding="utf-8"))
    cache = json.loads(conf["cache"].read_text(encoding="utf-8")) if conf["cache"].exists() else {}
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
            "tmdb": c.get("tmdb_id"),
            # Minisséries de TV (Welt am Draht) ficam em /tv/ no TMDB
            "tmdbTipo": c.get("tmdb_tipo") or "",
            "imdb": c.get("imdb_id"),
            "frames": min(len(frames), VAGAS),
            "mini": i if frames else -1,
        })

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


def montar(pasta_saida: Path, refazer: bool) -> None:
    colecoes: list[dict[str, Any]] = []
    for conf in COLECOES:
        if not conf["input"].exists():
            print(f"  {conf['nome']}: {conf['input'].name} não encontrado; acervo fica de fora.")
            continue
        colecoes.append(montar_colecao(conf, pasta_saida, refazer))
    if not colecoes:
        raise SystemExit("Nenhum JSON de filmes encontrado.")

    primeira = colecoes[0]
    texto = (
        MODELO.read_text(encoding="utf-8")
        .replace("__TITULO__", html.escape(TITULO_PAGINA))
        .replace("__H1__", html.escape(primeira["titulo"]))
        .replace("__SUBTITULO__", html.escape(primeira["subtitulo"]))
        .replace("__DADOS__", json_para_script({"colecoes": colecoes}))
    )
    cabeca, corpo = texto.split("<!--CORPO-->", 1)
    pagina = pasta_saida / "index.html"
    pagina.write_text(
        '<!doctype html>\n<html lang="pt-BR">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">\n'
        + cabeca + "</head>\n<body>\n" + corpo + "</body>\n</html>\n",
        encoding="utf-8",
    )
    # Sem o Jekyll do GitHub Pages: o site já está pronto, é só servir os arquivos
    (pasta_saida / ".nojekyll").touch()

    total, volume = 0, 0
    for c in colecoes:
        arquivos = sorted((pasta_saida / c["pasta"]).glob("*.webp"))
        total += len(arquivos)
        volume += sum(p.stat().st_size for p in arquivos)
        print(f"{c['nome']}: {len(c['filmes'])} filmes, {len(arquivos)} imagens "
              f"({sum(p.stat().st_size for p in arquivos) / 1e6:.1f} MB)")
    print(f"\nPágina: {pagina} ({pagina.stat().st_size / 1e6:.1f} MB)")
    print(f"Imagens: {total} arquivos, {volume / 1e6:.1f} MB")


def publicar(pasta_saida: Path) -> None:
    """Commit e push do site (a pasta é um worktree do branch gh-pages)."""
    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(pasta_saida), *args], check=True, text=True, capture_output=True)

    if not (pasta_saida / ".git").exists():
        raise SystemExit(f"{pasta_saida} não é um worktree do gh-pages (git worktree add site gh-pages).")
    git("add", "-A")
    if not git("status", "--porcelain").stdout.strip():
        print("Nada mudou no site; nada a publicar.")
        return
    git("commit", "-q", "-m", "Atualiza o catálogo")
    git("push", "-q")
    print("Site enviado ao GitHub; o Pages publica em um ou dois minutos.")


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Gera o catálogo interativo (site do GitHub Pages).")
    parser.add_argument("--output-dir", type=Path, default=SITE, help="Pasta do site (padrão: site/).")
    parser.add_argument("--refazer-imagens", action="store_true", help="Refaz todas as imagens do catálogo.")
    parser.add_argument("--publicar", action="store_true", help="Depois de gerar, faz o commit e o push do site.")
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    montar(args.output_dir, args.refazer_imagens)
    if args.publicar:
        publicar(args.output_dir)


if __name__ == "__main__":
    main()
