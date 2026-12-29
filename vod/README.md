# Servidor próprio de vídeo

Os vídeos que você tem viram HLS neste computador e tocam na ficha do catálogo, antes da cópia em domínio
público. Só a conta Google do dono assiste.

```
input/ ─► media-worker (ffmpeg) ─► output/<slug>/ ─► origin-server ─► edge-cache ─► navegador
               │                                                       │
               └─► Firestore videos/<slug>               auth-gateway ─┘ (token de mídia)
```

- **media-worker** vigia `input/`. Cada vídeo que para de crescer vira HLS em segmentos de 6 s em
  `output/<slug>/`: H.264 de 8 bits é copiado, o resto é convertido; HDR passa por tone mapping para SDR;
  cada faixa de áudio vira uma rendição AAC com o idioma; as legendas em texto, embutidas ou ao lado do
  arquivo, viram `.vtt`. No fim, grava `videos/<slug>` no Firestore.
- **origin-server** (nginx) só serve `output/`. Nunca fica exposto: a borda chega nele pela rede do Docker ou
  pela tailnet.
- **auth-gateway** troca o login do Firebase por um token de mídia (HMAC, vale 6 h e só para um filme), se a
  conta estiver em `ALLOWED_EMAILS` com o e-mail verificado.
- **edge-cache** (nginx) é o que o navegador vê. Confere o token em cada playlist, segmento, legenda e pôster;
  guarda segmentos, legendas e pôster por 60 min (a chave do cache não leva o token); playlists não ficam
  em cache.

No catálogo, a ficha procura `videos/<slug>` pelo título original, em português ou em inglês, mais o ano.
Achando, aparece **Assistir (servidor próprio)**, e a cópia em domínio público, quando existe, fica como
segunda opção. O player é o hls.js; no Safari, o HLS do próprio navegador. As legendas viram `<track>`, há um
seletor de áudio, o progresso fica no navegador a cada 5 s (`progress:local:<slug>`), o filme continua de onde
parou e, no fim, é marcado como visto.

## Preparar (uma vez)

1. Instale o Docker Desktop.
2. `cp .env.example .env` e preencha `MEDIA_TOKEN_SECRET`
   (`python -c "import secrets; print(secrets.token_urlsafe(48))"`). Neste computador o `.env` já existe,
   com o segredo gerado.
3. Conta de serviço do Firebase: Console do Firebase > Configurações do projeto > Contas de serviço > Gerar
   nova chave privada. Salve como `secrets/serviceAccountKey.json`. O worker precisa dela para gravar no
   Firestore; o gateway a usa para barrar login revogado. `secrets/`, `.env`, `input/` e `output/` ficam
   fora do git.
4. `docker compose up -d --build`

A regra do Firestore que libera `videos/{slug}` só para a conta do dono está em `../firestore.rules`
(publicada com `npx firebase-tools@16.0.1 deploy --only firestore:rules`).

## Pôr um filme

Copie o arquivo para `input/` com o título e o ano que o catálogo usa, de preferência o título original (o
que aparece em itálico sob o título na ficha):

```
Nosferatu, eine Symphonie des Grauens (1922).mkv
Nosferatu, eine Symphonie des Grauens (1922).pt-BR.srt     legenda ao lado (opcional)
Nosferatu, eine Symphonie des Grauens (1922).en.forced.srt  forçada; .sdh marca legenda para surdos
```

Nomes de release também servem (`Le.Samourai.1967.1080p.BluRay.mkv` vira `le-samourai-1967`). Quando o
arquivo para de crescer, o worker começa; acompanhe com `docker compose logs -f media-worker`. Pronto, o
arquivo vai para `input/processados/`; se falhar, para `input/falhas/`, com o motivo num `.erro.txt`.

Com a ficha aberta, um filme recém-empacotado aparece quando a ficha é aberta de novo, até um minuto depois.

## Assistir fora deste computador

A borda em `http://localhost:8080` só serve o navegador deste computador. O site publicado consegue chamá-la,
e o Chrome pode pedir permissão para "acessar dispositivos na rede local". Para o iPhone ou outra rede, há
dois caminhos. Nos dois, depois de trocar `EDGE_PUBLIC_BASE_URL` no `.env`, rode `docker compose up -d`: o
worker passa sozinho os vídeos já prontos para o endereço novo.

### Cloudflare Tunnel (sem VPS e sem abrir porta)

1. No painel Cloudflare Zero Trust: Networks > Tunnels > Create a tunnel (cloudflared). Copie o token para
   `CLOUDFLARE_TUNNEL_TOKEN`.
2. Em Public Hostname, aponte um subdomínio seu (por exemplo `video.seudominio.com`) para o serviço
   `http://edge-cache:8080`.
3. No `.env`: `EDGE_PUBLIC_BASE_URL=https://video.seudominio.com`
4. `docker compose --profile cloudflare up -d --build`

Atenção aos termos da Cloudflare: o plano gratuito não foi feito para servir muito vídeo. Para uso pessoal,
de uma pessoa, costuma passar; se for além disso, prefira a VPS.

