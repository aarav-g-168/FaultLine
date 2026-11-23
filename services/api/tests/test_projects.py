from concurrent.futures import ThreadPoolExecutor

from conftest import headers, register
from fastapi.testclient import TestClient
from faultline.main import create_app


def setup_project(client):
    owner = register(client)
    workspace = client.post('/workspaces', headers=headers(owner), json={'name': 'Northstar'}).json()
    project = client.post(
        f'/workspaces/{workspace["id"]}/projects', headers=headers(owner), json={'name': 'Checkout'}
    ).json()
    return owner, workspace, project


def test_scope_grants_and_revocation(client):
    owner, workspace, project = setup_project(client)
    other = register(client, 'other@example.com')
    own, outsider = headers(owner), headers(other)
    wid, pid, uid = workspace['id'], project['id'], other['user']['id']
    assert client.get('/workspaces', headers=outsider).json() == []
    assert client.get(f'/projects/{pid}', headers=outsider).status_code == 404
    assert client.get(f'/workspaces/{wid}/projects', headers=outsider).status_code == 404
    assert (
        client.post(
            f'/workspaces/{wid}/members', headers=own, json={'email': 'other@example.com'}
        ).status_code
        == 201
    )
    assert client.get(f'/workspaces/{wid}/projects', headers=outsider).json() == []
    assert (
        client.post(f'/workspaces/{wid}/projects', headers=outsider, json={'name': 'Forbidden'}).status_code
        == 403
    )
    assert (
        client.put(f'/projects/{pid}/grants/{uid}', headers=own, json={'role': 'viewer'}).status_code == 200
    )
    assert client.get(f'/projects/{pid}', headers=outsider).json()['role'] == 'viewer'
    assert (
        client.post(f'/projects/{pid}/environments', headers=outsider, json={'name': 'staging'}).status_code
        == 403
    )
    assert client.get(f'/workspaces/{wid}/members', headers=outsider).status_code == 403
    assert (
        client.put(f'/projects/{pid}/grants/{uid}', headers=outsider, json={'role': 'maintainer'}).status_code
        == 403
    )
    assert (
        client.put(f'/projects/{pid}/grants/{uid}', headers=own, json={'role': 'maintainer'}).status_code
        == 200
    )
    assert (
        client.post(f'/projects/{pid}/environments', headers=outsider, json={'name': 'staging'}).status_code
        == 201
    )
    assert client.delete(f'/projects/{pid}/grants/{uid}', headers=own).status_code == 204
    assert client.get(f'/projects/{pid}', headers=outsider).status_code == 404
    assert client.get(f'/projects/{pid}/environments', headers=outsider).status_code == 404
    assert client.get(f'/workspaces/{wid}/audit', headers=outsider).status_code == 403
    actions = [event['action'] for event in client.get(f'/workspaces/{wid}/audit', headers=own).json()]
    assert 'project.grant.revoke' in actions


def test_membership_removal_clears_grants_and_owner_is_protected(client):
    owner, workspace, project = setup_project(client)
    other = register(client, 'member@example.com')
    wid, pid, uid = workspace['id'], project['id'], other['user']['id']
    own = headers(owner)
    client.post(f'/workspaces/{wid}/members', headers=own, json={'email': 'member@example.com'})
    client.put(f'/projects/{pid}/grants/{uid}', headers=own, json={'role': 'viewer'})
    assert client.delete(f'/workspaces/{wid}/members/{owner["user"]["id"]}', headers=own).status_code == 403
    assert client.delete(f'/workspaces/{wid}/members/{uid}', headers=own).status_code == 204
    client.post(f'/workspaces/{wid}/members', headers=own, json={'email': 'member@example.com'})
    assert client.get(f'/projects/{pid}', headers=headers(other)).status_code == 404


def test_projects_persist_after_api_restart(client, settings):
    owner, workspace, project = setup_project(client)
    restarted = create_app(settings)
    with TestClient(restarted) as new_client:
        assert new_client.get('/workspaces', headers=headers(owner)).json()[0]['id'] == workspace['id']
        assert (
            new_client.get(f'/projects/{project["id"]}', headers=headers(owner)).json()['name'] == 'Checkout'
        )
        assert (
            new_client.get(f'/projects/{project["id"]}/environments', headers=headers(owner)).json()[0][
                'name'
            ]
            == 'production'
        )
    restarted.state.engine.dispose()


def test_cross_workspace_grants_duplicate_names_and_audit(client):
    owner, workspace, project = setup_project(client)
    other = register(client, 'other@example.com')
    own = headers(owner)
    assert (
        client.put(
            f'/projects/{project["id"]}/grants/{other["user"]["id"]}', headers=own, json={'role': 'viewer'}
        ).status_code
        == 404
    )
    assert (
        client.post(
            f'/workspaces/{workspace["id"]}/projects', headers=own, json={'name': 'Checkout'}
        ).status_code
        == 409
    )
    assert (
        client.post(
            f'/projects/{project["id"]}/environments', headers=own, json={'name': 'production'}
        ).status_code
        == 409
    )


def test_concurrent_refresh_reuse_revokes_family(client, app, settings):
    import pytest

    if not settings.database_url.startswith('postgresql'):
        pytest.skip('Row-lock concurrency tested against PostgreSQL in CI')
    tokens = register(client)

    def refresh(_):
        with TestClient(app) as concurrent:
            return concurrent.post('/auth/refresh', json={'refresh_token': tokens['refresh_token']})

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(refresh, range(2)))
    assert sorted(result.status_code for result in results) == [200, 401]
    winner = next(result.json() for result in results if result.status_code == 200)
    assert client.get('/auth/me', headers=headers(winner)).status_code == 401
