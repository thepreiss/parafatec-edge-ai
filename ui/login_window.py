import customtkinter as ctk

class LoginWindow(ctk.CTk):
    def __init__(self, auth_service, on_login_success):
        super().__init__()
        self.auth_service = auth_service
        self.on_login_success = on_login_success
        
        self.title("ParaFatec Automation - Login")
        self.geometry("400x480")
        self.resizable(False, False)
        
        # Center the window
        self.update_idletasks()
        width = self.winfo_width()
        height = self.winfo_height()
        x = (self.winfo_screenwidth() // 2) - (width // 2)
        y = (self.winfo_screenheight() // 2) - (height // 2)
        self.geometry('{}x{}+{}+{}'.format(width, height, x, y))

        # UI Setup
        self._setup_ui()

    def _setup_ui(self):
        self.grid_columnconfigure(0, weight=1)
        
        self.logo_label = ctk.CTkLabel(self, text="ParaFatec", font=ctk.CTkFont(size=30, weight="bold"))
        self.logo_label.grid(row=0, column=0, padx=20, pady=(60, 5))
        
        self.subtitle_label = ctk.CTkLabel(self, text="Sistema de Automação", font=ctk.CTkFont(size=14))
        self.subtitle_label.grid(row=1, column=0, padx=20, pady=(0, 30))
        
        self.email_entry = ctk.CTkEntry(self, placeholder_text="E-mail", width=250)
        self.email_entry.grid(row=2, column=0, padx=20, pady=(10, 10))
        
        self.password_entry = ctk.CTkEntry(self, placeholder_text="Senha", show="*", width=250)
        self.password_entry.grid(row=3, column=0, padx=20, pady=(10, 20))
        
        self.login_button = ctk.CTkButton(self, text="Entrar", command=self.handle_login, width=250)
        self.login_button.grid(row=4, column=0, padx=20, pady=10)
        
        self.status_label = ctk.CTkLabel(self, text="", text_color="red")
        self.status_label.grid(row=5, column=0, padx=20, pady=10)

    def handle_login(self):
        email = self.email_entry.get().strip()
        pwd = self.password_entry.get()
        
        if not email or not pwd:
            self.status_label.configure(text="Por favor, insira e-mail e senha")
            return
            
        self.status_label.configure(text="Autenticando...", text_color="gray")
        self.update_idletasks()
        
        success, msg = self.auth_service.login(email, pwd)
        if success:
            self.status_label.configure(text="Login realizado! Iniciando sistema...", text_color="green")
            self.update_idletasks()
            self.after(800, self.finish_login)
        else:
            self.status_label.configure(text=msg, text_color="red")
            
    def finish_login(self):
        self.on_login_success()
        self.destroy()
