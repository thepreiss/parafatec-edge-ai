import threading
import customtkinter as ctk


class HelmetSelectorDialog(ctk.CTkToplevel):
    """
    Modal dialog exibida quando uma motocicleta é detectada na entrada.

    Fluxo:
    1. Busca ganchos ocupados do Firestore em background.
    2. Exibe grade visual: Verde = livre, Vermelho = ocupado, Azul = selecionado.
    3. O gestor seleciona a quantidade (0, 1 ou 2) e os ganchos desejados.
    4. Se o timeout de TIMEOUT_SECONDS expirar sem confirmação:
       - Auto-atribui o 1º gancho livre (padrão: 1 capacete).
       - Chama on_complete com auto_assigned=True para exibir aviso de confirmação.
    5. Se não houver ganchos disponíveis → fecha com lista vazia.

    Parâmetros de on_complete: (hooks: list[int], auto_assigned: bool)
    """

    TIMEOUT_SECONDS = 30

    def __init__(
        self,
        parent,
        plate: str,
        cam_name: str,
        db_service,
        patio_col: str,
        on_complete,
    ):
        super().__init__(parent)
        self.plate = plate
        self.cam_name = cam_name
        self.db_service = db_service
        self.patio_col = patio_col
        self.on_complete = on_complete

        self._selected_hooks: list = []
        self._occupied_hooks: list = []
        self._total_hooks: int = 0
        self._hook_buttons: dict = {}
        self._desired_count: int = 1  # Padrão: 1 capacete
        self._time_left: int = self.TIMEOUT_SECONDS
        self._completed: bool = False

        # Janela modal
        self.title(f"🏍️ Capacetes — Moto {plate}")
        self.geometry("680x530")
        self.resizable(False, False)
        self.grab_set()
        self.focus_force()
        self.attributes("-topmost", True)
        self.protocol("WM_DELETE_WINDOW", self._on_close_button)

        self._build_ui()

        # Buscar dados de ganchos em background (não bloqueia a UI)
        threading.Thread(target=self._fetch_hooks_async, daemon=True).start()

        # Iniciar contagem regressiva
        self.after(1000, self._tick)

    # ------------------------------------------------------------------
    # Construção da interface
    # ------------------------------------------------------------------

    def _build_ui(self):
        # Cabeçalho
        header = ctk.CTkFrame(self, fg_color="#1a1a2e", corner_radius=0)
        header.pack(fill="x")

        ctk.CTkLabel(
            header,
            text=f"🏍️  Motocicleta Detectada   —   {self.plate}",
            font=ctk.CTkFont(size=20, weight="bold"),
            text_color="white",
        ).pack(pady=(14, 2))

        ctk.CTkLabel(
            header,
            text=f"Câmera: {self.cam_name}",
            font=ctk.CTkFont(size=12),
            text_color="#aaaaaa",
        ).pack(pady=(0, 10))

        # Contagem regressiva
        self.lbl_countdown = ctk.CTkLabel(
            self,
            text=f"⏳  Auto-atribuindo 1 gancho em {self.TIMEOUT_SECONDS}s ...",
            font=ctk.CTkFont(size=13),
            text_color="orange",
        )
        self.lbl_countdown.pack(pady=(10, 4))

        # Seletor de quantidade
        qty_frame = ctk.CTkFrame(self)
        qty_frame.pack(fill="x", padx=24, pady=6)
        ctk.CTkLabel(
            qty_frame,
            text="Quantidade de capacetes:",
            font=ctk.CTkFont(size=14, weight="bold"),
        ).pack(side="left", padx=12)

        self._qty_buttons: dict = {}
        for n in range(3):  # 0, 1, 2
            label = f"{'Nenhum' if n == 0 else str(n)}"
            btn = ctk.CTkButton(
                qty_frame,
                text=label,
                width=80,
                fg_color="#1f6aa5" if n == 1 else "#404040",
                command=lambda v=n: self._set_desired_count(v),
            )
            btn.pack(side="left", padx=5, pady=6)
            self._qty_buttons[n] = btn

        # Frame da grade de ganchos
        self.lbl_loading = ctk.CTkLabel(
            self, text="⌛ Carregando ganchos disponíveis...", font=ctk.CTkFont(size=13)
        )
        self.lbl_loading.pack(pady=8)

        grid_outer = ctk.CTkFrame(self)
        grid_outer.pack(fill="both", expand=True, padx=24, pady=4)

        self.scroll_frame = ctk.CTkScrollableFrame(grid_outer, height=160)
        self.scroll_frame.pack(fill="both", expand=True, padx=4, pady=4)

        # Label de estado
        self.lbl_status = ctk.CTkLabel(
            self,
            text="Selecione 1 gancho na grade acima.",
            font=ctk.CTkFont(size=13),
        )
        self.lbl_status.pack(pady=4)

        # Botões de ação
        btn_row = ctk.CTkFrame(self, fg_color="transparent")
        btn_row.pack(fill="x", padx=24, pady=(4, 16))

        self.btn_zero = ctk.CTkButton(
            btn_row,
            text="0 Capacetes (Sem guardar)",
            fg_color="#555555",
            hover_color="#333333",
            width=200,
            command=lambda: self._complete([], False),
        )
        self.btn_zero.pack(side="left", padx=4)

        self.btn_confirm = ctk.CTkButton(
            btn_row,
            text="✅  Confirmar Seleção",
            fg_color="#2d8a4e",
            hover_color="#1e6035",
            width=180,
            state="disabled",
            command=self._confirm,
        )
        self.btn_confirm.pack(side="right", padx=4)

    # ------------------------------------------------------------------
    # Lógica de seleção de quantidade
    # ------------------------------------------------------------------

    def _set_desired_count(self, n: int):
        self._desired_count = n
        # Atualizar visual dos botões de quantidade
        for num, btn in self._qty_buttons.items():
            btn.configure(fg_color="#1f6aa5" if num == n else "#404040")
        # Limpar seleção anterior
        for hook, btn in self._hook_buttons.items():
            if hook not in self._occupied_hooks:
                btn.configure(fg_color="#388E3C")
        self._selected_hooks.clear()

        if n == 0:
            self._complete([], False)
            return

        self.lbl_status.configure(
            text=f"Selecione {n} gancho(s) na grade acima.",
            text_color="white",
        )
        self.btn_confirm.configure(state="disabled")

    # ------------------------------------------------------------------
    # Busca assíncrona de ganchos
    # ------------------------------------------------------------------

    def _fetch_hooks_async(self):
        """Executa em thread de background. Nunca toca em widgets diretamente."""
        try:
            total = self.db_service.get_vagasCapacete()
            occupied = self.db_service.get_occupied_hooks(self.patio_col)
        except Exception as e:
            print(f"[HelmetSelector] Erro ao buscar ganchos: {e}")
            total, occupied = 10, []

        # Agendar renderização na thread principal
        self.after(0, lambda: self._render_grid(total, occupied))

    def _render_grid(self, total: int, occupied: list):
        """Chamada na thread principal. Renderiza os botões de gancho."""
        if self._completed:
            return

        self._total_hooks = total
        self._occupied_hooks = list(occupied)
        self.lbl_loading.pack_forget()

        # Limpar grade anterior
        for w in self.scroll_frame.winfo_children():
            w.destroy()
        self._hook_buttons.clear()

        cols = 8
        free_count = 0
        for idx, num in enumerate(range(1, total + 1)):
            is_occ = num in occupied
            if not is_occ:
                free_count += 1
            color = "#D32F2F" if is_occ else "#388E3C"
            hover = "#B71C1C" if is_occ else "#1B5E20"
            btn = ctk.CTkButton(
                self.scroll_frame,
                text=str(num),
                width=58,
                height=52,
                font=ctk.CTkFont(size=17, weight="bold"),
                fg_color=color,
                hover_color=hover,
                state="disabled" if is_occ else "normal",
                command=(lambda n=num: self._toggle_hook(n)) if not is_occ else None,
            )
            btn.grid(row=idx // cols, column=idx % cols, padx=3, pady=3)
            self._hook_buttons[num] = btn

        avail_txt = f"{free_count} gancho(s) livre(s) de {total}"
        self.lbl_status.configure(
            text=f"Selecione {self._desired_count} gancho(s) — {avail_txt}",
            text_color="white",
        )

        if free_count == 0:
            self.lbl_status.configure(
                text="⚠️ Nenhum gancho disponível. Confirme sem guardar capacete.",
                text_color="orange",
            )

    # ------------------------------------------------------------------
    # Seleção de ganchos
    # ------------------------------------------------------------------

    def _toggle_hook(self, num: int):
        max_count = self._desired_count
        if max_count <= 0:
            return

        if num in self._selected_hooks:
            self._selected_hooks.remove(num)
            self._hook_buttons[num].configure(fg_color="#388E3C", hover_color="#1B5E20")
        elif len(self._selected_hooks) < max_count:
            self._selected_hooks.append(num)
            self._hook_buttons[num].configure(fg_color="#1565C0", hover_color="#0D47A1")
        else:
            # Substituir o primeiro selecionado pelo novo
            old = self._selected_hooks.pop(0)
            if old in self._hook_buttons:
                self._hook_buttons[old].configure(fg_color="#388E3C", hover_color="#1B5E20")
            self._selected_hooks.append(num)
            self._hook_buttons[num].configure(fg_color="#1565C0", hover_color="#0D47A1")

        # Habilitar confirmação quando quantidade atingida
        if len(self._selected_hooks) == max_count:
            self.btn_confirm.configure(state="normal")
            self.lbl_status.configure(
                text=f"✅ Ganchos selecionados: {self._selected_hooks}",
                text_color="#00FF88",
            )
        else:
            self.btn_confirm.configure(state="disabled")
            remaining = max_count - len(self._selected_hooks)
            self.lbl_status.configure(
                text=f"Selecione mais {remaining} gancho(s).",
                text_color="white",
            )

    # ------------------------------------------------------------------
    # Confirmação / auto-atribuição
    # ------------------------------------------------------------------

    def _confirm(self):
        self._complete(list(self._selected_hooks), False)

    def _auto_complete(self):
        """Chamada quando o timeout expira. Atribui o 1º gancho livre."""
        if self._completed:
            return
        auto_hooks: list = []
        try:
            for i in range(1, (self._total_hooks or 10) + 1):
                if i not in self._occupied_hooks:
                    auto_hooks = [i]
                    break
        except Exception:
            pass
        self._complete(auto_hooks, True)

    def _on_close_button(self):
        """Fechar via X = 0 capacetes."""
        self._complete([], False)

    def _complete(self, hooks: list, auto_assigned: bool):
        if self._completed:
            return
        self._completed = True
        try:
            self.on_complete(hooks, auto_assigned)
        finally:
            self.destroy()

    # ------------------------------------------------------------------
    # Contagem regressiva
    # ------------------------------------------------------------------

    def _tick(self):
        if self._completed:
            return
        self._time_left -= 1
        color = "orange" if self._time_left > 10 else "#FF4444"
        self.lbl_countdown.configure(
            text=f"⏳  Auto-atribuindo 1 gancho em {self._time_left}s ...",
            text_color=color,
        )
        if self._time_left <= 0:
            self._auto_complete()
        else:
            self.after(1000, self._tick)
