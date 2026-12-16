#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import argparse
import json
import sys

from lib.core import run_job
from lib.monitor_sync import flush_queue

p = argparse.ArgumentParser(description='BT Safe Backup 0.1.3 worker')
p.add_argument('category', choices=['website', 'database', 'monitor-sync'])
a = p.parse_args()
try:
    if a.category == 'monitor-sync':
        result = flush_queue()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        sys.exit(0 if 'error' not in result else 2)
    result = run_job(a.category, source='cron')
    print(json.dumps(result, ensure_ascii=False, indent=2))
    sys.exit(0 if result and all(x.get('status') for x in result) else 2)
except Exception as exc:
    print(str(exc), file=sys.stderr)
    sys.exit(1)
