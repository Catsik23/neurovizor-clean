import os
import threading
import requests

SUPABASE_URL = os.environ.get('SUPABASE_URL')
SUPABASE_KEY = os.environ.get('SUPABASE_KEY')

if not SUPABASE_URL or not SUPABASE_KEY:
    raise RuntimeError('SUPABASE_URL and SUPABASE_KEY must be set in environment')

# Per-greenlet HTTP-сессия с keep-alive (requests.Session не thread-safe; под gevent threading.local = greenlet-local)
_thread_local = threading.local()

def _get_session():
    sess = getattr(_thread_local, 'session', None)
    if sess is None:
        from requests.adapters import HTTPAdapter
        from urllib3.util.retry import Retry
        sess = requests.Session()
        adapter = HTTPAdapter(
            pool_connections=10,
            pool_maxsize=20,
            max_retries=Retry(
                total=3,
                connect=2,
                read=2,
                backoff_factor=0.5,
                status_forcelist=[429, 500, 502, 503, 504],
                allowed_methods=["GET", "POST", "PATCH", "DELETE"]
            )
        )
        sess.mount('https://', adapter)
        _thread_local.session = sess
    return sess

def _headers(prefer="return=minimal"):
    return {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type": "application/json",
        "Prefer": prefer
    }

def supabase_get(endpoint, params=None):
    url = f"{SUPABASE_URL}/rest/v1/{endpoint}"
    return _get_session().get(url, headers=_headers(), params=params, timeout=20)

def supabase_post(endpoint, json_data, prefer="return=minimal"):
    url = f"{SUPABASE_URL}/rest/v1/{endpoint}"
    return _get_session().post(url, headers=_headers(prefer), json=json_data, timeout=20)

def supabase_patch(endpoint, params=None, json_data=None, prefer="return=minimal"):
    url = f"{SUPABASE_URL}/rest/v1/{endpoint}"
    return _get_session().patch(url, headers=_headers(prefer), params=params, json=json_data, timeout=20)

def supabase_delete(endpoint, params=None):
    url = f"{SUPABASE_URL}/rest/v1/{endpoint}"
    return _get_session().delete(url, headers=_headers(), params=params, timeout=20)

def supabase_rpc(function_name, json_data):
    url = f"{SUPABASE_URL}/rest/v1/rpc/{function_name}"
    return _get_session().post(url, headers=_headers(), json=json_data, timeout=20)

# Совместимость со старым кодом
from supabase import create_client

# Ленивый singleton-клиент: создаётся один раз на процесс.
_client = None
_client_lock = threading.Lock()

def get_supabase():
    """Возвращает общий клиент Supabase (создаётся один раз на процесс)."""
    global _client
    if _client is None:
        with _client_lock:
            if _client is None:
                _client = create_client(SUPABASE_URL, SUPABASE_KEY)
    return _client

def reset_supabase():
    """Сбрасывает кэшированный клиент (создастся заново при следующем вызове)."""
    global _client
    with _client_lock:
        _client = None
    return get_supabase()
