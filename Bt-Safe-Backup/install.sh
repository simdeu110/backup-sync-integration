#!/bin/bash
set -euo pipefail
PLUGIN_NAME="btsafebackup"
PANEL_PLUGIN_DIR="/www/server/panel/plugin/${PLUGIN_NAME}"
case "${1:-install}" in
  install)
    if [ ! -d /www/server/panel ]; then echo "未检测到宝塔面板目录 /www/server/panel" >&2; exit 1; fi
    mkdir -p "$PANEL_PLUGIN_DIR/config" "$PANEL_PLUGIN_DIR/logs" "$PANEL_PLUGIN_DIR/tmp"
    chmod 700 "$PANEL_PLUGIN_DIR/config" "$PANEL_PLUGIN_DIR/logs" "$PANEL_PLUGIN_DIR/tmp"
    find "$PANEL_PLUGIN_DIR" -type f -name '*.py' -exec chmod 600 {} \;
    chmod 755 "$PANEL_PLUGIN_DIR/worker.py" "$PANEL_PLUGIN_DIR/install.sh"
    echo "安装文件权限初始化完成。首次进入插件后配置 FTPS。"
    ;;
  uninstall)
    # Only remove this plugin's dedicated cron file and plugin-owned directory.
    rm -f /etc/cron.d/btsafebackup /etc/cron.d/btsafebackup-monitor-sync
    rm -rf "$PANEL_PLUGIN_DIR"
    echo "已清理 btsafebackup 自有文件及专属计划任务；不会删除远端备份或其他插件数据。"
    ;;
  *) echo "用法: bash install.sh [install|uninstall]" >&2; exit 2 ;;
esac