### VPS com Tailscale

A borda roda numa VPS com HTTPS (Caddy e Let's Encrypt) e busca os vídeos em casa pela tailnet; o cache da VPS
poupa o upload de casa quando o mesmo trecho é visto de novo.

1. Na política da tailnet (Access controls), crie as tags e libere só a borda para o origin:
   ```json
   "tagOwners": { "tag:vod-origin": ["autogroup:admin"], "tag:vod-edge": ["autogroup:admin"] },
   "grants": [{ "src": ["tag:vod-edge"], "dst": ["tag:vod-origin"], "ip": ["tcp:80"] }]
   ```
2. Em casa: gere uma auth key com a tag `tag:vod-origin`, ponha em `TS_AUTHKEY` e rode
   `docker compose --profile tailscale up -d --build`. O origin entra na tailnet como `filmes-vod-origin`.
3. Na VPS: instale o Tailscale (`tailscale up --advertise-tags=tag:vod-edge`), copie a pasta `vod/`, faça
   `cp vps/.env.example vps/.env` e preencha `EDGE_DOMAIN`, `ORIGIN_TAILNET_ADDR`
   (`tailscale ip -4 filmes-vod-origin`) e um `MEDIA_TOKEN_SECRET` próprio da VPS.
4. Aponte o DNS do `EDGE_DOMAIN` (registro A) para a VPS e rode
   `docker compose -f vps/docker-compose.yml --env-file vps/.env up -d --build`.
5. Em casa, no `.env`: `EDGE_PUBLIC_BASE_URL=https://<EDGE_DOMAIN>`, e `docker compose up -d`.

A VPS não precisa da conta de serviço: o gateway de lá confere o login com as chaves públicas do Google.

## Segurança

- CORS não protege o conteúdo (quem pede direto o ignora); só serve para o navegador. Ficam liberados o site
  (`*.web.app` e `*.firebaseapp.com` do projeto) e, para teste, `localhost`. Quem protege é o token, conferido
  em cada pedido, inclusive nos que saem do cache.
- O token só abre os arquivos de um filme e vence em 6 h; o player pede outro sozinho. No log da borda ele
  aparece mascarado (`/s/-/...`). Quem copiar um endereço com token assiste àquele filme até o token vencer.
- `meta.json`, `.staging/` e `.falhas/` não são servidos.
- O documento `videos/<slug>` só a conta do dono lê; só a conta de serviço grava.

## Cache em RAM

Por padrão o cache da borda fica num volume em disco. Para usar a memória, troque no `docker-compose.yml`, no
serviço `edge-cache`, a linha do volume `edge_cache` por:

```yaml
    tmpfs:
      - /var/cache/nginx/hls:size=2g
```

e ponha `EDGE_CACHE_MAX_SIZE=1800m` no `.env` (um pouco menos que o tmpfs).

## Limites

- Legenda em imagem (PGS do Blu-ray, VobSub do DVD) fica de fora: viraria texto só com OCR. Converta antes
  (no Subtitle Edit, por exemplo) e ponha a `.srt` ao lado do vídeo.
- Converter na CPU é lento: um longa em 1080p pode levar mais que a duração do filme. O H.264 de 8 bits, que é
  copiado, fica pronto em segundos.
- O upload de casa limita quem assiste de fora: o master informa a taxa de cada vídeo (`BANDWIDTH`).
  `VIDEO_MAXRATE` limita a taxa na conversão; `COPY_MAX_MBPS` manda converter o H.264 acima de uma taxa.
- Áudio AC-3, E-AC-3 ou DTS em 5.1 vira AAC estéreo.
- Dolby Vision perfil 5 (sem camada HDR10) sai com as cores erradas no tone mapping.
- Se o ano do arquivo não bater com o do catálogo, a ficha não acha o vídeo: renomeie e ponha de novo.

## Arquivos

| Caminho | O quê |
| --- | --- |
| `docker-compose.yml` | worker, origin, gateway e borda; perfis `tailscale` e `cloudflare` |
| `worker/process_media.py` | o media-worker (variáveis em `.env.example`) |
| `auth/gateway.py` | o auth-gateway |
| `origin/`, `edge/`, `nginx-snippets/` | configuração do nginx (templates com envsubst da imagem oficial) |
| `vps/` | a borda na VPS (Caddy + edge-cache + gateway) |
| `tailscale/serve.json` | publica o origin na tailnet |
| `frontend-snippet/` | `vod-player.js`, o mesmo player para outra página do site, e um exemplo |

Testado no Windows, sem Docker: o worker com o ffmpeg 8.1 sobre vídeos sintéticos (H.264 copiado, HEVC 10 bits
HDR convertido para SDR, só vídeo, arquivo quebrado, legenda em cp1252), o nginx 1.30.9 com os templates
(tokens, CORS, cache, Range e travessia de caminho) e o catálogo no Chrome (hls.js, legendas, áudio,
progresso, retomada, "visto" no fim, renovação do token). As imagens Docker em si não foram montadas aqui.
