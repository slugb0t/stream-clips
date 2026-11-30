"""Validated operational overrides, applied between jobs. Host/security configuration stays in TOML."""
from __future__ import annotations

import copy
from contextlib import closing
import hashlib
import json
import math
import re
import sqlite3
from pathlib import Path

from . import db
from .config import Config

KEY = 'server_config'
GROUPS = [
    ('Recording and clips', 'i-lucide-radio-tower', 'New monitoring polls and clip jobs use these settings. Reducing recorder capacity can stop excess recordings.'),
    ('Caption drafting', 'i-lucide-captions', 'Used for future drafts. Existing captions and clips stay as they are.'),
    ('Posting plan', 'i-lucide-calendar-clock', 'Used when planning new posts. Existing planned posts keep their slots. Posting while away has its own schedule.'),
    ('Storage and cleanup', 'i-lucide-hard-drive', 'Used at the next cleanup run, normally within 10 minutes. Lower limits may remove existing media; deleted video cannot be restored by resetting settings.'),
]


def field(key, label, group, kind='number', low=None, high=None, unit='', help='', step=1):
    return {'key': key, 'label': label, 'group': group, 'kind': kind, 'min': low, 'max': high,
            'unit': unit, 'help': help, 'step': step}


FIELDS = [
    field('capture.max_recordings', 'Simultaneous recordings', 0, 'integer', 1, 16, help='More recordings need more bandwidth and disk space.'),
    field('budget.per_channel_per_hour', 'Clips per streamer', 0, 'integer', 1, 120, 'per hour'),
    field('budget.global_per_hour', 'Clips across all streamers', 0, 'integer', 1, 500, 'per hour'),
    field('clip.min_len_s', 'Baseline minimum clip length', 0, 'number', 5, 180, 'seconds'),
    field('clip.max_len_s', 'Baseline maximum clip length', 0, 'number', 5, 180, 'seconds', 'The tighter-cut profile can refine the final length.'),
    field('clip.pre_roll_s', 'Before the chat spike', 0, 'number', 0, 120, 'seconds'),
    field('clip.post_roll_s', 'After the chat spike', 0, 'number', 0, 120, 'seconds'),
    field('posts.options', 'Caption options', 1, 'integer', 1, 10),
    field('posts.max_caption_chars', 'Caption length limit', 1, 'integer', 20, 2000, 'characters'),
    field('posts.lookback_h', 'Draft clips from the last', 1, 'number', 1, 720, 'hours'),
    field('posts.fixed_tags', 'Always include these hashtags', 1, 'tags', help='Separate with spaces or new lines. Include the # prefix.'),
    field('posts.hashtag_pool', 'Suggested hashtag pool', 1, 'tags', help='The model chooses additional tags from this list.'),
    field('posts.extra_tags', 'Additional hashtags', 1, 'integer', 0, 20),
    field('posts.max_tags', 'Total hashtag limit', 1, 'integer', 1, 30, help='Includes fixed tags and the streamer tag.'),
    field('posts.slots', 'Usual posting times', 2, 'times', help='One HH:MM time per line, in the server time zone. Times must be unique and in order.'),
    field('posts.autopick_at', 'Daily automatic pick time', 2, 'time'),
    field('posts.autopick_hours', 'Choose automatic picks from the last', 2, 'number', 1, 720, 'hours'),
    field('retention.raw_max_age_h', 'Keep raw recordings for', 3, 'number', 1, 720, 'hours'),
    field('retention.raw_quota_gb', 'Raw recording quota', 3, 'number', 1, 100000, 'GB'),
    field('retention.derived_quota_gb', 'Clip video quota', 3, 'number', 1, 100000, 'GB'),
    field('cleanup.rejected_after_h', 'Keep rejected clip videos for', 3, 'number', 0, 8760, 'hours'),
    field('cleanup.unreviewed_after_h', 'Keep unapproved clip videos for', 3, 'number', 1, 8760, 'hours'),
    field('cleanup.posted_after_h', 'Keep posted clip videos for', 3, 'number', 0, 8760, 'hours', 'Marking a manual post Done can delete video immediately.'),
    field('cleanup.held_after_h', 'Keep held-back clip videos for', 3, 'number', 1, 8760, 'hours'),
    field('cleanup.source_after_h', 'Keep render source files for', 3, 'number', 1, 8760, 'hours'),
]
BY_KEY = {f['key']: f for f in FIELDS}


