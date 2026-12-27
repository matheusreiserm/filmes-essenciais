# Filmes Essenciais

Catálogo interativo de treze acervos de 250 filmes cada (França, Japão, Itália, Leste Europeu,
Língua Alemã, Nórdico, América Latina, Ibérico & Mediterrâneo, Ásia, EUA & Canadá, Britânico &
Antípodas, Oriente Médio & África e Vanguardas Europeias), com busca, filtros, sorteio e marcações
de "visto" e "quero ver".

Site: https://matheusreiserm.github.io/filmes-essenciais/

## O que há aqui

- `filmes_<acervo>_250.json`: a lista de cada acervo, com seções, resenhas e as sinopses traduzidas
  quando o TMDB não tinha versão em português.
- `gerar_livro_cinema_<acervo>.py`: busca cada filme no TMDB (dados, sinopse e até 3 frames) e
  monta o livro do acervo. O motor comum é `gerar_livro_cinema_frances.py`; cada acervo guarda só
  a busca adaptada a ele e o projeto gráfico do livro.
- `cache_tmdb_<acervo>.json`: o que veio do TMDB, para não buscar tudo de novo.
- `buscar_frames_extras.py`: completa os frames que o TMDB não tem, com o próprio TMDB sem filtro
  de idioma, o Wikimedia Commons, a MUBI (pelo Wikidata) e, se pedido, a busca de imagens do
  Tavily. O registro do que foi aceito ou recusado fica em `frames_extras.json`.
- `gerar_catalogo.py` + `catalogo_modelo.html`: geram o site em `site/`.
- `gerar_catalogo_mestre.py`: índice único de todos os volumes, para uso no computador.

As pastas `frames*/` (imagens originais, perto de 1 GB) e `dist*/` (livros) ficam só no
computador. O site gerado vive no branch `gh-pages`, publicado pelo GitHub Pages.

## Atualizar o site

```
python gerar_catalogo.py --publicar
```

Gera a página e as imagens que mudaram, faz o commit no `gh-pages` e o push. Num computador novo,
antes da primeira vez: `git worktree add site gh-pages`.

As marcações ficam no navegador de cada aparelho. Para levá-las a outro, use "Exportar marcações"
num e "Importar" no outro.

## Chave do TMDB

Num arquivo `.env` ao lado dos scripts, fora do repositório: `TMDB_API_KEY=...`

## Créditos

Dados, sinopses e a maior parte dos frames: The Movie Database (TMDB). Este projeto usa a API do
TMDB, mas não é endossado nem certificado pelo TMDB. Frames complementares: Wikimedia Commons, MUBI
e busca de imagens na web.
