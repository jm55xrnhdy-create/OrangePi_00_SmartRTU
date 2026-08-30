#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Tank Monitor Server Pro (v4.2 – Modbus RTU Temp/Hum)
- Tuya + Modbus TCP + Modbus RTU (Temp/Hum)
- CSV field selection + FTP + Test FTP
- Dashboard: Device/Internet status, GMT+7 clock, Download CSV
- Fully configurable via web UI
"""
import os, csv, json, time, socket, struct, threading, re, io, contextlib, subprocess
from datetime import datetime, timedelta
from flask import Flask, request, jsonify, send_file
import tinytuya
from ftplib import FTP
import minimalmodbus
import serial

# ============================================================
# Paths & Config
# ============================================================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_F = os.path.join(BASE_DIR, "config.json")
DATA_DIR = os.path.join(BASE_DIR, "data")
os.makedirs(DATA_DIR, exist_ok=True)

TARGET_MAC = "4c:a9:19:50:dd:e3"

DEFAULT_CONFIG = {
    "tuya": {
        "enabled": True,
        "device_id": "eb359d0d1f7f21ec25j0f9",
        "local_key": "(9[Q?lHalis#?#<$",
        "device_ip": "192.168.1.138",
        "version": "3.4",
        "poll_sec": 30,
        "dp_level_cm": "2",
        "dp_status": "1",
        "tank_height_cm": 300,
        "target_mac": TARGET_MAC,
        "device_name": "Tank Sensor"
    },
    "modbus": {
        "enabled": True,
        "listen_port": 1502,
        "unit_id": 1,
        "timeout_sec": 5
    },
    "modbus_rtu": {
        "enabled": False,
        "port": "/dev/ttyUSB0",
        "baudrate": 9600,
        "bytesize": 8,
        "parity": "N",
        "stopbits": 1,
        "slave_id": 1,
        "temp_register": 0,
        "humidity_register": 1,
        "data_type": "float"  # float, int16, uint16
    },
    "csv": {
        "enabled": True,
        "filename_pattern": "tank_{date}.csv",
        "record_sec": 60,
        "delimiter": ",",
        "max_days_keep": 7,
        "fields": ["timestamp", "level_cm", "level_pct", "alarm", "temp", "humidity", "internal_temp"]
    },
    "ftp": {
        "enabled": False,
        "host": "192.168.1.135",
        "port": 21,
        "user": "prapart",
        "password": "your_password",
        "remote_dir": "/tank_data",
        "upload_sec": 300,
        "upload_pattern": "tank_{date}.csv"
    },
    "web": {"port": 8080}
}

def load_config():
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if os.path.exists(CONFIG_F):
        try:
            with open(CONFIG_F) as f:
                saved = json.load(f)
            for sec, vals in saved.items():
                if sec in cfg and isinstance(vals, dict):
                    cfg[sec].update(vals)
        except Exception as e:
            print("config load error:", e)
    # Ensure all fields exist
    for key in ["fields", "enabled"]:
        if key not in cfg["csv"]:
            cfg["csv"][key] = DEFAULT_CONFIG["csv"][key]
    for key in ["enabled"]:
        if key not in cfg["tuya"]:
            cfg["tuya"][key] = True
        if key not in cfg["modbus"]:
            cfg["modbus"][key] = True
    if "modbus_rtu" not in cfg:
        cfg["modbus_rtu"] = DEFAULT_CONFIG["modbus_rtu"]
    try:
        with open(CONFIG_F, "w") as f:
            json.dump(cfg, f, indent=2)
    except PermissionError:
        print(f"!! Cannot write config.json — try: sudo chown {os.getlogin()}:{os.getlogin()} {BASE_DIR}")
    return cfg

cfg = load_config()
cfg_lock = threading.Lock()
state_lock = threading.Lock()

state = {
    "level_pct": 0.0,
    "level_cm": 0.0,
    "alarm": 0,
    "ts": "-",
    "online": False,
    "temp": None,
    "humidity": None,
    "internal_temp": None
}

stop_events = {
    "tuya": threading.Event(),
    "modbus": threading.Event(),
    "csv": threading.Event(),
    "ftp": threading.Event(),
    "auto_scan": threading.Event()
}
workers = {}

def get_cfg():
    with cfg_lock:
        return json.loads(json.dumps(cfg))

def save_config(new_cfg):
    with open(CONFIG_F, "w") as f:
        json.dump(new_cfg, f, indent=2)
    with cfg_lock:
        cfg.update(new_cfg)

# ============================================================
# Modbus RTU Reader
# ============================================================
def read_modbus_rtu():
    c = get_cfg().get("modbus_rtu", {})
    if not c.get("enabled", False):
        return None, None
    try:
        instrument = minimalmodbus.Instrument(c["port"], c["slave_id"])
        instrument.serial.baudrate = c["baudrate"]
        instrument.serial.bytesize = c["bytesize"]
        instrument.serial.parity = c["parity"]
        instrument.serial.stopbits = c["stopbits"]
        instrument.serial.timeout = 1.0
        instrument.mode = minimalmodbus.MODE_RTU
        data_type = c.get("data_type", "float")
        if data_type == "float":
            temp = instrument.read_float(c["temp_register"], byteorder=minimalmodbus.BYTEORDER_BIG)
            hum = instrument.read_float(c["humidity_register"], byteorder=minimalmodbus.BYTEORDER_BIG)
        elif data_type == "int16":
            temp = instrument.read_register(c["temp_register"], 1, signed=True)
            hum = instrument.read_register(c["humidity_register"], 1, signed=True)
        elif data_type == "uint16":
            temp = instrument.read_register(c["temp_register"], 1, signed=False)
            hum = instrument.read_register(c["humidity_register"], 1, signed=False)
        else:
            return None, None
        return round(temp, 1), round(hum, 1)
    except Exception as e:
        print("Modbus RTU read error:", e)
        return None, None

def read_internal_temp():
    try:
        with open("/sys/class/thermal/thermal_zone0/temp", "r") as f:
            temp_raw = int(f.read().strip())
            return round(temp_raw / 1000.0, 1)
    except Exception:
        return None

# ============================================================
# Tuya Worker
# ============================================================
def tuya_worker():
    while not stop_events["tuya"].is_set():
        c = get_cfg()["tuya"]
        if not c.get("enabled", True):
            with state_lock:
                state["online"] = False
                state["ts"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            stop_events["tuya"].wait(5)
            continue
        try:
            d = tinytuya.Device(dev_id=c["device_id"], address=c["device_ip"],
                                local_key=c["local_key"], version=c["version"])
            d.set_socketTimeout(5)
            status = d.status()
            dps = status.get("dps", {})

            dp_cm = str(c["dp_level_cm"])
            dp_status = str(c["dp_status"])

            if dp_cm not in dps or dps.get(dp_cm) is None:
                with state_lock:
                    state["online"] = False
                    state["ts"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                print("Tuya offline (no DP data)")
                stop_events["tuya"].wait(max(5, int(c["poll_sec"])))
                continue

            cm = float(dps.get(dp_cm, 0))
            h = float(c["tank_height_cm"]) or 300.0
            pct = max(0.0, min(100.0, cm / h * 100.0))
            st = dps.get(dp_status)
            alarm = 0 if st in (None, "normal", "", False) else 1

            with state_lock:
                state.update({
                    "level_cm": round(cm, 1),
                    "level_pct": round(pct, 1),
                    "alarm": alarm,
                    "online": True,
                    "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                })
            print("Tuya OK:", state)

        except Exception as e:
            with state_lock:
                state["online"] = False
                state["ts"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            print("Tuya read error:", e)

        stop_events["tuya"].wait(max(5, int(c["poll_sec"])))

# ============================================================
# Modbus TCP Worker
# ============================================================
def modbus_worker():
    while not stop_events["modbus"].is_set():
        c = get_cfg()["modbus"]
        if not c.get("enabled", True):
            stop_events["modbus"].wait(2)
            continue
        srv = None
        try:
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind(("0.0.0.0", int(c["listen_port"])))
            srv.listen(2)
            srv.settimeout(1.0)
            print(f"Modbus TCP listening on port {c['listen_port']}")
            while not stop_events["modbus"].is_set():
                try:
                    conn, addr = srv.accept()
                except socket.timeout:
                    continue
                conn.settimeout(float(c["timeout_sec"]))
                try:
                    while not stop_events["modbus"].is_set():
                        req = conn.recv(260)
                        if len(req) < 12:
                            break
                        fc = req[7]
                        start = (req[8] << 8) | req[9]
                        qty = (req[10] << 8) | req[11]
                        if fc == 4 and start == 0 and 1 <= qty <= 3:
                            with state_lock:
                                vals = [int(state["level_pct"] * 10),
                                        int(state["level_cm"]),
                                        int(state["alarm"])]
                            data = b"".join(struct.pack(">H", v & 0xFFFF) for v in vals[:qty])
                            resp = req[:7] + struct.pack(">BB", 4, qty * 2) + data
                        else:
                            resp = req[:7] + bytes([fc | 0x80, 2])
                        resp = resp[:4] + struct.pack(">H", len(resp) - 6) + resp[6:]
                        conn.send(resp)
                except Exception:
                    pass
                finally:
                    try:
                        conn.close()
                    except Exception:
                        pass
        except Exception as e:
            print("Modbus server error:", e)
            stop_events["modbus"].wait(5)
        finally:
            if srv:
                try:
                    srv.close()
                except Exception:
                    pass

# ============================================================
# CSV Worker
# ============================================================
def csv_path_for(pattern):
    return os.path.join(DATA_DIR,
                        pattern.replace("{date}", datetime.now().strftime("%Y%m%d")))

def csv_worker():
    while not stop_events["csv"].is_set():
        c = get_cfg()["csv"]
        if not c.get("enabled", True):
            stop_events["csv"].wait(5)
            continue
        try:
            # Read Modbus RTU for temp/hum
            temp, hum = read_modbus_rtu()
            internal = read_internal_temp()

            with state_lock:
                data = {
                    "timestamp": state["ts"],
                    "level_cm": state["level_cm"],
                    "level_pct": state["level_pct"],
                    "alarm": state["alarm"],
                }
            data["temp"] = temp if temp is not None else ""
            data["humidity"] = hum if hum is not None else ""
            data["internal_temp"] = internal if internal is not None else ""

            fields = c.get("fields", DEFAULT_CONFIG["csv"]["fields"])
            row = [data.get(f, "") for f in fields]

            path = csv_path_for(c["filename_pattern"])
            new = not os.path.exists(path)
            with open(path, "a", newline="") as f:
                w = csv.writer(f, delimiter=str(c["delimiter"]) or ",")
                if new:
                    w.writerow(fields)
                w.writerow(row)

            cutoff = time.time() - int(c["max_days_keep"]) * 86400
            for fn in os.listdir(DATA_DIR):
                fp = os.path.join(DATA_DIR, fn)
                if os.path.isfile(fp) and os.path.getmtime(fp) < cutoff:
                    os.remove(fp)

        except Exception as e:
            print("CSV error:", e)
        stop_events["csv"].wait(max(5, int(c["record_sec"])))

# ============================================================
# FTP Worker
# ============================================================
def ftp_upload(local_path, remote_path, c):
    ftp = FTP()
    ftp.connect(c["host"], int(c["port"]), timeout=10)
    ftp.login(c["user"], c["password"])
    try:
        ftp.mkd(c["remote_dir"])
    except Exception:
        pass
    with open(local_path, "rb") as f:
        ftp.storbinary("STOR " + remote_path, f)
    ftp.quit()
    return True

def ftp_worker():
    while not stop_events["ftp"].is_set():
        c = get_cfg()["ftp"]
        if not c.get("enabled", False):
            stop_events["ftp"].wait(5)
            continue
        try:
            local = csv_path_for(c["upload_pattern"])
            if os.path.exists(local):
                remote = c["remote_dir"].rstrip("/") + "/" + os.path.basename(local)
                ftp_upload(local, remote, c)
                print("FTP uploaded:", remote)
        except Exception as e:
            print("FTP error:", e)
        stop_events["ftp"].wait(max(30, int(c["upload_sec"])))

# ============================================================
# Auto Scan Worker (Tuya)
# ============================================================
def scan_tuya_device(timeout=15, retries=2):
    all_devices = []
    seen_ids = set()
    scan_func = tinytuya.scan if hasattr(tinytuya, 'scan') else tinytuya.deviceScan

    for attempt in range(retries):
        print(f"Scan attempt {attempt+1}/{retries} (timeout={timeout}s)...")
        try:
            try:
                raw = scan_func(timeout=timeout)
            except TypeError:
                raw = scan_func()
        except Exception as e:
            print(f"Scan error: {e}")
            raw = []

        if isinstance(raw, dict):
            for ip, info in raw.items():
                if isinstance(info, dict):
                    dev_id = info.get('id')
                    if dev_id and dev_id not in seen_ids:
                        seen_ids.add(dev_id)
                        all_devices.append({
                            'ip': ip,
                            'device_id': dev_id,
                            'version': info.get('version', ''),
                            'product_id': info.get('product', '')
                        })
        elif isinstance(raw, list):
            for item in raw:
                if isinstance(item, dict):
                    dev_id = item.get('id')
                    if dev_id and dev_id not in seen_ids:
                        seen_ids.add(dev_id)
                        all_devices.append({
                            'ip': item.get('ip', ''),
                            'device_id': dev_id,
                            'version': item.get('version', ''),
                            'product_id': item.get('product', '')
                        })

        # Capture stdout for fallback
        f = io.StringIO()
        with contextlib.redirect_stdout(f):
            try:
                scan_func(timeout=timeout)
            except TypeError:
                scan_func()
        output = f.getvalue()
        if attempt == 0:
            print(output)

        lines = output.splitlines()
        current = {}
        for line in lines:
            if 'Address =' in line and 'Device ID =' in line:
                ip_match = re.search(r'Address = (\d+\.\d+\.\d+\.\d+)', line)
                id_match = re.search(r'Device ID = ([a-zA-Z0-9]+)', line)
                prod_match = re.search(r'Product ID = ([a-zA-Z0-9]+)', line)
                if ip_match and id_match:
                    current['ip'] = ip_match.group(1)
                    current['device_id'] = id_match.group(1)
                    if prod_match:
                        current['product_id'] = prod_match.group(1)
            if 'Version =' in line:
                ver_match = re.search(r'Version = (\d+\.\d+)', line)
                if ver_match:
                    current['version'] = ver_match.group(1)
            if 'ip' in current and 'device_id' in current:
                dev_id = current['device_id']
                if dev_id not in seen_ids:
                    seen_ids.add(dev_id)
                    all_devices.append({
                        'ip': current['ip'],
                        'device_id': dev_id,
                        'version': current.get('version', ''),
                        'product_id': current.get('product_id', '')
                    })
                current = {}

        if attempt < retries - 1:
            time.sleep(2)

    print(f"Scan complete. Found {len(all_devices)} unique devices.")
    return all_devices

def update_device_id_and_ip(new_id, new_ip):
    with cfg_lock:
        old_id = cfg["tuya"]["device_id"]
        old_ip = cfg["tuya"]["device_ip"]
        updated = False
        if old_id != new_id:
            cfg["tuya"]["device_id"] = new_id
            updated = True
        if old_ip != new_ip:
            cfg["tuya"]["device_ip"] = new_ip
            updated = True
        if updated:
            save_config(cfg)
            print(f"Device updated: ID {old_id}->{new_id}, IP {old_ip}->{new_ip}")
        return updated

def auto_scan_worker():
    while not stop_events["auto_scan"].is_set():
        stop_events["auto_scan"].wait(300)
        if stop_events["auto_scan"].is_set():
            break
        c = get_cfg()["tuya"]
        if not c.get("enabled", True):
            continue
        with state_lock:
            online = state["online"]
        if not online:
            devices = scan_tuya_device(timeout=15, retries=2)
            if devices:
                current_id = c["device_id"]
                found = next((d for d in devices if d.get('device_id') == current_id), None)
                if not found and devices:
                    found = devices[0]
                if found:
                    new_ip = found.get('ip')
                    if new_ip and new_ip != c["device_ip"]:
                        updated = update_device_id_and_ip(found.get('device_id', current_id), new_ip)
                        if updated:
                            restart_workers(["tuya"])

# ============================================================
# Worker management
# ============================================================
SPECS = [("tuya", tuya_worker),
         ("modbus", modbus_worker),
         ("csv", csv_worker),
         ("ftp", ftp_worker),
         ("auto_scan", auto_scan_worker)]

def start_workers(only=None):
    for name, fn in SPECS:
        if only and name not in only:
            continue
        stop_events[name].clear()
        t = threading.Thread(target=fn, daemon=True, name=name)
        t.start()
        workers[name] = t

def restart_workers(only):
    for name in only:
        if name in stop_events:
            stop_events[name].set()
    time.sleep(1.5)
    start_workers(only)
    print("workers restarted:", only)

# ============================================================
# Flask App (Dashboard + Settings)
# ============================================================
app = Flask(__name__)

PAGE = r"""<!DOCTYPE html>
<html lang="th"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Tank Monitor Pro</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4"></script>
<style>
:root{--bg1:#0b1220;--bg2:#101a33;--card:rgba(255,255,255,.05);--bord:rgba(255,255,255,.09);
 --acc:#38bdf8;--acc2:#818cf8;--ok:#34d399;--warn:#f87171;--txt:#e8edf7;--mut:#8ea0bf}
*{box-sizing:border-box;margin:0;padding:0;font-family:'Segoe UI',system-ui,sans-serif}
body{background:linear-gradient(135deg,var(--bg1),var(--bg2) 60%,#13234a);
 color:var(--txt);min-height:100vh}
body::before{content:'';position:fixed;inset:0;pointer-events:none;
 background:radial-gradient(600px 300px at 15% 0%,rgba(56,189,248,.12),transparent),
            radial-gradient(700px 350px at 90% 100%,rgba(129,140,248,.10),transparent)}
nav{display:flex;align-items:center;gap:.6rem;padding:.9rem 2rem;
 background:rgba(10,16,30,.75);backdrop-filter:blur(12px);
 border-bottom:1px solid var(--bord);position:sticky;top:0;z-index:10}
.logo{font-weight:800;font-size:1.1rem;letter-spacing:.03em;margin-right:auto;
 background:linear-gradient(90deg,var(--acc),var(--acc2));
 -webkit-background-clip:text;background-clip:text;color:transparent}
nav a{color:var(--mut);text-decoration:none;padding:.45rem 1.1rem;border-radius:10px;
 font-weight:600;transition:.2s}
nav a:hover{color:var(--txt);background:rgba(255,255,255,.06)}
nav a.active{color:#06121f;background:linear-gradient(90deg,var(--acc),var(--acc2));
 box-shadow:0 4px 14px rgba(56,189,248,.35)}
.wrap{max-width:1180px;margin:1.8rem auto;padding:0 1.2rem;position:relative}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:1.1rem;margin-bottom:1.3rem}
.card{background:var(--card);border:1px solid var(--bord);border-radius:18px;padding:1.4rem;
 backdrop-filter:blur(10px);box-shadow:0 8px 24px rgba(0,0,0,.35);transition:.25s}
.card:hover{transform:translateY(-3px);border-color:rgba(56,189,248,.35)}
.label{color:var(--mut);font-size:.78rem;text-transform:uppercase;letter-spacing:.12em;font-weight:700}
.value{font-size:2.5rem;font-weight:800;margin:.35rem 0;background:linear-gradient(90deg,#fff,#a9c7ff);
 -webkit-background-clip:text;background-clip:text;color:transparent}
.unit{color:var(--mut);font-size:.9rem}
.badge{display:inline-block;padding:.3rem .95rem;border-radius:99px;font-weight:700;font-size:.85rem}
.badge.ok{background:rgba(52,211,153,.15);color:var(--ok);border:1px solid rgba(52,211,153,.4)}
.badge.warn{background:rgba(248,113,113,.15);color:var(--warn);border:1px solid rgba(248,113,113,.4);animation:pulse 1.2s infinite}
@keyframes pulse{50%{box-shadow:0 0 0 6px rgba(248,113,113,.12)}}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:6px}
.dot.on{background:var(--ok);box-shadow:0 0 8px var(--ok)}
.dot.off{background:var(--warn);box-shadow:0 0 8px var(--warn)}
.gauge{display:flex;flex-direction:column;align-items:center;padding:1.6rem 1.4rem}
.gauge svg{width:230px;height:130px}
.gauge .main-value{font-size:2.2rem;font-weight:800;margin-top:-72px;letter-spacing:0.5px}
.gauge .sub-value{color:var(--mut);font-size:1.0rem;margin-top:.2rem}
.track{fill:none;stroke:rgba(255,255,255,.08);stroke-width:16;stroke-linecap:round}
.bar{fill:none;stroke:url(#grad);stroke-width:16;stroke-linecap:round;
 transition:stroke-dashoffset 1s ease;filter:drop-shadow(0 0 6px rgba(56,189,248,.5))}
#chartBox{height:320px;margin-top:.8rem}
table{width:100%;border-collapse:collapse;margin-top:.8rem}
th,td{padding:.7rem 1rem;text-align:left;border-bottom:1px solid rgba(255,255,255,.06)}
th{color:var(--mut);font-size:.75rem;text-transform:uppercase;letter-spacing:.08em}
tbody tr{transition:.15s}
tbody tr:hover{background:rgba(56,189,248,.07)}
.scroll{max-height:420px;overflow-y:auto;border-radius:12px}
.scroll::-webkit-scrollbar{width:8px}
.scroll::-webkit-scrollbar-thumb{background:rgba(255,255,255,.15);border-radius:8px}
input, select{width:100%;padding:.6rem .85rem;border-radius:10px;border:1px solid rgba(255,255,255,.15);
 background:rgba(0,0,0,.3);color:var(--txt);margin:.2rem 0 .6rem;transition:.2s;font-size:.9rem}
input:focus, select:focus{outline:none;border-color:var(--acc);box-shadow:0 0 0 3px rgba(56,189,248,.18)}
select option{background:#1a2a4a}
label{font-size:.85rem;color:var(--mut);font-weight:600;display:block;margin-top:.3rem}
.help-text{font-size:.75rem;color:var(--mut);opacity:0.7;margin-top:-0.3rem;margin-bottom:0.2rem}
fieldset{border:1px solid var(--bord);border-radius:16px;padding:1.2rem 1.4rem;margin-bottom:1.2rem;background:var(--card)}
legend{padding:0 .7rem;color:var(--acc);font-weight:700;font-size:.95rem}
.fields-grid{display:grid;grid-template-columns:1fr 1fr;gap:0.5rem 1.5rem}
.fields-grid .full{grid-column:1 / -1}
.chk{display:flex;align-items:center;gap:.6rem;margin:.4rem 0 .8rem}
.chk input[type="checkbox"]{width:1.2rem;height:1.2rem;accent-color:var(--acc);flex-shrink:0}
.btn{background:linear-gradient(90deg,var(--acc),var(--acc2));color:#06121f;border:0;
 padding:.8rem 2rem;border-radius:12px;font-weight:800;font-size:1rem;cursor:pointer;
 box-shadow:0 6px 18px rgba(56,189,248,.35);transition:.2s}
.btn:hover{transform:translateY(-2px);filter:brightness(1.08)}
.btn-warn{background:linear-gradient(90deg,#f59e0b,#f97316);color:#fff;box-shadow:0 6px 18px rgba(245,158,11,.35)}
.btn-sm{padding:.5rem 1.2rem;font-size:.85rem}
.btn-group{display:flex;gap:1rem;flex-wrap:wrap;align-items:center;margin-top:1.2rem}
.status-bar{display:flex;flex-wrap:wrap;align-items:center;gap:1rem;padding:.8rem 1.2rem;background:var(--card);border-radius:12px;border:1px solid var(--bord);margin-bottom:1.5rem}
.status-bar .dot{margin-right:0.2rem}
#msg{margin-left:1rem;font-weight:700}
#msg.ok{color:var(--ok)} #msg.err{color:var(--warn)}
h2.title{margin-bottom:0.8rem;font-size:1.4rem}
.footer{text-align:center;color:var(--mut);font-size:.8rem;padding:1.5rem 0 2rem}
.time-display{font-size:.85rem;color:var(--mut);text-align:right;padding-right:0.5rem}
@media(max-width:640px){.fields-grid{grid-template-columns:1fr}.value{font-size:2rem}.gauge .main-value{font-size:1.8rem}}
</style></head><body>
<nav><div class="logo">◈ TANK MONITOR PRO</div>
<a href="/" id="navDash">Dashboard</a><a href="/settings" id="navSet">⚙ Settings</a></nav>
<div class="wrap" id="content"></div>
<div class="footer">Tank Monitor Pro • Tuya → Modbus TCP • Orange Pi</div>
<script>
const page=location.pathname;
document.getElementById(page==='/settings'?'navSet':'navDash').classList.add('active');
const esc=s=>String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');

function updateClock(){
 const now=new Date();
 const options={timeZone:'Asia/Bangkok', year:'numeric', month:'short', day:'numeric', hour:'2-digit', minute:'2-digit', second:'2-digit'};
 const el=document.getElementById('clockDisplay');
 if(el) el.textContent=now.toLocaleString('th-TH', options);
}
setInterval(updateClock,1000);
</script>

<script>
/* ===================== DASHBOARD ===================== */
if(page!=='/settings'){
document.getElementById('content').innerHTML=`
<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:0.5rem;">
 <h2 class="title">📊 Dashboard</h2>
 <div class="time-display" id="clockDisplay">--:--:--</div>
</div>
<div class="grid">
  <div class="card gauge" style="grid-column:span 1">
    <svg viewBox="0 0 200 110">
      <defs><linearGradient id="grad" x1="0" y1="0" x2="1" y2="0">
        <stop offset="0%" stop-color="#38bdf8"/><stop offset="100%" stop-color="#818cf8"/>
      </linearGradient></defs>
      <path class="track" d="M20 100 A 80 80 0 0 1 180 100"/>
      <path class="bar" id="gBar" d="M20 100 A 80 80 0 0 1 180 100"/>
    </svg>
    <div class="main-value" id="gMain">-- cm</div>
    <div class="sub-value" id="gSub">--%</div>
  </div>
  <div class="card"><div class="label">Device Status</div>
    <div class="value" style="font-size:1.6rem"><span id="vDot" class="dot off"></span><span id="vConn">--</span></div>
    <div class="unit" id="vTs" style="margin-top:.5rem">last update: --</div></div>
  <div class="card"><div class="label">Internet Status</div>
    <div class="value" style="font-size:1.6rem"><span id="internetDot" class="dot off"></span><span id="internetStatus">--</span></div>
    <div class="unit" style="margin-top:.5rem">ping google.com</div></div>
  <div class="card"><div class="label">⚠ Alarm Status</div>
    <div class="value" style="font-size:1.6rem;margin-top:.7rem"><span id="vAlarm" class="badge ok">NORMAL</span></div>
    <div class="unit" style="margin-top:.6rem">water level alarm</div></div>
  <div class="card"><div class="label">🌡️ Temp/Hum (Modbus RTU)</div>
    <div class="value" style="font-size:1.4rem;margin-top:.5rem"><span id="tempVal">--</span> °C</div>
    <div class="unit">Humidity: <span id="humVal">--</span> %</div></div>
  <div class="card"><div class="label">🔥 CPU Temperature</div>
    <div class="value" style="font-size:1.8rem;margin-top:.5rem"><span id="cpuTemp">--</span> °C</div>
    <div class="unit">internal sensor</div></div>
  <div class="card"><div class="label">Modbus Registers</div>
    <div class="unit" style="margin-top:.8rem;line-height:2">
      IR0 (level%×10) : <b id="r0">--</b><br>
      IR1 (level cm) : <b id="r1">--</b><br>
      IR2 (alarm) : <b id="r2">--</b></div></div>
</div>
<div class="card"><div class="label">Trend — Last 24 hours</div>
  <div id="chartBox"><canvas id="chart"></canvas></div></div>
<div class="card" style="margin-top:1.3rem"><div class="label">History — Latest 100 records</div>
  <div class="scroll"><table>
  <thead><tr><th>Date</th><th>Time</th><th>Level (cm)</th><th>Level (%)</th><th>Alarm</th><th>Temp</th><th>Humidity</th></tr></thead>
  <tbody id="tbody"></tbody></table></div>
  <div style="margin-top:1rem;text-align:right">
    <button class="btn btn-sm" onclick="downloadCSV()">📥 Download CSV</button>
  </div>
</div>`;

const ctx=document.getElementById('chart').getContext('2d');
const chart=new Chart(ctx,{type:'line',
 data:{labels:[],datasets:[
  {label:'Level (cm)',data:[],borderColor:'#38bdf8',backgroundColor:'rgba(56,189,248,.14)',
   fill:true,tension:.35,pointRadius:0,yAxisID:'y'},
  {label:'Level (%)',data:[],borderColor:'#818cf8',borderDash:[5,4],fill:false,
   tension:.35,pointRadius:0,yAxisID:'y1'}]},
 options:{responsive:true,maintainAspectRatio:false,interaction:{mode:'index',intersect:false},
  plugins:{legend:{labels:{color:'#8ea0bf'}}},
  scales:{x:{ticks:{color:'#8ea0bf',maxTicksLimit:12},grid:{color:'rgba(255,255,255,.05)'}},
   y:{position:'left',ticks:{color:'#38bdf8'},grid:{color:'rgba(255,255,255,.05)'},suggestedMin:0},
   y1:{position:'right',ticks:{color:'#818cf8'},grid:{drawOnChartArea:false},min:0,max:100}}}});

const LEN=251;
const gBar=document.getElementById('gBar');
gBar.style.strokeDasharray=LEN;
gBar.style.strokeDashoffset=LEN;

updateClock();

async function refresh(){
 try{
  const live=await(await fetch('/api/live')).json();
  const pct=live.level_pct||0, off=LEN*(1-pct/100);
  gBar.style.strokeDashoffset=off;
  document.getElementById('gMain').textContent=live.level_cm+' cm';
  document.getElementById('gSub').textContent=pct.toFixed(1)+'%';
  const vDot=document.getElementById('vDot');
  vDot.className='dot '+(live.online?'on':'off');
  document.getElementById('vConn').textContent=live.online?'ONLINE':'OFFLINE';
  document.getElementById('vTs').textContent='last update: '+esc(live.ts);
  const vAlarm=document.getElementById('vAlarm');
  vAlarm.textContent=live.alarm?'ALARM':'NORMAL';
  vAlarm.className='badge '+(live.alarm?'warn':'ok');
  document.getElementById('r0').textContent=Math.round(pct*10);
  document.getElementById('r1').textContent=live.level_cm;
  document.getElementById('r2').textContent=live.alarm;
  document.getElementById('tempVal').textContent=live.temp!==undefined && live.temp!==null ? live.temp : '--';
  document.getElementById('humVal').textContent=live.humidity!==undefined && live.humidity!==null ? live.humidity : '--';
  document.getElementById('cpuTemp').textContent=live.internal_temp!==undefined && live.internal_temp!==null ? live.internal_temp : '--';

  const net=await(await fetch('/api/internet')).json();
  const idot=document.getElementById('internetDot');
  idot.className='dot '+(net.online?'on':'off');
  document.getElementById('internetStatus').textContent=net.online?'ONLINE':'OFFLINE';

  const h=await(await fetch('/api/history?hours=24')).json();
  chart.data.labels=h.map(r=>r.time);
  chart.data.datasets[0].data=h.map(r=>r.level_cm);
  chart.data.datasets[1].data=h.map(r=>r.level_pct);
  chart.update('none');
  document.getElementById('tbody').innerHTML = h.slice(-100).reverse().map(r =>
   `<tr><td>${esc(r.date)}</td><td>${esc(r.time)}</td>
    <td>${r.level_cm}</td><td>${r.level_pct.toFixed(1)}%</td>
    <td>${r.alarm ? '<span class="badge warn">ALARM</span>' : '<span class="badge ok">OK</span>'}</td>
    <td>${r.temp!==undefined?r.temp:'--'}</td>
    <td>${r.humidity!==undefined?r.humidity:'--'}</td></tr>`
  ).join('') || '<tr><td colspan="7" style="color:#8ea0bf">No data yet — recording…</td></tr>';
 }catch(e){console.error(e)}
}
refresh();
setInterval(refresh,10000);

window.downloadCSV = function(){
 window.location.href='/api/download_csv';
};
}
</script>

<script>
/* ===================== SETTINGS ===================== */
if(page==='/settings'){
let cfg=null;
let liveStatus=null;

async function loadData(){
 try{
  const [cfgRes, liveRes] = await Promise.all([
    fetch('/api/settings'),
    fetch('/api/live')
  ]);
  cfg = await cfgRes.json();
  liveStatus = await liveRes.json();
  render();
 } catch(e){ console.error(e); }
}
loadData();

const inp = (id, label, value, type='text', placeholder='', help='') => `
  <div class="field-group">
    <label for="${id}">${label}</label>
    <input type="${type}" id="${id}" value="${esc(value || '')}" placeholder="${esc(placeholder)}">
    ${help ? `<div class="help-text">${help}</div>` : ''}
  </div>
`;
const chk = (id, label, checked) => `
  <div class="chk">
    <input type="checkbox" id="${id}" ${checked?'checked':''}>
    <label for="${id}">${label}</label>
  </div>
`;
const fieldChk = (field, label, checked) => `
  <div class="chk" style="margin:0.2rem 0;">
    <input type="checkbox" id="field_${field}" ${checked?'checked':''}>
    <label for="field_${field}" style="font-size:0.85rem;">${label}</label>
  </div>
`;

function render(){
 const online = liveStatus ? liveStatus.online : false;
 const ip = cfg ? cfg.tuya.device_ip : '--';
 const name = cfg ? cfg.tuya.device_name : '--';
 const dotClass = online ? 'on' : 'off';
 const statusText = online ? 'ONLINE' : 'OFFLINE';
 const fields = cfg ? cfg.csv.fields : [];

 document.getElementById('content').innerHTML = `
  <h2 class="title">⚙ System Settings</h2>

  <div class="status-bar">
    <span><span class="dot ${dotClass}"></span> <strong>Device Status:</strong> ${statusText}</span>
    <span><strong>IP:</strong> ${ip}</span>
    <span><strong>Name:</strong> ${esc(name)}</span>
  </div>

  <form onsubmit="save(event)">

    <!-- Tuya & Modbus TCP -->
    <div style="display:grid; grid-template-columns:1fr 1fr; gap:1rem;">
      <fieldset><legend>Tuya Device</legend>
        <div class="fields-grid">
          <div class="full">${chk('t_enabled','Enable Tuya',cfg.tuya.enabled)}</div>
          ${inp('t_device_id','Device ID',cfg.tuya.device_id,'text','เช่น eb359d0d1f7f21ec25j0f9','ID ของอุปกรณ์จากแอป Tuya')}
          ${inp('t_local_key','Local Key',cfg.tuya.local_key,'password','เช่น (9[Q?lHalis#?#<$','Local key จากแอป Tuya')}
          ${inp('t_device_ip','Device IP',cfg.tuya.device_ip,'text','เช่น 192.168.1.138','IP Address ของอุปกรณ์ใน LAN')}
          ${inp('t_version','Protocol Version',cfg.tuya.version,'text','เช่น 3.4','เวอร์ชันโปรโตคอล')}
          ${inp('t_device_name','Device Name',cfg.tuya.device_name,'text','เช่น Tank Sensor','ชื่อที่ใช้แสดง')}
          ${inp('t_poll_sec','Poll Interval (sec)',cfg.tuya.poll_sec,'number','เช่น 30','ระยะเวลาอ่านค่า')}
          ${inp('t_dp_cm','DP: Level (cm)',cfg.tuya.dp_level_cm,'text','เช่น 2','Data Point ID')}
          ${inp('t_dp_status','DP: Status',cfg.tuya.dp_status,'text','เช่น 1','Data Point ID สำหรับ alarm')}
          ${inp('t_height','Tank Height (cm)',cfg.tuya.tank_height_cm,'number','เช่น 300','ความสูงถัง')}
          ${inp('t_mac','Target MAC (auto scan)',cfg.tuya.target_mac,'text','เช่น 4c:a9:19:50:dd:e3','MAC สำหรับค้นหาอัตโนมัติ')}
        </div>
      </fieldset>

      <fieldset><legend>Modbus TCP</legend>
        <div class="fields-grid">
          <div class="full">${chk('m_enabled','Enable Modbus',cfg.modbus.enabled)}</div>
          ${inp('m_port','Listen Port',cfg.modbus.listen_port,'number','เช่น 1502','พอร์ตที่ฟัง')}
          ${inp('m_unit','Unit ID',cfg.modbus.unit_id,'number','เช่น 1','Slave ID')}
          ${inp('m_timeout','Timeout (sec)',cfg.modbus.timeout_sec,'number','เช่น 5','เวลารอตอบกลับ')}
        </div>
      </fieldset>
    </div>

    <!-- Modbus RTU (Temp/Hum) -->
    <fieldset><legend>🌡️ Modbus RTU (Temperature & Humidity)</legend>
      <div class="fields-grid">
        <div class="full">${chk('r_enabled','Enable Modbus RTU',cfg.modbus_rtu.enabled)}</div>
        ${inp('r_port','Serial Port',cfg.modbus_rtu.port,'text','เช่น /dev/ttyUSB0','พอร์ตอนุกรมที่เชื่อมต่อ')}
        ${inp('r_baudrate','Baudrate',cfg.modbus_rtu.baudrate,'number','เช่น 9600','อัตราบอด')}
        ${inp('r_bytesize','Data Bits',cfg.modbus_rtu.bytesize,'number','8','ขนาดข้อมูล (ปกติ 8)')}
        ${inp('r_parity','Parity',cfg.modbus_rtu.parity,'text','N','N, E, O')}
        ${inp('r_stopbits','Stop Bits',cfg.modbus_rtu.stopbits,'number','1','1 หรือ 2')}
        ${inp('r_slave','Slave ID',cfg.modbus_rtu.slave_id,'number','1','ID ของอุปกรณ์ทาส')}
        ${inp('r_temp_reg','Temperature Register',cfg.modbus_rtu.temp_register,'number','0','Register address for temperature')}
        ${inp('r_hum_reg','Humidity Register',cfg.modbus_rtu.humidity_register,'number','1','Register address for humidity')}
        ${inp('r_data_type','Data Type',cfg.modbus_rtu.data_type,'text','float','float, int16, uint16')}
      </div>
    </fieldset>

    <!-- CSV & FTP -->
    <div style="display:grid; grid-template-columns:1fr 1fr; gap:1rem; margin-top:0.5rem;">
      <fieldset><legend>CSV Recording</legend>
        <div class="fields-grid">
          <div class="full">${chk('c_enabled','Enable CSV Recording',cfg.csv.enabled)}</div>
          ${inp('c_pattern','Filename Pattern ({date}=YYYYMMDD)',cfg.csv.filename_pattern,'text','tank_{date}.csv','ชื่อไฟล์')}
          ${inp('c_sec','Record Interval (sec)',cfg.csv.record_sec,'number','เช่น 60','บันทึกทุกกี่วินาที')}
          ${inp('c_delim','Delimiter',cfg.csv.delimiter,'text',',','ตัวคั่นข้อมูล')}
          ${inp('c_keep','Keep Files (days)',cfg.csv.max_days_keep,'number','เช่น 7','เก็บไฟล์กี่วัน')}
          <div class="full" style="margin-top:0.5rem;">
            <label>Fields to record</label>
            <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.2rem;">
              ${fieldChk('timestamp','timestamp',fields.includes('timestamp'))}
              ${fieldChk('level_cm','level_cm',fields.includes('level_cm'))}
              ${fieldChk('level_pct','level_pct',fields.includes('level_pct'))}
              ${fieldChk('alarm','alarm',fields.includes('alarm'))}
              ${fieldChk('temp','temp (Modbus RTU)',fields.includes('temp'))}
              ${fieldChk('humidity','humidity (Modbus RTU)',fields.includes('humidity'))}
              ${fieldChk('internal_temp','internal_temp (CPU)',fields.includes('internal_temp'))}
            </div>
          </div>
        </div>
      </fieldset>

      <fieldset><legend>FTP Client</legend>
        <div class="fields-grid">
          <div class="full">${chk('f_enabled','Enable FTP Upload',cfg.ftp.enabled)}</div>
          ${inp('f_host','FTP Host',cfg.ftp.host,'text','เช่น 192.168.1.135','IP หรือ Domain')}
          ${inp('f_port','FTP Port',cfg.ftp.port,'number','เช่น 21','พอร์ต FTP')}
          ${inp('f_user','Username',cfg.ftp.user,'text','เช่น prapart','ชื่อผู้ใช้')}
          ${inp('f_pass','Password',cfg.ftp.password,'password','','รหัสผ่าน')}
          ${inp('f_dir','Remote Directory',cfg.ftp.remote_dir,'text','/tank_data','ไดเรกทอรีปลายทาง')}
          ${inp('f_sec','Upload Interval (sec)',cfg.ftp.upload_sec,'number','เช่น 300','อัปโหลดทุกกี่วินาที')}
          ${inp('f_pattern','Upload File Pattern',cfg.ftp.upload_pattern,'text','tank_{date}.csv','ชื่อไฟล์ที่อัปโหลด')}
          <div class="full">
            <button type="button" class="btn btn-sm" onclick="testFTP()" style="background:var(--mut);color:#06121f;box-shadow:none;">🧪 Test FTP Connection</button>
            <span id="ftpMsg" style="margin-left:0.5rem;"></span>
          </div>
        </div>
      </fieldset>
    </div>

    <div class="btn-group">
      <button class="btn" type="submit">💾 Save &amp; Apply</button>
      <button type="button" class="btn btn-warn" onclick="scanNow()">🔍 Scan & Select Device</button>
      <button type="button" class="btn btn-sm" onclick="testConnection()" style="background:var(--mut);color:#06121f;box-shadow:none;">📡 Test Connection</button>
      <span id="msg"></span>
    </div>

    <div id="scanResult"></div>
  </form>
 `;
}

window.save = async function(ev){
 ev.preventDefault();
 const g=id=>{const el=document.getElementById(id); return el ? el.value : '';};
 const chkv=id=>{const el=document.getElementById(id); return el ? el.checked : false;};
 const nc=JSON.parse(JSON.stringify(cfg));
 nc.tuya.enabled = chkv('t_enabled');
 nc.tuya.device_id = g('t_device_id');
 nc.tuya.local_key = g('t_local_key');
 nc.tuya.device_ip = g('t_device_ip');
 nc.tuya.version = g('t_version');
 nc.tuya.device_name = g('t_device_name') || 'Tank Sensor';
 nc.tuya.poll_sec = parseInt(g('t_poll_sec')) || 30;
 nc.tuya.dp_level_cm = g('t_dp_cm');
 nc.tuya.dp_status = g('t_dp_status');
 nc.tuya.tank_height_cm = parseInt(g('t_height')) || 300;
 nc.tuya.target_mac = g('t_mac') || TARGET_MAC;
 nc.modbus.enabled = chkv('m_enabled');
 nc.modbus.listen_port = parseInt(g('m_port')) || 1502;
 nc.modbus.unit_id = parseInt(g('m_unit')) || 1;
 nc.modbus.timeout_sec = parseInt(g('m_timeout')) || 5;
 nc.modbus_rtu.enabled = chkv('r_enabled');
 nc.modbus_rtu.port = g('r_port') || '/dev/ttyUSB0';
 nc.modbus_rtu.baudrate = parseInt(g('r_baudrate')) || 9600;
 nc.modbus_rtu.bytesize = parseInt(g('r_bytesize')) || 8;
 nc.modbus_rtu.parity = g('r_parity') || 'N';
 nc.modbus_rtu.stopbits = parseInt(g('r_stopbits')) || 1;
 nc.modbus_rtu.slave_id = parseInt(g('r_slave')) || 1;
 nc.modbus_rtu.temp_register = parseInt(g('r_temp_reg')) || 0;
 nc.modbus_rtu.humidity_register = parseInt(g('r_hum_reg')) || 1;
 nc.modbus_rtu.data_type = g('r_data_type') || 'float';
 nc.csv.enabled = chkv('c_enabled');
 nc.csv.filename_pattern = g('c_pattern');
 nc.csv.record_sec = parseInt(g('c_sec')) || 60;
 nc.csv.delimiter = g('c_delim') || ',';
 nc.csv.max_days_keep = parseInt(g('c_keep')) || 7;
 const fieldNames = ['timestamp','level_cm','level_pct','alarm','temp','humidity','internal_temp'];
 const selectedFields = fieldNames.filter(f => chkv('field_'+f));
 nc.csv.fields = selectedFields.length ? selectedFields : ['timestamp','level_cm','level_pct','alarm'];
 nc.ftp.enabled = chkv('f_enabled');
 nc.ftp.host = g('f_host');
 nc.ftp.port = parseInt(g('f_port')) || 21;
 nc.ftp.user = g('f_user');
 nc.ftp.password = g('f_pass');
 nc.ftp.remote_dir = g('f_dir');
 nc.ftp.upload_sec = parseInt(g('f_sec')) || 300;
 nc.ftp.upload_pattern = g('f_pattern');

 try{
  const r=await(await fetch('/api/settings',{
    method:'POST',
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify(nc)
  })).json();
  const m=document.getElementById('msg');
  if(r.ok){
    m.className='ok';
    m.textContent='✔ Saved — restarted: '+(r.restarted||[]).join(', ');
    cfg=nc;
    const liveRes = await fetch('/api/live');
    liveStatus = await liveRes.json();
    render();
  } else {
    m.className='err';
    m.textContent='✖ '+r.error;
  }
 } catch(e){
  const m=document.getElementById('msg');
  m.className='err';
  m.textContent='✖ '+e.message;
 }
};

window.scanNow = async function(){
 const m=document.getElementById('msg');
 const resultDiv = document.getElementById('scanResult');
 m.className='';
 m.textContent='Scanning... this may take 30 seconds...';
 resultDiv.innerHTML = '';
 try{
  const r=await(await fetch('/api/scan',{method:'POST'})).json();
  if(r.ok && r.devices && r.devices.length>0){
    let html = '<div style="margin:15px 0;padding:15px;background:var(--card);border-radius:12px;border:1px solid var(--bord);">';
    html += '<p style="color:var(--mut);margin-bottom:10px;font-weight:600;">Select device to use:</p>';
    html += '<select id="deviceSelect" style="width:100%;padding:10px;border-radius:8px;background:rgba(0,0,0,0.4);color:#fff;border:1px solid var(--bord);font-size:1rem;">';
    r.devices.forEach((dev,idx) => {
      let label = '';
      const cfgName = cfg.tuya.device_name || '';
      if (cfgName && dev.device_id === cfg.tuya.device_id) {
        label = cfgName + ' ';
      }
      label += `${dev.ip} (ID: ${dev.device_id})`;
      if (dev.version) label += ` v${dev.version}`;
      if (dev.product_id) label += ` [${dev.product_id}]`;
      html += `<option value="${idx}" data-ip="${dev.ip}" data-id="${dev.device_id}">${label}</option>`;
    });
    html += '</select>';
    html += '<button onclick="selectDevice()" class="btn" style="margin-top:12px;">✅ Apply Selected</button>';
    html += '</div>';
    resultDiv.innerHTML = html;
    m.className='ok';
    m.textContent='✔ Scan completed. Found '+r.devices.length+' devices. Select and apply.';
  } else {
    m.className='err';
    m.textContent='✖ No devices found or scan error';
  }
 } catch(e){
  m.className='err';
  m.textContent='✖ '+e.message;
 }
};

window.selectDevice = async function(){
 const sel = document.getElementById('deviceSelect');
 if(!sel) return;
 const idx = sel.value;
 const option = sel.options[idx];
 const ip = option.dataset.ip;
 const id = option.dataset.id;
 const m=document.getElementById('msg');
 m.className='';
 m.textContent='Updating device...';
 try{
  const r=await(await fetch('/api/select_device',{
    method:'POST',
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify({device_id:id, device_ip:ip})
  })).json();
  if(r.ok){
    m.className='ok';
    m.textContent='✔ Device updated successfully! Refreshing...';
    const [cfgRes, liveRes] = await Promise.all([
      fetch('/api/settings'),
      fetch('/api/live')
    ]);
    cfg = await cfgRes.json();
    liveStatus = await liveRes.json();
    render();
  } else {
    m.className='err';
    m.textContent='✖ '+r.error;
  }
 } catch(e){
  m.className='err';
  m.textContent='✖ '+e.message;
 }
};

window.testConnection = async function(){
 const m=document.getElementById('msg');
 m.className='';
 m.textContent='Testing connection...';
 try{
  const live = await(await fetch('/api/live')).json();
  if(live.online){
    m.className='ok';
    m.textContent=`✔ Device ONLINE (${live.level_cm} cm, ${live.level_pct}%)`;
  } else {
    m.className='err';
    m.textContent='✖ Device OFFLINE (check IP and network)';
  }
 } catch(e){
  m.className='err';
  m.textContent='✖ Connection error: '+e.message;
 }
};

window.testFTP = async function(){
 const m=document.getElementById('ftpMsg');
 m.textContent='Testing...';
 try{
  const host = document.getElementById('f_host').value;
  const port = parseInt(document.getElementById('f_port').value) || 21;
  const user = document.getElementById('f_user').value;
  const pass = document.getElementById('f_pass').value;
  const r=await(await fetch('/api/test_ftp',{
    method:'POST',
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify({host, port, user, password:pass})
  })).json();
  if(r.ok){
    m.style.color='var(--ok)';
    m.textContent='✔ FTP OK: '+r.message;
  } else {
    m.style.color='var(--warn)';
    m.textContent='✖ '+r.error;
  }
 } catch(e){
  m.style.color='var(--warn)';
  m.textContent='✖ '+e.message;
 }
};
}
</script>
</body></html>"""

# ============================================================
# API Routes
# ============================================================
@app.route("/")
def index(): return PAGE

@app.route("/settings")
def settings_page(): return PAGE

@app.route("/api/live")
def api_live():
    # Read Modbus RTU on demand
    temp, hum = read_modbus_rtu()
    internal = read_internal_temp()
    with state_lock:
        data = state.copy()
    data["temp"] = temp
    data["humidity"] = hum
    data["internal_temp"] = internal
    return jsonify(data)

@app.route("/api/internet")
def internet_status():
    try:
        subprocess.run(["ping", "-c", "1", "-W", "2", "8.8.8.8"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
        return jsonify({"online": True})
    except Exception:
        return jsonify({"online": False})

@app.route("/api/history")
def api_history():
    try:
        hours = min(float(request.args.get("hours", 24)), 24)
    except ValueError:
        hours = 24
    since = datetime.now() - timedelta(hours=hours)
    c = get_cfg()["csv"]
    rows = []
    path = csv_path_for(c["filename_pattern"])
    if os.path.exists(path):
        try:
            with open(path, newline="") as f:
                reader = csv.DictReader(f, delimiter=str(c["delimiter"]) or ",")
                for r in reader:
                    try:
                        dt = datetime.strptime(r["timestamp"], "%Y-%m-%d %H:%M:%S")
                        if dt >= since:
                            rows.append({
                                "date": dt.strftime("%Y-%m-%d"),
                                "time": dt.strftime("%H:%M:%S"),
                                "level_cm": float(r.get("level_cm", 0)),
                                "level_pct": float(r.get("level_pct", 0)),
                                "alarm": int(r.get("alarm", 0)),
                                "temp": float(r.get("temp", 0)) if r.get("temp") and r["temp"] != "" else None,
                                "humidity": float(r.get("humidity", 0)) if r.get("humidity") and r["humidity"] != "" else None
                            })
                    except (ValueError, KeyError):
                        continue
        except Exception as e:
            print("history error:", e)
    rows.sort(key=lambda x: (x["date"], x["time"]))
    return jsonify(rows)

@app.route("/api/download_csv")
def download_csv():
    c = get_cfg()["csv"]
    path = csv_path_for(c["filename_pattern"])
    if os.path.exists(path):
        return send_file(path, as_attachment=True, download_name=os.path.basename(path))
    return "No CSV file yet", 404

@app.route("/api/settings")
def api_get():
    return jsonify(get_cfg())

@app.route("/api/settings", methods=["POST"])
def api_set():
    global cfg
    try:
        new = request.get_json(force=True)
        for sec in ("tuya", "modbus", "csv", "ftp", "modbus_rtu"):
            if sec not in new:
                raise ValueError("missing section: " + sec)
        save_config(new)
        with cfg_lock:
            cfg = new
        restart_workers(["tuya", "modbus", "csv", "ftp"])
        return jsonify({"ok": True, "restarted": ["tuya", "modbus", "csv", "ftp"]})
    except PermissionError as e:
        return jsonify({"ok": False, "error": f"Permission denied: {e}"}), 400
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400

@app.route("/api/scan", methods=["POST"])
def api_scan():
    try:
        devices = scan_tuya_device(timeout=15, retries=2)
        if not devices:
            return jsonify({"ok": False, "error": "No devices found"}), 404
        return jsonify({"ok": True, "devices": devices})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

@app.route("/api/select_device", methods=["POST"])
def api_select_device():
    try:
        data = request.get_json()
        device_id = data.get('device_id')
        device_ip = data.get('device_ip')
        if not device_id or not device_ip:
            return jsonify({"ok": False, "error": "Missing device_id or ip"}), 400
        updated = update_device_id_and_ip(device_id, device_ip)
        if updated:
            restart_workers(["tuya"])
        return jsonify({"ok": True, "message": "Device updated"})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

@app.route("/api/test_ftp", methods=["POST"])
def test_ftp():
    try:
        data = request.get_json()
        host = data.get('host')
        port = int(data.get('port', 21))
        user = data.get('user', '')
        password = data.get('password', '')
        if not host:
            return jsonify({"ok": False, "error": "Host required"}), 400
        ftp = FTP()
        ftp.connect(host, port, timeout=5)
        ftp.login(user, password)
        ftp.quit()
        return jsonify({"ok": True, "message": f"Connected to {host}:{port} as {user}"})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

# ============================================================
# Main
# ============================================================
if __name__ == "__main__":
    start_workers()
    port = int(cfg["web"]["port"])
    print(f"Web dashboard: http://0.0.0.0:{port}")
    app.run(host="0.0.0.0", port=port, threaded=True)