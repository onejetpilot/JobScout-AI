"""Bounded, per-list navigation snapshots for the local JobScout server."""
from collections import OrderedDict
from threading import Lock

from app.db import digest

_lists = OrderedDict()
_lock = Lock()


def remember(ids, path, filters):
    key = digest([ids, path, filters])[:24]
    with _lock:
        _lists[key] = (ids, path, filters)
        _lists.move_to_end(key)
        if len(_lists) > 64:
            _lists.popitem(last=False)
    return key


def recall(key):
    with _lock:
        if key in _lists:
            _lists.move_to_end(key)
            return _lists[key]


def card_url(vacancy_id, key):
    base = f"/vacancies/{vacancy_id}"
    return base + "?nav=" + key if key and recall(key) else base
