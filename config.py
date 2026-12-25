import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    host_name: str
    app_name: str
    ip: str
    port: int
    home_dir: str
    app_version: str
    expose_host_info: bool = False


def load_settings(env=None):
    """Read every setting from the environment in one place."""
    env = os.environ if env is None else env
    return Settings(
        host_name=env.get('OPENSHIFT_APP_DNS', 'localhost'),
        app_name=env.get('OPENSHIFT_APP_NAME', 'flask'),
        ip=env.get('OPENSHIFT_PYTHON_IP', '127.0.0.1'),
        port=int(env.get('OPENSHIFT_PYTHON_PORT', 8080)),
        home_dir=env.get('OPENSHIFT_HOMEDIR', os.getcwd()),
        app_version=env.get('APP_VERSION', 'unknown'),
        expose_host_info=env.get('EXPOSE_HOST_INFO', 'false').lower() == 'true',
    )
