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


def test_root_hides_host_details_by_default(monkeypatch):
    monkeypatch.delenv('EXPOSE_HOST_INFO', raising=False)
    body = client().get('/').get_json()
    assert set(body) == {'app_name', 'port'}


def test_root_shows_host_details_when_enabled(monkeypatch):
    monkeypatch.setenv('EXPOSE_HOST_INFO', 'true')
    body = client().get('/').get_json()
    assert {'host_name', 'ip', 'home_dir', 'host'} <= set(body)
