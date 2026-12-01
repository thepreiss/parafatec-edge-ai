# ParaFatec Edge AI (LPR)

Serviço em Python para leitura local de placas de veículos (License Plate Recognition) conectado a câmeras IP via RTSP/ONVIF. O processamento de imagem ocorre integralmente na máquina local, enviando apenas o texto da placa e o evento para o Firestore.

## Fluxo principal

1. Captura do stream RTSP da câmera IP com OpenCV.
2. Detecção da região da placa com YOLOv8.
3. Extração dos caracteres com EasyOCR e registro do evento no Firebase.

## Stack

- Python 3.11+, Ultralytics YOLOv8, OpenCV e EasyOCR
- `onvif-zeep`, CustomTkinter e `firebase-admin`

## Nota sobre esta versão

Versão pública sanitizada. Configure `.env` a partir de `.env.example` e forneça suas próprias credenciais de serviço caso deseje testar em ambiente local.
