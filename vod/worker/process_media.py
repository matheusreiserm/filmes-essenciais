#!/usr/bin/env python3
"""
media-worker do servidor próprio de vídeo (VOD) do catálogo Filmes Essenciais.

Vigia INPUT_DIR (padrão /input). Cada vídeo novo, quando para de crescer, é inspecionado com o
ffprobe e empacotado em HLS em OUTPUT_DIR/<slug>/:

    master.m3u8          playlist mestre, escrita aqui (idiomas, codecs, resolução e banda)
    video/index.m3u8     vídeo H.264 em segmentos de HLS_SEGMENT_SECONDS segundos
    audio_N/index.m3u8   uma rendição AAC por faixa de áudio, com o idioma
    subs/<idioma>-N.vtt  legendas em WebVTT: as embutidas em texto e os .srt/.vtt/.ass ao lado do vídeo
    poster.jpg           um quadro a 10% da duração
    meta.json            o documento gravado no Firestore e o arquivo de origem

O slug sai do nome do arquivo: tudo até o primeiro ano (1880 a 2039) mais o ano. "Le Samouraï (1967).mkv"
e "Le.Samourai.1967.1080p.BluRay.mkv" viram le-samourai-1967, o mesmo slug que o catálogo procura
com o título original e o ano do filme.

Vídeo H.264 de 8 bits e progressivo é copiado (-c:v copy); o resto (HEVC, AV1, VP9, MPEG-4, H.264 de
10 bits ou entrelaçado) vira H.264, com tone mapping quando é HDR. Áudio AAC-LC de até 2 canais é copiado;
o resto vira AAC estéreo. A saída é montada em OUTPUT_DIR/.staging e só vai para o lugar quando fica
pronta, para o origin nunca servir uma playlist pela metade. No fim, o documento
<FIRESTORE_COLLECTION>/<slug> é criado ou atualizado no Firestore; se o Firestore estiver fora do ar,
o registro fica pendente e é refeito no próximo vídeo ou na próxima vez que o worker subir.

A configuração vem das variáveis de ambiente descritas em ../.env.example.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer
from watchdog.observers.polling import PollingObserver


def _env(nome: str, padrao: str = "") -> str:
    return os.environ.get(nome, padrao).strip()


def _env_int(nome: str, padrao: int) -> int:
    valor = _env(nome)
    return int(valor) if valor else padrao


def _env_float(nome: str, padrao: float) -> float:
    valor = _env(nome)
    return float(valor) if valor else padrao


def _env_bool(nome: str, padrao: bool) -> bool:
    valor = _env(nome).lower()
    return padrao if not valor else valor in ("1", "true", "yes", "sim", "on")


INPUT_DIR = Path(_env("INPUT_DIR", "/input"))
OUTPUT_DIR = Path(_env("OUTPUT_DIR", "/output"))
EDGE_PUBLIC_BASE_URL = _env("EDGE_PUBLIC_BASE_URL").rstrip("/")
FFMPEG = _env("FFMPEG_BIN", "ffmpeg")
FFPROBE = _env("FFPROBE_BIN", "ffprobe")
SEGMENT_SECONDS = _env_int("HLS_SEGMENT_SECONDS", 6)
SEGMENT_TYPE = _env("HLS_SEGMENT_TYPE", "fmp4").lower()
VIDEO_MAX_HEIGHT = _env_int("VIDEO_MAX_HEIGHT", 0)
VIDEO_MAXRATE = _env("VIDEO_MAXRATE")
COPY_MAX_MBPS = _env_float("COPY_MAX_MBPS", 0.0)
X264_PRESET = _env("X264_PRESET", "veryfast")
X264_CRF = _env_int("X264_CRF", 20)
AUDIO_BITRATE = _env("AUDIO_BITRATE", "192k")
WATCH_MODE = _env("WATCH_MODE", "polling").lower()
POLL_SECONDS = _env_int("POLL_SECONDS", 5)
STABLE_CHECKS = _env_int("STABLE_CHECKS", 3)
AFTER_SUCCESS = _env("AFTER_SUCCESS", "move").lower()
FIRESTORE_ENABLED = _env_bool("FIRESTORE_ENABLED", True)
FIRESTORE_COLLECTION = _env("FIRESTORE_COLLECTION", "videos")
FIREBASE_CREDENTIALS = _env("FIREBASE_CREDENTIALS", _env("GOOGLE_APPLICATION_CREDENTIALS"))

PROCESSED_DIR = INPUT_DIR / "processados"
FAILED_DIR = INPUT_DIR / "falhas"
STAGING_DIR = OUTPUT_DIR / ".staging"
FAILURES_DIR = OUTPUT_DIR / ".falhas"

VIDEO_EXTS = {".mkv", ".mp4", ".m4v", ".avi", ".mov", ".webm", ".mpg", ".mpeg", ".ts", ".m2ts", ".wmv", ".flv"}
SIDECAR_EXTS = {".srt", ".vtt", ".ass", ".ssa"}
INCOMPLETOS = (".part", ".crdownload", ".tmp", ".partial", ".!qb", ".filepart")
TEXT_SUBS = {"subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text"}
H264_COPIAVEL = {"Constrained Baseline", "Baseline", "Main", "High"}
# Perfil do H.264 -> (profile_idc, constraint flags) do atributo CODECS do HLS (RFC 6381)
H264_PERFIS = {
    "Constrained Baseline": (0x42, 0x40), "Baseline": (0x42, 0x00), "Main": (0x4D, 0x00),
    "Extended": (0x58, 0x00), "High": (0x64, 0x00),
}
ENTRELACADO = {"tt", "bb", "tb", "bt"}
HDR_TRANSFER = {"smpte2084", "arib-std-b67"}
MARCAS_SIDECAR = {"forced", "forcada", "forçada", "sdh", "cc", "hi", "default", "padrao", "padrão"}

# Código do arquivo (ISO 639-1 ou 639-2, com ou sem região) -> (tag BCP 47 para o navegador, nome em português)
IDIOMAS: dict[str, tuple[str, str]] = {
    "por": ("pt", "Português"), "pt": ("pt", "Português"), "pt-br": ("pt-BR", "Português (Brasil)"),
    "pob": ("pt-BR", "Português (Brasil)"), "pt-pt": ("pt-PT", "Português (Portugal)"),
    "eng": ("en", "Inglês"), "en": ("en", "Inglês"),
    "spa": ("es", "Espanhol"), "es": ("es", "Espanhol"), "es-419": ("es-419", "Espanhol (América Latina)"),
    "fre": ("fr", "Francês"), "fra": ("fr", "Francês"), "fr": ("fr", "Francês"),
    "ger": ("de", "Alemão"), "deu": ("de", "Alemão"), "de": ("de", "Alemão"),
    "ita": ("it", "Italiano"), "it": ("it", "Italiano"),
    "jpn": ("ja", "Japonês"), "ja": ("ja", "Japonês"),
    "chi": ("zh", "Chinês"), "zho": ("zh", "Chinês"), "zh": ("zh", "Chinês"),
    "kor": ("ko", "Coreano"), "ko": ("ko", "Coreano"),
    "rus": ("ru", "Russo"), "ru": ("ru", "Russo"),
    "swe": ("sv", "Sueco"), "sv": ("sv", "Sueco"),
    "dan": ("da", "Dinamarquês"), "da": ("da", "Dinamarquês"),
    "nor": ("no", "Norueguês"), "nob": ("nb", "Norueguês"), "no": ("no", "Norueguês"), "nb": ("nb", "Norueguês"),
    "fin": ("fi", "Finlandês"), "fi": ("fi", "Finlandês"),
    "dut": ("nl", "Holandês"), "nld": ("nl", "Holandês"), "nl": ("nl", "Holandês"),
    "pol": ("pl", "Polonês"), "pl": ("pl", "Polonês"),
    "cze": ("cs", "Tcheco"), "ces": ("cs", "Tcheco"), "cs": ("cs", "Tcheco"),
    "hun": ("hu", "Húngaro"), "hu": ("hu", "Húngaro"),
    "gre": ("el", "Grego"), "ell": ("el", "Grego"), "el": ("el", "Grego"),
    "tur": ("tr", "Turco"), "tr": ("tr", "Turco"),
    "ara": ("ar", "Árabe"), "ar": ("ar", "Árabe"),
    "heb": ("he", "Hebraico"), "he": ("he", "Hebraico"),
    "hin": ("hi", "Híndi"), "hi": ("hi", "Híndi"),
    "per": ("fa", "Persa"), "fas": ("fa", "Persa"), "fa": ("fa", "Persa"),
    "rum": ("ro", "Romeno"), "ron": ("ro", "Romeno"), "ro": ("ro", "Romeno"),
    "cat": ("ca", "Catalão"), "ca": ("ca", "Catalão"),
    "ukr": ("uk", "Ucraniano"), "uk": ("uk", "Ucraniano"),
    "geo": ("ka", "Georgiano"), "kat": ("ka", "Georgiano"), "ka": ("ka", "Georgiano"),
}

# Letras que o NFKD não decompõe: a mesma tabela está no slugVideo do catalogo_modelo.html
ESPECIAIS = {"ß": "ss", "æ": "ae", "œ": "oe", "ø": "o", "đ": "d", "ł": "l", "þ": "th", "ð": "d", "ı": "i"}
# Ano entre parênteses ou colchetes tem prioridade ("Paris 1900 (1947)"); depois, o primeiro ano solto
ANO_ENTRE = re.compile(r"^(?P<titulo>.+?)\s*[(\[](?P<ano>18[89]\d|19\d\d|20[0-3]\d)[)\]]")
ANO_SOLTO = re.compile(r"^(?P<titulo>.+?)[\s._\-]+(?P<ano>18[89]\d|19\d\d|20[0-3]\d)(?!\d)")

logger = logging.getLogger("media-worker")
_parar = threading.Event()
_processo_atual: subprocess.Popen[str] | None = None
_filtros: set[str] | None = None
_db: Any = None


class ErroFFmpeg(RuntimeError):
    pass


# --------------------------------------------------------------------------------------------
# Nomes, idiomas e slugs


def slugify(texto: str, limite: int = 80) -> str:
    """Mesmo algoritmo do slugVideo do catálogo: NFKD, minúsculas, sem diacríticos, hífens."""
    s = unicodedata.normalize("NFKD", texto).lower()
    s = re.sub(r"[̀-ͯ]", "", s)
    s = "".join(ESPECIAIS.get(c, c) for c in s)
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s[:limite].rstrip("-") or "video"


def titulo_e_ano(stem: str) -> tuple[str, str]:
    for regex in (ANO_ENTRE, ANO_SOLTO):
        m = regex.match(stem)
        if m and slugify(m["titulo"]) != "video":
            return m["titulo"], m["ano"]
    return stem, ""


def slug_do_arquivo(caminho: Path) -> str:
    """Título e ano do nome do arquivo; sem ano no nome, o nome inteiro."""
    titulo, ano = titulo_e_ano(caminho.stem)
    return slugify(f"{titulo} {ano}")


def idioma(codigo: str | None) -> tuple[str, str]:
    c = (codigo or "").strip().lower().replace("_", "-")
    if c in IDIOMAS:
        return IDIOMAS[c]
    base = c.split("-")[0]
    if base in IDIOMAS:
        return IDIOMAS[base]
    return "und", "Idioma não identificado"


def rotulo(nome_idioma: str, stream: dict[str, Any], forcada: bool = False) -> str:
    titulo = str((stream.get("tags") or {}).get("title") or "").strip()
    texto = nome_idioma
    if titulo and titulo.lower() not in nome_idioma.lower():
        texto = f"{nome_idioma} — {titulo}"
    if forcada and "forç" not in texto.lower() and "forc" not in texto.lower():
        texto += " (forçada)"
    return texto


def titulo_de(arquivo: Path, info: dict[str, Any]) -> str:
    tags = (info.get("format") or {}).get("tags") or {}
    titulo = next((str(v).strip() for k, v in tags.items() if k.lower() == "title" and str(v).strip()), "")
    if titulo:
        return titulo
    nome, ano = titulo_e_ano(arquivo.stem)
    base = f"{nome} ({ano})" if ano else nome
    return re.sub(r"\s+", " ", re.sub(r"[._]+", " ", base)).strip()


def eh_video(caminho: Path) -> bool:
    nome = caminho.name.lower()
    return (caminho.suffix.lower() in VIDEO_EXTS and not nome.startswith((".", "~"))
            and not nome.endswith(INCOMPLETOS))


def aspas(texto: str) -> str:
    """Atributo entre aspas do HLS: sem aspas duplas nem quebras de linha."""
    return re.sub(r'["\r\n]+', "'", texto)


# --------------------------------------------------------------------------------------------
# FFmpeg e ffprobe


def cauda(arquivo: Path, linhas: int = 15) -> str:
    try:
        return "\n".join(arquivo.read_text(encoding="utf-8", errors="replace").splitlines()[-linhas:])
    except OSError:
        return ""


def rodar_ffmpeg(args: list[str], log: Path, duracao: float = 0.0, rotulo_log: str = "") -> None:
    """Roda o ffmpeg com o progresso no stdout (registrado a cada 30 s) e o stderr no log do trabalho."""
    global _processo_atual
    if _parar.is_set():
        raise ErroFFmpeg("worker encerrando")
    cmd = [FFMPEG, "-hide_banner", "-nostdin", "-y", "-progress", "pipe:1", "-nostats", *args]
    with open(log, "a", encoding="utf-8", errors="replace") as erro:
        erro.write("$ " + " ".join(cmd) + "\n")
        erro.flush()
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=erro, text=True, encoding="utf-8", errors="replace")
        _processo_atual = proc
        ultimo = time.monotonic()
        try:
            assert proc.stdout is not None
            for linha in proc.stdout:
                if duracao and linha.startswith(("out_time_us=", "out_time_ms=")):
                    try:
                        segundos = int(linha.split("=", 1)[1]) / 1_000_000
                    except ValueError:
                        continue
                    if time.monotonic() - ultimo >= 30:
                        ultimo = time.monotonic()
                        logger.info("  %s: %.0f%%", rotulo_log, min(100.0, 100 * segundos / duracao))
            codigo = proc.wait()
        finally:
            _processo_atual = None
    if codigo != 0:
        raise ErroFFmpeg(f"ffmpeg saiu com código {codigo}:\n{cauda(log)}")


def sondar(caminho: Path) -> dict[str, Any]:
    r = subprocess.run(
        [FFPROBE, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", caminho.as_posix()],
        check=False, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
    if r.returncode != 0:
        raise RuntimeError(f"ffprobe falhou em {caminho.name}: {r.stderr.strip()[-600:]}")
    return json.loads(r.stdout or "{}")


def tem_filtro(nome: str) -> bool:
    global _filtros
    if _filtros is None:
        r = subprocess.run([FFMPEG, "-hide_banner", "-filters"], check=False, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60)
        _filtros = {m.group(1) for m in re.finditer(r"^\s*[TSC.|]{2,3}\s+(\S+)\s", r.stdout, re.MULTILINE)}
    return nome in _filtros


def fps_de(stream: dict[str, Any]) -> float:
    for campo in ("avg_frame_rate", "r_frame_rate"):
        try:
            n, d = (float(x) for x in str(stream.get(campo) or "0/0").split("/"))
        except ValueError:
            continue
        if n > 0 and d > 0:
            return n / d
    return 0.0


def bitrate_video(stream: dict[str, Any], info: dict[str, Any]) -> int:
    tags = stream.get("tags") or {}
    for valor in (stream.get("bit_rate"), tags.get("BPS"), tags.get("BPS-eng"), (info.get("format") or {}).get("bit_rate")):
        try:
            if valor and int(valor) > 0:
                return int(valor)
        except ValueError:
            continue
    return 0


def dobro_taxa(taxa: str) -> str:
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([kKmMgG]?)", taxa)
    return f"{float(m[1]) * 2:g}{m[2]}" if m else taxa


# --------------------------------------------------------------------------------------------
# Faixas


@dataclass
class Audio:
    stream: dict[str, Any]
    lang: str
    nome: str
    default: bool
    copiar: bool
    canais: int


def faixas(info: dict[str, Any]) -> tuple[dict[str, Any] | None, list[Audio], list[dict[str, Any]]]:
    streams = info.get("streams") or []
    videos = [s for s in streams if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")]
    video = next((s for s in videos if (s.get("disposition") or {}).get("default")), videos[0] if videos else None)
    brutos = [s for s in streams if s.get("codec_type") == "audio"]
    padrao = next((i for i, s in enumerate(brutos) if (s.get("disposition") or {}).get("default")), 0)
    audios, nomes = [], set()
    for i, s in enumerate(brutos):
        lang, nome_idioma = idioma((s.get("tags") or {}).get("language"))
        nome = rotulo(nome_idioma, s)
        base, n = nome, 2
        while nome in nomes:  # o NAME tem de ser único no grupo de áudio
            nome, n = f"{base} {n}", n + 1
        nomes.add(nome)
        copiar = s.get("codec_name") == "aac" and s.get("profile") == "LC" and 0 < int(s.get("channels") or 0) <= 2
        audios.append(Audio(s, lang, nome, i == padrao, copiar, int(s.get("channels") or 2) if copiar else 2))
    legendas = [s for s in streams if s.get("codec_type") == "subtitle"]
    return video, audios, legendas


def copiar_video(v: dict[str, Any], info: dict[str, Any]) -> bool:
    if v.get("codec_name") != "h264" or v.get("pix_fmt") not in ("yuv420p", "yuvj420p") or eh_hdr(v):
        return False
    if v.get("profile") not in H264_COPIAVEL or v.get("field_order") in ENTRELACADO:
        return False
    return not (COPY_MAX_MBPS > 0 and bitrate_video(v, info) > COPY_MAX_MBPS * 1_000_000)


def completar_cores(src: Path, v: dict[str, Any]) -> dict[str, Any]:
    """Transferência e primárias do primeiro quadro, quando o contêiner não as declara: o HEVC as traz no
    próprio fluxo, e sem elas um HDR passaria sem tone mapping (e sairia marcado como HDR)."""
    if v.get("color_transfer") and v.get("color_primaries"):
        return v
    cmd = [FFPROBE, "-v", "error", "-select_streams", str(v["index"]), "-read_intervals", "%+#5",
           "-show_entries", "frame=color_transfer,color_primaries,color_space,color_range", "-print_format", "json",
           src.as_posix()]
    try:
        r = subprocess.run(cmd, check=False, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=120)
        quadro = (json.loads(r.stdout or "{}").get("frames") or [{}])[0]
    except (subprocess.TimeoutExpired, ValueError):
        return v
    campos = ("color_transfer", "color_primaries", "color_space", "color_range")
    return {**v, **{k: quadro[k] for k in campos if quadro.get(k) and quadro[k] != "unknown" and not v.get(k)}}


def eh_hdr(v: dict[str, Any]) -> bool:
    return v.get("color_transfer") in HDR_TRANSFER


def filtro_hdr(v: dict[str, Any]) -> str:
    """Tone mapping de HDR10/HLG para SDR BT.709, se o ffmpeg tiver zscale e tonemap."""
    if not eh_hdr(v) or not (tem_filtro("zscale") and tem_filtro("tonemap")):
        return ""
    entrada = (f"zscale=tin={v['color_transfer']}:min={v.get('color_space') or 'bt2020nc'}"
               f":pin={v.get('color_primaries') or 'bt2020'}:rin={v.get('color_range') or 'tv'}:t=linear:npl=100")
    return f"{entrada},format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv"


def args_video(v: dict[str, Any], copiar: bool) -> list[str]:
    if copiar:
        return ["-c:v", "copy"]
    filtros = []
    if v.get("field_order") in ENTRELACADO:
        filtros.append("yadif")
    hdr = filtro_hdr(v)
    if hdr:
        filtros.append(hdr)
    if VIDEO_MAX_HEIGHT and int(v.get("height") or 0) > VIDEO_MAX_HEIGHT:
        filtros.append(f"scale=-2:{VIDEO_MAX_HEIGHT}:flags=lanczos")
    filtros.append("format=yuv420p")
    args = ["-c:v", "libx264", "-preset", X264_PRESET, "-crf", str(X264_CRF), "-profile:v", "high",
            "-vf", ",".join(filtros),
            # Um quadro-chave a cada segmento: os cortes do HLS caem certinhos em HLS_SEGMENT_SECONDS
            "-force_key_frames", f"expr:gte(t,n_forced*{SEGMENT_SECONDS})", "-sc_threshold", "0"]
    if hdr:
        # Depois do tone mapping a imagem é BT.709 SDR: marcado aqui, o H.264 não herda as tags HDR da origem
        args += ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv"]
    if VIDEO_MAXRATE:
        args += ["-maxrate", VIDEO_MAXRATE, "-bufsize", dobro_taxa(VIDEO_MAXRATE)]
    return args


def args_audio(audios: list[Audio]) -> list[str]:
    args: list[str] = []
    for i, a in enumerate(audios):
        if a.copiar:
            args += [f"-c:a:{i}", "copy"]
        else:
            args += [f"-c:a:{i}", "aac", f"-b:a:{i}", AUDIO_BITRATE, f"-ac:a:{i}", "2"]
    return args


# --------------------------------------------------------------------------------------------
# Empacotamento


def empacotar(src: Path, destino: Path, v: dict[str, Any], audios: list[Audio], copiar: bool,
              duracao: float, log: Path) -> None:
    fmp4 = SEGMENT_TYPE == "fmp4"
    ext = "m4s" if fmp4 else "ts"
    args = ["-fflags", "+genpts", "-i", src.as_posix(), "-map", f"0:{v['index']}"]
    for a in audios:
        args += ["-map", f"0:{a.stream['index']}"]
    args += args_video(v, copiar) + args_audio(audios)
    args += ["-max_muxing_queue_size", "4096", "-f", "hls", "-hls_time", str(SEGMENT_SECONDS),
             "-hls_playlist_type", "vod", "-hls_flags", "independent_segments",
             "-hls_segment_type", "fmp4" if fmp4 else "mpegts"]
    if audios:
        # Uma variante só de vídeo e uma por faixa de áudio, cada uma na sua pasta (%v vira o nome)
        mapa = ["v:0,name:video"] + [f"a:{i},name:audio_{i}" for i in range(len(audios))]
        if fmp4:
            args += ["-hls_fmp4_init_filename", "init_%v.mp4"]
        args += ["-hls_segment_filename", (destino / "%v" / f"seg_%05d.{ext}").as_posix(),
                 "-var_stream_map", " ".join(mapa), (destino / "%v" / "index.m3u8").as_posix()]
    else:
        (destino / "video").mkdir(parents=True, exist_ok=True)
        if fmp4:
            args += ["-hls_fmp4_init_filename", "init.mp4"]
        args += ["-hls_segment_filename", (destino / "video" / f"seg_%05d.{ext}").as_posix(),
                 (destino / "video" / "index.m3u8").as_posix()]
    rodar_ffmpeg(args, log, duracao, "copiando" if copiar else "convertendo")


def limpar_variantes(destino: Path) -> None:
    for pasta in destino.iterdir():
        if pasta.is_dir() and (pasta.name == "video" or pasta.name.startswith("audio_")):
            shutil.rmtree(pasta, ignore_errors=True)


def vtt_valido(arquivo: Path) -> bool:
    try:
        texto = arquivo.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return texto.lstrip("﻿").startswith("WEBVTT") and "-->" in texto


def sidecars_de(video: Path) -> list[dict[str, Any]]:
    """Legendas soltas ao lado do vídeo: Filme.srt, Filme.pt-BR.srt, Filme.en.forced.srt..."""
    achados = []
    for p in sorted(video.parent.iterdir()):
        if not p.is_file() or p.suffix.lower() not in SIDECAR_EXTS:
            continue
        if p.stem == video.stem:
            meio = ""
        elif p.name.startswith(video.stem + "."):
            meio = p.name[len(video.stem) + 1:-len(p.suffix)]
        else:
            continue
        partes = [x for x in meio.lower().split(".") if x]
        codigo = next((x for x in partes if x not in MARCAS_SIDECAR), "")
        lang, nome = idioma(codigo)
        forcada = any(x in ("forced", "forcada", "forçada") for x in partes)
        if any(x in ("sdh", "cc", "hi") for x in partes):
            nome += " — SDH"
        if forcada:
            nome += " (forçada)"
        achados.append({"arquivo": p, "lang": lang, "label": nome, "forced": forcada,
                        "default": any(x in ("default", "padrao", "padrão") for x in partes)})
    return achados


def converter_sidecar(item: dict[str, Any], destino: Path, log: Path) -> None:
    arquivo: Path = item["arquivo"]
    bruto = arquivo.read_bytes()
    texto = ""
    for codificacao in ("utf-8-sig", "cp1252", "latin-1"):  # legenda brasileira antiga costuma vir em cp1252
        try:
            texto = bruto.decode(codificacao)
            break
        except UnicodeDecodeError:
            continue
    texto = texto.replace("\r\n", "\n").replace("\r", "\n")
    if arquivo.suffix.lower() == ".vtt":
        destino.write_text(texto if texto.lstrip().startswith("WEBVTT") else "WEBVTT\n\n" + texto, encoding="utf-8")
        return
    temp = destino.parent / f"_sidecar{arquivo.suffix.lower()}"
    temp.write_text(texto, encoding="utf-8")
    try:
        rodar_ffmpeg(["-i", temp.as_posix(), "-c:s", "webvtt", destino.as_posix()], log, rotulo_log="legenda")
    finally:
        temp.unlink(missing_ok=True)


def extrair_legendas(src: Path, pasta: Path, legendas: list[dict[str, Any]], sidecars: list[dict[str, Any]],
                     log: Path) -> list[dict[str, Any]]:
    usados: dict[str, int] = {}

    def nome_arquivo(lang: str) -> str:
        usados[lang] = usados.get(lang, 0) + 1
        return f"{lang}-{usados[lang]}.vtt"

    pasta.mkdir(parents=True, exist_ok=True)
    alvos: list[dict[str, Any]] = []
    for s in legendas:
        lang, nome_idioma = idioma((s.get("tags") or {}).get("language"))
        disp = s.get("disposition") or {}
        if s.get("codec_name") not in TEXT_SUBS:
            logger.warning("  legenda %s (%s, %s) é imagem: sem OCR não vira texto e ficou de fora",
                            s.get("index"), s.get("codec_name"), nome_idioma)
            continue
        alvos.append({"stream": s, "lang": lang, "label": rotulo(nome_idioma, s, bool(disp.get("forced"))),
                      "default": bool(disp.get("default")), "forced": bool(disp.get("forced")),
                      "arquivo": pasta / nome_arquivo(lang), "source": "embedded"})
    if alvos:
        # Todas num comando só (o arquivo é lido uma vez); se uma derrubar o comando, uma a uma
        args = ["-i", src.as_posix()]
        for a in alvos:
            args += ["-map", f"0:{a['stream']['index']}", "-c:s", "webvtt", a["arquivo"].as_posix()]
        try:
            rodar_ffmpeg(args, log, rotulo_log="legendas")
        except ErroFFmpeg:
            if _parar.is_set():
                raise
            for a in alvos:
                try:
                    rodar_ffmpeg(["-i", src.as_posix(), "-map", f"0:{a['stream']['index']}", "-c:s", "webvtt",
                                  a["arquivo"].as_posix()], log, rotulo_log="legenda")
                except ErroFFmpeg:
                    if _parar.is_set():
                        raise
                    logger.warning("  legenda %s não converteu; ficou de fora", a["stream"].get("index"))
    for item in sidecars:
        alvo = {**item, "arquivo": pasta / nome_arquivo(item["lang"]), "source": "sidecar", "origem": item["arquivo"]}
        try:
            converter_sidecar(item, alvo["arquivo"], log)
            alvos.append(alvo)
        except (ErroFFmpeg, OSError) as exc:
            if _parar.is_set():
                raise
            logger.warning("  legenda %s não converteu (%s); ficou de fora", item["arquivo"].name, exc)
    saida = []
    for a in alvos:
        if vtt_valido(a["arquivo"]):
            saida.append({"lang": a["lang"], "label": a["label"], "file": a["arquivo"].name,
                          "default": a["default"], "forced": a["forced"], "source": a["source"]})
        else:
            a["arquivo"].unlink(missing_ok=True)
    # Só uma legenda abre ligada: a marcada como padrão, se houver
    padrao = next((s for s in saida if s["default"]), None)
    for s in saida:
        s["default"] = s is padrao
    if not saida:
        shutil.rmtree(pasta, ignore_errors=True)
    return saida


def gerar_poster(src: Path, destino: Path, v: dict[str, Any], duracao: float, log: Path) -> bool:
    filtros = [f for f in (filtro_hdr(v), "scale=-2:min(720\\,ih):flags=lanczos") if f]
    instante = duracao * 0.1 if duracao else 5.0
    try:
        rodar_ffmpeg(["-ss", f"{instante:.3f}", "-i", src.as_posix(), "-map", f"0:{v['index']}", "-frames:v", "1",
                      "-vf", ",".join(filtros), "-q:v", "3", "-update", "1", destino.as_posix()], log, rotulo_log="pôster")
    except ErroFFmpeg:
        if _parar.is_set():
            raise
        logger.warning("  o pôster não saiu; segue sem ele")
        return False
    return destino.exists()


def medir_playlist(playlist: Path) -> tuple[int, int]:
    """(pico, média) em bits por segundo, pelos tamanhos dos segmentos e as durações do EXTINF."""
    pico, total_bits, total_dur, dur = 0, 0, 0.0, None
    for linha in playlist.read_text(encoding="utf-8").splitlines():
        linha = linha.strip()
        if linha.startswith("#EXTINF:"):
            dur = float(linha[8:].split(",")[0])
        elif linha and not linha.startswith("#") and dur:
            bits = (playlist.parent / linha).stat().st_size * 8
            if dur >= 1:  # o último segmento, curtinho, distorce o pico
                pico = max(pico, int(bits / dur))
            total_bits += bits
            total_dur += dur
            dur = None
    media = int(total_bits / total_dur) if total_dur else 0
    return max(pico, media), media


def codec_avc(s: dict[str, Any]) -> str:
    perfil, restricao = H264_PERFIS.get(str(s.get("profile") or ""), (0x64, 0x00))
    nivel = int(s.get("level") or 0)
    return f"avc1.{perfil:02X}{restricao:02X}{(nivel if nivel > 0 else 40):02X}"


def video_da_saida(destino: Path, v: dict[str, Any], copiar: bool) -> dict[str, Any]:
    """O stream de vídeo como saiu (perfil, nível e tamanho entram no CODECS e no RESOLUTION)."""
    try:
        info = sondar(destino / "video" / "index.m3u8")
        return next(s for s in info.get("streams", []) if s.get("codec_type") == "video")
    except (RuntimeError, StopIteration, subprocess.TimeoutExpired) as exc:
        logger.warning("  não deu para sondar o vídeo gerado (%s); uso os dados da origem", exc)
        return v if copiar else {**v, "profile": "High", "level": 40}


def escrever_master(destino: Path, video: dict[str, Any], audios: list[Audio]) -> None:
    v_pico, v_media = medir_playlist(destino / "video" / "index.m3u8")
    linhas = ["#EXTM3U", "#EXT-X-VERSION:6", "#EXT-X-INDEPENDENT-SEGMENTS"]
    a_pico = a_media = 0
    for i, a in enumerate(audios):
        pico, media = medir_playlist(destino / f"audio_{i}" / "index.m3u8")
        a_pico, a_media = max(a_pico, pico), max(a_media, media)
        attrs = ["TYPE=AUDIO", 'GROUP-ID="aud"', f'NAME="{aspas(a.nome)}"']
        if a.lang != "und":
            attrs.append(f'LANGUAGE="{a.lang}"')
        attrs += [f"DEFAULT={'YES' if a.default else 'NO'}", "AUTOSELECT=YES", f'CHANNELS="{a.canais}"',
                  f'URI="audio_{i}/index.m3u8"']
        linhas.append("#EXT-X-MEDIA:" + ",".join(attrs))
    codecs = [codec_avc(video)] + (["mp4a.40.2"] if audios else [])
    inf = [f"BANDWIDTH={v_pico + a_pico}", f"AVERAGE-BANDWIDTH={v_media + a_media}", f'CODECS="{",".join(codecs)}"']
    if video.get("width") and video.get("height"):
        inf.append(f"RESOLUTION={video['width']}x{video['height']}")
    if fps := fps_de(video):
        inf.append(f"FRAME-RATE={fps:.3f}")
    if audios:
        inf.append('AUDIO="aud"')
    linhas += ["#EXT-X-STREAM-INF:" + ",".join(inf), "video/index.m3u8", ""]
    (destino / "master.m3u8").write_text("\n".join(linhas), encoding="utf-8")


# --------------------------------------------------------------------------------------------
# Saída, Firestore e arquivo de origem


def url_publica(slug: str, relativo: str) -> str:
    return f"{EDGE_PUBLIC_BASE_URL}/{slug}/{relativo}" if EDGE_PUBLIC_BASE_URL else f"/{slug}/{relativo}"


def ler_meta(pasta: Path) -> dict[str, Any]:
    try:
        return json.loads((pasta / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def slug_livre(base: str, fonte: str) -> str:
    """O slug do arquivo; se outro arquivo já usa esse slug, base-2, base-3..."""
    slug, n = base, 1
    while True:
        meta = ler_meta(OUTPUT_DIR / slug)
        if not meta or meta.get("source", {}).get("name") == fonte:
            return slug
        n += 1
        slug = f"{base}-{n}"


def ja_processado(src: Path) -> bool:
    st = src.stat()
    for meta_arq in OUTPUT_DIR.glob("*/meta.json"):
        fonte = ler_meta(meta_arq.parent).get("source", {})
        if fonte.get("name") == src.name and fonte.get("size") == st.st_size and fonte.get("mtime") == int(st.st_mtime):
            return True
    return False


def publicar(staging: Path, destino: Path) -> None:
    """Troca a pasta do slug de uma vez (o rename é atômico no mesmo disco)."""
    velha = None
    if destino.exists():
        velha = STAGING_DIR / f"{destino.name}.antiga-{int(time.time())}"
        destino.rename(velha)
    staging.rename(destino)
    if velha:
        shutil.rmtree(velha, ignore_errors=True)


def firestore() -> Any:
    global _db
    if _db is None:
        import firebase_admin
        from firebase_admin import credentials
        from firebase_admin import firestore as fs

        if not firebase_admin._apps:
            firebase_admin.initialize_app(credentials.Certificate(FIREBASE_CREDENTIALS))
        _db = fs.client()
    return _db


def registrar(pasta: Path) -> None:
    """Cria ou atualiza o documento do vídeo. O título editado à mão no Firestore é mantido."""
    meta = ler_meta(pasta)
    if not FIRESTORE_ENABLED or meta.get("registered"):
        return
    if not FIREBASE_CREDENTIALS or not Path(FIREBASE_CREDENTIALS).is_file():
        logger.warning("  sem a conta de serviço do Firebase (%s): o registro no Firestore fica pendente",
                        FIREBASE_CREDENTIALS or "FIREBASE_CREDENTIALS vazio")
        return
    from firebase_admin import firestore as fs

    ref = firestore().collection(FIRESTORE_COLLECTION).document(meta["document"]["slug"])
    atual = ref.get()
    doc = {**meta["document"], "status": "ready", "updatedAt": fs.SERVER_TIMESTAMP}
    if atual.exists:
        titulo = (atual.to_dict() or {}).get("title")
        if titulo:
            doc["title"] = titulo
    else:
        doc["createdAt"] = fs.SERVER_TIMESTAMP
    ref.set(doc, merge=True)
    meta["registered"] = True
    (pasta / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("  Firestore: %s/%s gravado", FIRESTORE_COLLECTION, meta["document"]["slug"])


def rebasear_enderecos() -> None:
    """Quando EDGE_PUBLIC_BASE_URL muda (de localhost para o túnel ou a VPS, por exemplo), os vídeos já prontos
    passam para a borda nova e o documento volta para a fila do Firestore."""
    if not EDGE_PUBLIC_BASE_URL:
        return
    for meta_arq in sorted(OUTPUT_DIR.glob("*/meta.json")):
        meta = ler_meta(meta_arq.parent)
        doc = meta.get("document") or {}
        slug = doc.get("slug")
        if not slug or doc.get("hlsUrl") == url_publica(slug, "master.m3u8"):
            continue
        doc["hlsUrl"] = url_publica(slug, "master.m3u8")
        if doc.get("posterUrl"):
            doc["posterUrl"] = url_publica(slug, "poster.jpg")
        for s in doc.get("subtitles") or []:
            s["url"] = url_publica(slug, "subs/" + str(s.get("url") or "").rsplit("/", 1)[-1])
        meta["registered"] = False
        meta_arq.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        logger.info("  %s: endereços passam para %s", slug, EDGE_PUBLIC_BASE_URL)


def registrar_pendentes() -> None:
    if not FIRESTORE_ENABLED:
        return
    for meta_arq in sorted(OUTPUT_DIR.glob("*/meta.json")):
        if ler_meta(meta_arq.parent).get("registered"):
            continue
        try:
            registrar(meta_arq.parent)
        except Exception as exc:  # noqa: BLE001
            logger.warning("  Firestore indisponível para %s (%s); tenta de novo depois", meta_arq.parent.name, exc)


def mover_livre(origem: Path, pasta: Path) -> Path:
    pasta.mkdir(parents=True, exist_ok=True)
    alvo, n = pasta / origem.name, 2
    while alvo.exists():
        alvo, n = pasta / f"{origem.stem} ({n}){origem.suffix}", n + 1
    shutil.move(origem.as_posix(), alvo.as_posix())
    return alvo


def arquivar(src: Path, sidecars: list[Path], sucesso: bool, erro: str = "") -> None:
    arquivos = [p for p in [src, *sidecars] if p.exists()]
    if sucesso and AFTER_SUCCESS == "keep":
        return
    if sucesso and AFTER_SUCCESS == "delete":
        for p in arquivos:
            p.unlink(missing_ok=True)
        return
    if not sucesso and AFTER_SUCCESS != "move":
        FAILURES_DIR.mkdir(parents=True, exist_ok=True)
        (FAILURES_DIR / f"{src.name}.erro.txt").write_text(erro, encoding="utf-8")
        return
    pasta = PROCESSED_DIR if sucesso else FAILED_DIR
    for p in arquivos:
        mover_livre(p, pasta)
    if not sucesso:
        (pasta / f"{src.name}.erro.txt").write_text(erro, encoding="utf-8")


# --------------------------------------------------------------------------------------------
# Um vídeo


def processar(src: Path) -> None:
    inicio = time.monotonic()
    if not src.exists():
        return
    if AFTER_SUCCESS == "keep" and ja_processado(src):
        logger.info("já processado e sem mudanças: %s", src.name)
        return
    logger.info("novo vídeo: %s", src.name)
    sidecars = sidecars_de(src)
    STAGING_DIR.mkdir(parents=True, exist_ok=True)
    temp = Path(tempfile.mkdtemp(prefix="job-", dir=STAGING_DIR))
    log = temp / "ffmpeg.log"
    try:
        st = src.stat()
        info = sondar(src)
        duracao = float((info.get("format") or {}).get("duration") or 0)
        video, audios, legendas = faixas(info)
        if video is None:
            raise ValueError("o arquivo não tem faixa de vídeo")
        video = completar_cores(src, video)
        if eh_hdr(video) and not filtro_hdr(video):
            logger.warning("  vídeo HDR e o ffmpeg sem zscale/tonemap: as cores vão sair erradas")
        slug = slug_livre(slug_do_arquivo(src), src.name)
        copiar = copiar_video(video, info)
        logger.info("  slug %s | vídeo %s %sx%s %s | %d áudio(s) | %d legenda(s) embutida(s) | %d arquivo(s) de legenda",
                     slug, video.get("codec_name"), video.get("width"), video.get("height"),
                     "copiado" if copiar else "convertido para H.264", len(audios), len(legendas), len(sidecars))
        try:
            empacotar(src, temp, video, audios, copiar, duracao, log)
        except ErroFFmpeg:
            if not copiar or _parar.is_set():
                raise
            logger.warning("  a cópia do H.264 falhou; refazendo com conversão")
            limpar_variantes(temp)
            copiar = False
            empacotar(src, temp, video, audios, copiar, duracao, log)
        subs = extrair_legendas(src, temp / "subs", legendas, sidecars, log)
        poster = gerar_poster(src, temp / "poster.jpg", video, duracao, log)
        saida = video_da_saida(temp, video, copiar)
        escrever_master(temp, saida, audios)
        documento = {
            "title": titulo_de(src, info),
            "slug": slug,
            "hlsUrl": url_publica(slug, "master.m3u8"),
            "posterUrl": url_publica(slug, "poster.jpg") if poster else None,
            "subtitles": [{"lang": s["lang"], "label": s["label"], "url": url_publica(slug, f"subs/{s['file']}"),
                           "default": s["default"], "forced": s["forced"], "source": s["source"]} for s in subs],
            "audioTracks": [{"lang": a.lang, "label": a.nome, "default": a.default, "channels": a.canais} for a in audios],
            "duration": round(duracao, 3),
            "video": {"codec": "h264", "width": saida.get("width"), "height": saida.get("height"),
                      "copied": copiar, "sourceCodec": video.get("codec_name")},
            "sourceFile": src.name,
        }
        meta = {"document": documento, "registered": False,
                "source": {"name": src.name, "size": st.st_size, "mtime": int(st.st_mtime)},
                "processedAt": datetime.now(UTC).isoformat(timespec="seconds")}
        (temp / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        log.unlink(missing_ok=True)
        publicar(temp, OUTPUT_DIR / slug)
        try:
            registrar(OUTPUT_DIR / slug)
        except Exception as exc:  # noqa: BLE001
            logger.warning("  Firestore indisponível (%s); o registro fica pendente", exc)
        arquivar(src, [s["arquivo"] for s in sidecars], True)
        logger.info("pronto em %.0f s: %s -> %s", time.monotonic() - inicio, src.name, (OUTPUT_DIR / slug).as_posix())
    except Exception as exc:  # noqa: BLE001
        erro = f"{exc}\n\n{cauda(log, 40)}"
        shutil.rmtree(temp, ignore_errors=True)
        if _parar.is_set():
            logger.warning("interrompido: %s fica para a próxima vez", src.name)
            return
        logger.error("falhou: %s: %s", src.name, exc)
        arquivar(src, [s["arquivo"] for s in sidecars], False, erro)


# --------------------------------------------------------------------------------------------
# Vigia da pasta de entrada


class Fila:
    """Vídeos vistos na entrada; ficam prontos quando o tamanho e a data param de mudar."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._vistos: dict[Path, tuple[int, int, int]] = {}

    def notar(self, caminho: Path) -> None:
        with self._lock:
            self._vistos.setdefault(caminho, (-1, -1, 0))

    def prontos(self) -> list[Path]:
        saida = []
        with self._lock:
            for caminho, (tamanho, mtime, iguais) in list(self._vistos.items()):
                try:
                    st = caminho.stat()
                except OSError:
                    del self._vistos[caminho]
                    continue
                if st.st_size > 0 and (st.st_size, st.st_mtime_ns) == (tamanho, mtime):
                    iguais += 1
                    if iguais >= STABLE_CHECKS:
                        saida.append(caminho)
                        del self._vistos[caminho]
                        continue
                else:
                    iguais = 0
                self._vistos[caminho] = (st.st_size, st.st_mtime_ns, iguais)
        return sorted(saida, key=lambda p: p.name.lower())


