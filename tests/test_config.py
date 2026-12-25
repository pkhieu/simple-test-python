from config import load_settings


def test_defaults():
    s = load_settings({})
    assert s.app_name == 'flask'
    assert s.port == 8080
    assert s.app_version == 'unknown'


def test_reads_env():
    s = load_settings({'OPENSHIFT_PYTHON_PORT': '9090', 'APP_VERSION': '2.0'})
    assert s.port == 9090
    assert s.app_version == '2.0'
