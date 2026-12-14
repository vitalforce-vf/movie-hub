"""Поиск Samsung TV (Tizen и старый Samsung) в сети и определение UPnP endpoints.

Запуск (любым Python, без сторонних библиотек):
    python find_samsung_tizen.py 192.168.88.52

Скрипт:
  1. Шлёт SSDP M-SEARCH (мультикаст 239.255.255.250:1900 + unicast на 1900, 7676, 9197)
  2. Читает LOCATION из ответа ТВ
  3. Скачивает XML-описание устройства (urllib, без httpx)
  4. Находит AVTransport control URL (для команд Play/Pause/Seek/Stop)
     — относительный controlURL достраивается с портом из LOCATION
  5. Перебирает известные пути на портах 7676 (старый Samsung) и 9197 (Tizen)
  6. SOAP-проба на 9197: POST /upnp/control/AVTransport1 с GetTransportInfo.
     GET на этот путь Tizen отдаёт 400 — это нормально, нужен POST.

Ничего не меняет — только читает. Безопасно.
Только стандартная библиотека — работает любым Python.
"""

import re
import socket
import sys
import time
import urllib.request

TV_IP = sys.argv[1] if len(sys.argv) > 1 else None
PORTS = [7676, 9197]  # старый Samsung / Tizen (только для HTTP-fallback)

KNOWN_PATHS = [
    # Tizen (порт 9197)
    "/upnp/control/AVTransport1",
    "/upnp/control/RenderingControl1",
    "/upnp/AVTransport/1",
    "/upnp/RenderingControl/1",
    # старый Samsung (порт 7676) — без изменений
    "/smp_26_",
    "/smp_26",
    "/smp_1", "/smp_2", "/smp_3", "/smp_4", "/smp_5",
    "/smp_6", "/smp_7", "/smp_8", "/smp_9", "/smp_10",
    "/smp_11", "/smp_12", "/smp_13", "/smp_14", "/smp_15",
    # общие
    "/", "/rootDesc.xml", "/description.xml", "/upnp.xml", "/dd.xml",
    "/UMR.xml", "/pmr.xml", "/DMP_1.xml", "/DMS_1.xml",
]

SOAP_ACTION = "urn:schemas-upnp-org:service:AVTransport:1#GetTransportInfo"
SOAP_BODY = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" s:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
    "<s:Body>"
    '<u:GetTransportInfo xmlns:u="urn:schemas-upnp-org:service:AVTransport:1">'
    "<InstanceID>0</InstanceID>"
    "</u:GetTransportInfo>"
    "</s:Body>"
    "</s:Envelope>"
)


def http_get(url, timeout=5):
    """HTTP GET через urllib (без httpx). -> (status, text) или (None, error)."""
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Dewiar/0.1", "Accept": "text/xml, */*"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace") if hasattr(e, "read") else ""
    except Exception as e:  # noqa: BLE001
        return None, str(e)


def http_post(url, body, timeout=5):
    """HTTP POST с SOAP-телом. -> (status, text) или (None, error)."""
    try:
        req = urllib.request.Request(
            url,
            data=body.encode("utf-8"),
            method="POST",
            headers={
                "User-Agent": "Dewiar/0.1",
                "Content-Type": 'text/xml; charset="utf-8"',
                "SOAPAction": f'"{SOAP_ACTION}"',
                "Accept": "text/xml, */*",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace") if hasattr(e, "read") else ""
    except Exception as e:  # noqa: BLE001
        return None, str(e)