class Invalid(ValueError):
    def __init__(self, errors, status=400):
        self.errors, self.status = errors, status
        super().__init__(' '.join(errors.values()))


def base_config(cfg):
    return getattr(cfg, '_server_base', cfg)


def get(cfg, key):
    section, name = key.split('.')
    return cfg[section][name]


def stored(conn):
    value = db.meta_get(conn, KEY) or {}
    return value if isinstance(value, dict) else {}


def _apply(cfg, values):
    base = base_config(cfg)
    out = Config(copy.deepcopy(dict(base)))
    out.path = getattr(base, 'path', '')
    out._server_base = base
    for key, value in values.items():
        if key in BY_KEY:
            section, name = key.split('.')
            out[section][name] = copy.deepcopy(value)
    return out


def effective(conn, cfg):
    """Return a separate snapshot, so an active job never changes under its caller."""
    state = stored(conn)
    values = state.get('values', {})
    if not isinstance(values, dict):
        values = {}
    return _apply(cfg, {key: value for key, value in values.items() if key in BY_KEY})


def from_disk(cfg):
    """CLI startup also honors saved settings, without creating a database or changing its schema."""
    path = Path(cfg['paths']['state_db'])
    if not path.is_file():
        return cfg
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as conn:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone():
            return effective(conn, cfg)
    return cfg


def revision(conn, cfg):
    current = effective(conn, cfg)
    values = {f['key']: get(current, f['key']) for f in FIELDS}
    # Includes saved overrides: restoring a file value must detect concurrent changes too.
    payload = [values, stored(conn).get('values', {})]
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:20]


def view(conn, cfg):
    current, base = effective(conn, cfg), base_config(cfg)
    return {'revision': revision(conn, cfg), 'timezone': cfg['run']['timezone'],
            'quality': cfg['capture']['quality'], 'cut_mode': cfg['clip']['cut_mode'],
            'groups': [{'title': title, 'icon': icon, 'description': description,
                        'fields': [{**f, 'value': get(current, f['key']), 'baseline': get(base, f['key']),
                                    'overridden': f['key'] in stored(conn).get('values', {})}
                                   for f in FIELDS if f['group'] == i]}
                       for i, (title, icon, description) in enumerate(GROUPS)]}


