from datetime import datetime, timedelta, timezone

import jwt
import pytest
from conftest import headers, register
from faultline.models import RefreshToken, SessionFamily, User, now
from sqlalchemy import select


def test_registration_login_and_secret_storage(client, app):
    tokens = register(client, 'Alex@EXAMPLE.com')
    assert tokens['user']['email'] == 'alex@example.com'
    assert 'password' not in str(tokens)
    with app.state.sessions() as db:
        user = db.scalar(select(User))
        assert user.password_hash.startswith('$argon2id$')
        assert db.scalar(select(RefreshToken)).digest != tokens['refresh_token']
    assert client.get('/auth/me', headers=headers(tokens)).json()['id'] == tokens['user']['id']
    assert (
        client.post('/auth/login', json={'email': 'alex@example.com', 'password': 'wrong'}).status_code == 401
    )
    assert (
        client.post(
            '/auth/login', json={'email': 'alex@example.com', 'password': 'correct horse battery staple'}
        ).status_code
        == 200
    )
    assert (
        client.post(
            '/auth/register',
            json={'email': 'alex@example.com', 'password': 'correct horse battery staple', 'name': 'B'},
        ).status_code
        == 409
    )


@pytest.mark.parametrize(
    'body',
    [
        {'email': 'invalid', 'password': 'a' * 12, 'name': 'A'},
        {'email': 'a@example.com', 'password': 'short', 'name': 'A'},
        {'email': 'a@example.com', 'password': 'a' * 12, 'name': '   '},
        {'email': 'a@example.com', 'password': 'a' * 12, 'name': 'A', 'role': 'owner'},
    ],
)
def test_registration_validation(client, body):
    assert client.post('/auth/register', json=body).status_code == 422


@pytest.mark.parametrize('password,expected', [('a' * 7, 422), ('a' * 8, 201)])
def test_password_minimum_boundary(client, password, expected):
    response = client.post(
        '/auth/register', json={'email': 'boundary@example.com', 'name': 'A', 'password': password}
    )
    assert response.status_code == expected
    if expected == 201:
        assert client.post(
            '/auth/login', json={'email': 'boundary@example.com', 'password': password}
        ).status_code == 200


def test_rotation_reuse_revokes_entire_family(client):
    first = register(client)
    rotated = client.post('/auth/refresh', json={'refresh_token': first['refresh_token']})
    assert rotated.status_code == 200
    second = rotated.json()
    assert second['refresh_token'] != first['refresh_token']
    assert client.post('/auth/refresh', json={'refresh_token': first['refresh_token']}).status_code == 401
    assert client.get('/auth/me', headers=headers(second)).status_code == 401
    assert client.post('/auth/refresh', json={'refresh_token': second['refresh_token']}).status_code == 401


def test_logout_revokes_access_and_refresh(client):
    tokens = register(client)
    assert client.post('/auth/logout', json={'refresh_token': tokens['refresh_token']}).status_code == 204
    assert client.get('/auth/me', headers=headers(tokens)).status_code == 401
    assert client.post('/auth/refresh', json={'refresh_token': tokens['refresh_token']}).status_code == 401
    assert client.post('/auth/logout', json={'refresh_token': tokens['refresh_token']}).status_code == 204


def test_expired_refresh_session(client, app):
    tokens = register(client)
    with app.state.sessions() as db:
        db.scalar(select(SessionFamily)).expires_at = now() - 1
        db.commit()
    assert client.get('/auth/me', headers=headers(tokens)).status_code == 401
    assert client.post('/auth/refresh', json={'refresh_token': tokens['refresh_token']}).status_code == 401


@pytest.mark.parametrize('mutation', ['expired', 'audience', 'issuer', 'type', 'signature', 'missing_jti'])
def test_invalid_access_tokens(client, settings, mutation):
    tokens = register(client)
    claims = jwt.decode(
        tokens['access_token'], settings.jwt_secret, algorithms=['HS256'], audience=settings.jwt_audience
    )
    key = settings.jwt_secret
    if mutation == 'expired':
        claims['exp'] = datetime.now(timezone.utc) - timedelta(minutes=1)
    elif mutation == 'audience':
        claims['aud'] = 'other'
    elif mutation == 'issuer':
        claims['iss'] = 'other'
    elif mutation == 'type':
        claims['type'] = 'refresh'
    elif mutation == 'signature':
        key = 'another-key-' + 'x' * 40
    else:
        claims.pop('jti')
    bad = jwt.encode(claims, key, algorithm='HS256')
    assert client.get('/auth/me', headers={'Authorization': 'Bearer ' + bad}).status_code == 401


def test_login_throttling_shared_database(client, settings):
    # Separate API processes still share counters. Include known and unknown accounts.
    from fastapi.testclient import TestClient
    from faultline.main import create_app

    settings.auth_rate_limit = 2
    second_app = create_app(settings)
    with TestClient(second_app) as second:
        body = {'email': 'unknown@example.com', 'password': 'wrong'}
        assert client.post('/auth/login', json=body).status_code == 401
        assert second.post('/auth/login', json=body).status_code == 401
        result = client.post('/auth/login', json=body)
        assert result.status_code == 429
        assert 'Retry-After' in result.headers
    second_app.state.engine.dispose()


def test_unauthenticated_requests_and_headers(client):
    assert client.get('/workspaces').status_code == 401
    response = client.get('/health/ready')
    assert response.status_code == 200
    assert response.headers['cache-control'] == 'no-store'
