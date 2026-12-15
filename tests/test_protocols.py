"""MQTT yardımcıları (birleştirme, backoff, AMS çıkarımı) ve FTPS sınıf yapısı testleri."""
from __future__ import annotations

import ftplib
import ssl

from app.services.ams import extract_trays
from app.services.ftps_client import BambuFTPS, ImplicitFTP_TLS, check_ftps_connection
from app.services.mqtt_client import Backoff, deep_merge, check_mqtt_connection


def test_backoff_is_exponential_and_capped():
    b = Backoff(base=1, max_delay=30, jitter=0)
    delays = [b.next_delay() for _ in range(7)]
    assert delays == [1, 2, 4, 8, 16, 30, 30]
    b.reset()
    assert b.next_delay() == 1


def test_deep_merge_partial_reports():
    state = {
        "gcode_state": "RUNNING", "mc_percent": 10,
        "ams": {"ams": [{"id": "0", "tray": [{"id": "0", "tray_type": "PLA", "tray_color": "000000FF"},
                                              {"id": "1", "tray_type": "PETG", "tray_color": "FFFFFFFF"}]}],
                "tray_now": "0"},
    }
    deep_merge(state, {"mc_percent": 20, "ams": {"ams": [{"id": "0", "tray": [{"id": "1", "tray_color": "FF0000FF"}]}]}})
    assert state["gcode_state"] == "RUNNING" and state["mc_percent"] == 20
    trays = state["ams"]["ams"][0]["tray"]
    assert trays[0]["tray_type"] == "PLA"  # dokunulmayan tepsi korunur
    assert trays[1] == {"id": "1", "tray_type": "PETG", "tray_color": "FF0000FF"}
    assert state["ams"]["tray_now"] == "0"
    # boş tepsi raporu eski bilgiyi temizler
    deep_merge(state, {"ams": {"ams": [{"id": "0", "tray": [{"id": "0"}]}]}})
    assert state["ams"]["ams"][0]["tray"][0] == {"id": "0"}


def test_extract_trays_including_external():
    data = {
        "ams": {"ams": [{"id": "1", "tray": [{"id": "2", "tray_type": "PLA", "tray_color": "00AE42FF"}, {"id": "3"}]}]},
        "vt_tray": {"id": "254", "tray_type": "TPU", "tray_color": "F4EE2AFF"},
    }
    assert extract_trays(data) == [(1, 2, "PLA", "#00AE42"), (1, 3, "", ""), (255, 0, "TPU", "#F4EE2A")]


def test_implicit_ftps_class_structure():
    assert issubclass(ImplicitFTP_TLS, ftplib.FTP_TLS)
    ftp = ImplicitFTP_TLS(context=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
    assert ftp.sock is None
    ftp.sock = None  # None ataması güvenli olmalı
    client = BambuFTPS("127.0.0.1", "x")
    assert client.ftp is None


def test_connection_tests_report_turkish_errors():
    assert check_mqtt_connection("", "", "")["ok"] is False
    assert "gerekli" in check_ftps_connection("", "")["message"]
    # Kapalı port -> anlaşılır hata (ağ gerektirmez)
    res = check_ftps_connection("127.0.0.1", "12345678", timeout=1)
    assert res["ok"] is False and res["message"].startswith("FTPS:")
    res = check_mqtt_connection("127.0.0.1", "SN", "12345678", timeout=1)
    assert res["ok"] is False and res["message"].startswith("MQTT:")
