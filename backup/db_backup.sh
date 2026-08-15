#!/bin/bash
# Enterprise Database Automated Backup Script
BACKUP_DIR="/opt/aireceptionist/backup"
TIMESTAMP=$(date +%Y%m%d_%H%M%S)
BACKUP_FILE="${BACKUP_DIR}/telephony_cdr_${TIMESTAMP}.sql"

logger -t DB_BACKUP "Starting automated production PostgreSQL volume export sequence."

# Execute hot pg_dump extraction inside the live running database container
docker exec ai_telephony_db pg_dump -U postgres ai_telephony > "${BACKUP_FILE}"

if [ $? -eq 0 ]; then
    logger -t DB_BACKUP "Database backup completed successfully: ${BACKUP_FILE}"
    # Compress the file to preserve host storage layout space
    gzip "${BACKUP_FILE}"
    # Retain exactly 30 days of historical data logs, purge older archives
    find "${BACKUP_DIR}" -name "telephony_cdr_*.sql.gz" -mtime +30 -exec rm {} \;
else
    logger -t DB_BACKUP "CRITICAL: Database backup extraction sequence failed."
    exit 1
fi

# Backup Whisper model cache (bind-mounted to host)
WHISPER_BACKUP="${BACKUP_DIR}/whisper_cache_${TIMESTAMP}.tar.gz"
tar czf "${WHISPER_BACKUP}" -C /opt/aireceptionist whisper_model_cache
find "${BACKUP_DIR}" -name "whisper_cache_*.tar.gz" -mtime +30 -exec rm {} \;