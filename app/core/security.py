"""Cookie de sesión firmada y límite de peticiones."""

import math
import time
import uuid

from itsdangerous import BadSignature, TimestampSigner
from limits import RateLimitItem, parse_many
from limits.storage import MemoryStorage
from limits.strategies import MovingWindowRateLimiter

SESSION_COOKIE = "aic_session"
SESSION_MAX_AGE = 7 * 24 * 3600


def _signer(secret: str) -> TimestampSigner:
    return TimestampSigner(secret, salt=SESSION_COOKIE)


def sign_session(session_id: uuid.UUID, secret: str) -> str:
    return _signer(secret).sign(str(session_id)).decode()


def read_session(value: str | None, secret: str) -> uuid.UUID | None:
    """None si no hay cookie, la firma no es válida o ha caducado."""
    if not value or not secret:
        return None
    try:
        raw = _signer(secret).unsign(value, max_age=SESSION_MAX_AGE)
        return uuid.UUID(raw.decode())
    except (BadSignature, ValueError):
        return None


def session_cookie(value: str, max_age: int, production: bool) -> str:
    """Cabecera Set-Cookie.

    Se escribe a mano porque Starlette solo admite `Partitioned` con Python 3.14 y la
    imagen de producción usa 3.12.
    """
    attributes = [
        f"{SESSION_COOKIE}={value}",
        f"Max-Age={max_age}",
        "Path=/",
        "HttpOnly",
    ]
    if production:  # el frontend está en otro dominio
        attributes += ["Secure", "SameSite=None", "Partitioned"]
    else:
        attributes.append("SameSite=Lax")
    return "; ".join(attributes)


class RateLimiter:
    """Ventana deslizante en memoria: hay una sola instancia en Render."""

    def __init__(self, per_session: str, per_ip: str, global_: str) -> None:
        self._limiter = MovingWindowRateLimiter(MemoryStorage())
        self._rules: dict[str, list[RateLimitItem]] = {
            "session": parse_many(per_session),
            "ip": parse_many(per_ip),
            "global": parse_many(global_),
        }

    def hit(self, session_key: str, ip: str) -> int | None:
        """Segundos que hay que esperar, o None si la petición entra (y se cuenta)."""
        keys = {"session": session_key, "ip": ip, "global": "all"}
        checks = [
            (rule, (scope, keys[scope]))
            for scope, rules in self._rules.items()
            for rule in rules
        ]
        # Primero se comprueban todos: una petición rechazada no gasta cupo.
        for rule, key in checks:
            if not self._limiter.test(rule, *key):
                reset = self._limiter.get_window_stats(rule, *key).reset_time
                return max(1, math.ceil(reset - time.time()))
        for rule, key in checks:
            self._limiter.hit(rule, *key)
        return None
