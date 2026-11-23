import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from faultline.config import Settings
from faultline.main import create_app

API_DIR = Path(__file__).parents[1]


@pytest.fixture
def settings(tmp_path):
    return Settings(
        _env_file=None,
        app_env='test',
        jwt_secret='test-only-key-' + 'x' * 40,
        database_url=os.environ.get('TEST_DATABASE_URL', f'sqlite:///{tmp_path / "test.db"}'),
        auth_rate_limit=10000,
    )


@pytest.fixture
def app(settings):
    config = Config(str(API_DIR / 'alembic.ini'))
    config.attributes['database_url'] = settings.database_url
    command.upgrade(config, 'head')
    app = create_app(settings)
    yield app
    app.state.engine.dispose()
    command.downgrade(config, 'base')


@pytest.fixture
def client(app):
    with TestClient(app) as client:
        yield client


def register(client, email='owner@example.com'):
    result = client.post(
        '/auth/register', json={'email': email, 'name': 'Alex', 'password': 'correct horse battery staple'}
    )
    assert result.status_code == 201, result.text
    return result.json()


def headers(tokens):
    return {'Authorization': 'Bearer ' + tokens['access_token']}
