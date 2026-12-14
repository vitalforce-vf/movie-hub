#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# movie-hub 4.3b (beta)
#
# ЧАСТЬ 1: импорты, настройки, утилиты, профили ТВ, SOAP, SSDP, probe_tv, постеры, _wait_playing
# ЧАСТЬ 2: DVD, сканирование, watchdog, HTTP-сервер, Кинопоиск
# ЧАСТЬ 3: play_on_tv, управление ТВ (pause/resume/seek/volume/position/stop), set_tv_settings
# ЧАСТЬ 4: call_tool, mcp_loop, __main__
#
# ============================================================
# ЧАСТЬ 1
# ============================================================
import os, sys, json, hashlib, shutil, subprocess, threading, time, socket, base64, re, random, glob
import urllib.request, urllib.error, urllib.parse
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("DEWIAR_PLUGIN_DATA", PLUGIN_DIR / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
CACHE_DIR = DATA_DIR / "cache"
POSTER_DIR = CACHE_DIR / "posters"
STREAM_DIR = CACHE_DIR / "streams"
POSTER_DIR.mkdir(parents=True, exist_ok=True)
STREAM_DIR.mkdir(parents=True, exist_ok=True)
INDEX_FILE = DATA_DIR / "index.json"
METADATA_FILE = DATA_DIR / "metadata.json"
RESOURCES_FILE = DATA_DIR / "resources.json"
POSITIONS_FILE = DATA_DIR / "positions.json"
OVERRIDE_FILE = DATA_DIR / "settings_override.json"
LOG_FILE = DATA_DIR / "last_cast.log"

SETTINGS = json.loads(os.environ.get("DEWIAR_PLUGIN_SETTINGS", "{}"))
try:
    if OVERRIDE_FILE.exists():
        SETTINGS.update(json.loads(OVERRIDE_FILE.read_text(encoding="utf-8")))
except Exception:
    pass

KINOPOISK_API_KEY = (SETTINGS.get("kinopoisk_api_key") or "").strip() or "362c2b57-25fa-431c-bd56-a22917d986db"
KINOPOISK_BASE = "https://kinopoiskapiunofficial.tech/api"

RAM_DISK = SETTINGS.get("ram_disk", "R:\\")
if RAM_DISK and Path(RAM_DISK).exists():
    STREAM_OUT_DIR = Path(RAM_DISK)
    _init_msg = f"RAM disk: {STREAM_OUT_DIR}"
else:
    STREAM_OUT_DIR = STREAM_DIR
    _init_msg = f"RAM disk not found, using {STREAM_OUT_DIR}"

VIDEO_EXT = {".mkv", ".mp4", ".avi", ".mov", ".wmv", ".m4v", ".ts", ".m2ts", ".mts", ".webm", ".mpg", ".mpeg"}
POSTER_NAMES = {"poster.jpg", "folder.jpg", "cover.jpg", "poster.png", "folder.png",
                "cover.png", "poster.jpeg", "folder.jpeg", "cover.jpeg",
                "poster.webp", "folder.webp", "cover.webp"}
EXCLUDE_DIRS = {"#recycle", "@recycle", "$recycle.bin", ".trash", ".trashes",
                ".snapshot", "lost+found", "system volume information", "bdmv"}

_scan_state = {"running": False, "scanned": 0, "total": 0, "resource_id": None,
               "poster_running": False, "poster_done": 0, "poster_total": 0}

def _log(msg):
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(time.strftime("%H:%M:%S ") + str(msg) + "\n")
    except: pass

def _to_bool(v, default=False):
    if isinstance(v, bool): return v
    if v is None: return default
    if isinstance(v, (int, float)): return bool(v)
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("true", "1", "yes", "да", "on"): return True
        if s in ("false", "0", "no", "нет", "off", ""): return False
    return default

def _exe(name): return name + ".exe" if os.name == "nt" else name

def find_embedded_ffmpeg():
    candidates = []
    try:
        py_dir = Path(sys.executable).parent
        candidates.append(py_dir / "Lib" / "site-packages" / "imageio_ffmpeg" / "binaries")
        candidates.append(py_dir / "lib" / "site-packages" / "imageio_ffmpeg" / "binaries")
    except: pass
    try:
        d = PLUGIN_DIR
        for _ in range(6):
            candidates.append(d / "python" / "Lib" / "site-packages" / "imageio_ffmpeg" / "binaries")
            candidates.append(d / "python" / "lib" / "site-packages" / "imageio_ffmpeg" / "binaries")
            d = d.parent
    except: pass
    try:
        candidates.append(Path.home() / "AppData" / "Local" / "Programs" / "Dewiar" / "python" / "Lib" / "site-packages" / "imageio_ffmpeg" / "binaries")
    except: pass
    for cand in candidates:
        if cand.exists():
            for f in cand.glob("ffmpeg-*.exe"):
                _log(f"find_embedded_ffmpeg: {f}")
                return str(f)
    return None

def find_bin(name):
    if name in ("ffmpeg", "ffprobe"):
        embedded = find_embedded_ffmpeg()
        if embedded and name == "ffmpeg": return embedded
        if embedded and name == "ffprobe":
            probe = Path(embedded).parent / "ffprobe.exe"
            if probe.exists(): return str(probe)
    p = shutil.which(name)
    if p: return p
    custom = (SETTINGS.get("ffmpeg_path") or "").strip()
    if custom:
        cand = Path(custom) / _exe(name)
        if cand.exists(): return str(cand)
    cand = PLUGIN_DIR / "ffmpeg" / _exe(name)
    if cand.exists(): return str(cand)
    cand = PLUGIN_DIR / _exe(name)
    if cand.exists(): return str(cand)
    return None

FFMPEG = find_bin("ffmpeg")
FFPROBE = find_bin("ffprobe")

if not SETTINGS.get("tv_ip"): SETTINGS["tv_ip"] = "192.168.88.32"
if not SETTINGS.get("tv_port"): SETTINGS["tv_port"] = 7676
if not SETTINGS.get("tv_control_path"): SETTINGS["tv_control_path"] = "/smp_26_"
if not SETTINGS.get("http_port"): SETTINGS["http_port"] = 8765
if not SETTINGS.get("ffmpeg_path") and FFMPEG:
    SETTINGS["ffmpeg_path"] = str(Path(FFMPEG).parent)

def load_json(p, d):
    try: return json.loads(p.read_text(encoding="utf-8"))
    except: return d

def save_json(p, o):
    for _ in range(5):
        try:
            tmp = p.with_suffix(p.suffix + ".tmp")
            tmp.write_text(json.dumps(o, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(p); return
        except PermissionError: time.sleep(0.5)
        except Exception: time.sleep(0.5)

def load_index(): return load_json(INDEX_FILE, {"movies": []})
def save_index(i): save_json(INDEX_FILE, i)
def load_metadata(): return load_json(METADATA_FILE, {})
def save_metadata(m): save_json(METADATA_FILE, m)
def load_resources(): return load_json(RESOURCES_FILE, [])
def save_resources(r): save_json(RESOURCES_FILE, r)
def load_positions(): return load_json(POSITIONS_FILE, {})
def save_positions(p): save_json(POSITIONS_FILE, p)

# --- Профили ТВ ---
def _apply_active_profile():
    ovr = load_json(OVERRIDE_FILE, {})
    profiles = ovr.get("tv_profiles") or {}
    active = ovr.get("active_profile")
    if active and active in profiles:
        p = profiles[active]
        for k in ("tv_ip", "tv_port", "tv_control_path"):
            if p.get(k) is not None:
                SETTINGS[k] = p[k]
        _log(f"active profile applied: {active} → {p}")

def list_tv_profiles():
    ovr = load_json(OVERRIDE_FILE, {})
    profiles = ovr.get("tv_profiles") or {}
    active = ovr.get("active_profile")
    items = []
    for pid, p in profiles.items():
        items.append({
            "id": pid,
            "name": p.get("name") or pid,
            "tv_ip": p.get("tv_ip"),
            "tv_port": p.get("tv_port"),
            "tv_control_path": p.get("tv_control_path"),
            "active": pid == active,
        })
    return {
        "ok": True,
        "items": items,
        "active": active,
        "current": {
            "tv_ip": SETTINGS.get("tv_ip"),
            "tv_port": SETTINGS.get("tv_port"),
            "tv_control_path": SETTINGS.get("tv_control_path"),
        },
    }

def save_tv_profile(profile_id=None, name=None, tv_ip=None, tv_port=None, tv_control_path=None):
    ovr = load_json(OVERRIDE_FILE, {})
    profiles = ovr.get("tv_profiles") or {}
    if not profile_id:
        for pid, p in profiles.items():
            if (p.get("tv_ip") == tv_ip
                and int(p.get("tv_port") or 0) == int(tv_port or 0)
                and p.get("tv_control_path") == tv_control_path):
                profile_id = pid
                _log(f"save_tv_profile: reusing existing profile {pid}")
                break
    if not profile_id:
        base = f"{tv_ip or 'tv'}_{tv_port or ''}".strip("_")
        profile_id = re.sub(r"[^a-zA-Z0-9_.-]", "_", base) or "tv"
    profiles[profile_id] = {
        "name": name or (profiles.get(profile_id, {}) or {}).get("name") or profile_id,
        "tv_ip": tv_ip,
        "tv_port": int(tv_port) if tv_port is not None else None,
        "tv_control_path": tv_control_path,
    }
    ovr["tv_profiles"] = profiles
    save_json(OVERRIDE_FILE, ovr)
    _log(f"save_tv_profile: {profile_id} = {profiles[profile_id]}")
    return {"ok": True, "id": profile_id, "profile": profiles[profile_id]}

def activate_tv_profile(profile_id):
    ovr = load_json(OVERRIDE_FILE, {})
    profiles = ovr.get("tv_profiles") or {}
    if profile_id not in profiles:
        return {"ok": False, "error": "профиль не найден"}
    p = profiles[profile_id]
    ovr["active_profile"] = profile_id
    save_json(OVERRIDE_FILE, ovr)
    for k in ("tv_ip", "tv_port", "tv_control_path"):
        if p.get(k) is not None:
            SETTINGS[k] = p[k]
    _log(f"activate_tv_profile: {profile_id} → {p}")
    return {"ok": True, "active": profile_id, "settings": {
        "tv_ip": SETTINGS.get("tv_ip"),
        "tv_port": SETTINGS.get("tv_port"),
        "tv_control_path": SETTINGS.get("tv_control_path"),
    }}

def delete_tv_profile(profile_id):
    ovr = load_json(OVERRIDE_FILE, {})
    profiles = ovr.get("tv_profiles") or {}
    if profile_id not in profiles:
        return {"ok": False, "error": "профиль не найден"}
    del profiles[profile_id]
    ovr["tv_profiles"] = profiles
    if ovr.get("active_profile") == profile_id:
        ovr.pop("active_profile", None)
        _log(f"delete_tv_profile: active {profile_id} removed")
    save_json(OVERRIDE_FILE, ovr)
    return {"ok": True}

_apply_active_profile()

_streams = {}

def xml_escape(s):
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")

def _service_for(action):
    if action in ("SetVolume", "GetVolume", "SetMute", "GetMute"):
        return "RenderingControl"
    return "AVTransport"

def _soap(action, body, ctrl_url):
    env = (
        '<?xml version="1.0"?>\n'
        '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
        's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
        '<s:Body>'
        f'<u:{action} xmlns:u="urn:schemas-upnp-org:service:{_service_for(action)}:1">'
        f'{body}'
        f'</u:{action}>'
        '</s:Body>'
        '</s:Envelope>'
    ).encode("utf-8")
    req = urllib.request.Request(ctrl_url, data=env, method="POST")
    req.add_header("Content-Type", 'text/xml; charset="utf-8"')
    req.add_header("SOAPACTION", f'"urn:schemas-upnp-org:service:{_service_for(action)}:1#{action}"')
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            _log(f"SOAP {action} OK {r.status}")
            return r.status
    except urllib.error.HTTPError as e:
        body = e.read().decode('utf-8', 'replace')
        _log(f"SOAP {action} HTTP {e.code}: {body[:500]}")
        return e.code
    except Exception as e:
        _log(f"SOAP {action} EXCEPTION: {e}")
        return None

def _soap_get(action, body, ctrl_url):
    env = (
        '<?xml version="1.0"?>\n'
        '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
        's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
        '<s:Body>'
        f'<u:{action} xmlns:u="urn:schemas-upnp-org:service:{_service_for(action)}:1">'
        f'{body}'
        f'</u:{action}>'
        '</s:Body>'
        '</s:Envelope>'
    ).encode("utf-8")
    req = urllib.request.Request(ctrl_url, data=env, method="POST")
    req.add_header("Content-Type", 'text/xml; charset="utf-8"')
    req.add_header("SOAPACTION", f'"urn:schemas-upnp-org:service:{_service_for(action)}:1#{action}"')
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:
        return None, str(e)

def _parse_time(s):
    parts = s.split(":")
    try: parts = [int(p) for p in parts]
    except: return 0
    if len(parts) == 3: return parts[0]*3600 + parts[1]*60 + parts[2]
    if len(parts) == 2: return parts[0]*60 + parts[1]
    return parts[0] if parts else 0

def _format_time(sec):
    sec = int(sec)
    h = sec // 3600; m = (sec % 3600) // 60; s = sec % 60
    return f"{h:02d}:{m:02d}:{s:02d}"

def _parse_delta(pos):
    if isinstance(pos, (int, float)): return int(pos)
    m = re.match(r"^([+-]?)\s*(\d+)\s*(.*)$", str(pos).strip(), re.IGNORECASE)
    if not m: return 0
    sign = -1 if m.group(1) == "-" else 1
    num = int(m.group(2))
    unit = m.group(3).lower()
    if unit.startswith(("мин", "min", "m")): return sign * num * 60
    if unit.startswith(("сек", "sec", "s")): return sign * num
    return sign * num

# --- SSDP / DLNA discovery ---
SSDP_ADDR = ("239.255.255.250", 1900)
SSDP_ST = "urn:schemas-upnp-org:device:MediaRenderer:1"

def _ssdp_m_search(timeout=8, tries=3):
    msg = (
        "M-SEARCH * HTTP/1.1\r\n"
        f"HOST: {SSDP_ADDR[0]}:{SSDP_ADDR[1]}\r\n"
        'MAN: "ssdp:discover"\r\n'
        "MX: 3\r\n"
        f"ST: {SSDP_ST}\r\n"
        "\r\n"
    ).encode()

    local_ips = ["0.0.0.0"]
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and ip not in local_ips:
                local_ips.append(ip)
    except Exception: pass
    _log(f"ssdp: local_ips={local_ips}")

    locations = set()
    for attempt in range(tries):
        for bind_ip in local_ips:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try: sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
            except Exception: pass
            try: sock.bind((bind_ip, 0))
            except Exception as e:
                _log(f"ssdp bind {bind_ip} failed: {e}")
                sock.close(); continue
            try:
                sock.sendto(msg, SSDP_ADDR)
                _log(f"ssdp try {attempt+1} via {bind_ip}: sent")
            except Exception as e:
                _log(f"ssdp send via {bind_ip} failed: {e}")
                sock.close(); continue
            sock.settimeout(1.0)
            t0 = time.time()
            per_ip_timeout = max(1.0, timeout / tries / max(1, len(local_ips)))
            while time.time() - t0 < per_ip_timeout:
                try: data, addr = sock.recvfrom(65535)
                except socket.timeout: break
                except Exception as e:
                    _log(f"ssdp recv error: {e}"); break
                _log(f"ssdp recv {len(data)} bytes from {addr[0]}")
                text = data.decode("utf-8", "replace")
                for line in text.split("\r\n"):
                    if line.lower().startswith("location:"):
                        loc = line.split(":", 1)[1].strip()
                        if loc:
                            locations.add(loc)
                            _log(f"ssdp LOCATION {loc} from {addr[0]}")
            sock.close()
        if locations: break
    return list(locations)

def parse_device_description(location, timeout=5):
    import xml.etree.ElementTree as ET
    from urllib.parse import urljoin
    try:
        with urllib.request.urlopen(location, timeout=timeout) as r:
            xml_data = r.read()
    except Exception as e:
        return {"location": location, "error": f"fetch: {e}"}
    try:
        root = ET.fromstring(xml_data)
    except Exception as e:
        return {"location": location, "error": f"parse: {e}"}

    def _find_text(root, tag):
        el = root.find(f".//{{urn:schemas-upnp-org:device-1-0}}{tag}")
        if el is not None and el.text: return el.text
        el = root.find(f".//{tag}")
        if el is not None and el.text: return el.text
        return None

    name = _find_text(root, "friendlyName") or location
    base = _find_text(root, "URLBase") or ""
    av_ctrl = None; rc_ctrl = None
    for svc in root.iter():
        tag = svc.tag.split("}")[-1]
        if tag != "service": continue
        stype = None; ctrl = None
        for child in svc:
            ctag = child.tag.split("}")[-1]
            if ctag == "serviceType": stype = child.text or ""
            elif ctag == "controlURL": ctrl = child.text or ""
        if not stype or not ctrl: continue
        if "AVTransport" in stype: av_ctrl = ctrl
        elif "RenderingControl" in stype: rc_ctrl = ctrl

    def _abs(ctrl):
        if not ctrl: return None
        if ctrl.startswith("http"): return ctrl
        if base: return base.rstrip("/") + "/" + ctrl.lstrip("/")
        return urljoin(location, ctrl)

    return {
        "location": location,
        "name": name,
        "av_transport": _abs(av_ctrl),
        "rendering_control": _abs(rc_ctrl),
    }

def _soap_probe(ip, port, path, timeout=3):
    url = f"http://{ip}:{port}{path}"
    env = (
        '<?xml version="1.0"?>\n'
        '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
        's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
        '<s:Body>'
        '<u:GetTransportInfo xmlns:u="urn:schemas-upnp-org:service:AVTransport:1">'
        '<InstanceID>0</InstanceID>'
        '</u:GetTransportInfo>'
        '</s:Body>'
        '</s:Envelope>'
    ).encode("utf-8")
    req = urllib.request.Request(url, data=env, method="POST")
    req.add_header("Content-Type", 'text/xml; charset="utf-8"')
    req.add_header("SOAPACTION", '"urn:schemas-upnp-org:service:AVTransport:1#GetTransportInfo"')
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode("utf-8", "replace")
        m = re.search(r"<CurrentTransportState>(.*?)</CurrentTransportState>", body)
        state = m.group(1) if m else "?"
        _log(f"soap_probe OK {ip}:{port}{path} → {state}")
        return True, state, body
    except urllib.error.HTTPError as e:
        _log(f"soap_probe HTTP {e.code} {ip}:{port}{path}")
        return False, None, None
    except Exception as e:
        _log(f"soap_probe ERR {ip}:{port}{path}: {e}")
        return False, None, None

def _soap_probe_rc(ip, port, path, timeout=3):
    url = f"http://{ip}:{port}{path}"
    env = (
        '<?xml version="1.0"?>\n'
        '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
        's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
        '<s:Body>'
        '<u:GetVolume xmlns:u="urn:schemas-upnp-org:service:RenderingControl:1">'
        '<InstanceID>0</InstanceID><Channel>Master</Channel>'
        '</u:GetVolume>'
        '</s:Body>'
        '</s:Envelope>'
    ).encode("utf-8")
    req = urllib.request.Request(url, data=env, method="POST")
    req.add_header("Content-Type", 'text/xml; charset="utf-8"')
    req.add_header("SOAPACTION", '"urn:schemas-upnp-org:service:RenderingControl:1#GetVolume"')
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            r.read()
        return True, None, None
    except Exception:
        return False, None, None

def probe_tv(ip, ports=None):
    if ports is None:
        ports = [9197, 7676, 8080, 8001, 8002]
    av_paths = [
        "/upnp/control/AVTransport1",
        "/upnp/control/AVTransport",
        "/upnp/AVTransport/1",
        "/smp_26_",
        "/dmr/control/AVTransport1",
        "/sec/network/AVTransport1",
        "/AVTransport/control",
    ]
    rc_paths = [
        "/upnp/control/RenderingControl1",
        "/upnp/control/RenderingControl",
        "/upnp/RenderingControl/1",
        "/smp_20_",
        "/dmr/control/RenderingControl1",
        "/RenderingControl/control",
    ]
    found = []
    for port in ports:
        for av in av_paths:
            ok, state, _ = _soap_probe(ip, port, av)
            if not ok: continue
            rc = None
            for rcp in rc_paths:
                ok2, _, _ = _soap_probe_rc(ip, port, rcp)
                if ok2:
                    rc = rcp; break
            found.append({
                "ip": ip,
                "name": f"Samsung/Tizen @ {ip}:{port}",
                "port": port,
                "control_url": av,
                "av_transport": f"http://{ip}:{port}{av}",
                "rendering_control": f"http://{ip}:{port}{rc}" if rc else None,
                "state": state,
            })
            _log(f"probe_tv: FOUND {ip}:{port}{av} (state={state}, rc={rc})")
            break
    return {"ok": True, "devices": found, "ip": ip, "ports": ports}

def discover_tvs(timeout=8):
    locations = _ssdp_m_search(timeout=timeout)
    devices = []
    seen = set()
    for loc in locations:
        if loc in seen: continue
        seen.add(loc)
        info = parse_device_description(loc)
        if info.get("av_transport"):
            u = urllib.parse.urlparse(info["av_transport"])
            devices.append({
                "ip": u.hostname,
                "name": info.get("name") or u.hostname,
                "port": u.port or 80,
                "location": loc,
                "control_url": u.path,
                "av_transport": info["av_transport"],
                "rendering_control": info.get("rendering_control"),
            })
            _log(f"discover: {info.get('name')} @ {u.hostname}:{u.port}{u.path}")
        else:
            _log(f"discover: {loc} — нет AVTransport ({info.get('error', 'no av_transport')})")
    if not devices:
        ip = SETTINGS.get("tv_ip")
        if ip:
            _log(f"discover_tvs: SSDP пусто, fallback probe_tv({ip})")
            fb = probe_tv(ip)
            devices = fb.get("devices", [])
    return {"ok": True, "devices": devices, "raw_locations": locations}

# --- Постеры ---
def find_poster_for(video_path: Path):
    folder = video_path.parent
    for ext in (".jpg", ".jpeg", ".png", ".webp"):
        cand = video_path.with_suffix(ext)
        if cand.is_file(): return cand
    for ext in (".jpg", ".jpeg", ".png", ".webp"):
        cand = folder / (folder.name + ext)
        if cand.is_file(): return cand
    for name in POSTER_NAMES:
        cand = folder / name
        if cand.is_file(): return cand
    return None

def cache_poster(src: Path, movie_id: str):
    dest = POSTER_DIR / f"{movie_id}.jpg"
    if dest.exists() and dest.stat().st_size > 0: return str(dest)
    if not FFMPEG:
        try:
            shutil.copyfile(src, dest)
            return str(dest)
        except: return None
    cmd = [FFMPEG, "-y", "-hide_banner", "-loglevel", "error", "-i", str(src),
           "-vf", "scale=300:450:force_original_aspect_ratio=decrease,"
                  "pad=300:450:(ow-iw)/2:(oh-ih)/2:color=black",
           "-q:v", "3", "-frames:v", "1", str(dest)]
    try:
        subprocess.run(cmd, check=True, timeout=15,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return str(dest) if dest.exists() else None
    except Exception as e:
        _log(f"cache_poster error {src.name}: {e}")
        try:
            shutil.copyfile(src, dest)
            return str(dest)
        except: return None

def _poster_worker():
    idx = load_index()
    pending = [m for m in idx["movies"] if not m.get("poster")]
    total = len(pending)
    _scan_state.update({"poster_running": True, "poster_done": 0, "poster_total": total})
    _log(f"poster worker: {total} movies without poster")
    if not total:
        _scan_state["poster_running"] = False
        return
    done = 0
    for m in pending:
        try:
            if m.get("is_dvd"):
                folder = Path(m["file"])
                src = find_poster_for(folder / "dummy.mkv")
            else:
                src = find_poster_for(Path(m["file"]))
            if src:
                cached = cache_poster(src, m["id"])
                if cached: m["poster"] = cached
            done += 1
            _scan_state["poster_done"] = done
            if done % 20 == 0:
                save_index(idx)
                _log(f"poster worker: {done}/{total}")
        except Exception as e:
            _log(f"poster worker error {m['id']}: {e}")
    save_index(idx)
    _scan_state["poster_running"] = False
    _log(f"poster worker: done, {done}/{total}")


# ============================================================
# ЧАСТЬ 2
# ============================================================
# --- DVD ---
def scan_dvd(dvd_path: Path, resource):
    movies = []
    vts_groups = {}
    for vob in dvd_path.glob("VTS_*_*.VOB"):
        m = re.match(r"VTS_(\d+)_(\d+)\.VOB", vob.name, re.IGNORECASE)
        if not m: continue
        vts_num = int(m.group(1)); part_num = int(m.group(2))
        if part_num == 0: continue
        vts_groups.setdefault(vts_num, []).append((part_num, vob))
    if not vts_groups: return movies
    parent = dvd_path.parent
    parent_name = parent.name
    year_m = re.search(r"(19|20)\d{2}", parent_name)
    year = int(year_m.group(0)) if year_m else None
    for vts_num, parts in sorted(vts_groups.items()):
        parts.sort()
        total_size = sum(p.stat().st_size for _, p in parts)
        key = hashlib.md5((resource["id"] + ":" + str(dvd_path) + f":VTS_{vts_num:02d}").encode()).hexdigest()[:16]
        title = f"{parent_name} (Фильм {vts_num})" if len(vts_groups) > 1 else parent_name
        movies.append({
            "id": key, "title": title, "file": str(parent),
            "vts": vts_num, "is_dvd": True,
            "size": total_size, "resource_id": resource["id"],
            "year": year, "poster": None,
        })
        _scan_state["scanned"] += 1
        _log(f"scan_dvd: VTS_{vts_num:02d} → {len(parts)} parts, {total_size} bytes")
    return movies

def probe_audio_streams(first_vob: Path):
    if not FFPROBE: return []
    try:
        cmd = [FFPROBE, "-v", "error", "-select_streams", "a",
               "-show_entries", "stream=index,codec_name,channels:stream_tags=language",
               "-of", "json", str(first_vob)]
        out = subprocess.check_output(cmd, timeout=10).decode("utf-8", "replace")
        return json.loads(out).get("streams", [])
    except Exception as e:
        _log(f"probe_audio_streams error: {e}")
        return []

def scan_resource(resource):
    movies = []
    root = Path(resource["path"])
    if not root.exists():
        _log(f"scan: path not found {root}")
        return movies
    def walk(current):
        try: entries = list(current.iterdir())
        except Exception as e:
            _log(f"scan: skip {current}: {e}"); return
        has_video_ts = (current / "VIDEO_TS").is_dir() or (current / "VIDEO_TS.IFO").is_file()
        if has_video_ts:
            dvd_dir = current / "VIDEO_TS" if (current / "VIDEO_TS").is_dir() else current
            movies.extend(scan_dvd(dvd_dir, resource)); return
        for p in entries:
            try:
                if p.is_dir():
                    if p.name.lower() in EXCLUDE_DIRS: continue
                    if p.name.upper() == "VIDEO_TS":
                        movies.extend(scan_dvd(p, resource)); continue
                    walk(p); continue
                if p.suffix.lower() not in VIDEO_EXT: continue
                key = hashlib.md5((resource["id"] + ":" + str(p)).encode()).hexdigest()[:16]
                year_m = re.search(r"(19|20)\d{2}", p.name)
                year = int(year_m.group(0)) if year_m else None
                movies.append({
                    "id": key, "title": p.stem, "file": str(p),
                    "size": p.stat().st_size, "resource_id": resource["id"],
                    "year": year, "poster": None,
                })
                _scan_state["scanned"] += 1
            except Exception as e:
                _log(f"scan: skip {p}: {e}")
    walk(root)
    return movies

def _scan_worker(resource_id=None):
    _scan_state.update({"running": True, "scanned": 0, "resource_id": resource_id})
    try:
        resources = load_resources()
        idx = load_index()
        idx["movies"] = [m for m in idx["movies"] if not any(
            (d in m["file"].lower().split(os.sep) or d in m["file"].lower().replace("/", os.sep).split(os.sep))
            for d in EXCLUDE_DIRS)]
        existing = {m["id"]: m for m in idx["movies"]}
        if resource_id:
            existing = {k: v for k, v in existing.items() if v.get("resource_id") != resource_id}
        for r in resources:
            if not r.get("enabled", True): continue
            if resource_id and r["id"] != resource_id: continue
            _log(f"scan: resource {r['id']} ({r['path']})")
            new_movies = scan_resource(r)
            for m in new_movies:
                if m["id"] in existing and existing[m["id"]].get("poster"):
                    m["poster"] = existing[m["id"]]["poster"]
                existing[m["id"]] = m
            _log(f"scan: resource {r['id']} → {len(new_movies)} movies")
        idx["movies"] = list(existing.values())
        save_index(idx)
        _log(f"scan: done, total={len(idx['movies'])}")
        threading.Thread(target=_poster_worker, daemon=True).start()
    except Exception as e:
        _log(f"scan error: {e}")
    finally:
        _scan_state["running"] = False

def start_scan(resource_id=None):
    if _scan_state.get("running"):
        return {"ok": False, "error": "сканирование уже идёт"}
    threading.Thread(target=_scan_worker, args=(resource_id,), daemon=True).start()
    return {"ok": True, "started": True}

# --- Watchdog (4.2b) ---
def _ts_watchdog(movie_id):
    idle_timeout = int(SETTINGS.get("idle_timeout_seconds", 300) or 300)
    max_gb = float(SETTINGS.get("max_ts_gb", 4) or 4)
    max_bytes = int(max_gb * 1024 * 1024 * 1024)
    while movie_id in _streams:
        time.sleep(10)
        st = _streams.get(movie_id)
        if not st: break
        out = st.get("path")
        if out and out.exists() and out.stat().st_size > max_bytes:
            _log(f"watchdog: .ts превысил {max_gb} ГБ — killing {movie_id}")
            p = st.get("proc")
            if p and p.poll() is None:
                try: p.terminate(); p.wait(timeout=5)
                except Exception: p.kill()
            _streams.pop(movie_id, None)
            break
        last = st.get("last_access", st.get("started", time.time()))
        if time.time() - last > idle_timeout:
            tv_state = None
            try:
                ctrl = f"http://{SETTINGS['tv_ip']}:{SETTINGS['tv_port']}{SETTINGS['tv_control_path']}"
                status, resp = _soap_get("GetTransportInfo", "<InstanceID>0</InstanceID>", ctrl)
                if status == 200:
                    m = re.search(r"<CurrentTransportState>(.*?)</CurrentTransportState>", resp)
                    tv_state = m.group(1) if m else None
            except Exception as e:
                _log(f"watchdog: GetTransportInfo error: {e}")
            if tv_state in ("PLAYING", "PAUSED_PLAYBACK", "TRANSITIONING"):
                _log(f"watchdog: idle {int(time.time()-last)}s, но ТВ в {tv_state} — продлеваю")
                st["last_access"] = time.time()
                continue
            _log(f"watchdog: idle {int(time.time()-last)}s (state={tv_state}) — killing {movie_id}")
            p = st.get("proc")
            if p and p.poll() is None:
                try: p.terminate(); p.wait(timeout=5)
                except Exception: p.kill()
            if out and out.exists():
                for _ in range(10):
                    try: out.unlink(); break
                    except PermissionError: time.sleep(0.5)
                    except: break
            cl = st.get("concat_list")
            if cl and cl.exists():
                try: cl.unlink()
                except: pass
            _streams.pop(movie_id, None)
            break

class StreamHandler(SimpleHTTPRequestHandler):
    def do_GET(self):
        _log(f"HTTP GET: {self.path}")
        if self.path.startswith("/ts/"):
            mid = self.path.split("/")[2].replace(".ts", "")
            st = _streams.get(mid)
            if st: st["last_access"] = time.time()
            if st and st.get("path") and st["path"].exists():
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    with open(st["path"], "rb") as f:
                        while True:
                            chunk = f.read(65536)
                            if chunk:
                                self.wfile.write(chunk); self.wfile.flush()
                            else:
                                if st.get("proc") and st["proc"].poll() is None:
                                    time.sleep(0.1); continue
                                break
                except Exception: pass
                return
            else:
                self.send_error(404, "ts not found"); return
        if self.path.startswith("/raw/"):
            mid = self.path.split("/")[2].split(".")[0]
            st = _streams.get(mid)
            if st and st.get("raw_path"):
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Connection", "close")
                self.end_headers()
                sent = 0
                try:
                    with open(st["raw_path"], "rb") as f:
                        while True:
                            chunk = f.read(65536)
                            if not chunk: break
                            self.wfile.write(chunk); self.wfile.flush()
                            sent += len(chunk)
                except Exception as e:
                    _log(f"RAW copy error: {e}")
                    st["raw_error"] = True
                    st["raw_error_msg"] = str(e)
                finally:
                    st["raw_sent_bytes"] = st.get("raw_sent_bytes", 0) + sent
                    _log(f"RAW done: {sent} bytes total={st.get('raw_sent_bytes')} raw_error={st.get('raw_error')}")
                return
            else:
                self.send_error(404, "raw not found"); return
        super().do_GET()
    def do_HEAD(self): self.do_GET()
    def guess_type(self, path): return "video/mp4"
    def log_message(self, *args): pass

_http_server = None
def ensure_http_server(port):
    global _http_server
    if _http_server: return
    _http_server = ThreadingHTTPServer(("0.0.0.0", port), StreamHandler)
    threading.Thread(target=_http_server.serve_forever, daemon=True).start()
    _log(f"HTTP server started on 0.0.0.0:{port}")

# --- Кинопоиск ---
def _kinopoisk_request(path, params=None):
    url = KINOPOISK_BASE + path
    if params: url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url)
    req.add_header("X-API-KEY", KINOPOISK_API_KEY)
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8"))

def get_movie_info(movie_id):
    meta_cache = load_metadata()
    if movie_id in meta_cache: return meta_cache[movie_id]
    idx = load_index()
    m = next((x for x in idx["movies"] if x["id"] == movie_id), None)
    if not m: return {"ok": False, "error": "фильм не найден в индексе"}
    title = m.get("title", ""); year = m.get("year")
    try:
        search = _kinopoisk_request("/v2.1/films/search-by-keyword", {"keyword": title, "page": 1})
    except Exception as e:
        return {"ok": False, "error": f"Ошибка поиска: {e}"}
    films = search.get("films", [])
    if not films: return {"ok": False, "error": "не найдено на Кинопоиске"}
    target = films[0]
    if year:
        for f in films:
            if str(f.get("year")) == str(year): target = f; break
    film_id = target.get("filmId")
    if not film_id: return {"ok": False, "error": "не удалось определить ID фильма"}
    try:
        info = _kinopoisk_request(f"/v2.2/films/{film_id}")
    except Exception as e:
        return {"ok": False, "error": f"Ошибка получения данных: {e}"}
    meta_cache[movie_id] = info
    save_metadata(meta_cache)
    return info

# ============================================================
# ЧАСТЬ 3
# ============================================================
def play_on_tv(movie_id, transcode, audio_index=0, from_start=False):
    transcode = _to_bool(transcode, False)
    from_start = _to_bool(from_start, False)

    for mid in list(_streams.keys()):
        st = _streams.pop(mid)
        if st.get("proc"): st["proc"].kill()
        if st.get("path") and st["path"].exists():
            for _ in range(10):
                try: st["path"].unlink(); break
                except PermissionError: time.sleep(0.5)
                except: break
        cl = st.get("concat_list")
        if cl and cl.exists():
            try: cl.unlink()
            except: pass

    idx = load_index()
    m = next((x for x in idx["movies"] if x["id"] == movie_id), None)
    if not m: return {"ok": False, "error": "not found"}

    resume_pos = None
    if not from_start:
        positions = load_positions()
        saved = positions.get(movie_id)
        if saved and saved.get("position", 0) > 30:
            resume_pos = saved["position"]
            _log(f"play_on_tv: found saved position {_format_time(resume_pos)}")
    if from_start:
        positions = load_positions()
        positions.pop(movie_id, None)
        save_positions(positions)
        _log(f"play_on_tv: from_start=True, position cleared")

    tv_ip = SETTINGS.get("tv_ip", "192.168.88.32")
    tv_port = int(SETTINGS.get("tv_port", 7676))
    avt_ctrl = SETTINGS.get("tv_control_path", "/smp_26_")
    http_port = int(SETTINGS.get("http_port", 8765))

    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((tv_ip, tv_port)); my_ip = s.getsockname()[0]
    finally:
        s.close()

    ensure_http_server(http_port)

    use_transcode = bool(transcode or m.get("is_dvd"))
    mode = "transcode" if use_transcode else "raw"

    if use_transcode:
        if not FFMPEG:
            return {"ok": False, "error": "ffmpeg не найден", "title": m["title"], "mode": mode, "tv_ip": tv_ip, "tv_port": tv_port}
        out = STREAM_OUT_DIR / f"{movie_id}.ts"
        if m.get("is_dvd"):
            parent = Path(m["file"])
            dvd_dir = parent / "VIDEO_TS" if (parent / "VIDEO_TS").is_dir() else parent
            vts = m.get("vts", 1)
            vobs = sorted(dvd_dir.glob(f"VTS_{vts:02d}_[1-9].VOB"))
            if not vobs:
                return {"ok": False, "error": f"VTS_{vts:02d}_*.VOB не найдены", "title": m["title"], "mode": mode, "tv_ip": tv_ip, "tv_port": tv_port}
            concat_list = STREAM_OUT_DIR / f"{movie_id}_concat.txt"
            with open(concat_list, "w", encoding="utf-8") as f:
                for v in vobs: f.write(f"file '{v.as_posix()}'\n")
            audio_map = f"0:a:{audio_index}"
            cmd = [FFMPEG, "-y", "-hide_banner", "-f", "concat", "-safe", "0", "-i", str(concat_list),
                   "-map", "0:v:0", "-map", audio_map,
                   "-c:v", "libx264", "-preset", "superfast",
                   "-profile:v", "main", "-level", "4.1", "-pix_fmt", "yuv420p",
                   "-bf", "0", "-b:v", "4M", "-maxrate", "6M", "-bufsize", "8M",
                   "-vf", "scale=-2:720", "-c:a", "aac", "-b:a", "192k", "-ac", "2",
                   "-f", "mpegts", "-flush_packets", "1", str(out)]
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                _streams[movie_id] = {"proc": proc, "path": out, "concat_list": concat_list,
                                       "last_access": time.time(), "started": time.time(),
                                       "audio_index": audio_index}
            except Exception as e:
                return {"ok": False, "error": f"ffmpeg (DVD): {e}", "title": m["title"], "mode": mode, "tv_ip": tv_ip, "tv_port": tv_port}
        else:
            cmd = [FFMPEG, "-y", "-hide_banner", "-i", m["file"],
                   "-map", "0:v:0", "-map", f"0:a:{audio_index}",
                   "-c:v", "libx264", "-preset", "superfast",
                   "-profile:v", "main", "-level", "4.1", "-pix_fmt", "yuv420p",
                   "-bf", "0", "-b:v", "4M", "-maxrate", "6M", "-bufsize", "8M",
                   "-vf", "scale=-2:720", "-c:a", "aac", "-b:a", "192k", "-ac", "2",
                   "-f", "mpegts", "-flush_packets", "1", str(out)]
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            _streams[movie_id] = {"proc": proc, "path": out, "last_access": time.time(), "started": time.time()}
        threading.Thread(target=_ts_watchdog, args=(movie_id,), daemon=True).start()
        url = f"http://{my_ip}:{http_port}/ts/{movie_id}.ts"
        time.sleep(3)
    else:
        _streams[movie_id] = {"raw_path": m["file"], "raw_error": False, "raw_sent_bytes": 0,
                              "started": time.time()}
        url = f"http://{my_ip}:{http_port}/raw/{movie_id}"

    ctrl_url = f"http://{tv_ip}:{tv_port}{avt_ctrl}"
    didl = ('<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" '
            'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
            '<item id="1" parentID="0" restricted="1">'
            f'<dc:title>{xml_escape(m["title"])}</dc:title>'
            '<upnp:class>object.item.videoItem</upnp:class></item></DIDL-Lite>')
    meta = xml_escape(didl)
    st1 = _soap("SetAVTransportURI", f"<InstanceID>0</InstanceID><CurrentURI>{url}</CurrentURI><CurrentURIMetaData>{meta}</CurrentURIMetaData>", ctrl_url)
    st2 = _soap("Play", "<InstanceID>0</InstanceID><Speed>1</Speed>", ctrl_url) if st1 == 200 else None

    # 4.3b: ok = (st1 == 200). Без _wait_playing.
    ok = (st1 == 200)
    raw_error = False
    if not use_transcode:
        st = _streams.get(movie_id, {})
        raw_error = st.get("raw_error", False)
        if raw_error:
            ok = False
            _log(f"play_on_tv {movie_id}: raw_error=True — считаем провалом (raw оборван)")

    _log(f"play_on_tv {movie_id}: st1={st1}, st2={st2}, ok={ok}, tv={tv_ip}:{tv_port}{avt_ctrl}, mode={mode}, transcode_input={transcode}, raw_error={raw_error}")

    seek_status = None
    if resume_pos and ok:
        time.sleep(1)
        seek_body = f"<InstanceID>0</InstanceID><Unit>REL_TIME</Unit><Target>{_format_time(resume_pos)}</Target>"
        seek_status = _soap("Seek", seek_body, ctrl_url)
        _log(f"auto_resume: seek to {_format_time(resume_pos)} -> {seek_status}")
        positions = load_positions()
        positions.pop(movie_id, None)
        save_positions(positions)
        return {
            "ok": True, "title": m["title"], "mode": mode,
            "tv_ip": tv_ip, "tv_port": tv_port,
            "url": url, "st1": st1, "st2": st2,
            "raw_error": raw_error,
            "resumed_at": _format_time(resume_pos), "seek_status": seek_status,
        }

    if ok:
        return {
            "ok": True, "title": m["title"], "mode": mode,
            "tv_ip": tv_ip, "tv_port": tv_port,
            "url": url, "st1": st1, "st2": st2,
            "raw_error": raw_error,
            "resumed_at": None,
        }
    else:
        err = "ТВ оборвал raw-поток. Нужен транскодинг." if raw_error else f"SetAVTransportURI не принят (st1={st1})"
        return {
            "ok": False,
            "error": err,
            "title": m["title"], "mode": mode,
            "tv_ip": tv_ip, "tv_port": tv_port,
            "url": url, "st1": st1, "st2": st2,
            "raw_error": raw_error,
            "resumed_at": None,
        }

def pause_tv():
    try:
        ctrl = f"http://{SETTINGS['tv_ip']}:{SETTINGS['tv_port']}{SETTINGS['tv_control_path']}"
        st = _soap("Pause", "<InstanceID>0</InstanceID>", ctrl)
        return {"ok": st == 200, "status": st}
    except Exception as e:
        return {"ok": False, "error": str(e)}

def resume_tv():
    try:
        ctrl = f"http://{SETTINGS['tv_ip']}:{SETTINGS['tv_port']}{SETTINGS['tv_control_path']}"
        st = _soap("Play", "<InstanceID>0</InstanceID><Speed>1</Speed>", ctrl)
        return {"ok": st == 200, "status": st}
    except Exception as e:
        return {"ok": False, "error": str(e)}

def seek_tv(position):
    try:
        ctrl = f"http://{SETTINGS['tv_ip']}:{SETTINGS['tv_port']}{SETTINGS['tv_control_path']}"
        if str(position).startswith(("+", "-")):
            pos_status, pos_resp = _soap_get("GetPositionInfo", "<InstanceID>0</InstanceID>", ctrl)
            if pos_status != 200:
                return {"ok": False, "error": f"GetPositionInfo HTTP {pos_status}"}
            m = re.search(r"<RelTime>(.*?)</RelTime>", pos_resp)
            if not m: return {"ok": False, "error": "не удалось получить позицию"}
            cur = _parse_time(m.group(1)); delta = _parse_delta(position)
            target = max(0, cur + delta); target_str = _format_time(target)
        else:
            target_str = position
        body = f"<InstanceID>0</InstanceID><Unit>REL_TIME</Unit><Target>{target_str}</Target>"
        st = _soap("Seek", body, ctrl)
        return {"ok": st == 200, "target": target_str, "status": st}
    except Exception as e:
        return {"ok": False, "error": str(e)}

def volume_tv(level):
    try:
        ctrl = f"http://{SETTINGS['tv_ip']}:{SETTINGS['tv_port']}/smp_20_"
        level = max(0, min(100, int(level)))
        body = f"<InstanceID>0</InstanceID><Channel>Master</Channel><DesiredVolume>{level}</DesiredVolume>"
        st = _soap("SetVolume", body, ctrl)
        return {"ok": st == 200, "level": level, "status": st}
    except Exception as e:
        return {"ok": False, "error": str(e)}

def get_volume_tv():
    try:
        ctrl = f"http://{SETTINGS['tv_ip']}:{SETTINGS['tv_port']}/smp_20_"
        status, resp = _soap_get("GetVolume", "<InstanceID>0</InstanceID><Channel>Master</Channel>", ctrl)
        if status != 200: return {"ok": False, "error": f"GetVolume HTTP {status}"}
        m = re.search(r"<CurrentVolume>(\d+)</CurrentVolume>", resp)
        return {"ok": True, "level": int(m.group(1)) if m else None}
    except Exception as e:
        return {"ok": False, "error": str(e)}

def get_position(movie_id=None):
    try:
        ctrl = f"http://{SETTINGS['tv_ip']}:{SETTINGS['tv_port']}{SETTINGS['tv_control_path']}"
        status, resp = _soap_get("GetPositionInfo", "<InstanceID>0</InstanceID>", ctrl)
        if status == 200:
            tm = re.search(r"<RelTime>(.*?)</RelTime>", resp)
            dm = re.search(r"<TrackDuration>(.*?)</TrackDuration>", resp)
            if tm:
                pos = _parse_time(tm.group(1))
                dur = _parse_time(dm.group(1)) if dm else 0
                return {"ok": True, "position": pos, "position_str": _format_time(pos),
                        "duration": dur, "duration_str": _format_time(dur), "source": "tv"}
    except: pass
    if movie_id:
        positions = load_positions()
        p = positions.get(movie_id)
        if p:
            return {"ok": True, "position": p["position"],
                    "position_str": _format_time(p["position"]),
                    "updated": p.get("updated"), "source": "saved"}
    return {"ok": True, "position": 0, "position_str": "00:00:00", "source": "none"}

def clear_position(movie_id):
    positions = load_positions()
    positions.pop(movie_id, None)
    save_positions(positions)
    return {"ok": True}

def stop_tv():
    try:
        ctrl = f"http://{SETTINGS['tv_ip']}:{SETTINGS['tv_port']}{SETTINGS['tv_control_path']}"
        status, resp = _soap_get("GetPositionInfo", "<InstanceID>0</InstanceID>", ctrl)
        if status == 200:
            tm = re.search(r"<RelTime>(.*?)</RelTime>", resp)
            dm = re.search(r"<TrackDuration>(.*?)</TrackDuration>", resp)
            if tm:
                pos = _parse_time(tm.group(1))
                dur = _parse_time(dm.group(1)) if dm else 0
                if pos > 30 and (dur == 0 or pos < dur - 10):
                    positions = load_positions()
                    for mid in _streams.keys():
                        positions[mid] = {"position": pos, "duration": dur,
                                          "updated": time.strftime("%Y-%m-%dT%H:%M:%S")}
                        _log(f"saved position for {mid}: {_format_time(pos)}")
                    save_positions(positions)
    except Exception as e:
        _log(f"save position error: {e}")
    try:
        ctrl = f"http://{SETTINGS['tv_ip']}:{SETTINGS['tv_port']}{SETTINGS['tv_control_path']}"
        _soap("Stop", "<InstanceID>0</InstanceID>", ctrl)
    except: pass
    for mid in list(_streams.keys()):
        st = _streams.pop(mid)
        p = st.get("proc")
        if p and p.poll() is None:
            try: p.terminate(); p.wait(timeout=10)
            except Exception:
                try: p.kill(); p.wait(timeout=5)
                except: pass
        path = st.get("path")
        if path and path.exists():
            for _ in range(10):
                try: path.unlink(); break
                except PermissionError: time.sleep(0.5)
                except: break
        cl = st.get("concat_list")
        if cl and cl.exists():
            try: cl.unlink()
            except: pass
    return {"ok": True}

def set_tv_settings(tv_ip=None, tv_port=None, tv_control_path=None):
    ovr = load_json(OVERRIDE_FILE, {})
    if tv_ip is not None: ovr["tv_ip"] = tv_ip; SETTINGS["tv_ip"] = tv_ip
    if tv_port is not None:
        try: ovr["tv_port"] = int(tv_port); SETTINGS["tv_port"] = int(tv_port)
        except (ValueError, TypeError): pass
    if tv_control_path is not None: ovr["tv_control_path"] = tv_control_path; SETTINGS["tv_control_path"] = tv_control_path
    save_json(OVERRIDE_FILE, ovr)
    _log(f"set_tv_settings: {ovr}")
    return {"ok": True, "settings": {
        "tv_ip": SETTINGS.get("tv_ip"),
        "tv_port": SETTINGS.get("tv_port"),
        "tv_control_path": SETTINGS.get("tv_control_path"),
    }}

# ============================================================
# ЧАСТЬ 4
# ============================================================
def call_tool(name, args):
    _log(f"tool={name} args={args}")
    if name == "list_movies":
        idx = load_index()
        meta_cache = load_metadata()
        resources = load_resources()
        enabled_ids = {r["id"] for r in resources if r.get("enabled", True)}
        q = args.get("query", "").lower().strip()
        items = [m for m in idx["movies"]
                 if m.get("resource_id") in enabled_ids and (not q or m["title"].lower().startswith(q))]
        yf = args.get("year_from"); yt = args.get("year_to")
        if yf is not None:
            try: items = [m for m in items if (m.get("year") or 0) >= int(yf)]
            except: pass
        if yt is not None:
            try: items = [m for m in items if (m.get("year") or 0) <= int(yt)]
            except: pass
        genre_filter = (args.get("genre") or "").lower().strip()
        if genre_filter:
            filtered = []
            for m in items:
                info = meta_cache.get(m["id"], {})
                genres = [g.get("genre", "").lower() for g in info.get("genres", [])]
                if any(genre_filter in g for g in genres): filtered.append(m)
            items = filtered
        sort = args.get("sort", "title_asc")
        if sort == "title_asc": items.sort(key=lambda x: (x.get("title", "") or "").lower())
        elif sort == "title_desc": items.sort(key=lambda x: (x.get("title", "") or "").lower(), reverse=True)
        elif sort == "year_desc": items.sort(key=lambda x: x.get("year") or 0, reverse=True)
        elif sort == "year_asc": items.sort(key=lambda x: x.get("year") or 0)
        elif sort == "size_desc": items.sort(key=lambda x: x.get("size") or 0, reverse=True)
        elif sort == "size_asc": items.sort(key=lambda x: x.get("size") or 0)
        off = int(args.get("offset", 0)); lim = int(args.get("limit", 14))
        page = items[off:off+lim]
        if SETTINGS.get("show_year", False):
            for m in page:
                y = m.get("year")
                if y and not re.search(rf"\({y}\)", m["title"]): m["title"] = f"{m['title']} ({y})"
        return {"total": len(items), "items": page}
    if name == "get_poster":
        idx = load_index()
        m = next((x for x in idx["movies"] if x["id"] == args["movie_id"]), None)
        if m and m.get("poster"):
            try:
                p = Path(m["poster"])
                if p.exists():
                    return {"poster_b64": "data:image/jpeg;base64," + base64.b64encode(p.read_bytes()).decode("ascii")}
            except: pass
        return {"poster_b64": None}
    if name == "set_poster_b64":
        idx = load_index()
        m = next((x for x in idx["movies"] if x["id"] == args["movie_id"]), None)
        if not m: return {"ok": False, "error": "фильм не найден"}
        dest = POSTER_DIR / f"{m['id']}.jpg"
        try:
            raw = base64.b64decode(args["data_b64"])
            if not raw or len(raw) > 6 * 1024 * 1024:
                return {"ok": False, "error": "слишком большой файл"}
            dest.write_bytes(raw); m["poster"] = str(dest); save_index(idx)
            return {"ok": True, "poster": str(dest)}
        except Exception as e:
            return {"ok": False, "error": f"ошибка: {e}"}
    if name == "get_movie_info":
        try:
            info = get_movie_info(args["movie_id"])
            if info and "message" not in info: return {"ok": True, "info": info}
            return {"ok": False, "error": "не удалось получить данные"}
        except Exception as e:
            return {"ok": False, "error": str(e)}
    if name == "play_on_tv":
        return play_on_tv(
            args["movie_id"],
            _to_bool(args.get("transcode", False), False),
            int(args.get("audio_index", 0) or 0),
            _to_bool(args.get("from_start", False), False),
        )
    if name == "play_local":
        m = next((x for x in load_index()["movies"] if x["id"] == args["movie_id"]), None)
        if m: os.startfile(m["file"]); return {"ok": True, "title": m["title"]}
        return {"ok": False}
    if name == "pause_tv": return pause_tv()
    if name == "resume_tv": return resume_tv()
    if name == "seek_tv": return seek_tv(args.get("position", "0"))
    if name == "volume_tv": return volume_tv(args.get("level", 50))
    if name == "get_volume_tv": return get_volume_tv()
    if name == "get_position": return get_position(args.get("movie_id"))
    if name == "clear_position": return clear_position(args["movie_id"])
    if name == "stop_tv": return stop_tv()
    if name == "get_random_movie":
        idx = load_index(); items = idx["movies"]
        if not items: return {"ok": False, "error": "нет фильмов"}
        return {"ok": True, "movie": random.choice(items)}
    if name == "get_audio_streams":
        idx = load_index()
        m = next((x for x in idx["movies"] if x["id"] == args["movie_id"]), None)
        if not m: return {"ok": False, "error": "фильм не найден"}
        if m.get("is_dvd"):
            parent = Path(m["file"])
            dvd_dir = parent / "VIDEO_TS" if (parent / "VIDEO_TS").is_dir() else parent
            vts = m.get("vts", 1)
            vobs = sorted(dvd_dir.glob(f"VTS_{vts:02d}_[1-9].VOB"))
            if not vobs: return {"ok": False, "error": "VOB не найдены"}
            streams = probe_audio_streams(vobs[0])
        else:
            streams = probe_audio_streams(Path(m["file"]))
        return {"ok": True, "streams": streams}
    if name == "discover_tvs": return discover_tvs(args.get("timeout", 8))
    if name == "probe_tv": return probe_tv(args["ip"], args.get("ports"))
    if name == "set_tv_settings":
        return set_tv_settings(args.get("tv_ip"), args.get("tv_port"), args.get("tv_control_path"))
    if name == "list_tv_profiles": return list_tv_profiles()
    if name == "save_tv_profile":
        return save_tv_profile(args.get("profile_id"), args.get("name"),
                               args.get("tv_ip"), args.get("tv_port"), args.get("tv_control_path"))
    if name == "activate_tv_profile": return activate_tv_profile(args["profile_id"])
    if name == "delete_tv_profile": return delete_tv_profile(args["profile_id"])
    if name == "list_resources": return {"items": load_resources()}
    if name == "add_resource":
        resources = load_resources()
        rid = "res_" + hashlib.md5(args["path"].encode()).hexdigest()[:8]
        if any(r["id"] == rid for r in resources): return {"ok": False, "error": "уже есть", "id": rid}
        resources.append({"id": rid, "type": "local", "path": args["path"],
                          "username": args.get("username"), "password": args.get("password"),
                          "enabled": True, "added": time.strftime("%Y-%m-%dT%H:%M:%S")})
        save_resources(resources); return {"ok": True, "id": rid}
    if name == "remove_resource":
        resources = load_resources()
        new = [r for r in resources if r["id"] != args["resource_id"]]
        if len(new) == len(resources): return {"ok": False, "error": "нет такого ресурса"}
        save_resources(new)
        idx = load_index()
        idx["movies"] = [m for m in idx["movies"] if m["resource_id"] != args["resource_id"]]
        save_index(idx); return {"ok": True}
    if name == "toggle_resource":
        resources = load_resources()
        for r in resources:
            if r["id"] == args["resource_id"]:
                r["enabled"] = bool(args["enabled"]); save_resources(resources)
                return {"ok": True, "id": r["id"], "enabled": r["enabled"]}
        return {"ok": False, "error": "нет такого ресурса"}
    if name == "rescan": return start_scan(args.get("resource_id"))
    if name == "scan_status": return dict(_scan_state)
    return {"ok": False, "error": "unknown tool"}

def mcp_loop():
    for line in sys.stdin:
        try: msg = json.loads(line); mid = msg.get("id"); method = msg.get("method"); params = msg.get("params", {})
        except: continue
        if method == "initialize":
            resp = {"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}}, "serverInfo": {"name": "movie-hub", "version": "4.2b"}}}
        elif method == "tools/list":
            tools = [{"name": n, "inputSchema": {"type": "object"}} for n in [
                "list_movies", "get_poster", "set_poster_b64", "get_movie_info",
                "play_on_tv", "play_local", "pause_tv", "resume_tv", "seek_tv", "volume_tv", "get_volume_tv",
                "get_position", "clear_position",
                "stop_tv", "rescan", "scan_status", "get_random_movie", "get_audio_streams",
                "discover_tvs", "probe_tv", "set_tv_settings",
                "list_tv_profiles", "save_tv_profile", "activate_tv_profile", "delete_tv_profile",
                "list_resources", "add_resource", "remove_resource", "toggle_resource"
            ]]
            resp = {"jsonrpc": "2.0", "id": mid, "result": {"tools": tools}}
        elif method == "tools/call":
            try:
                res = call_tool(params.get("name"), params.get("arguments", {}))
                resp = {"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": json.dumps(res)}]}}
            except Exception as e:
                resp = {"jsonrpc": "2.0", "id": mid, "error": {"code": -32000, "message": str(e)}}
        else: continue
        sys.stdout.write(json.dumps(resp) + "\n"); sys.stdout.flush()

if __name__ == "__main__":
    _log(f"STARTUP: FFMPEG={FFMPEG}, FFPROBE={FFPROBE}, TV_IP={SETTINGS['tv_ip']}, {_init_msg}")
    for d in [STREAM_DIR, STREAM_OUT_DIR]:
        if d.exists():
            for p in d.glob("*.ts"):
                try: p.unlink()
                except: pass
            for p in d.glob("*_concat.txt"):
                try: p.unlink()
                except: pass
    mcp_loop()