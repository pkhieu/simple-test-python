import app as app_module


def client():
    app_module.app.config.update(TESTING=True)
    return app_module.app.test_client()


def test_root_returns_app_info():
    resp = client().get('/')
    assert resp.status_code == 200
    assert resp.get_json()['app_name'] == app_module.APP_NAME


def test_health_returns_ok():
    resp = client().get('/health')
    assert resp.status_code == 200
    assert resp.get_json()['status'] == 'ok'
