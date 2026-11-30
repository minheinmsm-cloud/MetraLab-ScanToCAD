"""Live chat over Firebase (email/password login + Realtime Database), using only the REST API.

Two logged-in users chat in a private room derived from both email addresses. No Tk code here,
so it can be tested on its own.
"""
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

# The developer can bake these in once; users can also paste them in the chat settings (gear button).
FIREBASE_API_KEY = ""      # Firebase console > Project settings > Web API Key
FIREBASE_DB_URL = ""       # e.g. https://myproject-default-rtdb.asia-southeast1.firebasedatabase.app

AUTH_BASE = "https://identitytoolkit.googleapis.com/v1"
TOKEN_URL = "https://securetoken.googleapis.com/v1/token"

FRIENDLY = {
    "EMAIL_EXISTS": "That email already has an account - use Log in.",
    "EMAIL_NOT_FOUND": "No account with that email - use Sign up.",
    "INVALID_PASSWORD": "Wrong password.",
    "INVALID_LOGIN_CREDENTIALS": "Wrong email or password.",
    "WEAK_PASSWORD": "Password must be at least 6 characters.",
    "INVALID_EMAIL": "That email address is not valid.",
    "MISSING_PASSWORD": "Please enter a password.",
    "USER_DISABLED": "This account has been disabled.",
    "TOO_MANY_ATTEMPTS_TRY_LATER": "Too many attempts - wait a few minutes and try again.",
    "OPERATION_NOT_ALLOWED": "Email/password sign-in is not enabled in the Firebase project.",
    "Permission denied": "The database refused access (check the Firebase rules).",
}


class ChatError(Exception):
    def __init__(self, msg, status=0):
        super().__init__(msg)
        self.status = status


def friendly(code):
    code = str(code)
    for k, v in FRIENDLY.items():
        if code.startswith(k):
            return v
    return code


def _enc(email):
    e = (email or "").strip().lower()
    if not re.fullmatch(r"[^@\s/\\#$\[\]|]+@[^@\s/\\#$\[\]|.]+(\.[^@\s/\\#$\[\]|.]+)+", e):
        raise ChatError("Please enter a valid email address.")
    return e.replace(".", ",")          # '.' is not allowed in Firebase keys


def room_for(a, b):
    """Private room id for two emails: '|a|b|' (sorted, '.' -> ',') - same for both people."""
    return "|" + "|".join(sorted([_enc(a), _enc(b)])) + "|"


def _http(url, data=None, form=False, timeout=20):
    body, headers = None, {}
    if data is not None:
        if form:
            body, headers["Content-Type"] = urllib.parse.urlencode(data).encode(), "application/x-www-form-urlencoded"
        else:
            body, headers["Content-Type"] = json.dumps(data).encode(), "application/json"
    req = urllib.request.Request(url, data=body, headers=headers, method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8")
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        try:
            j = json.loads(e.read().decode("utf-8", "replace"))
        except ValueError:
            j = {}
        err = j.get("error") if isinstance(j, dict) else None
        msg = (err.get("message") if isinstance(err, dict) else err) or e.reason
        raise ChatError(friendly(msg), e.code) from None
    except urllib.error.URLError as e:
        raise ChatError(f"Cannot reach the server: {e.reason}") from None


class Client:
    def __init__(self, api_key, db_url, auth_base=AUTH_BASE, token_url=TOKEN_URL):
        if not api_key or not db_url:
            raise ChatError("Live chat isn't set up: open the gear button and enter the Firebase "
                            "API key and database URL.")
        self.key, self.db = api_key, db_url.rstrip("/")
        self.auth_base, self.token_url = auth_base, token_url
        self.email = self.uid = self.id_token = self.refresh_token = None
        self.exp = 0.0

    # ---- accounts
    def _auth(self, endpoint, payload):
        return _http(f"{self.auth_base}/{endpoint}?key={urllib.parse.quote(self.key)}", payload)

    def _store(self, d, email):
        self.id_token, self.refresh_token, self.uid = d["idToken"], d["refreshToken"], d["localId"]
        self.email = (d.get("email") or email).strip().lower()
        self.exp = time.time() + int(d.get("expiresIn", 3600))

    def sign_up(self, email, password):
        email = email.strip()
        _enc(email)
        self._store(self._auth("accounts:signUp", {"email": email, "password": password,
                                                   "returnSecureToken": True}), email)

    def sign_in(self, email, password):
        email = email.strip()
        _enc(email)
        self._store(self._auth("accounts:signInWithPassword", {"email": email, "password": password,
                                                               "returnSecureToken": True}), email)

    def reset_password(self, email):
        _enc(email)
        self._auth("accounts:sendOobCode", {"requestType": "PASSWORD_RESET", "email": email.strip()})

    def _token(self, force=False):
        if not self.id_token:
            raise ChatError("Not logged in.")
        if force or time.time() > self.exp - 60:       # ID tokens last about an hour
            d = _http(f"{self.token_url}?key={urllib.parse.quote(self.key)}",
                      {"grant_type": "refresh_token", "refresh_token": self.refresh_token}, form=True)
            self.id_token = d["id_token"]
            self.refresh_token = d.get("refresh_token", self.refresh_token)
            self.exp = time.time() + int(d.get("expires_in", 3600))
        return self.id_token

    # ---- database
    def _db(self, path, params=None, data=None):
        for attempt in (0, 1):
            q = urllib.parse.urlencode({"auth": self._token(force=attempt == 1), **(params or {})})
            try:
                return _http(f"{self.db}/{path}.json?{q}", data)
            except ChatError as e:
                if e.status == 401 and attempt == 0:   # token may have just expired: refresh once
                    continue
                raise

    def send(self, room, text):
        path = "rooms/" + urllib.parse.quote(room, safe="") + "/messages"
        res = self._db(path, data={"from": self.email, "text": text[:2000], "ts": {".sv": "timestamp"}})
        return res["name"]

    def fetch(self, room, after=None, limit=50):
        """Messages newer than push-key `after` (or the last `limit` if None), oldest first."""
        path = "rooms/" + urllib.parse.quote(room, safe="") + "/messages"
        params = {"orderBy": '"$key"'}
        if after:
            params["startAt"] = json.dumps(after)
        else:
            params["limitToLast"] = str(limit)
        data = self._db(path, params)
        out = []
        if isinstance(data, dict):
            for k in sorted(data):
                v = data[k]
                if (not after or k > after) and isinstance(v, dict) and "text" in v:
                    out.append({"key": k, **v})
        return out
