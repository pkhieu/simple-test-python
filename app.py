import logging

from flask import Flask, jsonify

from config import load_settings
from info import app_info, health_info

log = logging.getLogger(__name__)
app = Flask(__name__)


@app.route('/')
def hello():
    return jsonify(app_info())


@app.route('/health')
def health():
    return jsonify(health_info())


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=load_settings().port)
