#!/usr/bin/env bash
# 只备份新系统。由业务方配置调度，不安装 cron/systemd，不清理其他备份。
set -euo pipefail
if [[ $# != 2 ]]; then
  printf '%s\n' '用法：bash deploy/backup-next.sh /root/IT-shop/private/next.env /root/IT-shop/backups/next'
  exit 2
fi
next_env_file=$1
next_backup_dir=$(realpath -m -- "$2")
case "$next_backup_dir" in /root/IT-shop/backups/next|/root/IT-shop/backups/next/*) ;; *) exit 2 ;; esac
umask 077
mkdir -p "$next_backup_dir"
# 同一备份目录只允许一个本脚本运行，防止覆盖同秒的归档。
exec 9> "$next_backup_dir/.backup-next.lock"
flock -n 9 || { printf '%s\n' '新系统备份正在运行，本次未启动。' >&2; exit 1; }
next_compose_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
next_stamp=$(date -u +%Y%m%dT%H%M%SZ)
next_dump="$next_backup_dir/it-shop-next-$next_stamp.dump"
if [[ -e "$next_dump" || -e "$next_dump.partial" ]]; then
  printf '%s\n' '本秒备份产物已存在，未覆盖；稍后重试。' >&2
  exit 1
fi
# 失败留下 .partial 便于诊断，只有成功备份才改为 .dump。
docker compose --env-file "$next_env_file" -f "$next_compose_dir/prod.compose.yml" \
  -p it-shop-next exec -T db sh -c 'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' \
  > "$next_dump.partial"
docker compose --env-file "$next_env_file" -f "$next_compose_dir/prod.compose.yml" \
  -p it-shop-next exec -T db pg_restore --list < "$next_dump.partial" > /dev/null
mv -- "$next_dump.partial" "$next_dump"
# 仅删除本脚本命名前缀且超过14天的完成备份；不递归目录，不删除 .partial。
find "$next_backup_dir" -maxdepth 1 -type f -name 'it-shop-next-????????T??????Z.dump' -mtime +14 -delete
printf '%s\n' "新系统数据库备份完成：$next_dump"
