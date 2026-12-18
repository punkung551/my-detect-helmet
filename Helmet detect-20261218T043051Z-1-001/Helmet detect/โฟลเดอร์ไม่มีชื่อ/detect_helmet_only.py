import cv2
from ultralytics import YOLO

# 1. โหลดโมเดลตรวจจับหมวกกันน็อก (ตรวจสอบว่าไฟล์ best.pt อยู่ในโฟลเดอร์ models หรือหน้าแรก)
model = YOLO('models/best.pt')

# 2. เปิดกล้องเว็บแคม (เปลี่ยนเลข 0 เป็นชื่อไฟล์วิดีโอได้ เช่น 'video.mp4')
cap = cv2.VideoCapture(0)

# 3. ตั้งค่าหน้าต่างแสดงผลให้ปรับขนาดได้ (กว้าง 800 x สูง 600 พิกเซล)
window_name = "Helmet Detection"
cv2.namedWindow(window_name, cv2.WINDOW_NORMAL)
cv2.resizeWindow(window_name, 800, 600)

while cap.isOpened():
    success, frame = cap.read()
    if not success:
        break

    # 4. ส่งภาพให้โมเดลประมวลผล (ค่าความมั่นใจขั้นต่ำ 0.5)
    results = model(frame, conf=0.5)

    for r in results:
        for box in r.boxes:
            # ดึงพิกัดกรอบสี่เหลี่ยม
            x1, y1, x2, y2 = map(int, box.xyxy[0])
            
            # ดึงชื่อคลาสและความมั่นใจ
            cls_id = int(box.cls[0])
            label_name = model.names[cls_id]
            conf = float(box.conf[0])

            # กำหนดสีกรอบ: สีแดง = ไม่ใส่หมวก, สีเขียว = ใส่หมวก
            if "Without" in label_name:
                color = (0, 0, 255)  # สีแดง (BGR)
            else:
                color = (0, 255, 0)  # สีเขียว (BGR)

            # วาดกรอบสี่เหลี่ยมและข้อความลงบนภาพ
            cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)
            text = f"{label_name} ({conf:.2f})"
            cv2.putText(frame, text, (x1, y1 - 10), 
                        cv2.FONT_HERSHEY_SIMPLEX, 0.7, color, 2)

    # 5. แสดงผลภาพ
    cv2.imshow(window_name, frame)

    # กดปุ่ม 'q' เพื่อปิดโปรแกรม
    if cv2.waitKey(1) & 0xFF == ord('q'):
        break

cap.release()
cv2.destroyAllWindows()