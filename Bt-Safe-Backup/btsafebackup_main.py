#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""宝塔插件入口。只操作本插件自有配置、日志和任务。"""
import json
import os
import sys
import time
import subprocess
from datetime import datetime, timezone
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(PLUGIN_DIR))
from lib import core

try:
    PANEL_DIR = '/www/server/panel'
    if os.path.isdir(PANEL_DIR):
        os.chdir(PANEL_DIR)
        sys.path.insert(0, os.path.join(PANEL_DIR, 'class'))
    import public
except Exception:
    public = None


class btsafebackup_main:
    def __init__(self):
        self.cfg = core.load_config()


    def get_server_time(self):
        now = datetime.now().astimezone()
        utc_now = datetime.now(timezone.utc)
        offset = now.utcoffset()
        offset_seconds = int(offset.total_seconds()) if offset else 0

        ntp_synced = None
        ntp_service = 'unknown'
        try:
            result = subprocess.run(
                ['timedatectl', 'show', '-p', 'NTPSynchronized', '--value'],
                capture_output=True, text=True, timeout=3
            )
            if result.returncode == 0:
                ntp_synced = result.stdout.strip().lower() == 'yes'
        except Exception:
            pass

        try:
            result = subprocess.run(
                ['timedatectl', 'show', '-p', 'NTP', '--value'],
                capture_output=True, text=True, timeout=3
            )
            if result.returncode == 0:
                ntp_service = result.stdout.strip().lower()
        except Exception:
            pass

        return {
            'epoch': int(time.time()),
            'timezone': now.tzinfo.tzname(now) or '',
            'timezone_name': time.strftime('%Z', time.localtime()),
            'utc_offset': now.strftime('%z'),
            'offset_seconds': offset_seconds,
            'local_time': now.strftime('%Y-%m-%d %H:%M:%S'),
            'utc_time': utc_now.strftime('%Y-%m-%d %H:%M:%S'),
            'ntp_synced': ntp_synced,
            'ntp_service': ntp_service
        }

    def index(self, args=None):
        return {'version': '0.1.3', 'config': self._public_config(), 'sites': self.get_sites(),
                'databases': self.get_databases(), 'logs': self.get_logs({'limit': 50}),
                'server_time': self.get_server_time(), 'history': self.get_history({'page': 1, 'page_size': 20, 'category': 'all'})}

    def _public_config(self):
        cfg = core.load_config()
        if cfg['ftps'].get('password'):
            cfg['ftps']['password'] = '******'
            cfg['ftps']['password_saved'] = True
        else:
            cfg['ftps']['password_saved'] = False
        sync = cfg.get('monitor_sync', {})
        sync['token_saved'] = bool(sync.get('token'))
        if sync.get('token'):
            sync['token'] = '******'
        for db in cfg['database'].get('items', []):
            if db.get('client', {}).get('password'):
                db['client']['password'] = '******'
        cfg['telegram'] = core.get_telegram_config_status()
        return cfg

    def get_sites(self, args=None):
        if public is None: return []
        try:
            rows = public.M('sites').field('id,name,path,status').order('id desc').select() or []
            return [{'id': r.get('id'), 'name': r.get('name'), 'path': r.get('path'), 'status': r.get('status')} for r in rows]
        except Exception:
            return []

    def get_databases(self, args=None):
        if public is None: return []
        try:
            rows = public.M('databases').field('id,name').order('id desc').select() or []
            return [{'id': r.get('id'), 'name': r.get('name')} for r in rows]
        except Exception:
            return []

    def save_config(self, args):
        try:
            data = self._args_json(args)
            old = core.load_config()
            # Keep existing secrets when UI submits masked placeholders.
            if data.get('ftps', {}).get('password') == '******':
                data['ftps']['password'] = old['ftps'].get('password', '')
            sync = data.setdefault('monitor_sync', {})
            if sync.get('token') in ('', '******'):
                sync['token'] = old.get('monitor_sync', {}).get('token', '')
            # Resolve database IDs on the server; never send DB passwords to browser JavaScript.
            selected = data.get('database', {}).get('items', [])
            if not isinstance(selected, list):
                raise ValueError('数据库选择列表格式错误')

            if selected:
                if not all(isinstance(x, dict) and x.get('id') is not None for x in selected):
                    raise ValueError('数据库选择项格式错误')

                raw_rows = public.M('databases').field(
                    'id,name,username,password,sid,db_type,type'
                ).select() if public else []

                if not isinstance(raw_rows, list):
                    raise RuntimeError('宝塔数据库列表读取失败，请检查面板数据库表')

                by_id = {
                    str(r.get('id')): r
                    for r in raw_rows
                    if isinstance(r, dict)
                }

                resolved = []
                for chosen in selected:
                    r = by_id.get(str(chosen.get('id')))
                    if not r:
                        raise ValueError('选中的数据库不存在或无法读取')

                    sid = int(r.get('sid') or 0)
                    if sid != 0:
                        raise ValueError(
                            '当前版本暂不支持远程数据库：' + str(r.get('name') or '')
                        )

                    if str(r.get('type') or 'MySQL').lower() != 'mysql':
                        raise ValueError(
                            '当前版本仅支持 MySQL：' + str(r.get('name') or '')
                        )

                    resolved.append({
                        'name': r.get('name'),
                        'client': {
                            'user': r.get('username') or r.get('name') or '',
                            'password': r.get('password') or '',
                            'host': '127.0.0.1',
                            'port': 3306
                        }
                    })

                data.setdefault('database', {})['items'] = resolved
            core.save_config(data)
            try:
                core.apply_schedules(core.load_config())
            except PermissionError:
                return {'status': False, 'msg': '配置已保存，但当前权限无法写入 /etc/cron.d；请通过宝塔管理员权限保存计划任务'}
            return {'status': True, 'msg': '配置已保存'}
        except Exception as e:
            core.logger.exception('save_config 接口发生异常')
            return {'status': False, 'msg': str(e)}

    def get_ftps_fingerprint(self, args=None):
        """Fetch the certificate fingerprint from explicit FTPS without login."""
        try:
            import json

            data = {}

            if isinstance(args, dict):
                data = args
            elif isinstance(args, (str, bytes)):
                raw = args.decode("utf-8") if isinstance(args, bytes) else args
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    data = parsed
            elif args is not None:
                # 兼容宝塔传入的请求参数对象
                for obj in (
                    args,
                    getattr(args, "post", None),
                    getattr(args, "form", None),
                    getattr(args, "data", None),
                ):
                    if isinstance(obj, dict):
                        data.update(obj)
                    elif hasattr(obj, "get"):
                        for key in ("host", "port"):
                            try:
                                value = obj.get(key)
                                if value is not None:
                                    data[key] = value
                            except Exception:
                                pass
                    elif isinstance(obj, (str, bytes)):
                        try:
                            raw = obj.decode("utf-8") if isinstance(obj, bytes) else obj
                            parsed = json.loads(raw)
                            if isinstance(parsed, dict):
                                data.update(parsed)
                        except Exception:
                            pass

            host = str(data.get("host") or "").strip()
            port = int(data.get("port") or 21)

            if not host:
                raise ValueError("没有收到 FTPS 服务器地址，请检查请求参数")

            fingerprint = core.get_ftps_certificate_fingerprint(host, port)

            return {
                "status": True,
                "msg": "已获取证书指纹。请先通过可信渠道核对，再保存使用。",
                "fingerprint": fingerprint
            }
        except Exception as e:
            return {"status": False, "msg": str(e)}

    def test_ftps(self, args=None):
        try:
            cfg = core.load_config()['ftps']
            if not cfg.get('host') or not cfg.get('username') or not cfg.get('password'):
                raise ValueError('请先填写 FTPS 主机、用户名和密码')
            with core.FTPS(cfg):
                pass
            return {'status': True, 'msg': 'FTPS 证书指纹匹配、登录成功，TLS 数据通道（PROT P）已启用'}
        except Exception as e:
            return {'status': False, 'msg': str(e)}

    def run_website(self, args=None): return self._run('website')
    def run_database(self, args=None): return self._run('database')

    def _run(self, category):
        try:
            results = core.run_job(category, source='manual')
            ok = all(x.get('status') for x in results) and bool(results)
            return {'status': ok, 'msg': json.dumps(results, ensure_ascii=False)}
        except Exception as e:
            core.logger.exception('_run 接口发生异常：%s', category)
            return {'status': False, 'msg': str(e)}


    def save_telegram_config(self, args):
        """保存 Telegram Bot 凭据；不向浏览器返回 Token。"""
        try:
            data = self._args_json(args)
            telegram = data.get('telegram') or {}
            if not isinstance(telegram, dict):
                raise ValueError('Telegram 配置格式错误')
            core.save_telegram_config(
                telegram.get('bot_token', ''),
                telegram.get('chat_id', '')
            )
            return {'status': True, 'msg': 'Telegram 配置已安全保存'}
        except Exception as e:
            core.logger.warning(
                '保存 Telegram 配置失败（%s）', type(e).__name__
            )
            return {'status': False, 'msg': str(e)}

    def test_telegram(self, args=None):
        """仅在用户主动点击测试时发送 Telegram 测试消息。"""
        try:
            core.send_test_telegram_alert()
            return {'status': True, 'msg': 'Telegram 测试消息发送成功'}
        except Exception as e:
            core.logger.warning(
                'Telegram 测试消息发送失败（%s）', type(e).__name__
            )
            return {'status': False, 'msg': str(e)}

    def save_alert_config(self, args):
        """只保存告警开关和收件人，不更新备份配置或计划任务。"""
        try:
            data = self._args_json(args)
            alerts = data.get('alerts')
            core.save_alert_config(alerts)
            return {'status': True, 'msg': '告警设置已保存'}
        except Exception as e:
            core.logger.exception('save_alert_config 接口发生异常')
            return {'status': False, 'msg': str(e)}

    def get_history(self, args=None):
        """分页读取本插件 SQLite 备份历史，不返回任何凭据。"""
        try:
            args = args or {}

            page = max(int(args.get('page', 1)), 1)
            page_size = min(max(int(args.get('page_size', 20)), 1), 100)
            offset = (page - 1) * page_size

            category = str(args.get('category', 'all')).lower()
            if category not in ('all', 'website', 'database', 'failed'):
                category = 'all'

            conn = core._history_connect()
            try:
                stats_row = conn.execute("""
                    SELECT
                        COUNT(*) AS total,
                        SUM(CASE WHEN status='success' THEN 1 ELSE 0 END) AS success,
                        SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS failed,
                        SUM(CASE WHEN status='running' THEN 1 ELSE 0 END) AS running
                    FROM backup_history
                """).fetchone()

                where = ''
                params = []

                if category == 'website':
                    where = ' WHERE category=?'
                    params.append('website')
                elif category == 'database':
                    where = ' WHERE category=?'
                    params.append('database')
                elif category == 'failed':
                    where = ' WHERE status=?'
                    params.append('failed')

                filtered_total = conn.execute(
                    'SELECT COUNT(*) FROM backup_history' + where,
                    params
                ).fetchone()[0]

                total_pages = max(
                    (filtered_total + page_size - 1) // page_size, 1
                )
                page = min(page, total_pages)
                offset = (page - 1) * page_size

                sql = """
                    SELECT id, started_at, finished_at, category,
                           object_name, filename, size, source, status,
                           verify_status, sha256, error, notification_status
                    FROM backup_history
                """ + where + " ORDER BY id DESC LIMIT ? OFFSET ?"

                rows = [
                    dict(row)
                    for row in conn.execute(
                        sql, params + [page_size, offset]
                    ).fetchall()
                ]

                stats = {
                    'total': stats_row['total'] or 0,
                    'success': stats_row['success'] or 0,
                    'failed': stats_row['failed'] or 0,
                    'running': stats_row['running'] or 0
                }

                # 全局失败摘要，不受当前历史分类筛选影响
                latest_failed = conn.execute("""
                    SELECT started_at, finished_at, category, object_name, error
                    FROM backup_history
                    WHERE status='failed'
                    ORDER BY id DESC
                    LIMIT 1
                """).fetchone()

                try:
                    active_alerts = conn.execute(
                        "SELECT COUNT(*) FROM backup_alert_state WHERE active=1"
                    ).fetchone()[0]
                except Exception:
                    active_alerts = 0

                alert_summary = {
                    'active': active_alerts or 0,
                    'failed_total': stats['failed'],
                    'latest_failed': dict(latest_failed) if latest_failed else None
                }

                return {
                    'status': True,
                    'stats': stats,
                    'alert_summary': alert_summary,
                    'data': rows,
                    'page': page,
                    'page_size': page_size,
                    'filtered_total': filtered_total,
                    'total_pages': total_pages,
                    'category': category
                }
            finally:
                conn.close()
        except Exception as exc:
            core.logger.exception('读取备份历史失败')
            return {
                'status': False,
                'msg': str(exc),
                'stats': {},
                'data': []
            }

    def get_logs(self, args=None):
        try:
            limit = min(max(int((args or {}).get('limit', 100)), 1), 500)
            p = core.LOG_DIR / 'backup.log'
            if not p.exists(): return {'status': True, 'data': []}
            lines = p.read_text(encoding='utf-8', errors='replace').splitlines()[-limit:]
            return {'status': True, 'data': lines}
        except Exception as e:
            core.logger.exception('get_logs 接口发生异常，参数类型：%s', type(args).__name__)
            return {'status': False, 'msg': str(e), 'data': []}

    @staticmethod
    def _args_json(args):
        """兼容宝塔不同版本传入的参数对象。"""
        if args is None:
            raise ValueError('没有收到请求参数，请刷新插件页面后重试')
        if isinstance(args, (str, bytes)):
            if isinstance(args, bytes): args = args.decode('utf-8')
            args = json.loads(args)
        raw = None
        if isinstance(args, dict):
            raw = args.get('config')
            if raw is None and 'ftps' in args: return args
        elif hasattr(args, 'get'):
            try: raw = args.get('config')
            except Exception: pass
        if raw is None:
            for attr in ('post', 'data', 'form'):
                try:
                    obj = getattr(args, attr, None)
                    if hasattr(obj, 'get'): raw = obj.get('config')
                    elif isinstance(obj, (str, bytes)): raw = obj
                    if raw is not None: break
                except Exception: pass
        if isinstance(raw, bytes): raw = raw.decode('utf-8')
        if isinstance(raw, str): raw = json.loads(raw)
        if isinstance(raw, dict): return raw
        try:
            converted = dict(args)
            raw = converted.get('config')
            if isinstance(raw, str): raw = json.loads(raw)
            if isinstance(raw, dict): return raw
            if 'ftps' in converted: return converted
        except Exception: pass
        raise ValueError('无法识别宝塔请求参数，实际类型：' + type(args).__name__)
