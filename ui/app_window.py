import customtkinter as ctk
from PIL import Image, ImageTk
import cv2
import threading
import time
import sys
import subprocess
from datetime import datetime
from core.camera_manager import CameraManager
from core.alpr_engine import ALPREngine
from core.storage_manager import StorageManager
import tkinter as tk


class VoiceEngine:
    """
    Text-to-speech usando Windows SAPI (nativo — sem dependências extras).
    Roda em thread daemon para não bloquear a UI.
    Enfileira mensagens; se uma fala está em andamento, descarta mensagens
    intermediárias e mantém apenas a última (evita fila interminável).
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._pending: str | None = None
        self._speaking = False
        self._enabled = True
        # Verificar se SAPI está disponível
        try:
            subprocess.run(
                ["powershell", "-Command", "Add-Type -AssemblyName System.Speech; exit 0"],
                capture_output=True, timeout=3
            )
        except Exception:
            self._enabled = False
            print("[Voice] Windows SAPI não disponível — TTS desativado.")

    def speak(self, text: str, priority: bool = False):
        """Anuncia o texto. Se priority=True, interrompe qualquer fala em andamento."""
        if not self._enabled:
            return
        with self._lock:
            self._pending = text
            if self._speaking and not priority:
                return  # Aguarda a fala atual terminar, usa a última mensagem
        threading.Thread(target=self._speak_thread, daemon=True).start()

    def _speak_thread(self):
        with self._lock:
            if self._speaking:
                return  # Outra thread já está falando
            self._speaking = True
            text = self._pending
            self._pending = None

        try:
            # Usar PowerShell + System.Speech.Synthesis para TTS nativo
            safe = text.replace('"', "'").replace('`', "'")
            ps_cmd = (
                "Add-Type -AssemblyName System.Speech; "
                "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                "$s.Rate = 1; "
                f'$s.Speak("{safe}")'
            )
            subprocess.run(
                ["powershell", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
                capture_output=True, timeout=20
            )
        except Exception as e:
            print(f"[Voice] Erro no TTS: {e}")
        finally:
            with self._lock:
                self._speaking = False
                leftover = self._pending

            # Se ficou mensagem pendente enquanto falava, falar agora
            if leftover:
                self._speak_thread()


class AppWindow(ctk.CTk):
    # ------------------------------------------------------------------
    # Parâmetros de detecção (estilo sistemas profissionais de cancela)
    # ------------------------------------------------------------------

    # Número de leituras estáveis da mesma placa necessárias para disparar
    _STABILITY_FRAMES: int = 3

    # Janela de tempo (segundos) para acumular leituras estáveis
    # Generoso para cobrir CPUs lentas com ALPR demorando ~2s/frame
    _STABILITY_WINDOW_S: float = 15.0

    # Cooldown por câmera (segundos) após disparo: evita re-entrada/re-saída
    # 5 minutos: carros normalmente ficam mais de 5 min no pátio
    _COOLDOWN_S: int = 300

    def __init__(self, auth_service, db_service, config, auditoria_col):
        super().__init__()
        self.auth_service = auth_service
        self.db_service = db_service
        self.config = config
        self.auditoria_col = auditoria_col

        # --- Estado da sessão ---
        self.is_closing = False
        self.is_running = True
        self.is_connected = False
        self.is_connecting = False

        # --- Coleções Firestore ---
        self.mensalistas_col = auth_service.get_collection_name("mensalistas")
        self.registros_col = auth_service.get_collection_name("patio_diarias")

        # --- Módulos de core ---
        self.camera_manager = CameraManager(config)
        self.alpr_engine = ALPREngine()
        self.storage_manager = StorageManager(r"C:\ParaFatec_Photos")

        # --- Motor de voz (TTS via Windows SAPI) ---
        self._voice = VoiceEngine()

        # --- Controle de threads ALPR ---
        # Lock protege os contadores de threads concorrentes
        self._threads_lock = threading.Lock()
        self.active_threads_in: int = 0
        self.active_threads_out: int = 0

        # --- Buffer de estabilidade por câmera ---
        # { cam_side: { plate: [(timestamp, vehicle_type), ...] } }
        self._detection_buffer: dict = {"in": {}, "out": {}}
        self._detection_lock = threading.Lock()

        # --- Cooldown por câmera (timestamp de expiração) ---
        # { cam_side: { plate: expire_unix_timestamp } }
        self._cooldown: dict = {"in": {}, "out": {}}

        # --- Controle do diálogo de capacetes ---
        # Evita abrir dois diálogos simultâneos
        self._helmet_dialog_active: bool = False

        # --- Painel de alerta (diarista/desconhecido) ---
        self._alert_blink_job: str | None = None  # ID do after() de piscar

        self.protocol("WM_DELETE_WINDOW", self.on_closing)
        self.title("ParaFatec Automation - Painel de Controle")
        self.geometry("1200x800")

        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(1, weight=1)

        # --- Sidebar ---
        self.sidebar_frame = ctk.CTkFrame(self, width=200, corner_radius=0)
        self.sidebar_frame.grid(row=0, column=0, rowspan=4, sticky="nsew")
        self.sidebar_frame.grid_rowconfigure(5, weight=1)

        self.logo_label = ctk.CTkLabel(
            self.sidebar_frame, text="ParaFatec",
            font=ctk.CTkFont(size=20, weight="bold")
        )
        self.logo_label.grid(row=0, column=0, padx=20, pady=(20, 10))

        self.dashboard_btn = ctk.CTkButton(
            self.sidebar_frame, text="Monitoramento",
            command=lambda: self.select_frame("dashboard")
        )
        self.dashboard_btn.grid(row=1, column=0, padx=20, pady=10)

        self.settings_btn = ctk.CTkButton(
            self.sidebar_frame, text="Configurações",
            command=lambda: self.select_frame("settings")
        )
        self.settings_btn.grid(row=2, column=0, padx=20, pady=10)

        self.connect_btn = ctk.CTkButton(
            self.sidebar_frame, text="Conectar Câmeras",
            command=self.connect_camera_action,
            fg_color="green", hover_color="darkgreen"
        )
        self.connect_btn.grid(row=3, column=0, padx=20, pady=10)

        self.status_led = ctk.CTkLabel(
            self.sidebar_frame, text="● Offline", text_color="gray"
        )
        self.status_led.grid(row=4, column=0, padx=20, pady=5)

        # --- Frames principais ---
        self.dashboard_frame = ctk.CTkFrame(self, corner_radius=0, fg_color="transparent")
        self.settings_frame = ctk.CTkFrame(self, corner_radius=0, fg_color="transparent")

        self._setup_dashboard()
        self._setup_settings()
        self.select_frame("dashboard")

    # ------------------------------------------------------------------
    # Navegação
    # ------------------------------------------------------------------

    def select_frame(self, name):
        self.dashboard_btn.configure(
            fg_color=("gray75", "gray25") if name == "dashboard" else "transparent"
        )
        self.settings_btn.configure(
            fg_color=("gray75", "gray25") if name == "settings" else "transparent"
        )
        if name == "dashboard":
            self.dashboard_frame.grid(row=0, column=1, sticky="nsew")
        else:
            self.dashboard_frame.grid_forget()
        if name == "settings":
            self.settings_frame.grid(row=0, column=1, sticky="nsew")
        else:
            self.settings_frame.grid_forget()

    # ------------------------------------------------------------------
    # Setup de telas
    # ------------------------------------------------------------------

    def _setup_dashboard(self):
        self.dashboard_frame.grid_rowconfigure(0, weight=2)
        self.dashboard_frame.grid_rowconfigure(1, weight=0)  # alert panel — altura fixa
        self.dashboard_frame.grid_rowconfigure(2, weight=1)
        self.dashboard_frame.grid_columnconfigure(0, weight=1)
        self.dashboard_frame.grid_columnconfigure(1, weight=1)

        # ── Feed da câmera de ENTRADA ────────────────────────────────────
        ip1 = self.config["camera_1"].get("ip")
        text1 = "Sem Sinal - Entrada" if ip1 else "Desativado - Entrada"
        self.feed_in_card = ctk.CTkFrame(self.dashboard_frame, corner_radius=10)
        self.feed_in_card.grid(row=0, column=0, padx=10, pady=10, sticky="nsew")
        self.feed_in_label = tk.Label(
            self.feed_in_card, text=text1, fg="white", bg="#2b2b2b", font=("Arial", 14)
        )
        self.feed_in_label.pack(expand=True, fill="both", padx=2, pady=2)
        self.feed_in_status = ctk.CTkLabel(
            self.feed_in_card, text="", font=("Arial", 28, "bold"), text_color="white"
        )
        self.feed_in_status.pack(side="bottom", fill="x", pady=5)

        # ── Feed da câmera de SAÍDA ──────────────────────────────────────
        ip2 = self.config["camera_2"].get("ip")
        text2 = "Sem Sinal - Saída" if ip2 else "Desativado - Saída"
        self.feed_out_card = ctk.CTkFrame(self.dashboard_frame, corner_radius=10)
        self.feed_out_card.grid(row=0, column=1, padx=10, pady=10, sticky="nsew")
        self.feed_out_label = tk.Label(
            self.feed_out_card, text=text2, fg="white", bg="#2b2b2b", font=("Arial", 14)
        )
        self.feed_out_label.pack(expand=True, fill="both", padx=2, pady=2)
        self.feed_out_status = ctk.CTkLabel(
            self.feed_out_card, text="", font=("Arial", 28, "bold"), text_color="white"
        )
        self.feed_out_status.pack(side="bottom", fill="x", pady=5)

        # ── Painel de Alerta (aparece quando placa não é mensalista) ─────
        self.alert_panel = ctk.CTkFrame(
            self.dashboard_frame,
            corner_radius=8,
            fg_color="#7B0000",  # vermelho escuro inicial (oculto)
            height=0,
        )
        # Não usa grid ainda — _show_alert_panel() faz isso
        self.alert_panel.grid_columnconfigure(0, weight=1)

        self.alert_icon = ctk.CTkLabel(
            self.alert_panel,
            text="🚨",
            font=ctk.CTkFont(size=32),
        )
        self.alert_icon.grid(row=0, column=0, padx=(20, 8), pady=8, sticky="w")

        self.alert_title = ctk.CTkLabel(
            self.alert_panel,
            text="AÇÃO MANUAL NECESSÁRIA",
            font=ctk.CTkFont(size=20, weight="bold"),
            text_color="white",
        )
        self.alert_title.grid(row=0, column=1, padx=4, pady=8, sticky="w")

        self.alert_plate = ctk.CTkLabel(
            self.alert_panel,
            text="",
            font=ctk.CTkFont(size=28, weight="bold"),
            text_color="#FFD700",
        )
        self.alert_plate.grid(row=0, column=2, padx=16, pady=8, sticky="w")

        self.alert_detail = ctk.CTkLabel(
            self.alert_panel,
            text="",
            font=ctk.CTkFont(size=14),
            text_color="#FFCCCC",
        )
        self.alert_detail.grid(row=0, column=3, padx=8, pady=8, sticky="w")

        self.alert_dismiss = ctk.CTkButton(
            self.alert_panel,
            text="✖  Dispensar",
            width=120,
            fg_color="#550000",
            hover_color="#330000",
            command=self._hide_alert_panel,
        )
        self.alert_dismiss.grid(row=0, column=4, padx=(8, 16), pady=8, sticky="e")
        self.alert_panel.grid_columnconfigure(3, weight=1)
        # Oculto inicialmente
        self._alert_visible = False

        # ── Log de eventos ───────────────────────────────────────────────
        self.log_textbox = ctk.CTkTextbox(self.dashboard_frame, height=200)
        self.log_textbox.grid(row=2, column=0, columnspan=2, padx=10, pady=10, sticky="nsew")

    def _setup_settings(self):
        self.settings_frame.grid_columnconfigure(0, weight=1)
        self.settings_frame.grid_columnconfigure(1, weight=1)

        title = ctk.CTkLabel(
            self.settings_frame, text="Configurações das Câmeras",
            font=ctk.CTkFont(size=24, weight="bold")
        )
        title.grid(row=0, column=0, padx=20, pady=20, sticky="w")

        group1 = ctk.CTkFrame(self.settings_frame)
        group1.grid(row=1, column=0, padx=20, pady=10, sticky="ew")
        ctk.CTkLabel(
            group1, text="Câmera de Entrada (ONVIF/RTSP)",
            font=ctk.CTkFont(weight="bold")
        ).grid(row=0, column=0, columnspan=2, padx=10, pady=5, sticky="w")

        self.cam1_ip = self._add_setting(group1, "IP:", self.config["camera_1"].get("ip"), 1)
        self.cam1_port = self._add_setting(group1, "Porta:", str(self.config["camera_1"].get("port", 80)), 2)
        self.cam1_user = self._add_setting(group1, "Usuário:", self.config["camera_1"].get("username"), 3)
        self.cam1_pwd = self._add_setting(group1, "Senha:", self.config["camera_1"].get("password"), 4, show="*")

        self.cam1_path = ctk.CTkEntry(group1, width=200)
        self.cam1_path.insert(0, self.config["camera_1"].get("rtsp_path", "/onvif1"))
        ctk.CTkLabel(group1, text="Caminho RTSP:").grid(row=5, column=0, padx=10, pady=5, sticky="e")
        self.cam1_path.grid(row=5, column=1, padx=(10, 110), pady=10, sticky="w")

        self.detect1_btn = ctk.CTkButton(
            group1, text="Auto-Detect", width=90,
            command=lambda: self.run_auto_detect("camera_1", self.cam1_path, self.detect1_btn, self.status1_label)
        )
        self.detect1_btn.grid(row=5, column=1, padx=(220, 10), pady=10, sticky="w")
        self.status1_label = ctk.CTkLabel(group1, text="", font=ctk.CTkFont(size=10, slant="italic"))
        self.status1_label.grid(row=6, column=1, padx=10, pady=(0, 5), sticky="w")

        group2 = ctk.CTkFrame(self.settings_frame)
        group2.grid(row=2, column=0, padx=20, pady=10, sticky="ew")
        ctk.CTkLabel(
            group2, text="Câmera de Saída (ONVIF/RTSP)",
            font=ctk.CTkFont(weight="bold")
        ).grid(row=0, column=0, columnspan=2, padx=10, pady=5, sticky="w")

        self.cam2_ip = self._add_setting(group2, "IP:", self.config["camera_2"].get("ip"), 1)
        self.cam2_port = self._add_setting(group2, "Porta:", str(self.config["camera_2"].get("port", 80)), 2)
        self.cam2_user = self._add_setting(group2, "Usuário:", self.config["camera_2"].get("username"), 3)
        self.cam2_pwd = self._add_setting(group2, "Senha:", self.config["camera_2"].get("password"), 4, show="*")

        self.cam2_path = ctk.CTkEntry(group2, width=200)
        self.cam2_path.insert(0, self.config["camera_2"].get("rtsp_path", "/onvif1"))
        ctk.CTkLabel(group2, text="Caminho RTSP:").grid(row=5, column=0, padx=10, pady=5, sticky="e")
        self.cam2_path.grid(row=5, column=1, padx=(10, 110), pady=10, sticky="w")

        self.detect2_btn = ctk.CTkButton(
            group2, text="Auto-Detect", width=90,
            command=lambda: self.run_auto_detect("camera_2", self.cam2_path, self.detect2_btn, self.status2_label)
        )
        self.detect2_btn.grid(row=5, column=1, padx=(220, 10), pady=10, sticky="w")
        self.status2_label = ctk.CTkLabel(group2, text="", font=ctk.CTkFont(size=10, slant="italic"))
        self.status2_label.grid(row=6, column=1, padx=10, pady=(0, 5), sticky="w")

        save_btn = ctk.CTkButton(
            self.settings_frame, text="Salvar Configurações",
            command=self.save_settings, width=200
        )
        save_btn.grid(row=3, column=0, padx=20, pady=30, sticky="w")

        self.diag_label = ctk.CTkLabel(
            self.settings_frame, text="Console de Diagnóstico (Auto-Detect)",
            font=ctk.CTkFont(weight="bold")
        )
        self.diag_label.grid(row=0, column=1, padx=20, pady=(20, 0), sticky="w")
        self.diag_log = ctk.CTkTextbox(self.settings_frame, height=450)
        self.diag_log.grid(row=1, column=1, rowspan=3, padx=20, pady=10, sticky="nsew")
        self.diag_log.insert("0.0", "Aguardando Auto-Detect...\n")

    def _add_setting(self, master, label, value, row, show=None):
        ctk.CTkLabel(master, text=label).grid(row=row, column=0, padx=10, pady=5, sticky="e")
        entry = ctk.CTkEntry(master, width=300, show=show)
        entry.insert(0, value if value else "")
        entry.grid(row=row, column=1, padx=10, pady=5, sticky="w")
        return entry

    def save_settings(self):
        import json
        self.config["camera_1"]["ip"] = self.cam1_ip.get()
        p1 = self.cam1_port.get()
        self.config["camera_1"]["port"] = int(p1) if p1.isdigit() else 80
        self.config["camera_1"]["username"] = self.cam1_user.get()
        self.config["camera_1"]["password"] = self.cam1_pwd.get()
        self.config["camera_1"]["rtsp_path"] = self.cam1_path.get()

        self.config["camera_2"]["ip"] = self.cam2_ip.get()
        p2 = self.cam2_port.get()
        self.config["camera_2"]["port"] = int(p2) if p2.isdigit() else 80
        self.config["camera_2"]["username"] = self.cam2_user.get()
        self.config["camera_2"]["password"] = self.cam2_pwd.get()
        self.config["camera_2"]["rtsp_path"] = self.cam2_path.get()

        try:
            with open("config.json", "w") as f:
                json.dump(self.config, f, indent=4)
            self.log("Configurações salvas no arquivo config.json")
            self.select_frame("dashboard")
        except Exception as e:
            self.log(f"Erro ao salvar configurações: {e}")

    def run_auto_detect(self, cam_key, entry_widget, btn_widget, status_widget):
        def ui_log(msg):
            self.after(0, lambda: self.diag_log.insert("end", f"{msg}\n"))
            self.after(0, lambda: self.diag_log.see("end"))

        def thread_task():
            self.after(0, lambda: self.diag_log.delete("1.0", "end"))
            self.after(0, lambda: self.diag_log.insert("end", f"--- Iniciando Busca: {cam_key} ---\n"))
            self.camera_manager.log_callback = ui_log
            btn_widget.configure(state="disabled", text="Detectando...")
            status_widget.configure(text="🔍 Buscando ONVIF...", text_color="orange")
            self.log(f"Iniciando Auto-Detect para {cam_key}...")
            if cam_key == "camera_1":
                self.config["camera_1"]["ip"] = self.cam1_ip.get()
                self.config["camera_1"]["username"] = self.cam1_user.get()
                self.config["camera_1"]["password"] = self.cam1_pwd.get()
            else:
                self.config["camera_2"]["ip"] = self.cam2_ip.get()
                self.config["camera_2"]["username"] = self.cam2_user.get()
                self.config["camera_2"]["password"] = self.cam2_pwd.get()
            path = self.camera_manager.auto_detect_rtsp(cam_key)
            self.camera_manager.diagnose_rtsp(cam_key)
            if path:
                self.log(f"✅ Sucesso: Caminho detectado: {path}")
                status_widget.configure(text="✅ Caminho detectado!", text_color="green")
                entry_widget.delete(0, "end")
                entry_widget.insert(0, path)
            else:
                self.log(f"❌ Falha: Não foi possível detectar o caminho ONVIF para {cam_key}.")
                status_widget.configure(text="❌ Falha na detecção", text_color="red")
            self.camera_manager.log_callback = None
            btn_widget.configure(state="normal", text="Auto-Detect")
            self.after(5000, lambda: status_widget.configure(text=""))

        threading.Thread(target=thread_task, daemon=True).start()

    # ------------------------------------------------------------------
    # Utilitários de UI e feedback
    # ------------------------------------------------------------------

    def log(self, message):
        now = datetime.now().strftime("%H:%M:%S")
        msg = f"[{now}] {message}"
        self.log_textbox.insert("end", msg + "\n")
        self.log_textbox.see("end")
        print(msg)

    def _play_sound(self, sound_type):
        """Emite avisos sonoros via winsound (não bloqueia — thread separada)."""
        def _beep():
            try:
                import winsound
                if sound_type == "success":
                    winsound.Beep(1200, 100)
                    winsound.Beep(1500, 150)
                elif sound_type == "warning":
                    winsound.Beep(600, 200)
                    winsound.Beep(600, 200)
                    winsound.Beep(600, 200)
                elif sound_type == "exit":
                    winsound.Beep(1500, 100)
                    winsound.Beep(1000, 150)
                elif sound_type == "alert":
                    # Alarme mais urgente para diarista/desconhecido
                    for _ in range(3):
                        winsound.Beep(880, 150)
                        winsound.Beep(440, 150)
            except Exception:
                pass
        threading.Thread(target=_beep, daemon=True).start()

    def _announce(self, text: str, priority: bool = False):
        """Anuncia texto via TTS (Windows SAPI). Não bloqueia a UI."""
        self._voice.speak(text, priority=priority)

    def _show_notification(self, title, message):
        """Dispara uma notificação nativa do Windows (Toast)."""
        title = title.replace('"', "'")
        message = message.replace('"', "'")
        command = (
            '[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null; '
            '$template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02); '
            '$textNodes = $template.GetElementsByTagName("text"); '
            f'$textNodes.Item(0).AppendChild($template.CreateTextNode("{title}")) | Out-Null; '
            f'$textNodes.Item(1).AppendChild($template.CreateTextNode("{message}")) | Out-Null; '
            '$toast = [Windows.UI.Notifications.ToastNotification]::new($template); '
            '[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("ParaFatec").Show($toast)'
        )
        try:
            subprocess.Popen(
                ["powershell", "-ExecutionPolicy", "Bypass", "-Command", command],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, shell=True
            )
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Painel de alerta (diarista / placa não reconhecida)
    # ------------------------------------------------------------------

    def _show_alert_panel(self, plate: str, cam_name: str):
        """Exibe o painel vermelho piscante na main thread."""
        if self.is_closing:
            return
        self._hide_alert_panel()  # Cancela alerta anterior se houver

        self.alert_plate.configure(text=plate)
        self.alert_detail.configure(
            text=f"Câmera: {cam_name}  |  Não cadastrado  |  Registre manualmente no balcão"
        )
        self.alert_panel.grid(row=1, column=0, columnspan=2, padx=10, pady=(0, 4), sticky="ew")
        self._alert_visible = True
        self._blink_alert(state=True)

    def _hide_alert_panel(self):
        """Oculta o painel de alerta e cancela piscar."""
        if self._alert_blink_job:
            self.after_cancel(self._alert_blink_job)
            self._alert_blink_job = None
        try:
            self.alert_panel.grid_forget()
        except Exception:
            pass
        self._alert_visible = False

    def _blink_alert(self, state: bool):
        """Alterna a cor do painel para efeito de piscar."""
        if not self._alert_visible or self.is_closing:
            return
        color = "#CC0000" if state else "#FF4444"
        self.alert_panel.configure(fg_color=color)
        self._alert_blink_job = self.after(500, lambda: self._blink_alert(not state))

    def _log_on_dashboard(self, message):
        self.after(0, lambda: self.log(message))

    # ------------------------------------------------------------------
    # Conexão de câmeras
    # ------------------------------------------------------------------

    def connect_camera_action(self):
        if self.is_connecting:
            return
        if self.is_connected:
            self.is_connected = False
            self.camera_manager.release_all()
            self.status_led.configure(text="● Offline", text_color="gray")
            self.connect_btn.configure(text="Conectar Câmeras", fg_color="green", hover_color="darkgreen")
            self._log_on_dashboard("[*] Câmeras desconectadas manualmente.")
            return
        ip1 = self.config["camera_1"].get("ip", "")
        ip2 = self.config["camera_2"].get("ip", "")
        if not ip1 and not ip2:
            self._log_on_dashboard("⚠️ Erro: Nenhuma câmera configurada. Vá em 'Câmeras / Config'.")
            return
        self.is_connecting = True
        self.connect_btn.configure(state="disabled", text="Conectando...")
        self.status_led.configure(text="● Carregando...", text_color="orange")
        threading.Thread(target=self._connect_thread, daemon=True).start()

    def _connect_thread(self):
        try:
            self._log_on_dashboard("[*] Iniciando conexão com as câmeras...")
            res1 = self.camera_manager.connect_camera("camera_1")
            res2 = self.camera_manager.connect_camera("camera_2")
            success = res1 or res2
            self.after(0, lambda: self._on_connect_finished(success))
        except Exception as e:
            self._log_on_dashboard(f"❌ Erro crítico na thread de conexão: {str(e)}")
            self.after(0, lambda: self._on_connect_finished(False))

    def _on_connect_finished(self, success):
        self.is_connecting = False
        self.connect_btn.configure(state="normal")
        if success:
            self.is_connected = True
            self.status_led.configure(text="● Conectado", text_color="green")
            self.connect_btn.configure(text="Desconectar", fg_color="red", hover_color="darkred")
            self.update_video()
        else:
            self.is_connected = False
            self.status_led.configure(text="● Erro Conexão", text_color="red")
            self.connect_btn.configure(text="Conectar Câmeras", fg_color="green", hover_color="darkgreen")

    # ------------------------------------------------------------------
    # Loop de vídeo
    # ------------------------------------------------------------------

    def update_video(self):
        if self.is_closing or not self.is_running:
            return

        # Câmera de ENTRADA
        frame_in = self.camera_manager.get_frame("Entrance")
        if frame_in is not None:
            self._display_frame(frame_in, self.feed_in_label)
            with self._threads_lock:
                if self.active_threads_in < 2:
                    self.active_threads_in += 1
                    launch = True
                else:
                    launch = False
            if launch:
                threading.Thread(
                    target=self._process_alpr,
                    args=(frame_in.copy(), "Entrada", "check-in", "in"),
                    daemon=True
                ).start()

        # Câmera de SAÍDA
        frame_out = self.camera_manager.get_frame("Exit")
        if frame_out is not None:
            self._display_frame(frame_out, self.feed_out_label)
            with self._threads_lock:
                if self.active_threads_out < 2:
                    self.active_threads_out += 1
                    launch = True
                else:
                    launch = False
            if launch:
                threading.Thread(
                    target=self._process_alpr,
                    args=(frame_out.copy(), "Saída", "check-out", "out"),
                    daemon=True
                ).start()

        self.after(30, self.update_video)  # ~33 fps

    def _display_frame(self, cv_img, label_widget):
        try:
            w = label_widget.winfo_width()
            h = label_widget.winfo_height()
            if w < 100:
                w, h = 640, 360
            cv_img = cv2.resize(cv_img, (w, h))
            cv_img = cv2.cvtColor(cv_img, cv2.COLOR_BGR2RGB)
            img = Image.fromarray(cv_img)
            imgtk = ImageTk.PhotoImage(image=img, master=self)
            label_widget.configure(image=imgtk, text="")
            label_widget.image = imgtk
        except Exception:
            pass

    # ------------------------------------------------------------------
    # ALPR — Processamento de frames com buffer de estabilidade
    # Inspirado em sistemas profissionais de LPR (ex: Genetec AutoVu,
    # Nedap ANPR): a placa deve ser lida de forma consistente em N frames
    # dentro de uma janela de tempo antes de disparar qualquer ação.
    # ------------------------------------------------------------------

    def _process_alpr(self, frame, cam_name: str, action_type: str, cam_side: str):
        """
        Executado em thread de background.

        1. Chama o motor ALPR → [(plate, vehicle_type)]
        2. Atualiza o buffer de estabilidade por câmera.
        3. Só dispara quando a mesma placa aparecer _STABILITY_FRAMES vezes
           dentro de _STABILITY_WINDOW_S segundos — e não estiver em cooldown.
        4. Após disparo, placa fica em cooldown por _COOLDOWN_S segundos.
        """
        try:
            detections = self.alpr_engine.process_frame(frame)  # [(plate, vtype)]
            if not detections:
                return

            now = time.time()
            triggered: list = []  # [(plate, vehicle_type)]

            with self._detection_lock:
                buf = self._detection_buffer[cam_side]
                cooldown = self._cooldown[cam_side]

                for plate, vtype in detections:
                    # Inicializar buffer se necessário
                    if plate not in buf:
                        buf[plate] = []

                    # Adicionar leitura e limpar entradas antigas
                    buf[plate].append((now, vtype))
                    buf[plate] = [
                        (t, v) for t, v in buf[plate]
                        if now - t <= self._STABILITY_WINDOW_S
                    ]

                    # Verificar cooldown
                    if plate in cooldown and now < cooldown[plate]:
                        continue  # Ainda em cooldown

                    # Verificar estabilidade (N leituras dentro da janela)
                    if len(buf[plate]) >= self._STABILITY_FRAMES:
                        # Votação por tipo de veículo (maioria)
                        types = [v for _, v in buf[plate]]
                        final_vtype = 1 if types.count(1) > types.count(2) else 2

                        triggered.append((plate, final_vtype))
                        # Registrar cooldown
                        cooldown[plate] = now + self._COOLDOWN_S
                        # Limpar buffer para não re-disparar imediatamente
                        buf[plate] = []

            for plate, vtype in triggered:
                self._log_on_dashboard(
                    f"🎯 Placa confirmada [{cam_name}]: {plate} "
                    f"({'Moto' if vtype == 1 else 'Carro'})"
                )
                # _handle_plate roda em background (consultas ao Firestore)
                # Para o diálogo de capacete, agenda na thread principal via self.after
                self._handle_plate(plate, frame.copy(), action_type, cam_name, vtype)

        finally:
            with self._threads_lock:
                if cam_side == "in":
                    self.active_threads_in -= 1
                else:
                    self.active_threads_out -= 1

    # ------------------------------------------------------------------
    # Lógica de negócio por placa
    # ------------------------------------------------------------------

    def _handle_plate(self, plate: str, frame, action_type: str, cam_name: str, vehicle_type: int = 2):
        """
        Executado em thread de background.
        Consulta o Firestore e decide o fluxo correto:
          - Mensalista moto (check-in) → abre diálogo de capacetes na UI
          - Demais → feedback imediato + escrita no DB
        """
        status_label = self.feed_in_status if action_type == "check-in" else self.feed_out_status
        mensalista = self.db_service.get_mensalista_by_plate(self.mensalistas_col, plate)

        if mensalista:
            nome = mensalista.get("nome", "Desconhecido")
            self._log_on_dashboard(f"✅ MENSALISTA: {plate} ({nome})")

            if action_type == "check-in" and vehicle_type == 1:
                # Moto entrando → diálogo de capacetes obrigatoriamente na main thread
                self.after(
                    0,
                    lambda: self._show_helmet_dialog(plate, frame, cam_name, mensalista, status_label)
                )
            else:
                # Carro/bike na entrada, ou qualquer saída
                self._do_mensalista_action(
                    plate, frame, action_type, cam_name,
                    mensalista, vehicle_type, capacetes=[], auto_assigned=False
                )
        else:
            # Diarista / desconhecido: alerta visual + som + voz + painel piscante
            self._log_on_dashboard(f"⚠️ PLACA NÃO RECONHECIDA (Diarista?): {plate}")

            def update_diarista_ui():
                status_label.configure(
                    text=f"⚠️ DIARISTA / NÃO CADASTRADO\nPLACA: {plate}",
                    text_color="#FFD700"
                )
                self._show_alert_panel(plate, cam_name)

            self.after(0, update_diarista_ui)
            self._play_sound("alert")
            # Anúncio de voz urgente para o gestor
            self._announce(
                f"Atenção! Veículo não cadastrado. Placa {' '.join(plate)}. "
                f"Câmera de {'entrada' if action_type == 'check-in' else 'saída'}. Atendimento manual necessário.",
                priority=True
            )
            self._show_notification(
                "⚠️ Placa Não Reconhecida — Ação Manual",
                f"Placa {plate} em {cam_name} — Não é mensalista cadastrado"
            )
            self.storage_manager.save_plate_image(action_type, f"DIARISTA_{plate}", frame)
            # Status label limpa após 20s; painel fica até dispensar manualmente
            self.after(20000, lambda sl=status_label: sl.configure(text=""))

    def _do_mensalista_action(
        self,
        plate: str,
        frame,
        action_type: str,
        cam_name: str,
        mensalista: dict,
        vehicle_type: int,
        capacetes: list,
        auto_assigned: bool = False,
    ):
        """
        Executa em background (ou main thread via callback de diálogo).
        Salva imagem e chama db_service.log_action.
        """
        status_label = self.feed_in_status if action_type == "check-in" else self.feed_out_status
        nome = mensalista.get("nome", "Desconhecido")

        # Feedback visual imediato (agendado na main thread)
        if action_type == "check-in":
            if auto_assigned and capacetes:
                text = f"⚠️ CONFIRMAR GANCHO {capacetes[0]}\nMOTO: {plate}"
                color = "orange"
            elif not capacetes and vehicle_type == 1:
                text = f"MOTO SEM CAPACETE\n{plate}"
                color = "#00CCFF"
            else:
                text = f"MENSALISTA: {plate}\n{nome}"
                color = "#00FF00"
        else:
            text = f"SAÍDA: {plate}\n{nome}"
            color = "#00FF00"

        self.after(0, lambda: status_label.configure(text=text, text_color=color))
        self._play_sound("success" if action_type == "check-in" else "exit")

        # ── Anúncio de voz ──────────────────────────────────────────────
        primeiro_nome = nome.split()[0] if nome and nome != "Desconhecido" else ""
        vtype_str = "moto" if vehicle_type == 1 else "veículo"
        if action_type == "check-in":
            if auto_assigned and capacetes:
                voice_msg = (
                    f"Entrada registrada. {primeiro_nome}, placa {' '.join(plate)}. "
                    f"Capacete no gancho {capacetes[0]}. Por favor confirme o gancho."
                )
            elif capacetes:
                ganchos_str = " e ".join(str(g) for g in capacetes)
                voice_msg = (
                    f"Entrada registrada. {primeiro_nome}, {vtype_str}, placa {' '.join(plate)}. "
                    f"Capacete{'s' if len(capacetes) > 1 else ''} no gancho{'s' if len(capacetes) > 1 else ''} {ganchos_str}."
                )
            elif vehicle_type == 1:
                voice_msg = (
                    f"Entrada registrada. {primeiro_nome}, moto, placa {' '.join(plate)}. Sem capacete guardado."
                )
            else:
                voice_msg = f"Entrada registrada. {primeiro_nome}, placa {' '.join(plate)}."
        else:
            voice_msg = f"Saída registrada. {primeiro_nome}, placa {' '.join(plate)}. Até logo!"

        self._announce(voice_msg)

        caps_info = f" - Ganchos {capacetes}" if capacetes else ""
        self._show_notification(
            f"{'Entrada' if action_type == 'check-in' else 'Saída'}: {nome}",
            f"Placa {plate} em {cam_name}{caps_info}"
        )

        # Escrita no Firestore
        img_path = self.storage_manager.save_plate_image(action_type, plate, frame)
        user_email = getattr(self.auth_service, "email", "automation@example.com")

        success = self.db_service.log_action(
            self.registros_col,
            self.auditoria_col,
            user_email,
            plate,
            action_type,
            img_path,
            mensalista,
            vehicle_type=vehicle_type,
            capacetes=capacetes,
        )

        if success:
            obs = " (gancho auto-atribuído — confirmar)" if auto_assigned else ""
            self._log_on_dashboard(f"Registro de {action_type} concluído para {plate}{obs}")

        # Limpar status após 8s (15s se foi auto-atribuído para o gestor confirmar)
        delay = 15000 if auto_assigned else 8000
        self.after(delay, lambda sl=status_label: sl.configure(text=""))

    # ------------------------------------------------------------------
    # Diálogo de seleção de capacetes (apenas para motos na entrada)
    # ------------------------------------------------------------------

    def _show_helmet_dialog(self, plate: str, frame, cam_name: str, mensalista: dict, status_label):
        """
        Chamado SEMPRE na main thread (via self.after).
        Abre o HelmetSelectorDialog e trata seu resultado.
        """
        if self.is_closing:
            return

        # Se já há um diálogo aberto, não abrir outro
        if self._helmet_dialog_active:
            self._log_on_dashboard(
                f"[Capacetes] Diálogo já ativo. Placa {plate} aguardará próxima detecção."
            )
            return

        self._helmet_dialog_active = True

        def on_complete(hooks: list, auto_assigned: bool):
            """Callback chamado pelo diálogo (main thread)."""
            self._helmet_dialog_active = False
            # Inicia escrita no DB em background thread
            threading.Thread(
                target=self._do_mensalista_action,
                args=(plate, frame, "check-in", cam_name, mensalista, 1, hooks),
                kwargs={"auto_assigned": auto_assigned},
                daemon=True,
            ).start()

        from ui.helmet_selector import HelmetSelectorDialog
        HelmetSelectorDialog(
            parent=self,
            plate=plate,
            cam_name=cam_name,
            db_service=self.db_service,
            patio_col=self.registros_col,
            on_complete=on_complete,
        )

    # ------------------------------------------------------------------
    # Encerramento
    # ------------------------------------------------------------------

    def on_closing(self):
        self.is_closing = True
        try:
            self.camera_manager.release_all()
        except Exception:
            pass
        self.destroy()
        sys.exit(0)
