import json
import os
import sys
from core.auth_service import AuthService
from core.db_service import DBService
from ui.login_window import LoginWindow
from core.updater import GitHubUpdater

CURRENT_VERSION = "0.0.1"

def check_for_updates(config):
    # Use config for repo details if available, or defaults
    updater = GitHubUpdater(
        repo_owner="thepreiss", # Adjusted to confirmed user/org
        repo_name="ParaFatecAutomation",
        current_version=CURRENT_VERSION,
        github_token=config.get("githubToken")
    )
    
    found, latest, url = updater.check_for_updates()
    if found:
        print(f"New version {latest} available!")
        # In a real UI we'd show a dialog
        # For now, we simulate the path
        # updater.download_and_install(url)
    else:
        print(f"App is up to date (v{CURRENT_VERSION}).")

def resource_path(relative_path):
    """ Get absolute path to resource, works for dev and for PyInstaller """
    try:
        # PyInstaller creates a temp folder and stores path in _MEIPASS
        base_path = sys._MEIPASS
    except Exception:
        base_path = os.path.abspath(".")

    return os.path.join(base_path, relative_path)

# Ensure assets dir exists in dev
if not os.path.exists("assets"):
    os.makedirs("assets")

# Create default config.json if not present
def load_config():
    config_path = resource_path("config.json")
    if not os.path.exists(config_path):
        default_config = {
            "camera_1": {"name": "Entrance", "ip": "", "port": 80, "username": "admin", "password": ""},
            "camera_2": {"name": "Exit", "ip": "", "port": 80, "username": "admin", "password": ""},
            "firebaseConfig": {"apiKey": "YOUR_FIREBASE_API_KEY", "authDomain": "demo-smartparking.firebaseapp.com"}
        }
        # Only write if we are not frozen (otherwise the temp dir is meant to be immutable)
        if not getattr(sys, 'frozen', False):
            with open(config_path, "w") as f:
                json.dump(default_config, f, indent=4)
        return default_config
        
    with open(config_path, "r") as f:
        return json.load(f)

def run_app():
    print("Iniciando ParaFatec Automação...")
    config = load_config()
    
    # Check for updates
    check_for_updates(config)
    
    api_key = config.get("firebaseConfig", {}).get("apiKey", "")
    
    auth_service = AuthService(api_key=api_key)
    login_app = None

    # Callback to start the main UI
    def on_login_success():
        print(f"Login concluído. Ambiente de desenvolvimento: {auth_service.is_dev_env}")
        
        # Hide login window
        if login_app:
            login_app.withdraw()
            
        # Initialize Firebase Admin
        key_path = resource_path("firebase-adminsdk.json")
        db_service = DBService(key_path=key_path if os.path.exists(key_path) else None)
        
        # Determine the correct collections names
        mensalistas_col = auth_service.get_collection_name("mensalistas")
        registros_col = auth_service.get_collection_name("patio_diarias")
        auditoria_col = auth_service.get_collection_name("auditoria")
        print(f"Utilizando coleções: {mensalistas_col}, {registros_col}, {auditoria_col}")
        
        # Run main app window
        from ui.app_window import AppWindow
        app = AppWindow(auth_service, db_service, config, auditoria_col)
        
        # Set Icon
        icon_path = resource_path("assets/icon.ico")
        if os.path.exists(icon_path):
            app.after(200, lambda: app.iconbitmap(icon_path))
            
        app.protocol("WM_DELETE_WINDOW", lambda: sys.exit(0))
        app.mainloop()

    # Start with login
    login_app = LoginWindow(auth_service, on_login_success)
    icon_path = resource_path("assets/icon.ico")
    if os.path.exists(icon_path):
        login_app.after(200, lambda: login_app.iconbitmap(icon_path))
    login_app.mainloop()

if __name__ == "__main__":
    run_app()
