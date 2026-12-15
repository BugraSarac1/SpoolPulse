"""Bambu yazıcılar için Implicit FTPS (port 990) istemcisi.

Bambu yazıcılar *implicit* FTPS kullanır: TLS, kontrol bağlantısı açılır açılmaz başlar
(AUTH TLS komutu yoktur). Ayrıca veri kanalı, kontrol kanalının TLS oturumunu
yeniden kullanmak (session reuse) zorundadır; aksi halde sunucu transferi reddeder.
"""
from __future__ import annotations

import ftplib
import io
import logging
import posixpath
import socket
import re
import ssl
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable, List, Optional
from urllib.parse import unquote

from app.timeutil import UTC_MIN, as_utc

log = logging.getLogger(__name__)

FTPS_PORT = 990
FTPS_USER = "bblp"
SEARCH_DIRS = ("/", "/cache", "/model")
# Bilinen klasörlerin dışındakiler de taranır; yalnızca .3mf içermeyen medya/sistem klasörleri atlanır.
SKIP_DIRS = {"ipcam", "timelapse", "system volume information"}
MAX_DIR_DEPTH = 3

_TR_MAP = str.maketrans({"ı": "i", "İ": "i", "ş": "s", "Ş": "s", "ğ": "g", "Ğ": "g",
                         "ü": "u", "Ü": "u", "ö": "o", "Ö": "o", "ç": "c", "Ç": "c"})
_EXTS = (".gcode.3mf", ".3mf", ".gcode")


def _stem(name: str) -> str:
    """Yol, URL kodlaması ve uzantıdan arındırılmış dosya adı."""
    base = unquote(str(name or "")).replace("\\", "/").strip()
    for prefix in ("ftp://", "file://"):
        if base.lower().startswith(prefix):
            base = base[len(prefix):]
    base = posixpath.basename(base.rstrip("/")).strip()
    lower = base.lower()
    for ext in _EXTS:
        if lower.endswith(ext):
            return base[: -len(ext)]
    return base


def normalize_name(name: str) -> str:
    """Eşleştirme anahtarı: Türkçe karakter / aksan / boşluk / '_' / '-' farklarını yok sayar.

    'Kedi Şapkası v2.gcode.3mf' ve 'kedi_sapkasi-v2.3mf' -> 'kedisapkasiv2'
    """
    s = unicodedata.normalize("NFC", _stem(name)).translate(_TR_MAP)
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return re.sub(r"[^0-9a-z]", "", s.lower())


def ascii_key(name: str) -> str:
    """Yazıcı firmware'i ASCII dışı karakterleri silmiş / '_' yapmış olabilir: onları tamamen at."""
    s = unicodedata.normalize("NFC", _stem(name))
    return re.sub(r"[^0-9a-z]", "", "".join(ch for ch in s if ch.isascii()).lower())


def _is_plate_gcode(gcode_file: str) -> bool:
    """'Metadata/plate_3.gcode' gibi arşiv içi yollar dosya adı değildir."""
    return bool(re.search(r"(^|/)plate_\d+\.gcode$", (gcode_file or "").strip(), re.IGNORECASE))


_PLATE_SUFFIX_RE = re.compile(r"[ _-]*plate[ _-]*\d+$", re.IGNORECASE)


def _without_plate_suffix(name: str) -> str:
    """'SOGUTMA FANI_plate_3' -> 'SOGUTMA FANI' (tüm projeyi içeren .3mf için)."""
    return _PLATE_SUFFIX_RE.sub("", _stem(name)).strip()


