#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Standalone full-backup engine for BT Safe Backup. Python stdlib only."""
import ftplib
import fcntl
import hashlib
import html
from email.utils import parseaddr
import json
import logging
import os
import re
import shutil
import sqlite3
import socket
import ssl
import subprocess
import tarfile
import tempfile
import time
import urllib.request
import urllib.error
import uuid
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath

PLUGIN_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = PLUGIN_DIR / 'config'
LOG_DIR = PLUGIN_DIR / 'logs'
TMP_DIR = PLUGIN_DIR / 'tmp'
CONFIG_FILE = CONFIG_DIR / 'settings.json'
TELEGRAM_CONFIG_FILE = CONFIG_DIR / 'telegram.json'

for _p in (CONFIG_DIR, LOG_DIR, TMP_DIR):
    _p.mkdir(mode=0o700, parents=True, exist_ok=True)

logger = logging.getLogger('btsafebackup')
if not logger.handlers:
    logger.setLevel(logging.INFO)
    _h = logging.FileHandler(str(LOG_DIR / 'backup.log'), encoding='utf-8')
    _h.setFormatter(logging.Formatter('%(asctime)s [%(levelname)s] %(message)s'))
    logger.addHandler(_h)
    try: os.chmod(LOG_DIR / 'backup.log', 0o600)
    except OSError: pass

DEFAULTS = {
    'ftps': {'host': '', 'port': 21, 'mode': 'explicit', 'username': '', 'password': '',
             'remote_dir': '/btsafebackup', 'passive': True, 'verify_tls': True, 'timeout': 30,
             'strict_download_verify': True, 'cert_sha256': ''},
    'website': {'enabled': False, 'items': [], 'format': 'zip', 'exclude': ['.git/*', '*/.git/*', 'node_modules/*', '*/node_modules/*']},
    'database': {'enabled': False, 'items': [], 'gzip': True, 'mysqldump': 'mysqldump'},
    'schedule': {'website': {'enabled': False, 'frequency': 'daily', 'time': '03:00', 'weekday': 0},
                 'database': {'enabled': False, 'frequency': 'daily', 'time': '04:00', 'weekday': 0}},
    'retention': {'enabled': False, 'keep': 7},
    'alerts': {'enabled': False, 'recipient': ''},
    'monitor_sync': {'enabled': False, 'hub_url': '', 'token': ''}
}



DATA_DIR = PLUGIN_DIR / 'data'
HISTORY_DB = DATA_DIR / 'history.sqlite3'
DATA_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)


