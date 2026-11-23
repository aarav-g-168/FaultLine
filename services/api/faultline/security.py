import hashlib
import secrets
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import HTTPException
from pwdlib import PasswordHash
from sqlalchemy import delete

from .models import AuditEvent, AuthBucket, RefreshToken, SessionFamily, new_id, now
from .schemas import Tokens, UserOut

passwords = PasswordHash.recommended()
DUMMY_HASH = passwords.hash(secrets.token_urlsafe(32))


def digest(token: str):
    return hashlib.sha256(token.encode()).hexdigest()


def audit(db, actor_id, action, target_id, workspace_id=None):
    db.add(AuditEvent(actor_id=actor_id, action=action, target_id=target_id, workspace_id=workspace_id))


def throttle(db, settings, category, value):
    # Atomic shared-DB counter, not a per-process limiter. Never trust forwarded IP headers.
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert

    window = now() // settings.auth_rate_window_seconds
    key = digest(category + ':' + value)
    insert = sqlite_insert if db.bind.dialect.name == 'sqlite' else pg_insert
    statement = insert(AuthBucket).values(key=key, window=window, count=1)
    count = db.scalar(
        statement.on_conflict_do_update(
            index_elements=['key', 'window'],
            set_={'count': AuthBucket.count + 1},
        ).returning(AuthBucket.count)
    )
    db.execute(delete(AuthBucket).where(AuthBucket.window < window - 1))
    db.commit()
    if count > settings.auth_rate_limit:
        raise HTTPException(
            429,
            'Too many attempts. Try again shortly.',
            headers={'Retry-After': str(settings.auth_rate_window_seconds)},
        )


def issue(db, user, family, settings):
    raw = secrets.token_urlsafe(48)
    db.add(RefreshToken(digest=digest(raw), family_id=family.id))
    issued = datetime.now(timezone.utc)
    access = jwt.encode(
        {
            'sub': user.id,
            'sid': family.id,
            'jti': new_id(),
            'type': 'access',
            'iat': issued,
            'exp': issued + timedelta(minutes=settings.access_minutes),
            'iss': settings.jwt_issuer,
            'aud': settings.jwt_audience,
        },
        settings.jwt_secret,
        algorithm='HS256',
    )
    return Tokens(
        access_token=access,
        refresh_token=raw,
        expires_in=settings.access_minutes * 60,
        user=UserOut.model_validate(user),
    )


def new_session(db, user, settings):
    family = SessionFamily(user_id=user.id, expires_at=now() + settings.refresh_days * 86400)
    db.add(family)
    db.flush()
    return issue(db, user, family, settings)
