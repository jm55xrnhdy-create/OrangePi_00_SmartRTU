# Modbus TCP bridge: Tuya Tank A -> Modbus Input Registers
# IR0 = level% x10, IR1 = raw, IR2 = alarm(0/1)
import tinytuya
import socket
import struct
import threading

DEVICE_ID  = "eb359d0d1f7f21ec25j0f9"
LOCAL_KEY  = "(9[Q?lHalis#?#<$"
DEVICE_IP  = "192.168.1.138"
LISTEN_PORT = 1502          # 502 ต้องเป็น admin บน Windows จึงใช้ 1502

regs = {"level": 0, "raw": 0, "alarm": 0}
lock = threading.Lock()

def poll_tank():
    global regs
    d = tinytuya.Device(dev_id=DEVICE_ID, address=DEVICE_IP,
                        local_key=LOCAL_KEY, version=3.4)
    d.set_socketTimeout(5)
    while True:
        try:
            dps = d.status().get("dps", {})
            with lock:
                regs["level"]  = int(dps.get("22", 0) * 10)
                regs["raw"]    = int(dps.get("2", 0))
                regs["alarm"]  = 1 if dps.get("1") not in (None, "normal") else 0
            print("Tank A:", regs)
        except Exception as e:
            print("read error:", e)
        threading.Event().wait(30)

def modbus_server():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", LISTEN_PORT))
    srv.listen(1)
    print(f"Modbus TCP listening on :{LISTEN_PORT}")
    while True:
        conn, addr = srv.accept()
        print("client:", addr)
        try:
            while True:
                req = conn.recv(260)
                if len(req) < 12: break
                fc, start, qty = req[7], (req[8]<<8)|req[9], (req[10]<<8)|req[11]
                if fc == 4 and start == 0 and 1 <= qty <= 3:
                    with lock:
                        vals = [regs["level"], regs["raw"], regs["alarm"]]
                    data = b"".join(struct.pack(">H", vals[i]) for i in range(qty))
                    resp = req[:7] + struct.pack(">BB", 4, qty*2) + data
                    resp = resp[:4] + struct.pack(">H", len(resp)-6) + resp[6:]
                    conn.send(resp)
                else:
                    conn.send(req[:7] + bytes([fc|0x80, 2])[:1] + bytes([2]))
        finally:
            conn.close()

threading.Thread(target=poll_tank, daemon=True).start()
modbus_server()
