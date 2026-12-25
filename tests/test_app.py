import app as app_module


def client():
    app_module.app.config.update(TESTING=True)
    return app_module.app.test_client()


def test_root_returns_app_name():
    body = client().get('/').get_json()
    assert body['app_name'] == 'flask'


def test_health_returns_ok_and_version(monkeypatch):
    monkeypatch.setenv('APP_VERSION', '1.2.3')
    body = client().get('/health').get_json()
    assert body == {'status': 'ok', 'version': '1.2.3'}
