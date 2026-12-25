import socket

from config import load_settings


def app_info(settings=None):
    s = settings or load_settings()
    return {
        'host_name': s.host_name,
        'app_name': s.app_name,
        'ip': s.ip,
        'port': s.port,
        'home_dir': s.home_dir,
        'host': socket.gethostname(),
    }


def health_info(settings=None):
    s = settings or load_settings()
    return {'status': 'ok', 'version': s.app_version}
