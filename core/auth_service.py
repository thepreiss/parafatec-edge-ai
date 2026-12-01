import requests

class AuthService:
    def __init__(self, api_key):
        self.api_key = api_key
        self.id_token = None
        self.local_id = None
        self.email = None
        self.is_dev_env = False

    def login(self, email, password):
        """
        Logs into Firebase Auth via Identity Toolkit API.
        Returns (True, "Success") or (False, "Error message")
        """
        if not self.api_key or self.api_key == "YOUR_FIREBASE_API_KEY":
            return False, "Invalid Firebase API Key in configuration."

        url = f"https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key={self.api_key}"
        payload = {
            "email": email,
            "password": password,
            "returnSecureToken": True
        }

        try:
            response = requests.post(url, json=payload)
            response.raise_for_status()
            data = response.json()
            
            self.id_token = data.get("idToken")
            self.local_id = data.get("localId")
            self.email = data.get("email")
            
            # Determine environment: dev/test emails according to requirements
            email_lower = self.email.lower()
            if email_lower in ["a@a.com", "demo-google@example.com"] or "demo" in email_lower:
                self.is_dev_env = True
            else:
                self.is_dev_env = False
                
            return True, "Login successful"
        except requests.exceptions.HTTPError as e:
            try:
                error_msg = e.response.json().get('error', {}).get('message', str(e))
                return False, f"Login failed: {error_msg}"
            except ValueError:
                return False, f"Login failed: {str(e)}"
        except Exception as e:
            return False, f"Unexpected error: {str(e)}"

    def get_collection_name(self, base_collection):
        """
        Returns the appropriate collection name depending on whether it's dev or prod environment.
        e.g., base_collection="mensalistas" -> returns "mensalistas_demo" if is_dev_env else "mensalistas"
        """
        if self.is_dev_env:
            return f"{base_collection}_demo"
        return base_collection
