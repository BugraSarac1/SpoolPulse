"""Yazıcının IP adresini seri numarasından bulur (DHCP adresi değişince).

1) SSDP: yazıcı yaklaşık 5 saniyede bir UDP 2021'e NOTIFY yayınlar; `USN` alanı seri numarasıdır.
2) Yedek: bu bilgisayarın /24 ağında 8883 (MQTT) portu açık cihazlar taranır.

Access Code asla tanınmayan bir cihaza gönderilmez: her aday önce TLS sertifikasındaki addan (CN)
doğrulanır; Bambu yazıcılarda bu ad seri numarasıdır.

Terminalden:  python -m app.services.discovery [--scan]
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import re
import select
import socket
import time
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Set

from app.services.mqtt_client import MQTT_PORT, check_mqtt_connection, make_tls_context

log = logging.getLogger(__name__)

SSDP_PORTS = (2021, 1990)
SSDP_GROUP = "239.255.255.250"
SSDP_TIMEOUT = 7.0  # yayın aralığı ~5 sn
SCAN_TIMEOUT = 0.5
SCAN_PARALLEL = 100  # macOS'ta süreç başına varsayılan 256 dosya tanıtıcısı sınırı var
VERIFY_TIMEOUT = 5.0


@dataclass
class DiscoveryResult:
    ip: Optional[str] = None
    method: str = ""  # ssdp | scan
    message: str = ""

    @property
    def ok(self) -> bool:
        return self.ip is not None


# ------------------------------------------------------------------ kimlik doğrulama


def certificate_names(der: bytes) -> Set[str]:
    """DER sertifikadaki CN (OID 2.5.4.3) değerleri; 127 bayta kadar kısa biçim yeterlidir."""
    names = set()
    for m in re.finditer(rb"\x06\x03\x55\x04\x03[\x0c\x13\x14\x16]", der):
        length = der[m.end()] if m.end() < len(der) else 0
        if 0 < length < 0x80:
            names.add(der[m.end() + 1: m.end() + 1 + length].decode("utf-8", "replace"))
    return names


def is_printer(host: str, serial: str, timeout: float = 3.0) -> bool:
    """Adresteki cihaz bu seri numaralı yazıcı mı? (Şifre göndermez.)"""
    try:
        with socket.create_connection((host, MQTT_PORT), timeout=timeout) as raw:
            with make_tls_context().wrap_socket(raw) as tls:
                return serial in certificate_names(tls.getpeercert(binary_form=True) or b"")
    except (OSError, ValueError) as exc:
        log.debug("%s doğrulanamadı: %s", host, exc)
        return False


# ------------------------------------------------------------------ 1. aşama: SSDP


def parse_ssdp(packet: bytes) -> Dict[str, str]:
    headers: Dict[str, str] = {}
    for line in packet.decode("utf-8", "replace").splitlines()[1:]:
        key, sep, value = line.partition(":")
        if sep:
            headers[key.strip().lower()] = value.strip()
    return headers


def ssdp_matches(packet: bytes, serial: str) -> bool:
    usn = parse_ssdp(packet).get("usn", "")
    return bool(serial) and usn.split("::")[0].upper() == serial.upper()


def _ssdp_socket(port: int) -> Optional[socket.socket]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # Bambu Studio aynı portu dinliyor olabilir
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        sock.bind(("", port))
        sock.setblocking(False)
    except OSError as exc:
        log.info("SSDP portu %s dinlenemiyor: %s", port, exc)
        sock.close()
        return None
    try:
        sock.setsockopt(
            socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, socket.inet_aton(SSDP_GROUP) + socket.inet_aton("0.0.0.0")
        )
    except OSError:
        pass  # yayın (broadcast) paketleri yine de alınır
    return sock


def listen_ssdp(serial: str, timeout: float = SSDP_TIMEOUT, ports: Iterable[int] = SSDP_PORTS) -> Optional[str]:
    """Seri numarası eşleşen ve sertifikası doğrulanan yazıcının IP'si; yoksa None."""
    socks = [s for s in map(_ssdp_socket, ports) if s is not None]
    try:
        deadline = time.monotonic() + timeout
        while socks:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            for sock in select.select(socks, [], [], left)[0]:
                try:
                    packet, (ip, _port) = sock.recvfrom(4096)
                except OSError:
                    continue
                if not ssdp_matches(packet, serial):
                    continue
                if is_printer(ip, serial):
                    return ip
                # Yazıcı yeni açılmış, MQTT henüz hazır değil olabilir: sonraki yayını bekle
                log.info("SSDP: %s seri numarasını duyurdu ama MQTT'den doğrulanamadı", ip)
    finally:
        for sock in socks:
            sock.close()
    return None


