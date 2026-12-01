import cv2
import os
import socket
import threading
import time
import numpy as np
import ctypes
import hashlib
import json

# Robust VLC DLL loading for Windows 64-bit
if os.name == 'nt':
    vlc_paths = [
        r"C:\Program Files\VideoLAN\VLC",
        r"C:\Program Files (x86)\VideoLAN\VLC"
    ]
    for p in vlc_paths:
        if os.path.exists(p):
            try:
                os.add_dll_directory(p)
            except: pass

import vlc
from onvif import ONVIFCamera
import urllib.parse

class VLCCameraStream:
    """Uma stream de câmera usando o motor VLC para máxima compatibilidade RTSP."""
    def __init__(self, uri, name="Camera"):
        self.uri = uri
        self.name = name
        self.is_running = False
        
        # Dimensões fixas para amostragem amigável ao ALPR
        self.width = 1280
        self.height = 720
        self.channels = 4 # RGBA (RV32 é mais estável e alinhado)
        
        # Buffer de memória para frames (numpy array amigável)
        self.buffer = np.zeros((self.height, self.width, self.channels), dtype=np.uint8)
        self.buffer_ptr = self.buffer.ctypes.data_as(ctypes.c_void_p)
        self.new_frame = False
        self.lock = threading.Lock()
        
        # VLC Dynamic Callbacks Types
        self._lock_cb_proto = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
        self._unlock_cb_proto = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
        self._display_cb_proto = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)
        
        self._lock_cb = self._lock_cb_proto(self._lock_callback)
        self._unlock_cb = self._unlock_cb_proto(self._unlock_callback)
        self._display_cb = self._display_cb_proto(self._display_callback)
        
        # Instância VLC
        vlc_opts = [
            "--network-caching=500", # Slightly more caching for stability
            "--clock-jitter=0",
            "--no-audio",
            "--no-video-title-show",
            "--avcodec-hw=none",
            "--quiet"
        ]
        # Adicionar transportes comuns conforme sugerido pela comunidade VLC
        vlc_opts += ["--rtsp-tcp"]
        
        self.instance = vlc.Instance(*vlc_opts)
        if not self.instance:
            self.instance = vlc.Instance()
            
        self.player = self.instance.media_player_new()
        
        # Configurar callbacks de memória (vmem)
        vlc.libvlc_video_set_format(self.player, b"RV32", self.width, self.height, self.width * self.channels)
        vlc.libvlc_video_set_callbacks(
            self.player, 
            self._lock_cb, 
            self._unlock_cb, 
            self._display_cb, 
            None
        )
        
    def _lock_callback(self, opaque, planes):
        planes[0] = self.buffer_ptr
        return None # Return None to avoid 'cannot be converted to pointer' error

    def _unlock_callback(self, opaque, picture, planes):
        return None

    def _display_callback(self, opaque, picture):
        with self.lock:
            self.new_frame = True

    def start(self):
        # Usar media_new_location para URIs de rede (rtsp)
        media = self.instance.media_new(self.uri)
        self.player.set_media(media)
        self.player.play()
        self.is_running = True
        
    def stop(self):
        self.is_running = False
        self.player.stop()
        self.player.release()
        self.instance.release()
        
    def get_frame(self):
        """Retorna o último frame em formato BGR (compatível OpenCV)."""
        with self.lock:
            if not self.new_frame:
                return None
            try:
                # Criar uma cópia local para evitar acesso simultâneo
                img_copy = np.copy(self.buffer)
                
                # Conversão robusta de 4 canais (VLC RV32) para 3 canais (OpenCV BGR)
                # RV32 no VLC geralmente é BGRA ou RGBA dependendo da plataforma
                try:
                    frame = cv2.cvtColor(img_copy, cv2.COLOR_RGBA2BGR)
                except:
                    frame = cv2.cvtColor(img_copy, cv2.COLOR_BGRA2BGR)
                return frame
            except Exception as e:
                print(f"[*] Erro na conversão de frame {self.name}: {e}")
                return None