class Observador(FileSystemEventHandler):
    def __init__(self, fila: Fila) -> None:
        self.fila = fila

    def on_created(self, event: FileSystemEvent) -> None:
        self._ver(event.src_path, event.is_directory)

    def on_modified(self, event: FileSystemEvent) -> None:
        self._ver(event.src_path, event.is_directory)

    def on_moved(self, event: FileSystemEvent) -> None:
        self._ver(getattr(event, "dest_path", "") or event.src_path, event.is_directory)

    def _ver(self, caminho: str | bytes, eh_pasta: bool) -> None:
        if eh_pasta or not caminho:
            return
        p = Path(os.fsdecode(caminho))
        if p.parent == INPUT_DIR and eh_video(p):
            self.fila.notar(p)


def encerrar(signum: int, _frame: Any) -> None:
    logger.info("sinal %s: encerrando", signum)
    _parar.set()
    proc = _processo_atual
    if proc and proc.poll() is None:
        proc.terminate()


def main() -> None:
    logging.basicConfig(level=_env("LOG_LEVEL", "INFO").upper(), format="%(asctime)s %(levelname)s %(message)s")
    if FIRESTORE_ENABLED and not EDGE_PUBLIC_BASE_URL:
        raise SystemExit("EDGE_PUBLIC_BASE_URL vazio: o documento do Firestore precisa do endereço da borda")
    if SEGMENT_TYPE not in ("fmp4", "mpegts"):
        raise SystemExit("HLS_SEGMENT_TYPE deve ser fmp4 ou mpegts")
    if AFTER_SUCCESS not in ("move", "keep", "delete"):
        raise SystemExit("AFTER_SUCCESS deve ser move, keep ou delete")
    for binario in (FFMPEG, FFPROBE):
        if not shutil.which(binario):
            raise SystemExit(f"não achei {binario} no PATH")
    INPUT_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    # Sobras de uma execução interrompida
    shutil.rmtree(STAGING_DIR, ignore_errors=True)
    STAGING_DIR.mkdir(parents=True, exist_ok=True)
    signal.signal(signal.SIGTERM, encerrar)
    signal.signal(signal.SIGINT, encerrar)

    fila = Fila()
    for p in sorted(INPUT_DIR.iterdir()):
        if p.is_file() and eh_video(p):
            fila.notar(p)
    observador = PollingObserver(timeout=POLL_SECONDS) if WATCH_MODE == "polling" else Observer()
    observador.schedule(Observador(fila), INPUT_DIR.as_posix(), recursive=False)
    observador.start()
    logger.info("vigiando %s (%s); saída em %s; borda %s", INPUT_DIR, WATCH_MODE, OUTPUT_DIR,
                 EDGE_PUBLIC_BASE_URL or "(sem endereço)")
    rebasear_enderecos()
    registrar_pendentes()
    try:
        while not _parar.is_set():
            prontos = fila.prontos()
            for p in prontos:
                if _parar.is_set():
                    break
                processar(p)
            if prontos:
                registrar_pendentes()
            _parar.wait(POLL_SECONDS)
    finally:
        observador.stop()
        observador.join(timeout=10)
        logger.info("worker parado")


if __name__ == "__main__":
    main()
