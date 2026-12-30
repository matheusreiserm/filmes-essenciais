# Filmes Essenciais

Catálogo interativo de catorze acervos de 250 filmes cada (França, Japão, Itália, Leste Europeu,
Língua Alemã, Nórdico, América Latina, Ibérico & Mediterrâneo, Ásia, EUA & Canadá, Britânico &
Antípodas, Oriente Médio & África, Vanguardas Europeias e Era Muda), com busca, filtros, sorteio e
marcações de "visto" e "quero ver".

Site: <https://filmes-essenciais.firebaseapp.com> (só abre com a conta Google do dono)

## O que há aqui

- `catalogo_filmes.json`: catálogo unificado dos 14 acervos (3.500 filmes, em `acervos.<id>`), com
  seções, resenhas e as sinopses traduzidas quando o TMDB não tinha versão em português. Campos
  postos à mão: `tmdb_id` fixa o casamento com o TMDB; `imdb_id` (`tt0012345`, ou o link da página
  do IMDb) também fixa, pelo IMDb; `sem_tmdb`, com o `imdb_id`, marca filme que não existe no TMDB;
  `duracao_min` corrige a duração do TMDB.
- `cache_tmdb.json`: cache unificado do que veio do TMDB para os 14 acervos (em `acervos.<id>`),
  para não buscar tudo de novo.
- `buscar_tmdb.py`: busca no TMDB os filmes que ainda não estão no cache (dados, sinopse e até 3
  frames, em `frames_<acervo>/<slug>/`) e aponta no fim os casamentos para conferir.
- `buscar_frames_extras.py`: completa os frames que o TMDB não tem, com o próprio TMDB sem filtro
  de idioma, o Wikimedia Commons, a MUBI (pelo Wikidata) e, se pedido, a busca de imagens do
  Tavily. O registro do que foi aceito ou recusado fica em `frames_extras.json`.
- `buscar_dominio_publico.py`: acha cópias dos filmes em domínio público no Brasil (Wikimedia Commons e
  Internet Archive, pelo Wikidata e por busca), que tocam na própria ficha. O registro das escolhidas,
  reservas e recusadas fica em `dominio_publico.json`; só entram no site as conferidas.
- `gerar_catalogo.py` + `catalogo_modelo.html`: geram o catálogo em duas versões: `catalogo_local/`,
  sem cifra, que abre direto do disco, e `site/`, a que vai ao Firebase Hosting.
- `catalogo_acesso.html`: a entrada do site publicado (login Google e decifração no navegador).
- `firebase.json`, `.firebaserc`, `firestore.rules` e `gravar_chave_firestore.js`: o projeto
  Firebase `filmes-essenciais` (Hosting, Firestore e login Google).
- `vod/`: o servidor próprio de vídeo (Docker: FFmpeg, nginx com cache e tokens de mídia). Os filmes que
  passam por ele tocam na ficha antes da cópia em domínio público; veja `vod/README.md`.

As pastas `frames*/` (imagens originais, perto de 1 GB), `catalogo_local/` e `site/` ficam só no
computador.

## Atualizar o site

```bash
python buscar_tmdb.py               # só quando entra filme novo no catalogo_filmes.json
python gerar_catalogo.py --publicar
```

Gera a cópia local e o site cifrado e publica no Firebase Hosting; só sobem os arquivos que mudaram.
O site não acompanha o GitHub: ele é montado neste computador, com os frames e a chave do `.env`, que
não vão para o repositório. Um commit no GitHub só chega ao site quando o `--publicar` roda aqui.
Usa o Node (`npx firebase-tools`) com o login do Firebase CLI (`npx firebase-tools login`, uma vez
por computador).

## Acesso

O Hosting serve arquivos para qualquer um, por isso os dados (`dados.bin`) e as imagens
(`<pasta>/<id>.bin`) vão cifrados com AES-256-GCM. A página pede o login Google e lê a chave no
Firestore, cujas regras só liberam a leitura para a conta do dono; sem a chave, os arquivos não
servem para nada. A chave fica no `.env` (`CHAVE_SITE`); se ela se perder, apague a linha e rode
`--publicar`: o script cria outra, cifra tudo de novo e a grava no Firestore. Para regravar a chave
atual no Firestore: `python gerar_catalogo.py --gravar-chave`.

No iPhone, use o endereço `firebaseapp.com` (o `web.app` redireciona para ele): o Safari só mantém o
login no mesmo domínio do Firebase Auth.

## Usar como aplicativo (iPhone e Smart TV)

