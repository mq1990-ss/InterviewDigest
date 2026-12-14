"""User-authorized, site-scoped export. Never print cookie values or key material."""
import base64
import ctypes
from ctypes import wintypes
import hashlib
from http.cookiejar import Cookie, MozillaCookieJar
import json
import os
from pathlib import Path
import sqlite3
import sys

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class Blob(ctypes.Structure):
    _fields_ = [('size', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_ubyte))]


def unprotect(data):
    buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    source = Blob(len(data), buffer)
    target = Blob()
    fn = ctypes.windll.crypt32.CryptUnprotectData
    fn.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                   ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    fn.restype = wintypes.BOOL
    if not fn(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise OSError('Windows could not unlock the authorized Chrome session')
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.cast(target.data, ctypes.c_void_p))


def main(site='colossus'):
    domain_name, credential_name = {
        'colossus': ('colossus.com', 'colossus_cookies.txt'),
        'tip': ('theinvestorspodcast.com', 'tip_cookies.txt'),
    }[site]
    root = Path(__file__).resolve().parents[1]
    destination = root / 'secrets' / credential_name
    if destination.exists():
        raise FileExistsError('Credential file already exists; refusing to overwrite')
    chrome = Path(os.environ['LOCALAPPDATA']) / 'Google/Chrome/User Data'
    with sqlite3.connect((chrome / 'Default/Network/Cookies').as_uri() + '?mode=ro', uri=True) as con:
        version = int(con.execute("SELECT value FROM meta WHERE key='version'").fetchone()[0])
        rows = con.execute(
            "SELECT host_key,name,path,is_secure,expires_utc,encrypted_value,is_httponly FROM cookies "
            "WHERE (host_key=? OR host_key LIKE ?) "
            "AND name GLOB 'wordpress_logged_in_*'", (domain_name, '%.' + domain_name)).fetchall()
    if not rows:
        raise ValueError('No login cookie is available for ' + domain_name)
    state = json.loads((chrome / 'Local State').read_text(encoding='utf-8'))
    wrapped = base64.b64decode(state['os_crypt']['encrypted_key'])
    if not wrapped.startswith(b'DPAPI'):
        raise ValueError('Unsupported browser key format')
    key = unprotect(wrapped[5:])
    jar = MozillaCookieJar(str(destination))
    for domain, name, path, secure, expires, encrypted, httponly in rows:
        if encrypted[:3] not in (b'v10', b'v11'):
            raise ValueError('Browser-managed export is required for this encryption format')
        value = AESGCM(key).decrypt(encrypted[3:15], encrypted[15:], None)
        if version >= 24:
            if value[:32] != hashlib.sha256(domain.encode()).digest():
                raise ValueError('Cookie host binding validation failed')
            value = value[32:]
        expiry = int(expires / 1000000 - 11644473600) if expires else None
        jar.set_cookie(Cookie(0, name, value.decode('utf-8'), None, False,
                              domain, domain.startswith('.'), domain.startswith('.'),
                              path, True, bool(secure), expiry, expiry is None,
                              None, None, {'HTTPOnly': ''} if httponly else {}, False))
    destination.parent.mkdir(exist_ok=True)
    jar.save(ignore_discard=True, ignore_expires=False)
    print(json.dumps({'exported_login_cookies': len(jar), 'destination': str(destination),
                      'analytics_cookies_exported': 0}))


if __name__ == '__main__':
    try:
        main('tip' if sys.argv[1:] == ['--tip'] else 'colossus')
    except Exception as exc:
        print(type(exc).__name__ + ': ' + str(exc), file=sys.stderr)
        raise SystemExit(1)
