"""A successful Allsky Map ping clears its old auth warning and leaves the video worker running."""

import json
import sys
from datetime import datetime
from unittest import mock

import pytest

pytestmark = pytest.mark.app

ITEM = 'allskymap_auth_error'


@pytest.fixture
def app(tmp_path, monkeypatch):
    pytest.importorskip('flask')
    pytest.importorskip('flask_login')

    # dbus-python and systemd-python do not build off Linux; the views import them at module level.
    for name in ('dbus', 'systemd', 'systemd.journal'):
        try:
            __import__(name)
        except ImportError:
            monkeypatch.setitem(sys.modules, name, mock.MagicMock())

    flask_json = tmp_path / 'flask.json'
    flask_json.write_text(json.dumps({
        'SQLALCHEMY_DATABASE_URI': 'sqlite:///' + str(tmp_path / 'test.sqlite'),
        'SQLALCHEMY_TRACK_MODIFICATIONS': False,
        'MIGRATION_FOLDER': str(tmp_path / 'migrations'),
        'SECRET_KEY': 'test-secret-key',
        'PASSWORD_KEY': 'test-password-key',
    }))
    monkeypatch.setenv('INDI_ALLSKY_FLASK_CONFIG', str(flask_json))

    from indi_allsky.flask import create_app
    from indi_allsky.flask import db

    app = create_app()
    with app.app_context():
        db.create_all()
        yield app
        db.session.remove()


@pytest.fixture
def misc_db(app):
    from indi_allsky.flask.miscDb import miscDb
    return miscDb({})


def test_clears_only_the_matching_active_notification(misc_db):
    from indi_allsky.flask.models import NotificationCategory

    target = misc_db.addNotification(NotificationCategory.STATE, ITEM, 'bad key')
    other_item = misc_db.addNotification(NotificationCategory.STATE, 'other', 'keep')
    other_category = misc_db.addNotification(NotificationCategory.WORKER, ITEM, 'keep')

    misc_db.clearNotification(NotificationCategory.STATE, ITEM)

    assert target.ack is True
    assert target.expireDate <= datetime.now()
    for notice in (other_item, other_category):
        assert notice.ack is False
        assert notice.expireDate > datetime.now()


def test_does_nothing_without_a_notification(misc_db):
    from indi_allsky.flask.models import NotificationCategory

    misc_db.clearNotification(NotificationCategory.STATE, ITEM)


def test_successful_map_ping_does_not_crash_the_video_worker(misc_db, monkeypatch):
    from indi_allsky import allsky_map
    from indi_allsky.flask.models import NotificationCategory
    from indi_allsky.video import VideoWorker

    monkeypatch.setattr(allsky_map, 'send_allsky_map_ping', lambda *args: (True, 'Success'))
    notice = misc_db.addNotification(NotificationCategory.STATE, ITEM, 'bad key')
    worker = mock.Mock(config={}, _miscDb=misc_db)
    task = mock.Mock()

    VideoWorker.sendAllskyMapPing(worker, task)

    task.setSuccess.assert_called_once()
    assert notice.ack is True
