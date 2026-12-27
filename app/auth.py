"""Local classroom accounts, password hashes and expiring access tokens."""
import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from .store import connect, log, utc_now

ROLES = {'admin': '管理员', 'forecaster': '预报员', 'reviewer': '审核员', 'viewer': '只读用户'}
# Explicit local-demo credentials; deployments should set their own before initialization.
DEMO_PASSWORDS = {role: f'QH-{role}-2026' for role in ROLES}
bearer = HTTPBearer(auto_error=False)


def password_hash(password, salt):
    return hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), 260_000).hex()


def seed_users(conn):
    for role, default in DEMO_PASSWORDS.items():
        if not conn.execute('SELECT 1 FROM users WHERE username=?', (role,)).fetchone():
            password = os.environ.get(f'QINGHE_{role.upper()}_PASSWORD', default)
            if len(password) < 10:
                raise ValueError('账号密码至少需要 10 个字符')
            salt = secrets.token_hex(16)
            conn.execute('INSERT INTO users(username,role,salt,password_hash) VALUES(?,?,?,?)',
                         (role, role, salt, password_hash(password, salt)))


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def login(conn, username, password):
    row = conn.execute('SELECT * FROM users WHERE username=?', (username,)).fetchone()
    # Always perform password hashing, even for unknown accounts.
    salt = row['salt'] if row else '0' * 32
    check = password_hash(password, salt)
    if row is None or not hmac.compare_digest(check, row['password_hash']):
        raise HTTPException(401, '账号或密码错误', headers={'WWW-Authenticate':'Bearer'})
    token = secrets.token_urlsafe(32)
    expiry = (datetime.now(timezone.utc) + timedelta(hours=8)).isoformat(timespec='seconds')
    conn.execute('DELETE FROM sessions WHERE expires_at<=?', (utc_now(),))
    conn.execute('INSERT INTO sessions(token_hash,username,expires_at) VALUES(?,?,?)',
                 (token_hash(token), username, expiry))
    log(conn, username, 'login', 'user', None)
    return {'access_token':token, 'token_type':'bearer', 'username':username,
            'role':row['role'], 'expires_at':expiry}


def authenticated(request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
    if credentials is None:
        raise HTTPException(401, '请先登录', headers={'WWW-Authenticate':'Bearer'})
    with connect(request.app.state.db_path) as conn:
        row = conn.execute('''SELECT u.username,u.role FROM sessions s JOIN users u ON s.username=u.username
                              WHERE s.token_hash=? AND s.expires_at>?''',
                           (token_hash(credentials.credentials), utc_now())).fetchone()
    if not row:
        raise HTTPException(401, '登录已失效，请重新登录', headers={'WWW-Authenticate':'Bearer'})
    return dict(row)


def require_roles(*roles):
    def dependency(user=Depends(authenticated)):
        if user['role'] not in roles:
            raise HTTPException(403, '当前角色没有此操作权限')
        return user['username']
    return dependency
