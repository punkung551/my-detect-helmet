# Smart Traffic AI — Helmet Detection Web Viewer

หน้าเว็บ HTML Dashboard สำหรับเปิดดูและใช้งานโมเดลตรวจจับผู้ไม่สวมหมวกนิรภัย (`YOLOv8`)

## โครงสร้างโปรเจกต์
- `web/index.html`, `web/styles.css`, `web/app.js` — หน้าเว็บ Dashboard (กล้องสด / RTSP, อัปโหลดภาพ, วิเคราะห์วิดีโอ, สลับไฟล์โมเดล, เสียงแจ้งเตือน, บันทึกภาพผลลัพธ์, Export CSV)
- `server.py` — Backend Flask + YOLOv8 (`http://127.0.0.1:5050`) พร้อมบันทึกประวัติและภาพหลักฐานลงดิสก์ถาวร
- `models/` — วางไฟล์โมเดล `.pt` (เช่น `best.pt`, `best_thai.pt`) สามารถสลับใช้งานได้จากหน้าเว็บโดยตรง และมี `yolov8n.pt` สำหรับโหมด Dual Model
- `logs/` — เก็บประวัติ `violations.csv` และภาพหลักฐานใน `logs/snapshots/`
- `.vscode/` — ตั้งค่าสำหรับรันใน Visual Studio Code ได้ทันที

## วิธีเปิดใช้งานใน VS Code
1. เปิดโฟลเดอร์ `smart-traffic-helmet-web` ใน VS Code
2. เปิดไฟล์ `server.py` แล้วกด **Run Python File** (มุมขวาบน) หรือกด `F5`
3. หน้าเว็บ `http://127.0.0.1:5050` จะเปิดขึ้นมาอัตโนมัติ (หรือดับเบิลคลิก `run.bat`)
