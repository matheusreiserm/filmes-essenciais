#!/usr/bin/env python3
"""
auth-gateway: emite e confere os tokens de mídia da camada de borda.

CORS não protege nada: qualquer programa pede o vídeo direto, sem passar pelo navegador. Quem protege
o conteúdo é este token, que a borda confere em cada playlist, segmento e legenda.

    GET /session?scope=<slug>     Authorization: Bearer <ID token do Firebase>
        Confere o ID token com o firebase-admin; o e-mail tem de estar em ALLOWED_EMAILS e verificado.
        Devolve {"token", "expiresAt", "scope"}: um token HMAC-SHA256 que vale MEDIA_TOKEN_TTL segundos
        e só abre os arquivos de <slug>/. O navegador põe o token no caminho, /s/<token>/<slug>/...,
        e assim os endereços relativos da playlist (segmentos, áudio, legendas) já o carregam.
    GET /verify                   (só o nginx chama, pelo auth_request; cabeçalho X-Original-URI)
        204 se o token do URI vale para aquele slug; 401 se falta, está errado ou venceu; 403 se é de outro slug.
    GET /healthz                  200

Configuração: MEDIA_TOKEN_SECRET (32+ caracteres), MEDIA_TOKEN_TTL (padrão 21600 s), ALLOWED_EMAILS,
FIREBASE_PROJECT_ID e, opcional, FIREBASE_CREDENTIALS. Sem a conta de serviço (o caso da borda na VPS), o ID
token é conferido com as chaves públicas do Firebase Auth; com ela, o firebase-admin barra também o login revogado.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

SEGREDO = os.environ.get("MEDIA_TOKEN_SECRET", "").strip().encode()
TTL = int(os.environ.get("MEDIA_TOKEN_TTL", "21600"))
EMAILS = {e.strip().lower() for e in os.environ.get("ALLOWED_EMAILS", "").split(",") if e.strip()}
PROJETO = os.environ.get("FIREBASE_PROJECT_ID", "").strip()
CREDENCIAIS = os.environ.get("FIREBASE_CREDENTIALS", "").strip()
PORTA = int(os.environ.get("AUTH_PORT", "8081"))

ESCOPO = re.compile(r"^[a-z0-9][a-z0-9-]{0,119}$")
URI_MIDIA = re.compile(r"^/s/(?P<carga>[A-Za-z0-9_-]+)\.(?P<assinatura>[A-Za-z0-9_-]+)/(?P<caminho>[^?#]*)")

logger = logging.getLogger("auth-gateway")
_trava = threading.Lock()
_app: Any = None
_requisicao: Any = None


def _b64(dados: bytes) -> str:
    return base64.urlsafe_b64encode(dados).rstrip(b"=").decode("ascii")


def _unb64(texto: str) -> bytes:
    return base64.urlsafe_b64decode(texto + "=" * (-len(texto) % 4))


def _assinar(carga: bytes) -> bytes:
    return hmac.new(SEGREDO, carga, hashlib.sha256).digest()


def emitir_token(escopo: str, agora: float | None = None) -> tuple[str, int]:
    validade = int(agora if agora is not None else time.time()) + TTL
    carga = f"{escopo}|{validade}".encode()
    return f"{_b64(carga)}.{_b64(_assinar(carga))}", validade


def conferir_uri(uri: str, agora: float | None = None) -> int:
    m = URI_MIDIA.match(uri or "")
    if not m:
        return 401
    try:
        carga, assinatura = _unb64(m["carga"]), _unb64(m["assinatura"])
    except (binascii.Error, ValueError):
        return 401
    if not hmac.compare_digest(_assinar(carga), assinatura):
        return 401
    try:
        escopo, validade = carga.decode("ascii").rsplit("|", 1)
        vence = int(validade)
    except ValueError:
        return 401
    if vence < (agora if agora is not None else time.time()):
        return 401
    partes = unquote(m["caminho"]).split("/")
    if len(partes) < 2 or ".." in partes or "" in partes:
        return 403
    if escopo != "*" and partes[0] != escopo:
        return 403
    return 204


def _por_chaves_publicas(id_token: str) -> dict[str, Any]:
    """Assinatura (chaves públicas do Firebase Auth), validade, projeto (aud) e emissor (iss) do ID token."""
    global _requisicao
    import cachecontrol
    import requests
    from google.auth.transport.requests import Request
    from google.oauth2 import id_token as google_id_token

    if _requisicao is None:
        # As chaves ficam em cache pelo tempo que o Google manda no Cache-Control
        _requisicao = Request(session=cachecontrol.CacheControl(requests.Session()))
    claims = dict(google_id_token.verify_firebase_token(id_token, _requisicao, audience=PROJETO,
                                                        clock_skew_in_seconds=10))
    if claims.get("iss") != f"https://securetoken.google.com/{PROJETO}" or not claims.get("sub"):
        raise ValueError("ID token de outro emissor")
    return claims


def tem_credencial() -> bool:
    return bool(CREDENCIAIS) and os.path.isfile(CREDENCIAIS) and os.access(CREDENCIAIS, os.R_OK)


def verificar_id_token(id_token: str) -> dict[str, Any]:
    """Claims do ID token do Firebase. O firebase-admin só confere o token com uma credencial (o cliente de
    auth pede uma ao ser criado); sem a conta de serviço, a conferência é feita aqui, com o google-auth."""
    global _app
    with _trava:
        if not tem_credencial():
            return _por_chaves_publicas(id_token)
        import firebase_admin
        from firebase_admin import auth, credentials

        if _app is None:
            _app = firebase_admin.initialize_app(credentials.Certificate(CREDENCIAIS), {"projectId": PROJETO},
                                                 name="auth-gateway")
        return auth.verify_id_token(id_token, app=_app, check_revoked=True)


class Gateway(BaseHTTPRequestHandler):
    server_version = "vod-auth/1.0"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        logger.debug("%s %s", self.address_string(), format % args)

    def _responder(self, codigo: int, corpo: dict[str, Any] | None = None) -> None:
        dados = json.dumps(corpo, ensure_ascii=False).encode() if corpo is not None else b""
        self.send_response(codigo)
        if dados:
            self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(dados)))
        self.end_headers()
        if dados and self.command != "HEAD":
            self.wfile.write(dados)

    def do_GET(self) -> None:
        rota = urlsplit(self.path)
        if rota.path == "/verify":
            self._responder(conferir_uri(self.headers.get("X-Original-URI", "")))
        elif rota.path == "/session":
            self._sessao(parse_qs(rota.query).get("scope", [""])[0])
        elif rota.path == "/healthz":
            self._responder(200, {"ok": True})
        else:
            self._responder(404, {"erro": "não encontrado"})

    do_HEAD = do_GET

    def _sessao(self, escopo: str) -> None:
        if not ESCOPO.match(escopo):
            self._responder(400, {"erro": "scope deve ser o slug do vídeo"})
            return
        cabecalho = self.headers.get("Authorization", "")
        if not cabecalho.startswith("Bearer "):
            self._responder(401, {"erro": "falta o ID token do Firebase"})
            return
        try:
            claims = verificar_id_token(cabecalho[7:].strip())
        except Exception as exc:  # noqa: BLE001 (token inválido, vencido, revogado ou chaves fora do ar)
            logger.info("ID token recusado: %s", type(exc).__name__)
            self._responder(401, {"erro": "ID token inválido ou vencido"})
            return
        email = str(claims.get("email") or "").lower()
        if email not in EMAILS or claims.get("email_verified") is not True:
            logger.warning("conta sem acesso aos vídeos: %s", email or "(sem e-mail)")
            self._responder(403, {"erro": "esta conta não tem acesso aos vídeos"})
            return
        token, validade = emitir_token(escopo)
        self._responder(200, {"token": token, "expiresAt": validade, "scope": escopo})


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO").upper(), format="%(asctime)s %(levelname)s %(message)s")
    if len(SEGREDO) < 32:
        raise SystemExit("MEDIA_TOKEN_SECRET precisa de 32 caracteres ou mais")
    if not PROJETO or not EMAILS:
        raise SystemExit("FIREBASE_PROJECT_ID e ALLOWED_EMAILS são obrigatórios")
    if CREDENCIAIS and not tem_credencial():
        logger.warning("não consigo ler FIREBASE_CREDENTIALS (%s): o login é conferido pelas chaves públicas, "
                       "sem checar se foi revogado", CREDENCIAIS)
    servidor = ThreadingHTTPServer(("0.0.0.0", PORTA), Gateway)
    logger.info("auth-gateway na porta %d (projeto %s, %d conta(s), tokens de %d s)", PORTA, PROJETO, len(EMAILS), TTL)
    servidor.serve_forever()


if __name__ == "__main__":
    main()