def select_active_3mf(
    files: Iterable["RemoteFile"], subtask_name: str = "", gcode_file: str = ""
) -> Optional["RemoteFile"]:
    """Aktif baskının `.3mf` dosyasını **yalnızca ad eşleşmesiyle** seçer.

    Öncelik: (1) `gcode_file` bir .3mf yoluysa birebir yol, (2) birebir dosya adı,
    (3) normalize ad (Türkçe karakter / boşluk / '_' / uzantı farkları), (4) ASCII
    anahtar (firmware'in sildiği/değiştirdiği karakterler), (5) ad eksiz gelmişse basılan
    plakanın '_plate_N' ekli dosyası, (6) '_plate_N' eki atılmış ad (tüm plakaları içeren
    proje dosyası). Başka bir plakanın dosyası asla seçilmez. Aynı seviyede birden fazla
    eşleşme varsa en yenisi alınır.

    Eşleşme yoksa None döner: eski / alakasız bir dosyanın görseli ve gramajı
    asla aktif baskıya bağlanmaz.
    """
    files = [f for f in files if f.path.lower().endswith(".3mf")]
    if not files:
        return None

    def newest(items: List["RemoteFile"]) -> Optional["RemoteFile"]:
        return max(items, key=lambda f: as_utc(f.modified) or UTC_MIN) if items else None

    names: List[str] = []
    gf = (gcode_file or "").strip()
    if gf and not _is_plate_gcode(gf):
        if gf.lower().endswith(".3mf"):
            wanted = "/" + unquote(gf).split("://", 1)[-1].replace("/sdcard", "", 1).lstrip("/")
            hit = newest([f for f in files if f.path == wanted])
            if hit:
                return hit
        names.append(gf)
    if subtask_name and subtask_name.strip():
        names.append(subtask_name.strip())
    if not names:
        return None

    stripped = [n for n in (_without_plate_suffix(x) for x in names) if n]
    plate = re.search(r"plate_(\d+)\.gcode$", gf, re.IGNORECASE)
    # 'SOGUTMA FANI' + plate_3.gcode -> 'SOGUTMA FANI_plate_3'
    bare = [_stem(n) for n in names if not _PLATE_SUFFIX_RE.search(_stem(n))]
    suffixed = [f"{n}_plate_{int(plate.group(1))}" for n in bare] if plate else []
    tiers = (
        (names, lambda n: _stem(n).lower()),
        (names, normalize_name),
        (names, ascii_key),
        (suffixed, normalize_name),
        (suffixed, ascii_key),
        (stripped, normalize_name),
        (stripped, ascii_key),
    )
    for wanted_names, key in tiers:
        wanted_keys = {key(n) for n in wanted_names} - {""}
        hit = newest([f for f in files if key(f.name) in wanted_keys])
        if hit:
            return hit
    log.warning(
        "Aktif baskının .3mf dosyası yazıcıda bulunamadı (subtask=%r, gcode=%r). Yazıcı dosyayı SD karta "
        "kaydetmemiş olabilir; başka bir dosya bağlanmayacak.",
        subtask_name, gcode_file,
    )
    return None