def _history_connect():
    DATA_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    conn = sqlite3.connect(str(HISTORY_DB), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA busy_timeout=15000')
    conn.execute('''
        CREATE TABLE IF NOT EXISTS backup_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            category TEXT NOT NULL,
            object_name TEXT NOT NULL,
            filename TEXT,
            size INTEGER,
            source TEXT NOT NULL,
            status TEXT NOT NULL,
            verify_status TEXT,
            sha256 TEXT,
            error TEXT,
            notification_status TEXT NOT NULL DEFAULT 'pending'
        )
    ''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_history_started ON backup_history(started_at)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_history_status ON backup_history(status)')
    conn.execute(
        'CREATE TABLE IF NOT EXISTS backup_alert_state ('
        'category TEXT NOT NULL, object_name TEXT NOT NULL, '
        'active INTEGER NOT NULL DEFAULT 0, first_failed_at TEXT, '
        'last_failed_at TEXT, last_notified_at TEXT, last_error TEXT, '
        'last_history_id INTEGER, PRIMARY KEY(category, object_name))'
    )
    # Independent delivery queue; the original backup_history schema remains untouched.
    conn.execute('''
        CREATE TABLE IF NOT EXISTS monitor_sync_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            history_id INTEGER NOT NULL UNIQUE,
            event_id TEXT NOT NULL UNIQUE,
            payload TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0,
            next_attempt_at INTEGER NOT NULL DEFAULT 0,
            last_error TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        )
    ''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_monitor_sync_due ON monitor_sync_queue(status,next_attempt_at)')
    conn.commit()
    try:
        os.chmod(HISTORY_DB, 0o600)
    except OSError:
        pass
    return conn


def history_start(category, object_name, source='manual'):
    conn = _history_connect()
    try:
        cur = conn.execute('''
            INSERT INTO backup_history
            (started_at, category, object_name, source, status)
            VALUES (?, ?, ?, ?, 'running')
        ''', (
            datetime.now().astimezone().isoformat(timespec='seconds'),
            str(category), str(object_name or '未知对象'), str(source)
        ))
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def _queue_monitor_event(conn, history_id):
    """Persist a completed backup event for independent, retryable delivery."""
    if not load_config().get('monitor_sync', {}).get('enabled'):
        return
    row = conn.execute(
        'SELECT started_at,finished_at,category,object_name,filename,size,source,status,verify_status,error '
        'FROM backup_history WHERE id=?', (int(history_id),)
    ).fetchone()
    if not row or row['object_name'] == '[任务级]' or not row['finished_at']:
        return
    try:
        started = int(datetime.fromisoformat(row['started_at']).timestamp())
        finished = int(datetime.fromisoformat(row['finished_at']).timestamp())
    except Exception:
        logger.warning('Monitor 同步队列跳过无法解析时间的备份记录 ID=%s', history_id)
        return

    # Redact common credentials and absolute paths before the event leaves this VPS.
    reason = str(row['error'] or '')
    reason = re.sub(r'(?i)(password|passwd|token|secret|authorization|bot_token)\s*[:=]\s*[^\s,;]+', r'\1=[已隐藏]', reason)
    reason = re.sub(r'(?i)(https?://)[^/@\s]+:[^/@\s]+@', r'\1[已隐藏]@', reason)
    reason = re.sub(r'(?:[A-Za-z]:\\|/)[^\s,;]+', '[路径已隐藏]', reason)
    reason = reason[:500]
    filename = str(row['filename'] or '').replace('\\', '/')
    filename = filename.rsplit('/', 1)[-1]
    event_id = str(uuid.uuid4())
    payload = {
        'event_id': event_id,
        'category': 'website' if row['category'] == 'website' else 'database',
        'object_name': str(row['object_name'] or '')[:255],
        'filename': filename[:255],
        'started_at': started,
        'finished_at': finished,
        'size': max(0, int(row['size'] or 0)),
        'source': row['source'] if row['source'] in ('manual', 'cron') else 'manual',
        'status': 'failed' if row['status'] == 'failed' else 'success',
        'verify_status': 'failed' if row['status'] == 'failed' else ('verified' if row['verify_status'] == 'verified' else 'not_available'),
        'error': reason,
    }
    now = int(time.time())
    conn.execute(
        "INSERT OR IGNORE INTO monitor_sync_queue(history_id,event_id,payload,status,created_at,updated_at) "
        "VALUES(?,?,?,'pending',?,?)",
        (int(history_id), event_id, json.dumps(payload, ensure_ascii=False), now, now)
    )


def history_finish(history_id, result=None, error=None):
    result = result or {}
    if not isinstance(result, dict):
        result = {}

    verified = result.get('verified')
    verify_status = (
        'verified' if verified is True else
        'failed' if verified is False else
        'not_available'
    )

    conn = _history_connect()
    try:
        conn.execute('''
            UPDATE backup_history SET
                finished_at = ?,
                filename = ?,
                size = ?,
                status = ?,
                verify_status = ?,
                sha256 = ?,
                error = ?
            WHERE id = ?
        ''', (
            datetime.now().astimezone().isoformat(timespec='seconds'),
            result.get('filename'),
            result.get('size'),
            'failed' if error else 'success',
            verify_status if not error else None,
            result.get('sha256'),
            str(error)[:4000] if error else None,
            int(history_id)
        ))
        try:
            _queue_monitor_event(conn, history_id)
        except Exception:
            # Queue failure must never roll back the already-completed backup history.
            logger.exception('Monitor Hub 同步队列写入失败；备份历史仍将正常提交')
        conn.commit()
    finally:
        conn.close()




def history_set_notification(history_id, status):
    allowed = {'pending', 'sent', 'failed', 'disabled', 'suppressed', 'not_required'}
    if status not in allowed:
        raise ValueError('通知状态无效')
    conn = _history_connect()
    try:
        conn.execute(
            'UPDATE backup_history SET notification_status=? WHERE id=?',
            (status, int(history_id))
        )
        conn.commit()
    finally:
        conn.close()


def alert_state_failure(category, object_name, error, history_id=None):
    now = datetime.now().astimezone().isoformat(timespec='seconds')
    conn = _history_connect()
    try:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute(
            'SELECT active, last_notified_at FROM backup_alert_state WHERE category=? AND object_name=?',
            (str(category), str(object_name))
        ).fetchone()
        is_new = not row or not bool(row['active'])
        # 活动故障尚未成功发送过通知时，后续失败允许重试。
        should_notify = is_new or not row['last_notified_at']
        conn.execute(
            'INSERT INTO backup_alert_state '
            '(category, object_name, active, first_failed_at, last_failed_at, last_error, last_history_id) '
            'VALUES (?, ?, 1, ?, ?, ?, ?) '
            'ON CONFLICT(category, object_name) DO UPDATE SET '
            'active=1, '
            'first_failed_at=CASE WHEN backup_alert_state.active=0 '
            'THEN excluded.first_failed_at ELSE backup_alert_state.first_failed_at END, '
            'last_failed_at=excluded.last_failed_at, last_error=excluded.last_error, '
            'last_history_id=excluded.last_history_id',
            (
                str(category), str(object_name), now, now,
                str(error or '')[:4000],
                int(history_id) if history_id is not None else None
            )
        )
        conn.commit()
        return should_notify
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def alert_state_recovery(category, object_name):
    conn = _history_connect()
    try:
        conn.execute(
            'UPDATE backup_alert_state SET active=0, last_notified_at=NULL '
            'WHERE category=? AND object_name=?',
            (str(category), str(object_name))
        )
        conn.commit()
    finally:
        conn.close()


def normalize_alert_recipients(value):
    import re
    parts = re.split(r'[,;，；\s]+', str(value or '').strip())
    recipients = []
    for item in parts:
        if not item:
            continue
        _, addr = parseaddr(item)
        if addr != item or not re.fullmatch(
            r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}",
            addr
        ):
            raise ValueError('告警收件人邮箱格式无效')
        if addr not in recipients:
            recipients.append(addr)
    if len(recipients) > 20:
        raise ValueError('告警收件人最多允许 20 个')
    return recipients




