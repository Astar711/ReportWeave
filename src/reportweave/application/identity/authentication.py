from datetime import timedelta

from reportweave.domain.auth import AuthenticationError, AuthenticatedUser, LoginResult, PasswordChangeRequired
from reportweave.domain.users import UserStatus
from reportweave.infrastructure.database.connection import Database
from reportweave.infrastructure.database.repositories.auth_sessions import AuthSessionRepository
from reportweave.infrastructure.database.repositories.users import UserRepository
from reportweave.infrastructure.security.passwords import hash_password, needs_rehash, verify_password
from reportweave.infrastructure.security.tokens import generate_token, hash_token


class Authentication:
    """服务端登录会话，默认八小时绝对有效期。"""

    def __init__(self, db: Database, ttl: timedelta = timedelta(hours=8)):
        """允许部署方调整有效期，拒绝无效配置。"""
        if ttl <= timedelta(0):
            raise ValueError("有效期必须大于零")
        self.db = db
        self.ttl = ttl

    def login(self, username: str, password: str) -> LoginResult:
        """先释放读取连接，再做昂贵校验，最后锁定账户并签发。"""
        with self.db.sessions() as session:
            credentials = UserRepository(session).get_credentials(username)
        encoded = credentials.password_hash.get_secret_value() if credentials else None
        if not verify_password(encoded, password) or not credentials or credentials.status != UserStatus.ACTIVE:
            raise AuthenticationError("用户名或密码错误")
        upgraded = hash_password(password) if needs_rehash(encoded) else None
        token = generate_token()
        with self.db.sessions.begin() as session:
            users = UserRepository(session)
            row = users.lock(credentials.id)
            # 防止密码校验期间发生重置或禁用。
            if not row or row.status != UserStatus.ACTIVE or row.password_hash != encoded:
                raise AuthenticationError("用户名或密码错误")
            if upgraded:
                users.update_password_hash(row.id, upgraded, must_change=row.must_change_password)
            users.update_last_login(row.id)
            login = AuthSessionRepository(session).create(row.id, hash_token(token), self.ttl)
            return LoginResult(token=token, expires_at=login.expires_at,
                               must_change_password=row.must_change_password)

    def authenticate(self, token: str) -> AuthenticatedUser:
        """只为有效且已完成首次改密的账户返回业务身份。"""
        with self.db.sessions() as session:
            return self.authenticate_in(session, token)

    @staticmethod
    def authenticate_in(session, token: str) -> AuthenticatedUser:
        """在授权服务已有的事务中校验同一登录，避免额外借用连接。"""
        from reportweave.infrastructure.database.repositories.auth_sessions import login_key
        identity = AuthSessionRepository(session).resolve_identity(login_key(token))
        if identity is None:
            raise AuthenticationError("登录已失效")
        user_id, must_change = identity
        if must_change:
            raise PasswordChangeRequired("请先修改密码")
        return AuthenticatedUser(user_id=user_id)

    def logout(self, token: str) -> None:
        """仅撤销本次登录，不影响其他设备。"""
        with self.db.sessions.begin() as session:
            AuthSessionRepository(session).revoke(hash_token(token))

    def change_password(self, token: str, old_password: str, new_password: str) -> None:
        """临时及正式会话均可改密，成功后所有设备重新登录。"""
        digest = hash_token(token)
        with self.db.sessions() as session:
            login = AuthSessionRepository(session).get_active_session(digest)
            user = UserRepository(session).get_by_id(login.user_id) if login else None
            if not user or user.status != UserStatus.ACTIVE:
                raise AuthenticationError("登录已失效")
            credentials = UserRepository(session).get_credentials(user.username)
        if not credentials or not verify_password(credentials.password_hash.get_secret_value(), old_password):
            raise AuthenticationError("当前密码错误")
        if old_password == new_password:
            raise ValueError("新密码不能与原密码相同")
        encoded = hash_password(new_password)
        with self.db.sessions.begin() as session:
            users = UserRepository(session)
            sessions = AuthSessionRepository(session)
            row = users.lock(user.id)
            # 先锁账户，再重新检查会话，退出、重置和禁用均可中止本次修改。
            if (not row or row.status != UserStatus.ACTIVE
                    or row.password_hash != credentials.password_hash.get_secret_value()
                    or not sessions.get_active_session(digest, lock=True)):
                raise AuthenticationError("登录已失效")
            users.update_password_hash(user.id, encoded, must_change=False)
            sessions.revoke_all(user.id)
