# 🌊 Tank Monitor Server Pro (v4.2)

ระบบมอนิเตอร์ระดับน้ำในถังแบบครบวงจร สำหรับบอร์ด Orange Pi / Raspberry Pi
รองรับ **Tuya WiFi Sensor + Modbus TCP + Modbus RTU (อุณหภูมิ/ความชื้น)**
พร้อม Dashboard แบบ Real-time, บันทึกข้อมูล CSV, อัปโหลดผ่าน FTP และตั้งค่าได้ทั้งหมดผ่านหน้าเว็บ

---

## 📋 สารบัญ

1. [คุณสมบัติ](#-คุณสมบัติ)
2. [สถาปัตยกรรมระบบ](#-สถาปัตยกรรมระบบ)
3. [ความต้องการของระบบ](#-ความต้องการของระบบ)
4. [การติดตั้ง](#-การติดตั้ง)
5. [การเดินสายและการเชื่อมต่อฮาร์ดแวร์](#-การเดินสายและการเชื่อมต่อฮาร์ดแวร์)
6. [การรันโปรแกรม](#-การรันโปรแกรม)
7. [การตั้งค่าผ่านหน้าเว็บ (Settings)](#-การตั้งค่าผ่านหน้าเว็บ-settings)
8. [Modbus TCP Registers](#-modbus-tcp-registers)
9. [การบันทึกข้อมูล CSV และ FTP](#-การบันทึกข้อมูล-csv-และ-ftp)
10. [ตั้งค่า Autostart ด้วย Systemd](#-ตั้งค่า-autostart-ด้วย-systemd)
11. [API Reference](#-api-reference)
12. [การแก้ปัญหา (Troubleshooting)](#-การแก้ปัญหา-troubleshooting)
13. [โครงสร้างไฟล์](#-โครงสร้างไฟล์)

---

## ✨ คุณสมบัติ

| ฟีเจอร์ | รายละเอียด |
|---|---|
| 📶 **Tuya Sensor** | อ่านระดับน้ำ (cm / %) ผ่านเครือข่าย LAN ด้วย `tinytuya` พร้อม Auto Scan หาอุปกรณ์เมื่อออฟไลน์ |
| 🔌 **Modbus TCP Server** | เปิดเป็น Modbus TCP Slave (Register 0–2) ให้ PLC/HMI อ่านค่าได้ |
| 🌡️ **Modbus RTU Client** | อ่านอุณหภูมิ/ความชื้นจากเซนเซอร์ RS485 ผ่าน `minimalmodbus` |
| 🔥 **CPU Temp** | อ่านอุณหภูมิภายในบอร์ดจาก `thermal_zone0` |
| 📄 **CSV Logging** | บันทึกข้อมูลรายวัน สร้างไฟล์ใหม่อัตโนมัติเมื่อขึ้นวันใหม่ เลือกคอลัมน์ (fields) ได้ |
| ☁️ **FTP Upload** | อัปโหลดไฟล์ CSV ขึ้นเซิร์ฟเวอร์ FTP ตามรอบเวลา พร้อมปุ่มทดสอบการเชื่อมต่อ |
| 🌐 **Web Dashboard** | กราฟแนวโน้ม 24 ชม., Gauge, สถานะอุปกรณ์/อินเทอร์เน็ต, นาฬิกา GMT+7, ดาวน์โหลด CSV |
| ⚙️ **Web Settings** | แก้ไขการตั้งค่าทุกส่วนได้ผ่านเบราว์เซอร์ ไม่ต้องแก้ไฟล์ config เอง |
| 🔍 **Auto Device Scan** | สแกนหาอุปกรณ์ Tuya อัตโนมัติทุก 5 นาที เมื่ออุปกรณ์ออฟไลน์ |
| 🗑️ **Auto Cleanup** | ลบไฟล์ CSV เก่าเกินจำนวนวันที่กำหนดอัตโนมัติ |

---

## 🏗️ สถาปัตยกรรมระบบ
┌──────────────┐ WiFi ┌─────────────────┐ Modbus TCP:1502 ┌───────┐
│ Tuya Sensor ├──────────►│ │◄───────────────────►│ PLC / │
│ (Level) │ │ Orange Pi / │ │ HMI │
└──────────────┘ │ Raspberry Pi │ RS485 (USB) └───────┘
│ tank_server.py │◄──────────┐
┌──────────────┐ RS485 │ │ ┌────────┴──────┐
│ Temp/Hum ├───────────►│ │ │ Temp/Hum │
│ Sensor │ └───────┬─────────┘ │ Modbus RTU │
└──────────────┘ │ └───────────────┘
▼
┌──────────────────┐ ┌─────────────┐
│ Web Dashboard │ │ FTP Server │
│ http://IP:8080 │ │ (CSV Files) │
└──────────────────┘ └─────────────┘


---

## 💻 ความต้องการของระบบ

- บอร์ด Orange Pi / Raspberry Pi (หรือ Linux ทั่วไป) พร้อม Python 3.7+
- เซนเซอร์ระดับน้ำ Tuya (WiFi, Local LAN)
- (ทางเลือก) เซนเซอร์อุณหภูมิ/ความชื้นแบบ Modbus RTU + ตัวแปลง **USB-to-RS485**
- Network ที่เชื่อมต่ออุปกรณ์ Tuya และเครื่อง Server อยู่ใน LAN เดียวกัน

---

## 📦 การติดตั้ง

### ขั้นตอนที่ 1 – ติดตั้งไลบรารีที่จำเป็น

```bash
sudo apt update
sudo apt install python3-pip python3-dev -y
sudo pip3 install flask tinytuya minimalmodbus pyserial

sudo python3 -m pip install flask tinytuya minimalmodbus pyserial

python3 -c "import flask; print('Flask OK')"
python3 -c "import tinytuya; print('tinytuya OK')"
python3 -c "import minimalmodbus; print('minimalmodbus OK')"
python3 -c "import serial; print('pyserial OK')"

ถ้าขึ้น OK ทั้งหมด แสดงว่าพร้อมใช้งาน ✅

🔌 การเดินสายและการเชื่อมต่อฮาร์ดแวร์
Modbus RTU (RS485) — เซนเซอร์อุณหภูมิ/ความชื้น
เซนเซอร์ RS485	USB-to-RS485 Converter
A (D+)	A (D+)
B (D−)	B (D−)
GND	GND (แนะนำ)
VCC	แหล่งจ่ายตามสเปคเซนเซอร์

ตรวจสอบพอร์ตอนุกรม
# ดูว่าตัวแปลงถูกจับเป็นพอร์ตอะไร
dmesg | grep tty

# ให้สิทธิ์การเข้าถึง (ชั่วคราว)
sudo chmod 666 /dev/ttyUSB0

# หรือแบบถาวร — เพิ่ม user เข้ากลุ่ม dialout
sudo usermod -a -G dialout $USER

▶️ การรันโปรแกรม
cd /home/prapart/ESP32_WROOM32_OnboardLCD_DHT11_Web
sudo python3 tank_server.py
เปิดเบราว์เซอร์ไปที่:

http://<IP-ของเครื่อง>:8080
/ → Dashboard
/settings → หน้าตั้งค่า
⚙️ การตั้งค่าผ่านหน้าเว็บ (Settings)
เปิดหน้า ⚙ Settings แล้วตั้งค่าได้ทั้งหมด:

1️⃣ Tuya Device
ค่า	คำอธิบาย
Enable Tuya	เปิด/ปิดการอ่านค่าจาก Tuya
Device ID / Local Key	ได้จากแอป Tuya (ดูวิธีผ่านเครื่องมือ tinytuya wizard)
Device IP	IP ของอุปกรณ์ใน LAN
Protocol Version	ปกติ 3.4
Poll Interval	รอบการอ่านค่า (วินาที)
DP: Level (cm) / DP: Status	Data Point ID ของอุปกรณ์
Tank Height (cm)	ความสูงถัง ใช้คำนวณ %
Target MAC	ใช้สำหรับ Auto Scan
2️⃣ Modbus TCP
ค่า	ค่าเริ่มต้น
Listen Port	1502
Unit ID	1
Timeout	5 วินาที
3️⃣ 🌡️ Modbus RTU (Temp/Hum)
ค่า	ค่าเริ่มต้น
Enable Modbus RTU	ปิด (เปิดเมื่อมีเซนเซอร์)
Serial Port	/dev/ttyUSB0
Baudrate / Parity / Stop Bits	9600 / N / 1
Slave ID	1
Temp / Humidity Register	0 / 1
Data Type	float, int16, หรือ uint16
4️⃣ CSV Recording
ค่า	ค่าเริ่มต้น
Filename Pattern	tank_{date}.csv ({date} = YYYYMMDD)
Record Interval	60 วินาที
Max Days Keep	7 วัน (ลบไฟล์เก่าอัตโนมัติ)
Fields	เลือกคอลัมน์ที่ต้องการบันทึกได้
Fields ที่รองรับ: timestamp, level_cm, level_pct, alarm, temp, humidity, internal_temp

5️⃣ FTP Client
ตั้งค่า Host, Port, Username, Password, Remote Directory, รอบอัปโหลด — พร้อมปุ่ม 🧪 Test FTP Connection เพื่อทดสอบทันที

ปุ่มอื่น ๆ
💾 Save & Apply — บันทึกและรีสตาร์ท workers ที่เกี่ยวข้องอัตโนมัติ
🔍 Scan & Select Device — สแกนหาอุปกรณ์ Tuya ในเครือข่ายแล้วเลือกใช้งาน
📡 Test Connection — ทดสอบการเชื่อมต่ออุปกรณ์ปัจจุบัน
🔌 Modbus TCP Registers
ผู้อื่น (PLC / SCADA / HMI) สามารถอ่านค่าผ่าน Modbus TCP (Function Code 4 — Input Registers):

Register	ค่า	หมายเหตุ
IR0	ระดับน้ำ (%) × 10	เช่น 655 = 65.5%
IR1	ระดับน้ำ (cm)	ค่าจริง
IR2	Alarm	0 = Normal, 1 = Alarm
ตัวอย่างการอ่าน (ทดสอบด้วย mbpoll):

mbpoll -m tcp -a 1 -t 4 -p 1502 <IP-ของเครื่อง>
📄 การบันทึกข้อมูล CSV
ไฟล์ถูกสร้างใหม่อัตโนมัติทุกวัน ตาม pattern เช่น data/tank_20240115.csv
หัวคอลัมน์ (header) เขียนเฉพาะเมื่อสร้างไฟล์ใหม่
ไฟล์เก่าเกิน max_days_keep วันจะถูกลบอัตโนมัติ
ตัวอย่างข้อมูล:
timestamp,level_cm,level_pct,alarm,temp,humidity,internal_temp
2024-01-15 10:30:00,145.2,48.4,0,28.5,65.2,45.1
ดาวน์โหลดไฟล์ล่าสุดได้จาก Dashboard ปุ่ม 📥 Download CSV หรือที่ /api/download_csv

🚀 ตั้งค่า Autostart ด้วย Systemd
ขั้นตอนที่ 1 – สร้างไฟล์ Service
sudo nano /etc/systemd/system/tank_server.service

วางเนื้อหา (ปรับพาธให้ตรงกับเครื่องของคุณ):

[Unit]
Description=Tank Monitor Server Pro (v4.2)
After=network.target

[Service]
User=root
Group=root
WorkingDirectory=/home/prapart/ESP32_WROOM32_OnboardLCD_DHT11_Web
ExecStart=/usr/bin/python3 /home/prapart/ESP32_WROOM32_OnboardLCD_DHT11_Web/tank_server.py
Restart=always
RestartSec=10
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
💡 ใช้ User=root เพราะโปรแกรมอาจต้องเข้าถึง GPIO / พอร์ตอนุกรม

ขั้นตอนที่ 2 – เปิดใช้งาน
sudo systemctl daemon-reload
sudo systemctl enable tank_server.service   # เปิด Autostart
sudo systemctl start tank_server.service    # เริ่มทันที
sudo systemctl status tank_server.service   # ตรวจสอบสถานะ
ขั้นตอนที่ 3 – ทดสอบหลังรีบูต
sudo reboot
# หลังบูตเสร็จ
sudo systemctl status tank_server.service
📋 คำสั่งจัดการ Service
การกระทำ	คำสั่ง
หยุด Service	sudo systemctl stop tank_server.service
เริ่มใหม่	sudo systemctl restart tank_server.service
ปิด Autostart	sudo systemctl disable tank_server.service
ดูสถานะ	sudo systemctl status tank_server.service
ดู Log Real-time	sudo journalctl -u tank_server.service -f
ดู Log 50 บรรทัดล่าสุด	sudo journalctl -u tank_server.service -n 50
🌐 API Reference
Method	Endpoint	คำอธิบาย
GET	/	Dashboard
GET	/settings	หน้าตั้งค่า
GET	/api/live	ค่าปัจจุบันทั้งหมด (level, temp, humidity, cpu temp)
GET	/api/internet	สถานะอินเทอร์เน็ต (ping 8.8.8.8)
GET	/api/history?hours=24	ประวัติย้อนหลัง (สูงสุด 24 ชม.)
GET	/api/download_csv	ดาวน์โหลดไฟล์ CSV วันนี้
GET	/api/settings	อ่านค่า config ทั้งหมด
POST	/api/settings	บันทึก config และรีสตาร์ท workers
POST	/api/scan	สแกนหาอุปกรณ์ Tuya
POST	/api/select_device	เลือกอุปกรณ์ Tuya (device_id + ip)
POST	/api/test_ftp	ทดสอบการเชื่อมต่อ FTP
🔧 การแก้ปัญหา (Troubleshooting)
❌ ImportError: No module named 'minimalmodbus' / 'flask' / 'tinytuya'
❌ Permission denied: /dev/ttyUSB0
❌ Cannot write config.json
❌ Tuya device offline
❌ Modbus RTU read error
❌ Service ไม่ทำงานหลังบูต
❌ ไฟล์ CSV ไม่ถูกสร้างใหม่ตอนขึ้นวันใหม่
ตรวจสอบว่า filename_pattern มี {date} เช่น tank_{date}.csv
ตรวจสอบว่าเปิด Enable CSV Recording ไว้

📁 โครงสร้างไฟล์
ESP32_WROOM32_OnboardLCD_DHT11_Web/
├── tank_server.py        # โปรแกรมหลักทั้งหมด (Web + Workers)
├── config.json           # ไฟล์ config (สร้าง/อัปเดตอัตโนมัติ)
├── data/                 # โฟลเดอร์เก็บไฟล์ CSV
│   ├── tank_20240114.csv
│   └── tank_20240115.csv
├── README.md
└── tank_server.service   # (คัดลอกไป /etc/systemd/system/)

📌 หมายเหตุ
การใช้ RS485 ต้องมีตัวแปลง USB-to-RS485 และตั้งค่าพอร์ตให้ถูกต้อง
ถ้าไม่มีเซนเซอร์ Modbus RTU สามารถปิดได้ใน Settings — ค่า temp/humidity จะแสดง --
⚠️ ความปลอดภัย: อย่าเปิดเผย local_key และรหัสผ่าน FTP ในไฟล์ config.json สู่สาธารณะ
Dashboard ปรับขนาดรองรับมือถือ (Responsive) และแสดงเวลาโซน GMT+7 (Asia/Bangkok)
📄 License
โปรเจกต์นี้เผยแพร่เพื่อการศึกษาและใช้งานส่วนบุคคล

👤 ผู้พัฒนา
สร้างโดยใช้ Python + Flask + TinyTuya + MinimalModbus
สำหรับระบบติดตามระดับน้ำแบบ Real-time บน Orange Pi