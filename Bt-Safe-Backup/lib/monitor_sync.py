#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Independent, retryable delivery of backup history to Monitor Hub."""
import fcntl
import json
import logging
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

from . import core

logger = logging.getLogger('btsafebackup.monitor_sync')


def flush_queue(limit=50):
    cfg = core.load_config().get('monitor_sync') or {}
    if not cfg.get('enabled'):
        return {'sent': 0, 'pending': 0, 'disabled': True}

    base = str(cfg.get('hub_url') or '').strip().rstrip('/')
    token = str(cfg.get('token') or '').strip()
    parsed = urlparse(base)
    if parsed.scheme != 'https' or not parsed.hostname or len(token) != 64:
        logger.warning('Monitor Hub 同步配置无效，本轮跳过')
        return {'sent': 0, 'pending': 0, 'error': 'invalid_config'}

    # A five-minute cron can overlap when a batch takes longer than expected.
    # Serialize senders so one retry cannot overwrite another worker's success.
    lock_file = open(core.TMP_DIR / 'monitor-sync.lock', 'a+')
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_file.close()
        return {'sent': 0, 'pending': 0, 'locked': True}

    conn = core._history_connect()
    sent = 0
    attempted = 0
    try:
        rows = conn.execute(
            "SELECT id,event_id,payload,attempts FROM monitor_sync_queue "
            "WHERE status IN ('pending','retry') AND next_attempt_at<=? "
            "ORDER BY id LIMIT ?",
            (int(time.time()), max(1, min(int(limit), 100)))
        ).fetchall()
        for row in rows:
            attempted += 1
            attempt = int(row['attempts']) + 1
            now = int(time.time())
            try:
                payload = json.loads(row['payload'])
                body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
                request = urllib.request.Request(
                    base + '/api/backup/report',
                    data=body,
                    headers={
                        'Content-Type': 'application/json',
                        'Authorization': 'Bearer ' + token,
                        'User-Agent': 'Bt-Safe-Backup/0.1.3',
                    },
                    method='POST',
                )
                with urllib.request.urlopen(request, timeout=8) as response:
                    if response.status not in (200, 201, 204):
                        raise RuntimeError('HTTP_%s' % response.status)
                    # Parse the acknowledgement, but never log the response body.
                    response.read(4096)
                conn.execute(
                    "UPDATE monitor_sync_queue SET status='success',attempts=?,last_error='',updated_at=? WHERE id=?",
                    (attempt, now, row['id'])
                )
                sent += 1
            except Exception as exc:
                # Retry indefinitely with a capped delay. The event_id is stable,
                # so a response lost after server commit is safely deduplicated.
                delay = min(6 * 3600, 30 * (2 ** min(attempt - 1, 10)))
                kind = type(exc).__name__
                if isinstance(exc, urllib.error.HTTPError):
                    kind = 'HTTP_%s' % exc.code
                conn.execute(
                    "UPDATE monitor_sync_queue SET status='retry',attempts=?,next_attempt_at=?,last_error=?,updated_at=? WHERE id=?",
                    (attempt, now + delay, kind, now, row['id'])
                )
                logger.warning('Monitor Hub 上报失败，事件将在稍后重试（%s）', kind)
        conn.commit()
        pending = conn.execute(
            "SELECT COUNT(*) FROM monitor_sync_queue WHERE status IN ('pending','retry')"
        ).fetchone()[0]
        return {'sent': sent, 'attempted': attempted, 'pending': int(pending)}
    finally:
        conn.close()
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        lock_file.close()
