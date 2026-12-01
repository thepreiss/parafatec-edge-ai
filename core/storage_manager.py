import os
import cv2
from datetime import datetime

class StorageManager:
    def __init__(self, base_path=r"C:\ParaFatec_Photos"):
        self.base_path = base_path
        self._ensure_base_path()

    def _ensure_base_path(self):
        if not os.path.exists(self.base_path):
            try:
                os.makedirs(self.base_path)
            except Exception as e:
                print(f"Error creating base directory {self.base_path}: {e}")

    def _get_period(self, hour):
        # Diurno: 06:00 to 17:59
        # Noturno: 18:00 to 05:59
        if 6 <= hour < 18:
            return "diurno"
        else:
            return "noturno"

    def save_plate_image(self, action_type, plate_text, frame):
        """
        action_type: 'check-in' or 'check-out'
        plate_text: e.g., 'ABC1234'
        frame: cv2 image object (numpy array)
        """
        now = datetime.now()
        year = now.strftime("%Y")
        month = now.strftime("%m")
        day = now.strftime("%d")
        period = self._get_period(now.hour)
        
        # Format timestamp safely for filename: YYYYMMDD_HHMMSS
        timestamp_str = now.strftime("%Y%m%d_%H%M%S")

        # Build directory path: C:\ParaFatec_Photos\check-in\2024\05\20\diurno
        dir_path = os.path.join(self.base_path, action_type, year, month, day, period)
        
        if not os.path.exists(dir_path):
            os.makedirs(dir_path)

        filename = f"{plate_text}_{timestamp_str}.jpg"
        filepath = os.path.join(dir_path, filename)

        try:
            # Save using OpenCV
            cv2.imwrite(filepath, frame)
            return filepath
        except Exception as e:
            print(f"Failed to save image {filepath}: {e}")
            return None
