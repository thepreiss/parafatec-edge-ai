import cv2
from ultralytics import YOLO
import easyocr
import threading
import re
import numpy as np


class ALPREngine:
    def __init__(self):
        self.detector = None
        self.reader = None
        self.is_ready = False
        self.gpu_available = False

        # Regex for Brazilian Mercosul and Old plates (e.g., ABC1234, ABC1D23)
        self.plate_pattern = re.compile(r'[A-Z]{3}[0-9][A-Z0-9][0-9]{2}')

        # Configuração para visão noturna/baixa luz
        self.clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8))

        # Inicia carregamento dos modelos em segundo plano para não travar a UI
        threading.Thread(target=self._load_models, daemon=True).start()

    def _load_models(self):
        try:
            import torch
            self.gpu_available = torch.cuda.is_available()
            print(f"Detectando HW: GPU NVIDIA (CUDA): {'SIM' if self.gpu_available else 'NÃO (Usando CPU)'}")
            print("Carregando modelos de IA (YOLO)...")
            self.detector = YOLO('yolov8n.pt')
            print("Carregando modelos de IA (EasyOCR)...")
            self.reader = easyocr.Reader(['en'], gpu=self.gpu_available)
            self.is_ready = True
            print(f"✅ Motor ALPR inicializado! [Aceleração: {'GPU' if self.gpu_available else 'CPU'}]")
        except Exception as e:
            print(f"❌ Erro ao carregar modelos de IA: {e}")

    def is_valid_plate(self, text):
        """
        Corrige erros comuns de OCR baseados na posição dos caracteres.
        Suporta padrão Mercosul (ABC1D23) e Antigo (ABC1234).
        """
        clean_text = re.sub(r'[^A-Z0-9]', '', text.upper())
        if len(clean_text) != 7:
            return None

        to_digit = {'O': '0', 'D': '0', 'Q': '0', 'I': '1', 'L': '1',
                    'T': '7', 'Z': '2', 'S': '5', 'G': '6', 'B': '8'}
        to_letter = {'0': 'O', '1': 'I', '2': 'Z', '5': 'S', '8': 'B', '4': 'A'}

        chars = list(clean_text)

        # Posições 0,1,2: Sempre Letras
        for i in range(3):
            if chars[i] in to_letter:
                chars[i] = to_letter[chars[i]]

        # Posição 3: Sempre Número
        if chars[3] in to_digit:
            chars[3] = to_digit[chars[3]]

        # Posições 5 e 6: Sempre Números
        for i in range(5, 7):
            if chars[i] in to_digit:
                chars[i] = to_digit[chars[i]]

        candidate = "".join(chars)

        old_pattern = re.compile(r'[A-Z]{3}[0-9]{4}')          # ABC1234
        mercosul_pattern = re.compile(r'[A-Z]{3}[0-9][A-Z][0-9]{2}')  # ABC1D23

        if old_pattern.fullmatch(candidate):
            return candidate
        if mercosul_pattern.fullmatch(candidate):
            return candidate

        # Tentativa de correção na posição 4
        if chars[4] in to_letter:
            temp = chars.copy()
            temp[4] = to_letter[chars[4]]
            if mercosul_pattern.fullmatch("".join(temp)):
                return "".join(temp)
        elif chars[4] in to_digit:
            temp = chars.copy()
            temp[4] = to_digit[chars[4]]
            if old_pattern.fullmatch("".join(temp)):
                return "".join(temp)

        return None

    def enhance_for_ocr(self, img):
        """Aplica filtros para destacar a placa em condições de baixa luz."""
        if len(img.shape) == 3:
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        else:
            gray = img

        gray = self.clahe.apply(gray)
        kernel = np.array([[-1, -1, -1], [-1, 9, -1], [-1, -1, -1]])
        gray = cv2.filter2D(gray, -1, kernel)
        gray = cv2.GaussianBlur(gray, (3, 3), 0)
        return gray

    def process_frame(self, frame) -> list:
        """
        Takes a BGR OpenCV image.
        Returns list of (plate_string, vehicle_type) tuples.
          vehicle_type: 1 = Moto, 2 = Carro/Outro

        YOLO class mapping:
          class 2 = car     → veiculoTipo 2
          class 3 = motorcycle → veiculoTipo 1
          class 5 = bus     → veiculoTipo 2
          class 7 = truck   → veiculoTipo 2
        """
        if not self.is_ready:
            return []

        try:
            # plate → first detected vehicle_type for that plate
            found: dict = {}
            device = 0 if self.gpu_available else 'cpu'
            results = self.detector.predict(
                frame, classes=[2, 3, 5, 7], verbose=False, device=device
            )

            vehicle_detected = False
            for r in results:
                boxes = r.boxes
                if len(boxes) > 0:
                    vehicle_detected = True
                    for box in boxes:
                        # Determine vehicle type from YOLO class
                        cls = int(box.cls[0])
                        vehicle_type = 1 if cls == 3 else 2  # class 3 = motorcycle

                        x1, y1, x2, y2 = [int(i) for i in box.xyxy[0]]
                        h, w = frame.shape[:2]
                        x1p = max(0, x1 - 20)
                        y1p = max(0, y1 - 20)
                        x2p = min(w, x2 + 20)
                        y2p = min(h, y2 + 20)

                        car_crop = frame[y1p:y2p, x1p:x2p]
                        if car_crop.size == 0 or car_crop.shape[0] < 50:
                            continue

                        processed_crop = self.enhance_for_ocr(car_crop)
                        scale = 100.0 / processed_crop.shape[0]
                        processed_crop = cv2.resize(
                            processed_crop, (0, 0), fx=scale, fy=scale
                        )

                        ocr_results = self.reader.readtext(
                            processed_crop,
                            allowlist='ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789',
                            paragraph=False,
                            decoder='greedy'
                        )
                        for (_, text, prob) in ocr_results:
                            if prob > 0.20:
                                plate = self.is_valid_plate(text)
                                if plate and plate not in found:
                                    found[plate] = vehicle_type

            # Fallback: scan wider ROI when no vehicle detected or no plates found
            if not vehicle_detected or not found:
                h, w = frame.shape[:2]
                y_start, y_end = int(h * 0.25), int(h * 0.75)
                x_start, x_end = int(w * 0.10), int(w * 0.90)
                crop = frame[y_start:y_end, x_start:x_end]

                processed_bg = self.enhance_for_ocr(crop)
                scale = 250.0 / processed_bg.shape[0]
                processed_bg = cv2.resize(
                    processed_bg, (0, 0), fx=scale, fy=scale
                )

                ocr_results = self.reader.readtext(
                    processed_bg,
                    allowlist='ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789',
                    paragraph=False,
                    decoder='greedy'
                )
                for (_, text, prob) in ocr_results:
                    if prob > 0.20:
                        plate = self.is_valid_plate(text)
                        # Fallback scan: vehicle type unknown, default to car
                        if plate and plate not in found:
                            found[plate] = 2

            return list(found.items())  # [(plate_str, vehicle_type_int), ...]

        except Exception as e:
            print(f"Error in ALPR processing: {e}")
            return []
