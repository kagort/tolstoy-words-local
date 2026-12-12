#!/bin/sh
# Резервная копия базы вручную: ./deploy/backup.sh  (запускать из папки проекта)
# Ежедневные копии делает контейнер backup (docker-compose.yml, deploy/backup-loop.sh) — cron больше не нужен.
set -e
cd "$(dirname "$0")/.."
. ./.env 2>/dev/null || true
mkdir -p backups
FILE="backups/tolstoy-$(date +%Y-%m-%d_%H%M).dump"
docker compose exec -T db pg_dump --exclude-table-data=public.registration_details -U "${DB_USER:-postgres}" -d "${DB_NAME:-tolstoy}" -Fc --exclude-schema='account_data_*' > "$FILE"
echo "$(date '+%F %T') копия сохранена: $FILE ($(du -h "$FILE" | cut -f1))"
# храним копии 14 дней
find backups -name 'tolstoy-*.dump' -mtime +14 -delete