class ImplicitFTP_TLS(ftplib.FTP_TLS):
    """`connect` aşamasında soketi TLS ile saran ve veri soketinde oturumu yeniden kullanan FTP_TLS."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._sock = None

    @property
    def sock(self):
        return self._sock

    @sock.setter
    def sock(self, value):
        # ftplib.connect() düz soketi atadığında hemen TLS ile sar (implicit TLS)
        if value is not None and not isinstance(value, ssl.SSLSocket):
            value = self.context.wrap_socket(value, server_hostname=self.host)
        self._sock = value

    def ntransfercmd(self, cmd, rest=None):
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p:
            session = getattr(self.sock, "session", None)
            if session is None:
                # Bazı OpenSSL derlemeleri (ör. Windows'taki bazı Python sürümleri) oturumu hemen
                # yayınlamaz: oturumsuz dene. Yazıcı reddederse hata describe_error ile açıklanır.
                log.debug("FTPS: TLS oturumu yok, veri kanalı oturum yeniden kullanımı olmadan açılıyor")
                conn = self.context.wrap_socket(conn, server_hostname=self.host)
            else:
                conn = self.context.wrap_socket(
                    conn, server_hostname=self.host, session=session  # TLS session reuse
                )
        return conn, size

    def retrbinary(self, cmd, callback, blocksize=8192, rest=None):
        # Bazı Bambu firmware'leri TLS kapanışını (unwrap) beklerken takılır; manuel yönet.
        self.voidcmd("TYPE I")
        conn = self.transfercmd(cmd, rest)
        try:
            while True:
                data = conn.recv(blocksize)
                if not data:
                    break
                callback(data)
        finally:
            try:
                conn.close()
            except Exception:
                pass
        return self.voidresp()


def _tls_context() -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


@dataclass
class RemoteFile:
    path: str
    size: int = 0
    modified: Optional[datetime] = None

    @property
    def name(self) -> str:
        return posixpath.basename(self.path)


class BambuFTPS:
    def __init__(self, host: str, access_code: str, timeout: float = 15.0,
                 search_dirs: Optional[Iterable[str]] = None) -> None:
        self.host = host
        self.access_code = access_code
        self.timeout = timeout
        # Model ailesine göre arama sırası (X1/H2/X2: /cache önce; P1/A1: kök önce)
        self.search_dirs = tuple(search_dirs) if search_dirs else SEARCH_DIRS
        self.ftp: Optional[ImplicitFTP_TLS] = None

    def __enter__(self) -> "BambuFTPS":
        self.connect()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def connect(self) -> None:
        ftp = ImplicitFTP_TLS(context=_tls_context(), timeout=self.timeout)
        ftp.connect(self.host, FTPS_PORT, timeout=self.timeout)
        ftp.login(FTPS_USER, self.access_code)
        ftp.prot_p()
        ftp.set_pasv(True)
        self.ftp = ftp

    def close(self) -> None:
        if self.ftp is not None:
            try:
                self.ftp.quit()
            except Exception:
                try:
                    self.ftp.close()
                except Exception:
                    pass
            self.ftp = None

    def _mdtm(self, path: str) -> Optional[datetime]:
        try:
            resp = self.ftp.sendcmd(f"MDTM {path}")
            return as_utc(datetime.strptime(resp.split()[-1][:14], "%Y%m%d%H%M%S"))  # MDTM her zaman UTC
        except Exception:
            return None

    def size(self, path: str) -> Optional[int]:
        try:
            self.ftp.voidcmd("TYPE I")
            return self.ftp.size(path)
        except Exception:
            return None

    def _mlsd(self, directory: str) -> Optional[List[RemoteFile]]:
        """MLSD destekleniyorsa boyut + değişiklik tarihini tek komutta alır."""
        try:
            entries = list(self.ftp.mlsd(directory, facts=["type", "size", "modify"]))
        except Exception:
            return None
        out: List[RemoteFile] = []
        for name, facts in entries:
            if facts.get("type", "file") != "file" or not name.lower().endswith(".3mf"):
                continue
            modified = None
            try:
                modified = as_utc(datetime.strptime(facts.get("modify", "")[:14], "%Y%m%d%H%M%S"))
            except ValueError:
                pass
            path = name if name.startswith("/") else posixpath.join(directory, name)
            out.append(RemoteFile(path=path, size=int(facts.get("size") or 0), modified=modified))
        return out

    def _subdirs(self, directory: str) -> List[str]:
        """Alt klasörler. MLSD her firmware'de yok; o zaman Unix biçimli LIST çıktısı okunur."""
        names: List[str] = []
        try:
            names = [n for n, facts in self.ftp.mlsd(directory, facts=["type"]) if facts.get("type") == "dir"]
        except Exception:
            lines: List[str] = []
            try:
                self.ftp.retrlines(f"LIST {directory}", lines.append)
            except Exception:
                return []
            for line in lines:
                parts = line.split(None, 8)  # izin, bağ, sahip, grup, boyut, ay, gün, saat, ad
                if len(parts) == 9 and line.startswith("d"):
                    names.append(parts[8])
        return [
            posixpath.join(directory, n)
            for n in (posixpath.basename(x.rstrip("/")) for x in names)
            if n and not n.startswith(".") and n.lower() not in SKIP_DIRS
        ]

    def _search_dirs(self) -> List[str]:
        """Bilinen klasörler + yazıcıda gerçekten bulunan diğer klasörler (en fazla MAX_DIR_DEPTH derinlik)."""
        dirs = [d.rstrip("/") or "/" for d in self.search_dirs]
        dirs += [d for d in SEARCH_DIRS if d not in dirs]
        level = ["/"]
        for _ in range(MAX_DIR_DEPTH):
            level = [sub for d in level for sub in self._subdirs(d)]
            dirs.extend(d for d in level if d not in dirs)
        return dirs

    def list_3mf(self, directories: Optional[Iterable[str]] = None) -> List[RemoteFile]:
        files: List[RemoteFile] = []
        seen = set()
        for directory in self._search_dirs() if directories is None else directories:
            listed = self._mlsd(directory)
            if listed is None:
                try:
                    names = self.ftp.nlst(directory)
                except Exception:
                    continue
                listed = []
                for name in names:
                    path = name if name.startswith("/") else posixpath.join(directory, name)
                    if path.lower().endswith(".3mf"):
                        listed.append(RemoteFile(path=path))
            for f in listed:
                if f.path in seen:
                    continue
                seen.add(f.path)
                if f.modified is None:
                    f.modified = self._mdtm(f.path)
                if not f.size:
                    f.size = self.size(f.path) or 0
                files.append(f)
        files.sort(key=lambda f: as_utc(f.modified) or UTC_MIN, reverse=True)
        return files

    def download(self, path: str) -> bytes:
        buf = io.BytesIO()
        self.ftp.retrbinary(f"RETR {path}", buf.write)
        return buf.getvalue()

    def find_active_3mf(self, subtask_name: str = "", gcode_file: str = "") -> Optional[str]:
        """MQTT'deki `subtask_name` / `gcode_file` ile eşleşen aktif .3mf yolunu bulur; yoksa None."""
        files = self.list_3mf()
        chosen = select_active_3mf(files, subtask_name, gcode_file)
        if chosen is not None:
            log.info("Aktif .3mf: %s (değişiklik: %s)", chosen.path, chosen.modified)
            return chosen.path
        if files:
            return None
        # Listeleme hiç sonuç vermediyse (izin/firmware farkı) bilinen yolları doğrudan dene.
        stems = [n for n in (gcode_file, subtask_name) if n and not _is_plate_gcode(n)]
        stems += [n for n in map(_without_plate_suffix, stems) if n and n not in stems]
        for d in dict.fromkeys((d.rstrip("/") + "/") for d in (*self.search_dirs, *SEARCH_DIRS)):
            for stem in stems:
                for ext in (".gcode.3mf", ".3mf"):
                    path = f"{d}{_stem(stem)}{ext}"
                    if self.size(path):
                        return path
        return None


