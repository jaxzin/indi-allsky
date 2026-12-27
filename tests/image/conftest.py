import json
import sys
from unittest import mock

import pytest


# dbus-python and systemd-python do not build off Linux; the views import them when the tests are collected
for name in ('dbus', 'systemd', 'systemd.journal'):
    try:
        __import__(name)
    except ImportError:
        sys.modules[name] = mock.MagicMock()


@pytest.fixture
def app(tmp_path, monkeypatch):
    """The real app with an empty database in a temporary folder."""
    flask_json = tmp_path / 'flask.json'
    flask_json.write_text(json.dumps({
        'SQLALCHEMY_DATABASE_URI': 'sqlite:///' + str(tmp_path / 'test.sqlite'),
        'SQLALCHEMY_TRACK_MODIFICATIONS': False,
        'MIGRATION_FOLDER': str(tmp_path / 'migrations'),
        'SECRET_KEY': 'test-secret-key',
        'PASSWORD_KEY': 'test-password-key',
        'INDI_ALLSKY_IMAGE_FOLDER': str(tmp_path),
        'INDI_ALLSKY_FOCUS_ADDRESS': str(tmp_path / 'focus.sock'),
    }))
    monkeypatch.setenv('INDI_ALLSKY_FLASK_CONFIG', str(flask_json))

    from indi_allsky.flask import create_app
    from indi_allsky.flask import db

    app = create_app()
    with app.app_context():
        db.create_all()
        yield app
        db.session.remove()
        db.engine.dispose()
