import firebase_admin
from firebase_admin import credentials, firestore
from datetime import datetime
import time

# Tempo máximo que o cache de mensalistas fica válido (10 minutos)
_CACHE_TTL_SECONDS = 600

# Permanência mínima no pátio para aceitar check-out via ALPR (segundos)
# Protege contra falsos positivos da câmera de saída vendo carros que estão entrando
_MIN_STAY_SECONDS = 60


class DBService:
    def __init__(self, key_path=None):
        self.db = None
        # Cache: { collection_name: { "ts": float, "data": list[dict] } }
        self._mensalistas_cache: dict = {}
        self._initialize_firebase(key_path)

    def _initialize_firebase(self, key_path):
        if not firebase_admin._apps:
            if key_path:
                cred = credentials.Certificate(key_path)
                firebase_admin.initialize_app(cred)
            else:
                firebase_admin.initialize_app()
        self.db = firestore.client()

    # ------------------------------------------------------------------
    # Cache helpers
    # ------------------------------------------------------------------

    def _is_cache_valid(self, collection_name: str) -> bool:
        entry = self._mensalistas_cache.get(collection_name)
        if not entry:
            return False
        return (time.monotonic() - entry["ts"]) < _CACHE_TTL_SECONDS

    def _load_cache(self, collection_name: str) -> list:
        """
        Carrega apenas mensalistas ativos do Firestore via query server-side.
        """
        docs = (
            self.db.collection(collection_name)
            .where("status", "==", "ativo")
            .stream()
        )
        data = [doc.to_dict() for doc in docs]
        self._mensalistas_cache[collection_name] = {
            "ts": time.monotonic(), "data": data
        }
        return data

    def invalidate_cache(self, collection_name: str | None = None):
        """Invalida o cache manualmente."""
        if collection_name:
            self._mensalistas_cache.pop(collection_name, None)
        else:
            self._mensalistas_cache.clear()

    # ------------------------------------------------------------------
    # Consulta de mensalistas
    # ------------------------------------------------------------------

    def get_mensalista_by_plate(self, collection_name: str, plate: str) -> dict | None:
        """
        Retorna o primeiro mensalista ativo cuja lista de veículos contém a placa.
        Usa cache local para evitar leituras repetidas a cada frame detectado.
        """
        if not self.db:
            return None

        try:
            clean_target = plate.upper().replace("-", "").strip()
            if not clean_target:
                return None

            if not self._is_cache_valid(collection_name):
                mensalistas = self._load_cache(collection_name)
            else:
                mensalistas = self._mensalistas_cache[collection_name]["data"]

            for mensalista in mensalistas:
                for veiculo in mensalista.get("veiculos", []):
                    placa_stored = veiculo.get("placa", "").upper().replace("-", "").strip()
                    if clean_target == placa_stored or clean_target in placa_stored:
                        return mensalista

            return None

        except Exception as e:
            print(f"[DBService] Erro ao consultar mensalista por placa: {e}")
            return None

    # ------------------------------------------------------------------
    # Consulta de ganchos / capacetes
    # ------------------------------------------------------------------

    def get_vagasCapacete(self) -> int:
        """
        Retorna o número total de ganchos de capacetes da configuração.
        Lê de configuracoes/tabela_atual.vagasCapacete.
        """
        if not self.db:
            return 10
        try:
            doc = self.db.collection("configuracoes").document("tabela_atual").get()
            if doc.exists:
                return int(doc.to_dict().get("vagasCapacete", 10))
        except Exception as e:
            print(f"[DBService] Erro ao buscar vagasCapacete: {e}")
        return 10

    def get_occupied_hooks(self, patio_collection: str) -> list:
        """
        Retorna lista de números dos ganchos atualmente ocupados
        (estadias com status == 0).
        """
        if not self.db:
            return []
        try:
            docs = (
                self.db.collection(patio_collection)
                .where("status", "==", 0)
                .stream()
            )
            occupied = []
            for doc in docs:
                data = doc.to_dict()
                caps = data.get("capacetes", [])
                if caps:
                    occupied.extend(int(c) for c in caps if c)
                elif data.get("capacete"):
                    occupied.append(int(data["capacete"]))
            return occupied
        except Exception as e:
            print(f"[DBService] Erro ao buscar ganchos ocupados: {e}")
            return []

    def suggest_free_hooks(self, patio_collection: str, amount: int = 1) -> list:
        """
        Sugere os primeiros N ganchos livres disponíveis.
        Retorna lista de inteiros com os números dos ganchos.
        """
        if amount <= 0:
            return []
        total = self.get_vagasCapacete()
        occupied = self.get_occupied_hooks(patio_collection)
        free = []
        for i in range(1, total + 1):
            if i not in occupied:
                free.append(i)
            if len(free) == amount:
                break
        return free

    # ------------------------------------------------------------------
    # Registro de eventos (check-in / check-out)
    # ------------------------------------------------------------------

    def _find_open_entry(self, patio_collection: str, plate: str) -> object | None:
        """
        Busca o registro de check-in aberto (status == 0) mais recente para a placa.
        """
        try:
            clean_plate = plate.upper().replace("-", "").strip()
            docs = (
                self.db.collection(patio_collection)
                .where("placa", "==", clean_plate)
                .where("status", "==", 0)
                .order_by("entradaTimestamp", direction=firestore.Query.DESCENDING)
                .limit(1)
                .stream()
            )
            for doc in docs:
                return doc
            return None
        except Exception as e:
            print(f"[DBService] Erro ao buscar registro aberto: {e}")
            return None

    def log_action(
        self,
        collection_name: str,
        auditoria_col: str,
        user_email: str,
        plate: str,
        action_type: str,
        image_path: str,
        mensalista_data: dict | None = None,
        vehicle_type: int = 2,
        capacetes: list | None = None,
    ) -> bool:
        """
        Registra um evento de entrada ou saída.

        check-in:
          - Idempotente: se a placa já tem entrada aberta, ignora silenciosamente.
          - Salva veiculoTipo, capacetes e capacete (legado).

        check-out:
          - Guarda mínimo de stay de 60s para evitar falsos positivos da câmera de saída.
          - Atualiza o registro aberto existente (status 0 → 1).
          - Cria registro avulso se nenhuma entrada aberta for encontrada.
        """
        if not self.db:
            print("[DBService] DB não inicializado.")
            return False

        try:
            now_ms = int(datetime.now().timestamp() * 1000)
            hour = datetime.now().hour
            if 6 <= hour < 12:
                entry_period = 1   # Manhã
            elif 12 <= hour < 18:
                entry_period = 2   # Tarde
            else:
                entry_period = 3   # Noite

            clean_plate = plate.upper().replace("-", "").strip()
            mensalista_id = mensalista_data.get("id") if mensalista_data else None
            caps = capacetes or []

            if action_type == "check-in":
                # ── Idempotência: verificar se já está no pátio ──────────────
                existing = self._find_open_entry(collection_name, clean_plate)
                if existing:
                    print(
                        f"[DBService] Placa {clean_plate} já tem entrada aberta. "
                        "Check-in ignorado (idempotente)."
                    )
                    return True  # Estado consistente, sem erro

                obs_caps = (
                    f" (Ganchos: {', '.join(str(c) for c in caps)})"
                    if caps else
                    (" (Moto sem capacete/ganchos)" if vehicle_type == 1 else "")
                )
                obs = f"ALPR Check-in{obs_caps}"

                data = {
                    "placa": clean_plate,
                    "veiculoTipo": vehicle_type,
                    "status": 0,           # Aberto
                    "isPago": False,
                    "mensalIstaIdRef": mensalista_id,
                    "observacoes": obs,
                    "image_path": image_path,
                    "entradaTimestamp": now_ms,
                    "entryPeriod": entry_period,
                    "capacetes": caps,
                }
                # Campo legado (primeiro gancho), esperado pelo Terminal e Migration
                if caps:
                    data["capacete"] = caps[0]

                doc_ref = self.db.collection(collection_name).document()
                doc_ref.set(data)
                audit_acao = "CREATE"
                audit_doc_id = doc_ref.id

            else:  # check-out
                open_doc = self._find_open_entry(collection_name, clean_plate)
                if open_doc:
                    entry_data = open_doc.to_dict()
                    entry_ts_ms = entry_data.get("entradaTimestamp", 0)
                    # ── Proteção de permanência mínima ───────────────────────
                    stay_seconds = (now_ms - entry_ts_ms) / 1000
                    if stay_seconds < _MIN_STAY_SECONDS:
                        print(
                            f"[DBService] Check-out de {clean_plate} ignorado: "
                            f"permanência de {stay_seconds:.0f}s < {_MIN_STAY_SECONDS}s "
                            "(possível falso positivo da câmera de saída)."
                        )
                        return True  # Não é erro, apenas ignoramos

                    open_doc.reference.update({
                        "status": 1,
                        "saidaTimestamp": now_ms,
                        "observacoes": "ALPR Check-out",
                    })
                    audit_doc_id = open_doc.id
                else:
                    # Sem entrada aberta → cria registro de saída avulso
                    data = {
                        "placa": clean_plate,
                        "veiculoTipo": vehicle_type,
                        "status": 1,
                        "isPago": False,
                        "mensalIstaIdRef": mensalista_id,
                        "observacoes": "ALPR Check-out (sem entrada registrada)",
                        "image_path": image_path,
                        "saidaTimestamp": now_ms,
                        "capacetes": [],
                    }
                    doc_ref = self.db.collection(collection_name).document()
                    doc_ref.set(data)
                    audit_doc_id = doc_ref.id
                audit_acao = "UPDATE"

            # Trilha de auditoria
            audit_data = {
                "timestamp": now_ms,
                "app": "automation",
                "usuarioEmail": user_email,
                "acao": audit_acao,
                "entidade": "patio_diarias",
                "entidadeId": audit_doc_id,
                "resumo": (
                    f"{action_type.capitalize()}: {clean_plate} "
                    f"({'Mensalista' if mensalista_data else 'Diarista'})"
                    + (f" - Ganchos {caps}" if caps else "")
                ),
            }
            self.db.collection(auditoria_col).add(audit_data)
            return True

        except Exception as e:
            print(f"[DBService] Erro ao registrar evento: {e}")
            return False