# ------------------------------------------------------------------ 2. aşama: ağ taraması


def local_ips(hint: str = "") -> List[str]:
    """Bu bilgisayarın yerel IPv4 adresleri. UDP `connect` paket göndermez, yalnızca rotayı seçer.

    `hint` (yazıcının eski IP'si) VPN açıkken doğru ağ arayüzünü bulmaya yarar.
    """
    found: List[str] = []
    for target in (hint, SSDP_GROUP, "8.8.8.8"):
        if not target:
            continue
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect((target, 9))
                ip = s.getsockname()[0]
        except OSError:
            continue
        addr = ipaddress.ip_address(ip)
        if addr.is_private and not addr.is_loopback and not addr.is_link_local and ip not in found:
            found.append(ip)
    return found


def subnet_hosts(ip: str) -> List[str]:
    net = ipaddress.ip_network(f"{ip}/24", strict=False)
    return [str(h) for h in net.hosts() if str(h) != ip]


async def scan_port(
    hosts: Iterable[str], port: int = MQTT_PORT, timeout: float = SCAN_TIMEOUT, parallel: int = SCAN_PARALLEL
) -> List[str]:
    gate = asyncio.Semaphore(parallel)

    async def probe(host: str) -> Optional[str]:
        async with gate:
            try:
                _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
            except (OSError, asyncio.TimeoutError):
                return None
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass
            return host

    return [h for h in await asyncio.gather(*(probe(h) for h in hosts)) if h]


def scan_network(serial: str, access_code: str = "", hint: str = "") -> Optional[str]:
    hosts = list(dict.fromkeys(h for ip in local_ips(hint) for h in subnet_hosts(ip)))
    if not hosts:
        log.info("Ağ taraması yapılamadı: yerel ağ bağlantısı yok")
        return None
    candidates = asyncio.run(scan_port(hosts))
    log.info("Ağ taraması: %s adres, %s portu açık: %s", len(hosts), MQTT_PORT, candidates or "yok")
    for host in candidates:
        if not is_printer(host, serial):
            continue
        if access_code:
            res = check_mqtt_connection(host, serial, access_code, timeout=VERIFY_TIMEOUT)
            if not res["ok"]:
                # Kimliği sertifikayla kesin: adres doğru, sorun başka (örn. Access Code yenilenmiş)
                log.warning("%s doğru yazıcı ama oturum açılamadı: %s", host, res["message"])
        return host
    return None


# ------------------------------------------------------------------ birleşik


def discover(
    serial: str, access_code: str = "", hint: str = "", scan: bool = True, ssdp_timeout: float = SSDP_TIMEOUT
) -> DiscoveryResult:
    serial = (serial or "").strip()
    if not serial:
        return DiscoveryResult(message="Yazıcıyı bulmak için önce Seri Numarası girilmeli.")
    ip = listen_ssdp(serial, ssdp_timeout)
    if ip:
        return DiscoveryResult(ip, "ssdp", f"Yazıcı bulundu: {ip}")
    if scan:
        ip = scan_network(serial, access_code, hint)
        if ip:
            return DiscoveryResult(ip, "scan", f"Yazıcı ağ taramasıyla bulundu: {ip}")
    return DiscoveryResult(
        message="Yazıcı ağda bulunamadı. Açık ve bu bilgisayarla aynı ağda olduğundan emin olun."
    )


def _main() -> int:
    import argparse

    from app.config import load_config
    from app.database import make_engine, make_session_factory, session_scope
    from app.services import settings_service

    parser = argparse.ArgumentParser(description="Kayıtlı yazıcıyı ağda bulur (ayarları değiştirmez).")
    parser.add_argument("--scan", action="store_true", help="SSDP'yi atla, yalnızca ağ taramasını dene")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    config = load_config()
    with session_scope(make_session_factory(make_engine(config.db_path))) as s:
        eff = settings_service.effective(s, config)
    began = time.monotonic()
    if args.scan:
        ip = scan_network(eff.printer_serial, eff.access_code, eff.printer_ip)
        result = DiscoveryResult(ip, "scan" if ip else "", "" if ip else "Bulunamadı")
    else:
        result = discover(eff.printer_serial, eff.access_code, eff.printer_ip)
    print(f"Kayıtlı IP : {eff.printer_ip or '-'}")
    print(f"Bulunan IP : {result.ip or '-'}  (yöntem: {result.method or '-'}, {time.monotonic() - began:.1f} sn)")
    if not result.ok:
        print(result.message)
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(_main())