def _telegram_read_config():
    """仅在服务器端读取 Telegram 凭据。"""
    if not TELEGRAM_CONFIG_FILE.exists():
        return {'bot_token': '', 'chat_id': ''}
    try:
        data = json.loads(TELEGRAM_CONFIG_FILE.read_text(encoding='utf-8'))
    except Exception:
        raise RuntimeError('Telegram 配置文件无法读取，请检查 JSON 格式')
    if not isinstance(data, dict):
        raise RuntimeError('Telegram 配置格式错误')
    return {
        'bot_token': str(data.get('bot_token') or '').strip(),
        'chat_id': str(data.get('chat_id') or '').strip()
    }


def get_telegram_config_status():
    """仅返回配置状态和 Chat ID，不返回 Bot Token。"""
    data = _telegram_read_config()
    return {
        'configured': bool(data['bot_token'] and data['chat_id']),
        'chat_id': data['chat_id']
    }


def save_telegram_config(bot_token, chat_id):
    """保存 Telegram 凭据；Token 留空时保留原有 Token。"""
    old = _telegram_read_config()
    token = str(bot_token or '').strip() or old['bot_token']
    chat = str(chat_id or '').strip()

    if not token:
        raise ValueError('请填写 Telegram Bot Token')
    if len(token) > 256 or re.search(r'[\s\x00-\x1f\x7f]', token):
        raise ValueError('Bot Token 格式无效')
    if not re.fullmatch(r'[0-9]+:[A-Za-z0-9_-]{20,}', token):
        raise ValueError('Bot Token 格式无效，请检查是否复制完整')
    if not chat or len(chat) > 128:
        raise ValueError('Chat ID 不能为空或过长')
    if not re.fullmatch(r'(?:-?[0-9]+|@[A-Za-z0-9_]{5,})', chat):
        raise ValueError('Chat ID 格式无效')

    CONFIG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix='.telegram-', dir=str(CONFIG_DIR))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(
                {'bot_token': token, 'chat_id': chat},
                f, ensure_ascii=False
            )
            f.flush()
            os.fsync(f.fileno())
        os.chmod(temp, 0o600)
        os.replace(temp, TELEGRAM_CONFIG_FILE)
        os.chmod(TELEGRAM_CONFIG_FILE, 0o600)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    return True


def _telegram_send_text(message):
    """通过 HTTPS 发送 Telegram 消息，不记录 Token 或完整请求 URL。"""
    cfg = _telegram_read_config()
    token = cfg['bot_token']
    chat_id = cfg['chat_id']

    if not token or not chat_id:
        raise RuntimeError('尚未配置 Telegram Bot Token 和 Chat ID')

    url = 'https://api.telegram.org/bot%s/sendMessage' % token
    payload = {
        'chat_id': chat_id,
        'text': str(message or '')[:3500],
        'disable_web_page_preview': True
    }
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    request = urllib.request.Request(
        url,
        data=body,
        headers={'Content-Type': 'application/json'},
        method='POST'
    )

    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            raw = response.read(65536)

        result = json.loads(raw.decode('utf-8', errors='replace'))
        if not isinstance(result, dict) or result.get('ok') is not True:
            description = ''
            if isinstance(result, dict):
                description = str(result.get('description') or '')
            description = re.sub(r'[\r\n\t]+', ' ', description)
            description = re.sub(
                r'(?i)bot[0-9]+:[A-Za-z0-9_-]+',
                '[TOKEN已隐藏]',
                description
            )
            raise RuntimeError(
                'Telegram API 返回失败：' + description[:180]
            )
        return True

    except urllib.error.HTTPError as exc:
        raise RuntimeError(
            'Telegram HTTPS 请求失败，HTTP %s' % int(exc.code)
        )
    except urllib.error.URLError as exc:
        reason = getattr(exc, 'reason', None)
        raise RuntimeError(
            'Telegram 网络连接失败（%s）' % type(reason).__name__
        )
    except (TimeoutError,):
        raise RuntimeError('Telegram 请求超时')
    except (ValueError, UnicodeError):
        raise RuntimeError('Telegram 返回内容无法解析')
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError(
            'Telegram 请求异常（%s）' % type(exc).__name__
        )


