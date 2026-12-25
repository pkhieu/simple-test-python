import socket

from config import load_settings


def app_info(settings=None):
    s = settings or load_settings()
    info = {'app_name': s.app_name, 'port': s.port}
    if s.expose_host_info:
        info.update(host_name=s.host_name, ip=s.ip, home_dir=s.home_dir, host=socket.gethostname())
    return info


def health_info(settings=None):
    s = settings or load_settings()
    return {'status': 'ok', 'version': s.app_version}
