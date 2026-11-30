"""Operational config changes validate as a unit, persist safely, and apply between jobs."""
import json
from contextlib import closing
import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from streamclips import api, config, db, server_config, web


class ServerConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.path = self.root / 'clips.toml'
        self.path.write_text('# Keep this comment\n[capture]\nmax_recordings = 2\n', encoding='utf-8')
        self.cfg = config.load(str(self.path))
        self.cfg['paths'].update(state_db=str(self.root / 'state.db'), media_root=str(self.root), reports_root=str(self.root / 'reports'))
        self.app = web.App(self.cfg)
        self.conn = self.app.conn()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def call(self, changes, action='server_save', **extra):
        body = {'action': action, 'revision': server_config.revision(self.conn, self.cfg), 'changes': changes, **extra}
        return api.route(self.app, 'POST', '/api/settings', {}, body)

    def test_preview_is_read_only_and_file_is_preserved(self):
        before = self.conn.total_changes
        code, out = self.call({'capture.max_recordings': 3}, 'server_preview')
        self.assertEqual(code, 200)
        self.assertEqual(len(out['changes']), 1)
        self.assertEqual(self.conn.total_changes, before)
        self.assertIsNone(db.meta_get(self.conn, server_config.KEY))
        self.assertIn('# Keep this comment', self.path.read_text())

    def test_save_persists_without_mutating_config_or_existing_job_snapshot(self):
        old_job = server_config.effective(self.conn, self.cfg)
        code, out = self.call({'capture.max_recordings': 3})
        self.assertEqual(code, 200, out)
        self.assertEqual(server_config.effective(self.conn, self.cfg)['capture']['max_recordings'], 3)
        self.assertEqual(old_job['capture']['max_recordings'], 2)
        self.assertEqual(self.app.cfg['capture']['max_recordings'], 2)
        with closing(db.connect(self.cfg['paths']['state_db'])) as other:
            self.assertEqual(server_config.effective(other, self.cfg)['capture']['max_recordings'], 3)
        self.assertEqual(server_config.from_disk(self.cfg)['capture']['max_recordings'], 3)
        self.assertEqual(self.path.read_text(), '# Keep this comment\n[capture]\nmax_recordings = 2\n')
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM events WHERE kind='server_config'").fetchone()[0], 1)

    def test_reset_from_an_effective_snapshot_restores_host_value(self):
        self.call({'capture.max_recordings': 3})
        cfg = server_config.effective(self.conn, self.cfg)
        code, out = server_config.handle(self.conn, cfg, {'action': 'server_save', 'revision': server_config.revision(self.conn, cfg), 'changes': {'capture.max_recordings': None}, 'acknowledge': True}, 'owner')
        self.assertEqual(code, 200, out)
        self.assertEqual(server_config.effective(self.conn, cfg)['capture']['max_recordings'], 2)
        field = out['server']['groups'][0]['fields'][0]
        self.assertFalse(field['overridden'])

    def test_unknown_and_security_settings_reject_whole_patch(self):
        code, out = self.call({'capture.max_recordings': 3, 'web.bind': '0.0.0.0', 'paths.state_db': '/tmp/other.db'})
        self.assertEqual(code, 400)
        self.assertIn('web.bind', out['errors'])
        self.assertIsNone(db.meta_get(self.conn, server_config.KEY))

    def test_invalid_numbers_and_types(self):
        for value in (True, '3', 0, 100, float('inf'), float('nan'), 2.5, [], {}):
            code, _ = self.call({'capture.max_recordings': value})
            self.assertEqual(code, 400, value)
        self.assertIsNone(db.meta_get(self.conn, server_config.KEY))

    def test_related_fields_validate_together(self):
        code, out = self.call({'clip.min_len_s': 80})
        self.assertEqual(code, 400)
        self.assertIn('clip.min_len_s', out['errors'])
        self.assertEqual(self.call({'clip.min_len_s': 80, 'clip.max_len_s': 100})[0], 200)
        self.assertEqual(self.call({'budget.per_channel_per_hour': 50})[0], 400)
        self.assertEqual(self.call({'budget.per_channel_per_hour': 50, 'budget.global_per_hour': 80})[0], 200)

    def test_tags_and_times_are_strictly_validated(self):
        cases = [ {'posts.fixed_tags': ['bad']}, {'posts.fixed_tags': ['#same', '#same']},
                  {'posts.slots': ['25:00']}, {'posts.slots': ['12:00', '11:00']},
                  {'posts.slots': ['12:00', '12:00']}, {'posts.slots': ['12:00']},
                  {'posts.autopick_at': 'tomorrow'}, {'posts.max_tags': 1} ]
        for changes in cases:
            self.assertEqual(self.call(changes)[0], 400, changes)
        self.assertEqual(self.call({'posts.slots': ['10:00', '12:00', '14:00', '16:00']})[0], 200)

    def test_slot_count_uses_the_current_saved_daily_goal(self):
        code, out = api.route(self.app, 'POST', '/api/settings', {}, {'action': 'goal', 'enabled': True, 'autopick': True, 'min': 1, 'max': 2})
        self.assertEqual(code, 200, out)
        code, out = self.call({'posts.slots': ['10:00', '12:00']})
        self.assertEqual(code, 200, out)

    def test_capacity_and_storage_reductions_require_acknowledgment(self):
        for change in ({'capture.max_recordings': 1}, {'retention.raw_max_age_h': 6}, {'cleanup.posted_after_h': 0}):
            code, preview = self.call(change, 'server_preview')
            self.assertEqual(code, 200)
            self.assertTrue(preview['risks'])
            self.assertEqual(self.call(change)[0], 400)
            self.assertEqual(self.call(change, acknowledge=True)[0], 200)

    def test_concurrent_edits_return_conflict_without_losing_newer_values(self):
        rev = server_config.revision(self.conn, self.cfg)
        self.assertEqual(self.call({'capture.max_recordings': 3})[0], 200)
        code, _ = self.call({'posts.options': 4}, revision=rev)
        self.assertEqual(code, 409)
        self.assertEqual(server_config.effective(self.conn, self.cfg)['posts']['options'], 3)

    def test_preview_then_concurrent_save_rechecks_revision(self):
        rev = server_config.revision(self.conn, self.cfg)
        self.assertEqual(self.call({'posts.options': 4}, 'server_preview')[0], 200)
        self.call({'capture.max_recordings': 3})
        self.assertEqual(self.call({'posts.options': 4}, revision=rev)[0], 409)

    def test_unrelated_existing_host_constraints_do_not_prevent_other_edits(self):
        self.cfg['posts'].update(fixed_tags=['#a', '#b'], extra_tags=3, max_tags=3)
        self.assertEqual(self.call({'capture.max_recordings': 3})[0], 200)

    def test_api_reads_effective_values_in_separate_request_snapshot(self):
        self.call({'capture.max_recordings': 3})
        self.call({'posts.options': 5})
        code, out = api.route(self.app, 'GET', '/api/settings', {})
        self.assertEqual(code, 200)
        recording = next(g for g in out['config'] if g['title'] == 'Recording and clips')
        self.assertEqual(recording['rows'][0]['value'], '3')
        self.assertEqual(self.app.cfg['capture']['max_recordings'], 2)

    def test_monitor_uses_new_capacity_on_next_poll(self):
        from streamclips.monitor import Monitor
        monitor = object.__new__(Monitor)
        monitor.cfg, monitor.conn = self.cfg, self.conn
        monitor.helix = None
        self.call({'capture.max_recordings': 3})
        # Stop before network work, after the poll has loaded its config snapshot.
        with patch('streamclips.monitor.watch.ids_by_login', side_effect=RuntimeError('stop before polling')):
            with self.assertRaisesRegex(RuntimeError, 'stop before polling'):
                monitor.poll()
        self.assertEqual(monitor.cfg['capture']['max_recordings'], 3)


if __name__ == '__main__':
    unittest.main()