def send_telegram_failure_alert(category, object_name, error):
    """发送网站或数据库备份失败通知。"""
    category_name = '网站' if category == 'website' else '数据库'
    message = (
        '⚠️ 备份失败告警\n'
        '类型：%s\n'
        '对象：%s\n'
        '时间：%s\n'
        '错误详情：%s'
    ) % (
        category_name,
        str(object_name or '')[:300],
        datetime.now().astimezone().strftime('%Y-%m-%d %H:%M:%S %Z'),
        str(error or '未知错误')[:2500]
    )
    return _telegram_send_text(message)


def send_test_telegram_alert():
    """发送测试消息，不改变备份历史或故障状态。"""
    message = (
        '✅ Telegram 通知测试成功\n'
        '这是一条由 btsafebackup 插件主动发起的测试消息。\n'
        '此消息不代表发生了备份故障，也不会写入备份历史。'
    )
    return _telegram_send_text(message)


def process_backup_failure(category, object_name, error, history_id, alerts):
    try:
        should_notify = alert_state_failure(category, object_name, error, history_id)
        if not should_notify:
            if history_id is not None:
                history_set_notification(history_id, 'suppressed')
            return

        if not alerts.get('enabled'):
            if history_id is not None:
                history_set_notification(history_id, 'disabled')
            return

        telegram_cfg = _telegram_read_config()
        if not telegram_cfg['bot_token'] or not telegram_cfg['chat_id']:
            if history_id is not None:
                history_set_notification(history_id, 'failed')
            logger.warning('备份告警未发送：Telegram 尚未配置')
            return

        if history_id is not None:
            history_set_notification(history_id, 'pending')

        send_telegram_failure_alert(category, object_name, error)

        conn = _history_connect()
        try:
            conn.execute(
                'UPDATE backup_alert_state SET last_notified_at=? '
                'WHERE category=? AND object_name=?',
                (
                    datetime.now().astimezone().isoformat(timespec='seconds'),
                    str(category), str(object_name)
                )
            )
            conn.commit()
        finally:
            conn.close()

        if history_id is not None:
            history_set_notification(history_id, 'sent')
        logger.info('备份失败告警发送成功：%s / %s', category, object_name)

    except Exception as exc:
        logger.warning(
            '备份失败告警处理失败：%s / %s（%s）',
            category, object_name, type(exc).__name__
        )
        try:
            if history_id is not None:
                history_set_notification(history_id, 'failed')
        except Exception:
            logger.exception('更新告警通知状态失败')


def history_list(limit=50, failed_only=False):
    limit = min(max(int(limit), 1), 500)
    conn = _history_connect()
    try:
        sql = 'SELECT * FROM backup_history'
        if failed_only:
            sql += " WHERE status = 'failed'"
        sql += ' ORDER BY id DESC LIMIT ?'
        return [dict(row) for row in conn.execute(sql, (limit,)).fetchall()]
    finally:
        conn.close()


def _merge(base, incoming):
    out = dict(base)
    for k, v in (incoming or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config():
    if not CONFIG_FILE.exists():
        return _merge(DEFAULTS, {})
    try:
        return _merge(DEFAULTS, json.loads(CONFIG_FILE.read_text(encoding='utf-8')))
    except Exception as exc:
        logger.exception('配置文件读取失败')
        raise RuntimeError('配置文件损坏，未覆盖原文件：%s' % exc)


def save_config(data):
    cfg = _merge(DEFAULTS, data)
    ftps = cfg['ftps']
    if ftps.get('mode') != 'explicit':
        raise ValueError('第一版仅支持显式 FTPS（AUTH TLS）')
    if not ftps.get('verify_tls', True):
        raise ValueError('禁止关闭 TLS 证书验证')
    if ftps.get('host'):
        ftps['cert_sha256'] = _normalize_fingerprint(ftps.get('cert_sha256'))
    if not 1 <= int(ftps.get('port', 0)) <= 65535:
        raise ValueError('FTPS 端口无效')
    remote_dir = str(ftps.get('remote_dir') or '')
    if not remote_dir or '..' in PurePosixPath(remote_dir).parts:
        raise ValueError('远程目录不能为空，也不能包含 .. 路径跳转')
    sync = cfg.get('monitor_sync') or {}
    if not isinstance(sync, dict):
        raise ValueError('Monitor Hub 配置格式错误')
    sync['enabled'] = bool(sync.get('enabled', False))
    sync['hub_url'] = str(sync.get('hub_url') or '').strip().rstrip('/')
    sync['token'] = str(sync.get('token') or '').strip()
    if sync['enabled']:
        from urllib.parse import urlparse
        parsed = urlparse(sync['hub_url'])
        if parsed.scheme != 'https' or not parsed.hostname or parsed.path not in ('', '/') or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError('Monitor Hub 地址必须是有效的 HTTPS 根地址')
        if not re.fullmatch(r'[a-fA-F0-9]{64}', sync['token']):
            raise ValueError('Monitor Backup Token 必须是 64 位十六进制字符串')
    alerts = cfg.get('alerts') or {}
    if not isinstance(alerts, dict):
        raise ValueError('告警配置格式错误')
    alerts['enabled'] = bool(alerts.get('enabled', False))
    # Telegram 通知不再依赖邮箱；保留旧字段以兼容已有配置。
    alerts['recipient'] = str(alerts.get('recipient', '') or '')
    if not isinstance(cfg['website'].get('items'), list) or not isinstance(cfg['database'].get('items'), list):
        raise ValueError('备份对象必须是列表')
    CONFIG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix='.settings-', dir=str(CONFIG_DIR))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
            f.flush(); os.fsync(f.fileno())
        os.chmod(temp, 0o600)
        os.replace(temp, CONFIG_FILE)
        os.chmod(CONFIG_FILE, 0o600)
    finally:
        if os.path.exists(temp): os.unlink(temp)
    return True



