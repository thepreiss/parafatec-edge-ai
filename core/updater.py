import os
import sys
import requests
import subprocess
import shutil
from datetime import datetime

class GitHubUpdater:
    def __init__(self, repo_owner, repo_name, current_version, github_token=None):
        self.repo_owner = repo_owner
        self.repo_name = repo_name
        self.current_version = current_version
        self.github_token = github_token
        self.api_url = f"https://api.github.com/repos/{repo_owner}/{repo_name}/releases/latest"

    def check_for_updates(self):
        """
        Checks GitHub for a newer release.
        Returns (True, latest_version, asset_url) if an update is available, else (False, None, None).
        """
        headers = {}
        if self.github_token:
            headers["Authorization"] = f"token {self.github_token}"
            
        try:
            response = requests.get(self.api_url, headers=headers, timeout=10)
            response.raise_for_status()
            data = response.json()
            
            latest_version = data.get("tag_name", "").replace("v", "")
            if self._is_newer(latest_version, self.current_version):
                # Find the .zip or .exe asset
                assets = data.get("assets", [])
                for asset in assets:
                    if asset["name"].endswith(".zip") or asset["name"].endswith(".exe"):
                        return True, latest_version, asset["browser_download_url"]
            
            return False, latest_version, None
        except Exception as e:
            print(f"Update check failed: {e}")
            return False, None, None

    def _is_newer(self, latest, current):
        try:
            l_parts = [int(p) for p in latest.split(".")]
            c_parts = [int(p) for p in current.split(".")]
            return l_parts > c_parts
        except:
            return latest > current

    def download_and_install(self, url):
        """
        Downloads the update and prepares for restart.
        """
        print(f"Downloading update from {url}...")
        try:
            response = requests.get(url, stream=True)
            response.raise_for_status()
            
            temp_file = "update_package.zip" if url.endswith(".zip") else "update_new.exe"
            with open(temp_file, "wb") as f:
                shutil.copyfileobj(response.raw, f)
            
            print("Download complete. To complete the update, the application needs to restart.")
            # In a real scenario, we'd spawn a separate process to swap the files
            # For this MVP, we will guide the user or use a simple batch script
            self._create_updater_script(temp_file)
            return True
        except Exception as e:
            print(f"Download failed: {e}")
            return False

    def _create_updater_script(self, temp_file):
        """
        Creates a small .bat script to swap the executable after the app closes.
        """
        exe_path = sys.executable
        exe_name = os.path.basename(exe_path)
        
        script_content = f"""
@echo off
timeout /t 2 /nobreak > nul
if exist "{temp_file}" (
    move /y "{temp_file}" "{exe_path}"
    start "" "{exe_path}"
)
del "%~f0"
"""
        with open("apply_update.bat", "w") as f:
            f.write(script_content)
        
        # Run the script and exit
        subprocess.Popen(["apply_update.bat"], shell=True)
        sys.exit(0)