def ssdp_probe(ip):
    """SSDP M-SEARCH: мультикаст 239.255.255.250:1900 + unicast на 1900, 7676, 9197.

    Старый монитор отвечает с 7676, Tizen — с 9197. Мультикаст — единственный
    настоящий SSDP-канал; unicast на 7676/9197 — подстраховка, когда 1900 режется.
    """
    msg = (
        "M-SEARCH * HTTP/1.1\r\n"
        "HOST: 239.255.255.250:1900\r\n"
        'MAN: "ssdp:discover"\r\n'
        "MX: 3\r\n"
        "ST: urn:schemas-upnp-org:device:MediaRenderer:1\r\n"
        "\r\n"
    ).encode()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.settimeout(5)
    if sys.platform == "win32":
        try:
            sock.ioctl(socket.SIO_UDP_CONNRESET, False)
        except (AttributeError, OSError):
            pass

    try:
        sock.sendto(msg, ("239.255.255.250", 1900))
    except OSError:
        pass
    for port in [1900, 7676, 9197]:
        try:
            sock.sendto(msg, (ip, port))
        except OSError:
            pass

    locations = set()
    end = time.time() + 5
    while time.time() < end:
        try:
            data, addr = sock.recvfrom(8192)
            text = data.decode(errors="replace")
            print(f"\n--- SSDP-ответ от {addr} ---")
            for line in text.split("\r\n"):
                if line.strip():
                    print(f"  {line}")
                if line.upper().startswith("LOCATION:"):
                    locations.add(line.split(":", 1)[1].strip())
        except socket.timeout:
            break
        except ConnectionResetError:
            continue
        except OSError:
            continue
    sock.close()
    return locations


def fetch_desc(url, ip):
    """Скачать XML-описание устройства, найти AVTransport control URL.

    Относительный controlURL (например /upnp/control/AVTransport1)
    достраивается до абсолютного с портом из LOCATION.
    """
    print(f"\n=== Описание устройства: {url} ===")
    status, text = http_get(url)
    if status is None:
        print(f"Ошибка: {text}")
        return None
    print(f"HTTP {status}, {len(text)} байт")
    if status != 200:
        return None

    xml = text
    services = re.findall(r"<service>(.*?)</service>", xml, re.DOTALL)
    print(f"\nUPnP-сервисы ({len(services)}):")
    avtransport_ctrl = None
    rendering_ctrl = None
    for svc in services:
        st = re.search(r"<serviceType>(.*?)</serviceType>", svc)
        ctrl = re.search(r"<controlURL>(.*?)</controlURL>", svc)
        if st and ctrl:
            stype = st.group(1)
            curl = ctrl.group(1)
            print(f"  {stype}")
            print(f"    controlURL: {curl}")
            if "AVTransport" in stype:
                avtransport_ctrl = curl
                print("    ^^^ AVTransport — команды Play/Pause/Seek/Stop")
            if "RenderingControl" in stype:
                rendering_ctrl = curl
                print("    ^^^ RenderingControl — громкость")

    if avtransport_ctrl and not avtransport_ctrl.startswith("http"):
        m = re.search(r":(\d+)", url)
        port = m.group(1) if m else "7676"
        avtransport_ctrl = f"http://{ip}:{port}{avtransport_ctrl}"
    if rendering_ctrl and not rendering_ctrl.startswith("http"):
        m = re.search(r":(\d+)", url)
        port = m.group(1) if m else "7676"
        rendering_ctrl = f"http://{ip}:{port}{rendering_ctrl}"

    if avtransport_ctrl:
        print(f"\n✅ AVTransport control URL: {avtransport_ctrl}")
    if rendering_ctrl:
        print(f"✅ RenderingControl control URL: {rendering_ctrl}")
    if not services:
        print("\nXML (первые 2000 символов):")
        print(xml[:2000])
    return xml