def save_alert_config(alerts):
    """只更新告警设置，不触碰其他配置或计划任务。"""
    if not isinstance(alerts, dict):
        raise ValueError('告警配置格式错误')

    cfg = load_config()
    enabled = alerts.get('enabled', False)
    if not isinstance(enabled, bool):
        raise ValueError('告警开关格式错误')

    # Telegram 通知不再依赖邮箱；保留旧字段以兼容已有配置。
    cfg['alerts'] = {
        'enabled': enabled,
        'recipient': str(cfg.get('alerts', {}).get('recipient', '') or '')
    }

    CONFIG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix='.settings-alert-', dir=str(CONFIG_DIR))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(temp, 0o600)
        os.replace(temp, CONFIG_FILE)
        os.chmod(CONFIG_FILE, 0o600)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)

    return True


def safe_name(value):
    value = str(value or '').strip()
    value = re.sub(r'[^A-Za-z0-9._-]+', '_', value).strip('._')
    if not value:
        raise ValueError('备份名称不能为空')
    return value[:100]


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def _normalize_fingerprint(value):
    """Normalize a SHA-256 certificate fingerprint to 64 lowercase hex chars."""
    value = re.sub(r'[^0-9a-fA-F]', '', str(value or '')).lower()
    if len(value) != 64 or not re.fullmatch(r'[0-9a-f]{64}', value):
        raise ValueError('证书 SHA-256 指纹格式无效，应为 64 位十六进制字符')
    return value


def _ftps_tls_context():
    # Self-signed certificates are authenticated by the pinned SHA-256
    # certificate fingerprint checked immediately after AUTH TLS.
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def get_ftps_certificate_fingerprint(host, port=21, timeout=15):
    """Read the certificate presented by an explicit-FTPS server (no login)."""
    host = str(host or '').strip()
    if not host or len(host) > 253 or any(ch in host for ch in '\r\n\x00'):
        raise ValueError('FTPS 主机地址无效')
    port = int(port)
    if not 1 <= port <= 65535:
        raise ValueError('FTPS 端口无效')
    timeout = max(5, min(int(timeout), 60))
    ftp = ftplib.FTP_TLS(context=_ftps_tls_context(), timeout=timeout)
    try:
        ftp.connect(host, port)
        ftp.auth()  # Explicit FTPS: AUTH TLS before login.
        cert = ftp.sock.getpeercert(binary_form=True)
        if not cert:
            raise RuntimeError('服务器没有提供 TLS 证书')
        digest = hashlib.sha256(cert).hexdigest()
        return ':'.join(digest[i:i+2] for i in range(0, len(digest), 2))
    finally:
        try: ftp.close()
        except Exception: pass


