"""Results and event filters use the full selection, including missing and early numbers."""
import json
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path

from streamclips import analytics, api, config, db, eventlog, web


class ResultsFiltersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        cfg = config.load('/nonexistent.toml')
        cfg['paths'].update(state_db=str(root / 'state.db'), media_root=str(root), reports_root=str(root / 'reports'))
        self.app = web.App(cfg)
        self.cfg, self.conn, self.now = cfg, self.app.conn(), time.time()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def clip(self, cid, views=None, login='kai', age_h=100, platform='tiktok'):
        at = self.now - age_h * 3600
        self.conn.execute("INSERT INTO candidates(id,login,status,created_at,refined_start,refined_end) VALUES(?,?,'ready',?,0,30)", (cid, login, at))
        self.conn.execute("INSERT INTO posts(candidate_id,login,status,status_at,caption,posted) VALUES(?,?,'posted',?,?,?)", (cid, login, at, 'Caption ' + cid, json.dumps({'done': {'at': at, 'by': 'owner'}})))
        if views is not None:
            ok, msg, _ = analytics.save(self.conn, self.cfg, cid, [{'platform': platform, 'views': views, 'likes': views // 10}], 'owner', now=self.now)
            self.assertTrue(ok, msg)

    def get(self, **query):
        return api.results(self.app, {k: [str(v)] for k, v in {'library': '1', **query}.items()})['library']

    def test_full_population_is_paginated_and_searchable_beyond_recent_thirty(self):
        for i in range(36):
            self.clip(f'clip{i:02}', i * 100)
        first = self.get(sort='views_desc')
        self.assertEqual((first['total'], first['pages'], len(first['items'])), (36, 2, 30))
        self.assertEqual(first['items'][0]['id'], 'clip35')
        second = self.get(sort='views_desc', page=2)
        self.assertEqual(len(second['items']), 6)
        self.assertEqual(self.get(search='clip00')['total'], 1)

    def test_missing_done_numbers_are_included_and_sort_last_in_both_directions(self):
        self.clip('pending')
        self.clip('zero', 0)
        self.clip('high', 1000)
        for order in ('views_desc', 'views_asc'):
            self.assertEqual(self.get(sort=order)['items'][-1]['id'], 'pending')
        due = self.get(kind='needs')['items']
        self.assertEqual([c['id'] for c in due], ['pending'])
        self.assertEqual(due[0]['needs'], ['manual'])
        self.assertIsNone(due[0]['views'])

    def test_best_worst_exclude_early_numbers(self):
        self.clip('high', 10000)
        self.clip('low', 100)
        self.clip('early', 99999, age_h=10)
        self.assertEqual([r['id'] for r in self.get(kind='best')['items']], ['high', 'low'])
        self.assertEqual([r['id'] for r in self.get(kind='worst')['items']], ['low', 'high'])
        self.assertEqual([r['id'] for r in self.get(kind='early')['items']], ['early'])

    def test_platform_streamer_and_period_apply_to_library(self):
        self.clip('kai', 500)
        self.clip('amy', 1000, login='amy', platform='instagram')
        self.clip('old', 2000, age_h=40 * 24)
        self.assertEqual(self.get(days='7')['total'], 2)
        self.assertEqual(self.get(platform='instagram')['items'][0]['id'], 'amy')
        self.assertEqual(self.get(login='amy')['total'], 1)
        self.assertEqual(self.get(kind='numbers')['total'], 2)

    def test_filters_are_parameterized(self):
        self.clip('safe', 10)
        self.assertEqual(self.get(login="' OR 1=1 --")['total'], 0)
        self.assertEqual(self.get(page='invalid')['page'], 1)

    def event(self, kind, login, detail, at=None):
        self.conn.execute('INSERT INTO events(t,login,kind,detail) VALUES(?,?,?,?)', (at or self.now, login, kind, json.dumps(detail)))

    def recent(self, **kw):
        return eventlog.recent(self.conn, self.cfg, lambda t, fmt='%Y-%m-%d %H:%M': datetime.fromtimestamp(t).strftime(fmt), now=self.now, **kw)['items']

    def test_event_streamer_filter_runs_before_hourly_bucketing(self):
        self.event('candidate', 'kai', {'id': 'a', 'ratio': 3})
        self.event('candidate', 'amy', {'id': 'b', 'ratio': 8})
        out = self.recent(login='kai')
        self.assertEqual(len(out), 1)
        self.assertEqual([r['login'] for r in out[0]['children']], ['kai'])

    def test_event_time_search_and_routine_filters(self):
        self.event('record_stop', 'kai', {'reason': 'endlist', 'bytes': 1000}, at=self.now - 2 * 86400)
        self.event('record_stop', 'amy', {'reason': 'endlist', 'bytes': 2000})
        self.event('service_start', '', 'worker')
        self.assertEqual(len(self.recent(since=self.now - 86400)), 1)
        self.assertEqual(self.recent(search='amy')[0]['login'], 'amy')
        self.assertEqual(len(self.recent(routine=True)), 3)
        self.assertTrue(all(r['tone'] == 'success' for r in self.recent(tone='success')))


if __name__ == '__main__':
    unittest.main()