class CameraManager:
    def __init__(self, config):
        """
        Gerencia múltiplas câmeras IP e o processamento ALPR.
        """
        self.config = config
        self.streams = {} # Dicionário de objetos VLCCameraStream

    def _log(self, message):
        print(message)

    def connect_camera(self, name):
        """Tenta conectar usando o motor VLC."""
        cam_info = self.config.get(name)
        if not cam_info: return False
        
        ip = cam_info.get('ip')
        port = cam_info.get('port', 554)
        if not ip: return False
        
        self._log(f"[Connecting: {cam_info.get('name', name)}]")
        self._log(f"[*] Endereço: {ip}:{port}")
        
        # Verificação rápida de porta antes de disparar o VLC
        try:
            with socket.create_connection((ip, port), timeout=2.0):
                self._log(f"[+] Porta de controle acessível.")
        except:
            self._log(f"❌ Porta {port} inacessível.")
            return False

        rtsp_uri = self._get_rtsp_uri(cam_info)
        name_label = cam_info.get('name', name)
        
        self._log(f"[*] Iniciando stream VLC ({name_label}) para: {rtsp_uri.split('@')[-1] if '@' in rtsp_uri else rtsp_uri}")
        
        try:
            stream = VLCCameraStream(rtsp_uri, name_label)
            stream.start()
            
            # Aguardar pacotes de vídeo iniciais (5s timeout ampliado)
            connected = False
            for _ in range(50):
                time.sleep(0.1)
                if stream.get_frame() is not None:
                    connected = True
                    break
            
            if connected:
                # Mapear ambos os nomes para o mesmo stream
                self.streams[name] = stream
                self.streams[name_label] = stream
                self._log(f"✅ [{name_label}] Conectado com sucesso via VLC.")
                return True
            else:
                stream.stop()
                self._log(f"❌ [{name_label}] Falha ao receber frames via VLC (Timeout).")
                return False
        except Exception as e:
            self._log(f"❌ [{name_label}] Erro ao iniciar VLC: {str(e)}")
            return False

    def _get_rtsp_uri(self, cam_info):
        """Constrói a URI RTSP baseada no modelo e configuração."""
        user = cam_info.get("username", "admin")
        pwd = cam_info.get("password", "")
        ip = cam_info.get("ip")
        port = cam_info.get("port", 554)
        custom_path = cam_info.get("rtsp_path", "/onvif1")
        
        if custom_path and not custom_path.startswith('/'):
            custom_path = '/' + custom_path
            
        return f"rtsp://{user}:{pwd}@{ip}:{port}{custom_path}"

    def get_frame(self, name):
        """Retorna o frame de uma câmera pelo nome ou ID."""
        if name in self.streams:
            return self.streams[name].get_frame()
        return None

    def release_camera(self, name):
        """Libera os recursos de uma câmera."""
        if name in self.streams:
            stream = self.streams[name]
            stream.stop()
            # Remover todas as referências ao objeto stream
            keys = [k for k, v in self.streams.items() if v == stream]
            for k in keys:
                del self.streams[k]
        self._log(f"[*] [{name}] Conexão encerrada.")

    def release_all(self):
        """Para todas as streams ativas."""
        # Criar lista de streams únicos
        unique_streams = set(self.streams.values())
        for s in unique_streams:
            s.stop()
        self.streams.clear()

    def diagnose_rtsp(self, cam_key):
        """Procura portas ONVIF e caminhos RTSP (Legado, mas mantido para utilidade)."""
        cam_info = self.config.get(cam_key, {})
        ip = cam_info.get('ip')
        if not ip: return ["❌ IP ausente."]
        
        test_ports = [554, 5000, 34567, 80, 8899]
        results = []
        for port in test_ports:
            try:
                with socket.create_connection((ip, port), timeout=1.0):
                    results.append(f"✅ Porta {port} aberta.")
            except:
                results.append(f"❌ Porta {port} fechada.")
        return results
