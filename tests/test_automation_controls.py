"""Automation controls gate service work and preserve per-stage choices across master pause."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from streamclips import automation, config, db, posting_goal


class AutomationControlsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(str(Path(self.tmp.name) / 'state.db'))
        db.init(self.conn)
        self.cfg = config.load('/nonexistent.toml')
        self.cfg['run']['timezone'] = 'UTC'

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_master_pause_clears_recording_intent_and_preserves_stage_choices(self):
        self.conn.execute("INSERT INTO channels(login,cfg_order,enabled,desired_capture) VALUES('example_streamer',1,1,1)")
        self.assertTrue(automation.save(self.conn, self.cfg, {'drafting': False}, 'owner')[0])
        self.assertTrue(automation.save(self.conn, self.cfg, {'enabled': False}, 'owner')[0])
        for stage in automation.STAGES:
            self.assertFalse(automation.allowed(self.conn, stage, self.cfg))
        self.assertEqual(self.conn.execute('SELECT desired_capture FROM channels').fetchone()[0], 0)
        self.assertTrue(automation.save(self.conn, self.cfg, {'enabled': True}, 'owner')[0])
        self.assertTrue(automation.allowed(self.conn, 'recording', self.cfg))
        self.assertFalse(automation.allowed(self.conn, 'drafting', self.cfg))

    def test_stage_pause_leaves_other_work_enabled(self):
        automation.save(self.conn, self.cfg, {'publishing': False}, 'owner')
        self.assertTrue(automation.allowed(self.conn, 'processing', self.cfg))
        from streamclips import publish
        with mock.patch.object(publish, 'ready') as ready:
            self.assertFalse(publish.step(self.conn, self.cfg, 'instagram', {}, mock.Mock()))
            ready.assert_not_called()

    def test_master_pause_blocks_discovery_and_clip_import_without_network(self):
        from streamclips import scout, topclips
        automation.save(self.conn, self.cfg, {'enabled': False}, 'owner')
        helix = mock.Mock()
        self.assertIn('skipped', scout.run(self.conn, self.cfg, helix))
        self.assertFalse(topclips.due(self.conn, self.cfg))
        self.assertTrue(topclips.run(self.conn, self.cfg, helix, 'test')['paused'])
        self.assertEqual(helix.mock_calls, [])

    def test_bad_switch_values_do_not_change_settings(self):
        before = automation.settings(self.conn, self.cfg)
        for body in ({'enabled': 'false'}, {'recording': 0}, {'enabled': None}, {}):
            self.assertFalse(automation.save(self.conn, self.cfg, body, 'owner')[0])
        self.assertEqual(automation.settings(self.conn, self.cfg), before)

    def test_monitor_does_not_restart_capture_until_recording_resumes(self):
        import time
        from streamclips.monitor import Monitor
        self.conn.execute("INSERT INTO channels(login,cfg_order,enabled,desired_capture,live,state,meta_fresh_at) "
                          "VALUES('example_streamer',1,1,0,1,'eligible',?)", (time.time(),))
        monitor = object.__new__(Monitor)
        monitor.conn, monitor.cfg = self.conn, self.cfg
        automation.save(self.conn, self.cfg, {'recording': False}, 'owner')
        monitor.admit()
        self.assertEqual(self.conn.execute('SELECT desired_capture FROM channels').fetchone()[0], 0)
        automation.save(self.conn, self.cfg, {'recording': True}, 'owner')
        monitor.admit()
        self.assertEqual(self.conn.execute('SELECT desired_capture FROM channels').fetchone()[0], 1)

    def test_recorder_checks_pause_even_with_stale_capture_intent(self):
        from streamclips import recorder
        service = object.__new__(recorder.Recorder)
        service.conn, service.cfg, service.login = self.conn, self.cfg, 'example_streamer'
        service.cap = self.cfg['capture']
        service.channel = mock.Mock(return_value={'enabled': 1, 'desired_capture': 1, 'live': 1, 'stream_id': 'example'})
        service.record, service.beat = mock.Mock(), mock.Mock()
        automation.save(self.conn, self.cfg, {'enabled': False}, 'owner')
        with mock.patch.object(recorder.time, 'sleep', side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                service.run()
        service.record.assert_not_called()

    def test_api_exposes_runtime_controls_and_goal_off(self):
        from streamclips import api
        app = SimpleNamespace(cfg=self.cfg, conn=lambda: self.conn)
        status, result = api.route(app, 'POST', '/api/automation', {}, {'enabled': False})
        self.assertEqual(status, 200)
        self.assertFalse(result['automation']['enabled'])
        status, result = api.settings_save(app, {'action': 'goal', 'enabled': False, 'min': 1, 'max': 3, 'autopick': True})
        self.assertEqual(status, 200)
        self.assertFalse(result['goal']['enabled'])
        plan = api.autopost_view(app, self.conn)
        self.assertFalse(plan['goal_enabled'])
        self.assertEqual(plan['plan_at'], '')

    def test_goal_validation_does_not_allow_impossible_or_fractional_targets(self):
        for low, high in [(0, 2), (3, 2), (1, 99), (True, 2), (1.5, 3)]:
            self.assertFalse(posting_goal.save(self.conn, self.cfg,
                             {'enabled': True, 'min': low, 'max': high, 'autopick': True}, 'owner')[0])
        self.assertIsNone(db.meta_get(self.conn, posting_goal.KEY))

    def test_settings_exposes_setup_before_and_after_twitch_connection(self):
        from streamclips import api
        self.cfg['paths']['token_file'] = str(Path(self.tmp.name) / 'secrets' / 'twitch.json')
        app = SimpleNamespace(cfg=self.cfg, conn=lambda: self.conn,
                              login_flow=lambda: SimpleNamespace(status=lambda: {'state': 'idle'}))
        fresh = api.settings_view(app)['setup']
        self.assertFalse(fresh['done'])
        self.assertFalse(fresh['login'])
        self.assertEqual(fresh['streamers'], 0)
        db.meta_set(self.conn, 'auth_state', {'ok': True})
        self.conn.execute("INSERT INTO channels(login,cfg_order,enabled) VALUES('example_streamer',1,1)")
        connected = api.settings_view(app)['setup']
        self.assertTrue(connected['done'])
        self.assertTrue(connected['login'])
        self.assertEqual(connected['streamers'], 1)

    def test_configured_accounts_do_not_imply_publishing_is_enabled(self):
        from streamclips import api
        app = SimpleNamespace(cfg=self.cfg, conn=lambda: self.conn,
                              login_flow=lambda: SimpleNamespace(status=lambda: {'state': 'idle'}))
        self.cfg['paths']['token_file'] = str(Path(self.tmp.name) / 'missing.json')
        token = {'ig_user_id': 'example', 'page_id': 'sample', 'page_token': 'placeholder'}
        with mock.patch.object(api.instagram, 'load_token', return_value=token), \
             mock.patch.object(api.notify, 'load_webhook', return_value=None):
            connections = api.settings_view(app)['connections']
        self.assertTrue(connections[0]['configured'])
        self.assertTrue(connections[1]['configured'])
        self.assertFalse(connections[0]['enabled'])
        self.assertFalse(connections[1]['enabled'])
        self.assertFalse(connections[2]['configured'])
        self.assertNotIn('page_token', str(connections))

    def service(self):
        from streamclips.posts import PostService
        from zoneinfo import ZoneInfo
        service = object.__new__(PostService)
        service.cfg, service.pcfg, service.conn = self.cfg, self.cfg['posts'], self.conn
        service.tz = ZoneInfo('UTC')
        return service

    def test_goal_off_and_drafting_pause_stop_regular_automatic_picks(self):
        from datetime import datetime, timezone
        now = datetime(2026, 11, 29, 23, tzinfo=timezone.utc).timestamp()
        posting_goal.save(self.conn, self.cfg, {'enabled': False, 'min': 2, 'max': 4, 'autopick': True}, 'owner')
        self.assertEqual(self.service().autopick_if_due(now), [])
        self.assertIsNone(db.meta_get(self.conn, 'posts_autopick_day'))
        posting_goal.save(self.conn, self.cfg, {'enabled': True, 'min': 3, 'max': 4, 'autopick': True}, 'owner')
        automation.save(self.conn, self.cfg, {'drafting': False}, 'owner')
        self.assertEqual(self.service().autopick_if_due(now), [])
        self.assertIsNone(db.meta_get(self.conn, 'posts_autopick_day'))

    def test_saved_goal_is_used_instead_of_server_default(self):
        from datetime import datetime, timezone
        now = datetime(2026, 11, 29, 23, tzinfo=timezone.utc).timestamp()
        posting_goal.save(self.conn, self.cfg, {'enabled': True, 'min': 3, 'max': 4, 'autopick': True}, 'owner')
        self.service().autopick_if_due(now)
        self.assertEqual(db.meta_get(self.conn, 'posts_autopick_day')['target'], 3)