def validate_value(f, value):
    kind = f['kind']
    if kind in ('integer', 'number'):
        if type(value) not in (int, float) or not math.isfinite(value):
            return 'Enter a finite number.'
        if kind == 'integer' and type(value) is not int:
            return 'Enter a whole number.'
        if not f['min'] <= value <= f['max']:
            return f"Choose a value from {f['min']} to {f['max']}."
    elif kind == 'time':
        if not isinstance(value, str) or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', value):
            return 'Use a valid HH:MM time.'
    elif kind in ('times', 'tags'):
        if not isinstance(value, list) or len(value) > (24 if kind == 'times' else 100) or any(not isinstance(x, str) for x in value):
            return 'Use a list of times.' if kind == 'times' else 'Use no more than 100 hashtags.'
        if len(set(value)) != len(value):
            return 'Remove duplicate entries.'
        if kind == 'times' and (not value or any(not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', x) for x in value) or value != sorted(value)):
            return 'Enter unique HH:MM times in chronological order.'
        if kind == 'tags' and any(not re.fullmatch(r'#[\w]{1,80}', x) for x in value):
            return 'Each hashtag needs # followed by letters, numbers, or underscores.'
    return None


def plan(conn, cfg, body):
    if body.get('revision') != revision(conn, cfg):
        raise Invalid({'_form': 'Settings changed elsewhere. Reload the current values and review your edits again.'}, 409)
    patch = body.get('changes')
    if not isinstance(patch, dict) or not patch:
        raise Invalid({'_form': 'Change a setting before reviewing.'})
    errors = {}
    state = stored(conn)
    values = dict(state.get('values') or {})
    for key, value in patch.items():
        if key not in BY_KEY:
            errors[str(key)] = 'This setting is managed on the host.'
        elif value is None:
            values.pop(key, None)
        elif problem := validate_value(BY_KEY[key], value):
            errors[key] = problem
        else:
            values[key] = value
    if errors:
        raise Invalid(errors)
    current, after = effective(conn, cfg), _apply(cfg, values)
    if {'clip.min_len_s', 'clip.max_len_s'} & patch.keys() and after['clip']['min_len_s'] > after['clip']['max_len_s']:
        errors['clip.min_len_s'] = 'Minimum clip length cannot exceed the maximum.'
    if {'budget.per_channel_per_hour', 'budget.global_per_hour'} & patch.keys() and after['budget']['per_channel_per_hour'] > after['budget']['global_per_hour']:
        errors['budget.per_channel_per_hour'] = 'Per-streamer budget cannot exceed the overall budget.'
    if {'posts.fixed_tags', 'posts.extra_tags', 'posts.max_tags'} & patch.keys() and len(after['posts']['fixed_tags']) + 1 + after['posts']['extra_tags'] > after['posts']['max_tags']:
        errors['posts.max_tags'] = 'Allow room for fixed tags, the streamer tag, and additional hashtags.'
    from . import posting_goal
    goal = posting_goal.settings(conn, after)
    minimum_slots = goal['max'] if goal['enabled'] else 1
    if 'posts.slots' in patch and len(after['posts']['slots']) < minimum_slots:
        errors['posts.slots'] = f'Keep at least {minimum_slots} posting times, or lower the daily goal first.'
    if errors:
        raise Invalid(errors)
    changes, risks = [], []
    for key in patch:
        before, new = get(current, key), get(after, key)
        if before == new and (key in state.get('values', {})) == (key in values):
            continue
        f = BY_KEY[key]
        changes.append({'key': key, 'label': f['label'], 'before': before, 'after': new,
                        'reset': patch[key] is None, 'timing': GROUPS[f['group']][2]})
        if f['group'] == 3 and new < before:
            risks.append(f"{f['label']}: a lower limit can delete existing media at the next cleanup.")
        if key == 'capture.max_recordings' and new < before:
            risks.append('Reducing simultaneous recordings can stop streams above the new capacity at the next monitoring poll.')
    if not changes:
        raise Invalid({'_form': 'There are no changes to save.'})
    return values, changes, risks


def handle(conn, cfg, body, by):
    try:
        if body.get('action') == 'server_preview':
            _, changes, risks = plan(conn, cfg, body)
            return 200, {'ok': True, 'changes': changes, 'risks': risks}
        with db.tx(conn):
            values, changes, risks = plan(conn, cfg, body)
            if risks and body.get('acknowledge') is not True:
                raise Invalid({'_form': 'Acknowledge the effects listed in the change preview before saving.'})
            before = stored(conn).get('values', {})
            db.meta_set(conn, KEY, {'values': values})
            db.event(conn, 'server_config', detail={'by': by, 'before': before, 'after': values, 'changes': changes})
        return 200, {'ok': True, 'message': 'Server settings saved. New work uses the updated values; active jobs may finish.', 'server': view(conn, cfg)}
    except Invalid as exc:
        return exc.status, {'ok': False, 'message': str(exc), 'errors': exc.errors}