A pasta `pwa/` traz o manifesto (`manifest.webmanifest`), o *service worker* (`sw.js`) e os ícones
para instalar o catálogo como aplicativo (PWA) depois de rodar `python gerar_catalogo.py --publicar`.

- **iPhone:** abra `https://filmes-essenciais.firebaseapp.com` no **Safari**, faça login com sua
  conta Google, toque em **Compartilhar** (quadrado com seta) → **Adicionar à Tela de Início** →
  **Adicionar**. O ícone "Filmes" abre em tela cheia como app.
- **Smart TV (AirPlay / espelhamento):** com o iPhone e a TV na mesma rede Wi-Fi, abra o catálogo
  no iPhone e use o ícone de **AirPlay** do player (nos filmes em domínio público) ou o **Espelhamento
  de Tela** na Central de Controle do iPhone.
- **Navegador da Smart TV:** também abre o endereço, mas o login Google costuma ser mais prático
  feito pelo celular com espelhamento.

As marcações (*visto* / *quero ver*) e o progresso de vídeo (*Continuar assistindo*) ficam guardados no
navegador e, no site publicado, **sincronizam automaticamente com a sua conta Google** no Firestore
(`usuarios/<uid>`, protegido em `firestore.rules` apenas para a conta do dono). Os botões "Exportar
marcações" e "Importar" continuam disponíveis como backup manual ou para uso na cópia local.

## Procurar qualquer filme

A aba **Procurar**, depois dos acervos, procura qualquer filme no TMDB (o título, ou o título e o ano:
`Persona 1966`) e mostra cartão e ficha como os dos acervos: direção, ano, país, duração, gêneros,
sinopse e até 3 frames. O filme que já está num acervo abre a ficha de lá. Para assistir, a ficha
oferece a cópia do servidor próprio, quando há, e, para filme em domínio público no Brasil, a cópia
que o Wikidata indica no Wikimedia Commons ou no Internet Archive. Essas cópias não passam pela
conferência das dos acervos: só a duração precisa bater com a do TMDB. Visto e Quero ver também valem
ali (guardados como `tm-<id do TMDB>`) e vão junto no Exportar e Importar.

A consulta sai do navegador com a chave do TMDB do `.env`, que vai cifrada nos dados do site. Na cópia
local, ela fica em texto puro no `index.html`, que só existe neste computador.

## Filmes em domínio público

No Brasil, a obra audiovisual fica protegida por 70 anos contados de 1º de janeiro do ano seguinte
ao lançamento (Lei 9.610/98, art. 44): em 2026, os filmes até 1955. Para esses, a ficha mostra o
botão "Assistir", que toca a cópia escolhida ali mesmo, e o filtro "Todos os filmes" ganha a opção
"Para assistir aqui". O ano de referência é o do catálogo. A busca já traz os filmes que entram em
domínio público no próximo 1º de janeiro, e a página só os mostra a partir desse dia.

```bash
python buscar_dominio_publico.py                 # busca (pula os já buscados; --sem-copia refaz os que não acharam)
python buscar_dominio_publico.py --folha         # folhas para conferir, em revisao_dominio_publico/
python buscar_dominio_publico.py --recusar vg/074
python buscar_dominio_publico.py --conferido vg  # depois de conferir as folhas do acervo
python buscar_dominio_publico.py --igualar       # filmes repetidos entre acervos ficam com a melhor cópia conferida
python gerar_catalogo.py --publicar
```

O `--igualar` só compara cópias já conferidas: rode-o depois do `--conferido` do acervo novo. Seriado em
episódios e longa em rolos vêm em partes, e a ficha passa sozinha de uma para a outra. Filme que
sobreviveu só em parte leva no JSON `duracao_copia_min`, a duração do que restou, para a busca aceitar
a cópia.

O ponto em que cada filme parou fica no navegador (`catalogo-filmes-progresso-v1`, a cada 5 s): a ficha
oferece continuar dali, os filmes começados aparecem em "Continuar assistindo" e, no fim da última parte,
o filme é marcado como visto. O mesmo vale para os filmes do servidor próprio (`vod/`), cujo ponto fica em
`progress:local:<slug>`.

## Chaves

Num arquivo `.env` ao lado dos scripts, fora do repositório: `TMDB_API_KEY=...` e `CHAVE_SITE=...`
(esta o próprio script cria).

## Créditos

Dados, sinopses e a maior parte dos frames: The Movie Database (TMDB). Este projeto usa a API do
TMDB, mas não é endossado nem certificado pelo TMDB. Frames complementares: Wikimedia Commons, MUBI
e busca de imagens na web. Vídeos dos filmes em domínio público: Wikimedia Commons e Internet Archive,
tocados direto de lá.
