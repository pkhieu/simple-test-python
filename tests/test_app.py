import app as app_module


def client():
    app_module.app.config.update(TESTING=True)
    return app_module.app.test_client()


def test_root_returns_app_info():
    resp = client().get('/')
    assert resp.status_code == 200
    assert resp.get_json()['app_name'] == app_module.APP_NAME


def test_health_returns_ok_and_version():
    resp = client().get('/health')
    assert resp.status_code == 200
    body = resp.get_json()
    assert body['status'] == 'ok'
    assert body['version'] == app_module.APP_VERSION


def test_health_hides_host_details():
    body = client().get('/health').get_json()
    assert set(body) == {'status', 'version'}


def test_app_version_defaults_to_unknown(monkeypatch):
    import importlib
    monkeypatch.delenv('APP_VERSION', raising=False)
    assert importlib.reload(app_module).APP_VERSION == 'unknown'
    monkeypatch.setenv('APP_VERSION', '1.2.3')
    assert importlib.reload(app_module).APP_VERSION == '1.2.3'