class FTPS:
    """Explicit FTPS with certificate SHA-256 pinning and private data channel."""
    def __init__(self, cfg):
        self.cfg = cfg
        self.ftp = None

    def __enter__(self):
        c = self.cfg
        expected = _normalize_fingerprint(c.get('cert_sha256'))
        timeout = max(5, min(int(c.get('timeout', 30)), 300))
        ftp = ftplib.FTP_TLS(context=_ftps_tls_context(), timeout=timeout)
        try:
            ftp.connect(c['host'], int(c['port']))
            ftp.auth()  # Upgrade control connection before sending credentials.
            cert = ftp.sock.getpeercert(binary_form=True)
            actual = hashlib.sha256(cert).hexdigest() if cert else ''
            if not actual or actual != expected:
                raise ssl.SSLError('FTPS 服务器证书指纹不匹配；拒绝登录。当前指纹：%s' % (
                    ':'.join(actual[i:i+2] for i in range(0, len(actual), 2)) if actual else '无法读取'))
            ftp.login(c['username'], c['password'])
            ftp.prot_p()
            ftp.set_pasv(bool(c.get('passive', True)))
            self.ftp = ftp
            return self
        except Exception:
            try: ftp.close()
            except Exception: pass
            raise

    def __exit__(self, exc_type, exc, tb):
        if self.ftp:
            try: self.ftp.quit()
            except Exception:
                try: self.ftp.close()
                except Exception: pass

    def ensure_dir(self, remote_dir):
        ftp = self.ftp
        path = PurePosixPath(remote_dir)
        current = '/' if str(path).startswith('/') else ''
        for part in path.parts:
            if part in ('/', '.', ''): continue
            current = str(PurePosixPath(current) / part)
            try: ftp.mkd(current)
            except ftplib.error_perm as e:
                # Only tolerate an existing directory; verify by CWD.
                try: ftp.cwd(current)
                except Exception: raise RuntimeError('无法创建/进入远端目录 %s: %s' % (current, e))
        ftp.cwd(str(path))

    def upload_and_verify(self, local_path, remote_path, strict=True):
        local_hash = sha256_file(local_path)
        with open(local_path, 'rb') as f:
            self.ftp.storbinary('STOR ' + remote_path, f, blocksize=1024 * 256)
        if strict:
            # Portable verification: download the stored object and hash it.
            h = hashlib.sha256()
            with tempfile.TemporaryFile() as temp:
                self.ftp.retrbinary('RETR ' + remote_path, temp.write, blocksize=1024 * 256)
                temp.seek(0)
                for block in iter(lambda: temp.read(1024 * 1024), b''):
                    h.update(block)
            remote_hash = h.hexdigest()
            if remote_hash != local_hash:
                raise RuntimeError('远端回读 SHA-256 不一致，文件可能损坏')
        else:
            remote_hash = None
        return {'sha256': local_hash, 'remote_sha256': remote_hash, 'verified': bool(strict)}


def _excluded(rel, patterns):
    import fnmatch
    return any(fnmatch.fnmatch(rel, p) for p in (patterns or []))