def describe_error(exc: Exception) -> str:
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return "FTPS: Yazıcıya ulaşılamadı (zaman aşımı). IP adresini kontrol edin."
    if isinstance(exc, ConnectionRefusedError):
        return "FTPS: Bağlantı reddedildi (port 990). Yazıcıda LAN modu açık mı?"
    if isinstance(exc, ftplib.error_perm):
        msg = str(exc)
        if msg.startswith("530"):
            return "FTPS: Giriş başarısız – Access Code hatalı."
        return f"FTPS: Sunucu hatası: {msg}"
    if isinstance(exc, ssl.SSLError):
        return f"FTPS: TLS hatası: {exc}"
    if isinstance(exc, OSError):
        return f"FTPS: Ağ hatası: {exc}"
    return f"FTPS: Beklenmeyen hata: {exc}"


def check_ftps_connection(host: str, access_code: str, timeout: float = 8.0) -> dict:
    if not host or not access_code:
        return {"ok": False, "message": "FTPS: IP ve Access Code gerekli."}
    try:
        with BambuFTPS(host, access_code, timeout=timeout) as client:
            names = client.ftp.nlst("/")
            return {"ok": True, "message": f"FTPS: Bağlantı başarılı, kök dizinde {len(names)} öğe listelendi."}
    except Exception as exc:
        return {"ok": False, "message": describe_error(exc)}