def try_paths(ip):
    """Перебрать известные пути на портах 7676 и 9197 обычным HTTP GET.

    GET на /upnp/control/AVTransport1 у Tizen отдаёт 400 — это ожидаемо,
    путь правильный, но метод не тот. Проверка метода — в soap_probe().
    """
    print(f"\n=== Перебор путей на {ip} (порты {PORTS}) ===")
    found_xml = None
    for port in PORTS:
        for path in KNOWN_PATHS:
            url = f"http://{ip}:{port}{path}"
            status, text = http_get(url, timeout=3)
            if status is None:
                print(f"    {port}{path:25s} → нет ответа ({text[:60]})")
                continue
            tag = "✅" if status == 200 else "  "
            info = f"{tag} {port}{path:25s} → {status}"
            if status == 200:
                info += f", {len(text)} байт"
                if "service" in text.lower() or "AVTransport" in text:
                    info += "  ← UPnP-описание!"
                    print(info)
                    found_xml = text
                else:
                    print(info)
                    preview = text[:120].replace("\n", " ").strip()
                    if preview:
                        print(f"       содержание: {preview}")
            else:
                print(info)
    return found_xml


def soap_probe(ip, port, path):
    """SOAP POST на controlURL. GET отдаёт 400 — проверяем именно POST.

    Если приходит 200 + SOAP-ответ с CurrentTransportState — endpoint рабочий.
    """
    url = f"http://{ip}:{port}{path}"
    print(f"\n=== SOAP-проба: POST {url} ===")
    status, text = http_post(url, SOAP_BODY)
    if status is None:
        print(f"Нет ответа: {text}")
        return False
    print(f"HTTP {status}, {len(text)} байт")
    if status == 200:
        m = re.search(r"<CurrentTransportState>(.*?)</CurrentTransportState>", text)
        state = m.group(1) if m else "(не распознан)"
        print(f"✅ SOAP-ответ получен. CurrentTransportState: {state}")
        print(f"✅ AVTransport control URL (рабочий): {url}")
        return True
    # 400/500/… — путь жив, но метод/заголовки не те; печатаем для диагностики
    preview = text[:300].replace("\n", " ").strip()
    print(f"Ответ: {preview}")
    return False


def main():
    if not TV_IP:
        print("Укажите IP телевизора: python find_samsung_tizen.py 192.168.88.32")
        return

    print(f"=== Поиск UPnP на Samsung TV {TV_IP} ===\n")

    # 1. SSDP
    print("[1/4] SSDP M-SEARCH...")
    locations = ssdp_probe(TV_IP)
    if locations:
        print(f"\nНайдены LOCATION URLs: {locations}")

    # 2. Скачиваем описание по найденным LOCATION
    if locations:
        print("\n[2/4] Чтение описания устройства...")
        for loc in locations:
            fetch_desc(loc, TV_IP)
    else:
        print("\n[2/4] SSDP не ответил. Пробуем прямые пути...")

    # 3. Перебор путей (всегда — для подстраховки)
    print("\n[3/4] Перебор известных путей на 7676 и 9197...")
    xml = try_paths(TV_IP)
    if xml and not locations:
        services = re.findall(r"<service>(.*?)</service>", xml, re.DOTALL)
        if services:
            print("\n=== Сервисы из найденного XML ===")
            for svc in services:
                st = re.search(r"<serviceType>(.*?)</serviceType>", svc)
                ctrl = re.search(r"<controlURL>(.*?)</controlURL>", svc)
                if st and ctrl:
                    print(f"  {st.group(1)} → {ctrl.group(1)}")

    # 4. SOAP-проба на Tizen-порту 9197 — единственный способ подтвердить,
    #    что /upnp/control/AVTransport1 принимает команды (GET даёт 400).
    print("\n[4/4] SOAP-проба на 9197 (Tizen AVTransport)...")
    ok = soap_probe(TV_IP, 9197, "/upnp/control/AVTransport1")
    if not ok:
        # на всякий случай — RenderingControl (громкость) тем же методом
        print("\nПробуем RenderingControl тем же POST...")
        soap_probe(TV_IP, 9197, "/upnp/control/RenderingControl1")

    print("\n=== Готово ===")
    print("Если выше есть строка 'AVTransport control URL (рабочий)' — ТВ полностью готов к управлению.")
    print("Пришлите весь вывод — скажу, какой endpoint использовать в myvideo.py.")


if __name__ == "__main__":
    main()