def make_website_archive(site, fmt, excludes):
    name = safe_name(site.get('name') or Path(site['path']).name)
    root = Path(site['path']).resolve(strict=True)
    if not root.is_dir(): raise ValueError('网站路径不是目录：%s' % root)
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    ext = '.zip' if fmt == 'zip' else '.tar.gz'
    target = TMP_DIR / ('website_%s_%s%s' % (name, stamp, ext))
    try:
        if fmt == 'zip':
            with zipfile.ZipFile(target, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as z:
                for base, dirs, files in os.walk(root, followlinks=False):
                    dirs[:] = [d for d in dirs if not _excluded(str((Path(base)/d).relative_to(root)), excludes)]
                    for fn in files:
                        full = Path(base) / fn
                        if full.is_symlink(): continue
                        rel = str(full.relative_to(root))
                        if _excluded(rel, excludes): continue
                        z.write(str(full), arcname=str(Path(name) / rel))
        elif fmt == 'tar.gz':
            with tarfile.open(target, 'w:gz', compresslevel=6) as tar:
                for base, dirs, files in os.walk(root, followlinks=False):
                    dirs[:] = [d for d in dirs if not _excluded(str((Path(base)/d).relative_to(root)), excludes)]
                    for fn in files:
                        full = Path(base) / fn
                        if full.is_symlink(): continue
                        rel = str(full.relative_to(root))
                        if _excluded(rel, excludes): continue
                        tar.add(str(full), arcname=str(Path(name) / rel), recursive=False)
        else: raise ValueError('网站压缩格式只支持 zip 或 tar.gz')
        os.chmod(target, 0o600)
        return target
    except Exception:
        try: target.unlink()
        except OSError: pass
        raise


def dump_database(db, cfg):
    db_name = str(db.get('name') or '').strip()
    if not db_name or '\x00' in db_name:
        raise ValueError('数据库名称无效')
    name = safe_name(db_name)
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    out = TMP_DIR / ('database_%s_%s.sql%s' % (name, stamp, '.gz' if cfg.get('gzip', True) else ''))
    client = db.get('client') or {}
    host = str(client.get('host') or '127.0.0.1')
    user = str(client.get('user') or '')
    password = str(client.get('password') or '')
    port = int(client.get('port') or 3306)
    if not user: raise ValueError('数据库 %s 缺少连接用户名' % name)
    # Avoid shell interpolation and avoid putting the password in process arguments.
    cnf_fd, cnf_path = tempfile.mkstemp(prefix='btbackup-mysql-', suffix='.cnf', dir=str(TMP_DIR))
    try:
        with os.fdopen(cnf_fd, 'w', encoding='utf-8') as f:
            esc = lambda x: str(x).replace('\\', '\\\\').replace('"', '\\"').replace('\n', '')
            f.write('[client]\nuser="%s"\npassword="%s"\nhost="%s"\nport=%d\n' % (esc(user), esc(password), esc(host), port))
            f.flush(); os.fsync(f.fileno())
        os.chmod(cnf_path, 0o600)
        cmd = [cfg.get('mysqldump') or 'mysqldump', '--defaults-extra-file=' + cnf_path,
               '--single-transaction', '--quick', '--routines', '--triggers', '--events', '--hex-blob', '--databases', db_name]
        if cfg.get('gzip', True):
            import gzip
            with open(out, 'wb') as raw:
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                with gzip.GzipFile(fileobj=raw, mode='wb', compresslevel=6) as gz:
                    shutil.copyfileobj(proc.stdout, gz)
                err = proc.stderr.read().decode('utf-8', 'replace')
                code = proc.wait()
            if code != 0: raise RuntimeError('mysqldump 失败：' + err[-2000:])
        else:
            with open(out, 'wb') as f:
                p = subprocess.run(cmd, stdout=f, stderr=subprocess.PIPE, check=False)
            if p.returncode: raise RuntimeError('mysqldump 失败：' + p.stderr.decode('utf-8', 'replace')[-2000:])
    except Exception:
        try: out.unlink()
        except OSError: pass
        raise
    finally:
        try: os.unlink(cnf_path)
        except OSError: pass
    if not out.exists() or out.stat().st_size == 0:
        try: out.unlink()
        except OSError: pass
        raise RuntimeError('数据库导出文件为空')
    os.chmod(out, 0o600)
    return out


def upload_artifact(path, category, object_name, cfg):
    ftps_cfg = cfg['ftps']
    host_label = safe_name(socket.gethostname())
    remote_dir = str(PurePosixPath(ftps_cfg.get('remote_dir') or '/btsafebackup') / host_label / category)
    with FTPS(ftps_cfg) as client:
        client.ensure_dir(remote_dir)
        remote_name = Path(path).name
        result = client.upload_and_verify(str(path), remote_name, bool(ftps_cfg.get('strict_download_verify', True)))
        manifest = {
            'plugin': 'btsafebackup', 'version': '0.1.3', 'category': category,
            'object': object_name, 'filename': remote_name,
            'size': Path(path).stat().st_size, 'created_at': datetime.now().isoformat(timespec='seconds'),
            **result
        }
        manifest_path = TMP_DIR / (remote_name + '.manifest.json')
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
        try:
            with open(manifest_path, 'rb') as f:
                client.ftp.storbinary('STOR ' + remote_name + '.manifest.json', f)
        finally:
            try: manifest_path.unlink()
            except OSError: pass
    return manifest


def run_website(site, cfg):
    path = make_website_archive(site, cfg['website'].get('format', 'zip'), cfg['website'].get('exclude', []))
    try: return upload_artifact(path, 'website', site.get('name') or Path(site['path']).name, cfg)
    finally:
        try: path.unlink()
        except OSError: pass


def run_database(db, cfg):
    path = dump_database(db, cfg['database'])
    try: return upload_artifact(path, 'database', db.get('name'), cfg)
    finally:
        try: path.unlink()
        except OSError: pass


def apply_monitor_sync_schedule(cfg):
    """Own a separate cron.d file; never change the backup schedules."""
    cron_file = Path('/etc/cron.d/btsafebackup-monitor-sync')
    sync = cfg.get('monitor_sync') or {}
    if not sync.get('enabled'):
        try:
            cron_file.unlink()
        except FileNotFoundError:
            pass
        return True
    py = '/www/server/panel/pyenv/bin/python3'
    if not Path(py).exists():
        py = shutil.which('python3') or '/usr/bin/python3'
    worker = str(PLUGIN_DIR / 'worker.py')
    line = '*/5 * * * * root %s %s monitor-sync >> %s 2>&1' % (py, worker, LOG_DIR / 'monitor_sync.log')
    cron_file.parent.mkdir(parents=True, exist_ok=True)
    temp = cron_file.with_name('.btsafebackup-monitor-sync.tmp')
    temp.write_text('SHELL=/bin/bash\nPATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin\n' + line + '\n', encoding='utf-8')
    os.chmod(temp, 0o644)
    os.replace(temp, cron_file)
    os.chmod(cron_file, 0o644)
    return True


def apply_schedules(cfg):
    """Write only this plugin's dedicated cron.d file; never edit the user's crontab."""
    cron_file = Path('/etc/cron.d/btsafebackup')
    py = '/www/server/panel/pyenv/bin/python3'
    if not Path(py).exists():
        py = shutil.which('python3') or '/usr/bin/python3'
    worker = str(PLUGIN_DIR / 'worker.py')
    lines = ['SHELL=/bin/bash', 'PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin']
    apply_monitor_sync_schedule(cfg)
    for category in ('website', 'database'):
        sc = cfg.get('schedule', {}).get(category, {})
        if not sc.get('enabled'):
            continue
        tm = str(sc.get('time', '03:00'))
        if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', tm):
            raise ValueError(category + ' 计划时间格式必须为 HH:MM')
        hour, minute = tm.split(':')
        freq = sc.get('frequency', 'daily')
        if freq == 'daily':
            dow = '*'
        elif freq == 'weekly':
            dow = str(int(sc.get('weekday', 0)))
            if not 0 <= int(dow) <= 6: raise ValueError('星期必须为 0-6')
        else:
            raise ValueError('计划频率仅支持 daily / weekly')
        enabled_key = 'website' if category == 'website' else 'database'
        if not cfg.get(enabled_key, {}).get('enabled'):
            raise ValueError(category + ' 定时任务已开启，但对应备份功能未启用')
        lines.append('%s %s * * %s root %s %s %s >> %s 2>&1' %
                     (int(minute), int(hour), dow, py, worker, category, LOG_DIR / 'cron.log'))
    if not any(' root ' in x for x in lines):
        try: cron_file.unlink()
        except FileNotFoundError: pass
        return True
    cron_file.parent.mkdir(parents=True, exist_ok=True)
    temp = cron_file.with_name('.btsafebackup.cron.tmp')
    temp.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    os.chmod(temp, 0o644)
    os.replace(temp, cron_file)
    os.chmod(cron_file, 0o644)
    return True


def run_job(category, source='manual'):
    if category not in ('website', 'database'):
        raise ValueError('未知任务类型')
    if source not in ('manual', 'cron'):
        raise ValueError('任务来源无效')

    task_started = datetime.now().astimezone().isoformat(timespec='seconds')

    def record_task_error(error):
        task_id = None
        try:
            task_id = history_start(category, '[任务级]', source)
            history_finish(task_id, error=error)
        except Exception:
            logger.exception('写入任务级历史记录失败：%s', category)

        try:
            alerts = load_config().get('alerts', {})
            process_backup_failure(
                category, '[任务级]', error, task_id, alerts
            )
        except Exception:
            logger.exception('任务级告警处理异常：%s', category)

    try:
        lock_path = TMP_DIR / (category + '.lock')
        with open(lock_path, 'a+') as lock_file:
            try:
                fcntl.flock(
                    lock_file.fileno(),
                    fcntl.LOCK_EX | fcntl.LOCK_NB
                )
            except BlockingIOError:
                raise RuntimeError(
                    category + ' 备份任务正在运行，本次不重复启动'
                )

            cfg = load_config()
            if not cfg[category].get('enabled'):
                raise RuntimeError(category + ' 备份尚未启用')

            items = cfg[category].get('items', [])
            if not items:
                record_task_error(category + ' 没有配置备份对象')
                return []

            runner = run_website if category == 'website' else run_database
            results = []
            alerts = cfg.get('alerts', {})

            for item in items:
                object_name = item.get('name') or '未知对象'
                history_id = None

                try:
                    try:
                        history_id = history_start(
                            category, object_name, source
                        )
                    except Exception:
                        logger.exception(
                            '创建备份历史记录失败：%s', object_name
                        )

                    res = runner(item, cfg)

                    if isinstance(res, dict) and res.get('status') is False:
                        raise RuntimeError(
                            str(res.get('error') or res.get('msg') or '备份执行失败')
                        )

                    if history_id is not None:
                        try:
                            history_finish(history_id, result=res)
                            history_set_notification(
                                history_id, 'not_required'
                            )
                        except Exception:
                            logger.exception(
                                '写入备份成功历史记录失败：%s', object_name
                            )

                    try:
                        alert_state_recovery(category, object_name)
                    except Exception:
                        logger.exception(
                            '解除备份故障状态失败：%s', object_name
                        )

                    results.append({'status': True, 'result': res})
                    logger.info('%s 备份成功：%s', category, object_name)

                except Exception as exc:
                    logger.exception(
                        '%s 备份失败：%s', category, object_name
                    )

                    if history_id is not None:
                        try:
                            history_finish(history_id, error=str(exc))
                        except Exception:
                            logger.exception(
                                '写入备份失败历史记录失败：%s', object_name
                            )

                    try:
                        process_backup_failure(
                            category, object_name, str(exc),
                            history_id, alerts
                        )
                    except Exception:
                        logger.exception(
                            '备份失败告警接入异常：%s', object_name
                        )

                    results.append({
                        'status': False,
                        'name': object_name,
                        'error': str(exc)
                    })

            return results

    except Exception as exc:
        logger.exception(
            '%s 备份任务级异常，来源：%s', category, source
        )
        record_task_error(str(exc))
        raise
