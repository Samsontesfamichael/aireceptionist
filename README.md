# AI Receptionist - Deployment Guide for Hostinger Ubuntu VPS

## Project Overview

**aireceptionist** is an AI middleware SIP server optimized for low-latency Amharic (`am-ET`) voice processing. It uses:

- **Google Gemini** for LLM responses
- **Azure Speech** for TTS (Amharic neural voice: `am-ET-MekdesNeural`)
- **Faster-Whisper** (small model) for local STT
- **PJSIP** for SIP signaling and media handling
- **PostgreSQL** for call detail record (CDR) persistence

Target hardware: 2 vCPU / 8 GB RAM Hostinger VPS.

---

## Directory Structure

```
aireceptionist/
├── docker-compose.yml          # Stack definition: AI handler + PostgreSQL
├── app/
│   ├── Dockerfile              # Multi-stage Python 3.10 build
│   ├── requirements.txt        # Python dependencies
│   ├── ai_handler.py           # Main SIP + AI pipeline
│   └── profile_config.py       # Amharic language profile config
├── postgres_data/              # Bind mount: PostgreSQL database (persistent)
├── whisper_model_cache/        # Bind mount: Faster-Whisper model cache (persistent)
├── logs/                       # Mounted volume for application logs
├── backup/
│   └── db_backup.sh            # Nightly PostgreSQL + Whisper backup script
└── readme/
    ├── backup.txt              # Backup instructions
    └── scheduler.txt           # Crontab instructions
```

---

## Prerequisites

- Hostinger Ubuntu VPS (Ubuntu 22.04 or 24.04 LTS recommended)
- SSH access (root or sudo-enabled user)
- Yeastar PBX IP and extension credentials (for production mode)
- API keys for Gemini and Azure Speech

---

## Step 1: Install Docker & Docker Compose

```bash
# Update system packages
apt update && apt upgrade -y

# Install Docker Engine and Compose plugin
apt install -y docker.io docker-compose-plugin

# Start and enable Docker daemon
systemctl enable --now docker

# Verify installation
docker --version
docker compose version
```

---

## Step 2: Deploy Application Files

```bash
# Create base directory and persistent data directories (bind mounts)
mkdir -p /opt/aireceptionist
mkdir -p /opt/aireceptionist/postgres_data
mkdir -p /opt/aireceptionist/whisper_model_cache
mkdir -p /opt/aireceptionist/logs
mkdir -p /opt/aireceptionist/backup

# Upload your local aireceptionist folder contents to /opt/aireceptionist/
# Ensure these paths exist on the VPS:
# - /opt/aireceptionist/docker-compose.yml
# - /opt/aireceptionist/app/
# - /opt/aireceptionist/postgres_data/    (persistent DB storage)
# - /opt/aireceptionist/whisper_model_cache/ (persistent model cache)
# - /opt/aireceptionist/logs/
# - /opt/aireceptionist/backup/db_backup.sh
```

---

## Step 3: Create Environment File

```bash
cat > /opt/aireceptionist/.env << 'EOF'
# AI Engine Configuration
GEMINI_API_KEY=your_gemini_api_key_here
AZURE_SPEECH_KEY=your_azure_speech_key_here
AZURE_SPEECH_REGION=eastus

# Deployment Mode: YEASTAR_PRODUCTION or KAMAILIO_LOOPBACK
DEPLOYMENT_MODE=YEASTAR_PRODUCTION

# Yeastar PBX Configuration
YEASTAR_PBX_IP=your_yeastar_pbx_ip_here
YEASTAR_EXT_NUM=700
YEASTAR_PASSWORD=your_yeastar_extension_password_here

# PostgreSQL Configuration
DB_NAME=ai_telephony
DB_USER=postgres
DB_PASSWORD=your_secure_postgres_password_here
EOF
```

---

## Step 4: Start the Stack

```bash
cd /opt/aireceptionist

# Build images and start containers in detached mode
docker compose up -d --build

# Verify containers are running
docker compose ps
```

Expected output:

```
NAME                    SERVICE             STATUS              PORTS
ai_sip_handler_prod     ai-sip-handler      running
ai_telephony_db         ai-postgres-db      running             127.0.0.1:5432->5432/tcp
```

---

## Step 5: Configure Firewall (UFW)

```bash
# Allow required ports
ufw allow 22/tcp      # SSH
ufw allow 5060/udp    # SIP signaling (Yeastar registration / production)
ufw allow 5070/udp    # SIP loopback listener (lab mode)
ufw allow 10000:20000/udp  # RTP audio range (adjust per Yeastar config)

# Enable firewall
ufw enable
```

---

## Step 6: Verify Deployment

```bash
# Check application logs
docker compose logs -f ai-sip-handler

# Check PostgreSQL logs if needed
docker compose logs ai-postgres-db
```

Successful startup logs should show:

- `Loading local Faster-Whisper 'small' model...`
- `Model loading complete. Transcription pipeline ready.`
- `Database connection schema successfully validated.`
- `Outward client mode armed. Registering to Yeastar PBX at ...` (production mode)
- OR `Standalone laboratory mode armed. Listening on loopback adapter port 5070.` (lab mode)

---

## Step 7: Auto-Start on Boot

Docker containers use `restart: always`, so they will auto-start when Docker starts. Ensure Docker starts on boot:

```bash
systemctl enable docker
```

---

## Step 8: Nightly Database Backup

```bash
# Make backup script executable
chmod +x /opt/aireceptionist/backup/db_backup.sh

# Add cron job (runs daily at midnight)
(crontab -l 2>/dev/null; echo "0 0 * * * /opt/aireceptionist/backup/db_backup.sh") | crontab -

# Verify cron job
crontab -l
```

---

## Code Reference

### `ai_handler.py` - Main SIP + AI Pipeline

| Component | Detail                                                               |
| --------- | -------------------------------------------------------------------- |
| STT       | Faster-Whisper`small` model, CPU-bound (2 threads), int8 quantized |
| LLM       | Google Gemini 1.5 Flash with Amharic system instruction              |
| TTS       | Azure Speech`am-ET-MekdesNeural`, Raw 8kHz 16-bit Mono PCM         |
| SIP       | PJSIP UDP transport (port 5060 production, 5070 lab)                 |
| Database  | PostgreSQL`call_detail_records` table with CDR logging             |

### `profile_config.py` - Language Profile

```python
AMHARIC_PROFILE = {
    "name": "Amharic Dedicated Voice Service",
    "whisper_code": "am",
    "azure_voice": "am-ET-MekdesNeural",
    "greeting": "ሲምቦል ቴክኖሎጂስ ስለደወሉ እናመሰግናለን። በምንድን ነው ልረዳዎት የምችለው?",
    "instruction": (
        "You are an expert professional AI receptionist answering a corporate phone call for Symbol Technologies. "
        "You must respond exclusively in the Amharic language using correct Ge'ez script syntax. "
        "Keep your answers brief, polite, helpful, and optimized for real-time speech synthesis. "
        "Do not output Latin characters under any circumstances."
    )
}
```

---

## Deployment Modes

| Mode                   | Behavior                                 | Port     |
| ---------------------- | ---------------------------------------- | -------- |
| `YEASTAR_PRODUCTION` | Registers to Yeastar PBX as SIP client   | 5060/udp |
| `KAMAILIO_LOOPBACK`  | Standalone lab mode, listens on loopback | 5070/udp |

Set via `.env`:

```env
DEPLOYMENT_MODE=YEASTAR_PRODUCTION
```

---

## Troubleshooting

```bash
# Rebuild containers after dependency changes
docker compose up -d --build

# Reset PostgreSQL volume (WARNING: deletes all data)
docker compose down -v
docker compose up -d

# Check container resource usage
docker stats

# Restart specific service
docker compose up -d --no-deps --force-recreate ai-sip-handler
```

---

## Data Persistence & Protection

This deployment uses **bind mounts** instead of Docker named volumes to ensure data survives accidental volume removal. All persistent data lives on the host filesystem under `/opt/aireceptionist/`.

### Persistent Storage Layout

| Host Path                                    | Container Mount                 | Data                               | Size             |
| -------------------------------------------- | ------------------------------- | ---------------------------------- | ---------------- |
| `/opt/aireceptionist/postgres_data/`       | `/var/lib/postgresql/data`    | PostgreSQL DB (call records, CDRs) | Grows with usage |
| `/opt/aireceptionist/whisper_model_cache/` | `/root/.cache/faster-whisper` | Faster-Whisper model (~1GB)        | ~1-2 GB          |
| `/opt/aireceptionist/logs/`                | `/opt/aireceptionist/logs`    | Application logs                   | Grows with usage |
| `/opt/aireceptionist/backup/`              | (host only)                     | Nightly compressed backups         | ~100-500 MB      |

### Protection Methods Against Accidental Data Loss

| Method                      | Protection Against         | Implementation                                 |
| --------------------------- | -------------------------- | ---------------------------------------------- |
| **Bind Mounts**       | `docker compose down -v` | Data stored on host FS, not Docker volumes     |
| **Automated Backups** | Disk failure, human error  | Nightly cron job compresses DB + Whisper cache |
| **Off-site Sync**     | VPS failure                | Optional rsync/rclone to remote backup         |
| **Host Snapshots**    | OS corruption              | LVM/ZFS snapshots (if available on VPS)        |

### Bind Mount Advantage

Named Docker volumes are managed by Docker and **can be accidentally deleted** with `docker compose down -v`. By using bind mounts:

```yaml
# docker-compose.yml
services:
  ai-postgres-db:
    volumes:
      - /opt/aireceptionist/postgres_data:/var/lib/postgresql/data
  ai-sip-handler:
    volumes:
      - /opt/aireceptionist/whisper_model_cache:/root/.cache/faster-whisper
```

The data is **directly visible and manageable** on the host filesystem and is **not removed** by Docker commands.

---

## Automated Backup Strategy

### What Gets Backed Up

The enhanced `db_backup.sh` script creates nightly compressed archives of:

1. **PostgreSQL logical dump** (`telephony_cdr_YYYYMMDD_HHMMSS.sql.gz`)

   - Contains all call detail records and schema
   - Retained for 30 days
2. **Whisper model cache** (`whisper_cache_YYYYMMDD_HHMMSS.tar.gz`)

   - Avoids re-downloading the ~1GB model after volume recreation
   - Retained for 30 days

### Restore Procedure

If data is lost or containers are recreated:

```bash
# 1. Recreate bind mount directories (if missing)
mkdir -p /opt/aireceptionist/postgres_data
mkdir -p /opt/aireceptionist/whisper_model_cache

# 2. Start containers (they will initialize empty DB)
cd /opt/aireceptionist
docker compose up -d --build

# 3. Restore PostgreSQL from latest backup
LATEST_DB=$(ls -t /opt/aireceptionist/backup/telephony_cdr_*.sql.gz | head -1)
gunzip -c "$LATEST_DB" | docker exec -i ai_telephony_db psql -U postgres ai_telephony

# 4. Restore Whisper model cache (optional, saves download time)
LATEST_WHISPER=$(ls -t /opt/aireceptionist/backup/whisper_cache_*.tar.gz | head -1)
tar xzf "$LATEST_WHISPER" -C /opt/aireceptionist/
```

### Optional: Off-Site Backup Sync

Add to crontab for extra safety:

```bash
# Sync backups to remote server daily at 2 AM
0 2 * * * rsync -avz /opt/aireceptionist/backup/ user@backup-server:/backups/aireceptionist/
```

---

## Important Notes

| Item                     | Detail                                                                                                                                                                                                  |
| ------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Storage**        | Uses bind mounts (`/opt/aireceptionist/postgres_data/`, `/opt/aireceptionist/whisper_model_cache/`) instead of Docker named volumes. Data survives `docker compose down` unless manually deleted. |
| **Database**       | PostgreSQL runs on`127.0.0.1:5432` inside the container. The app connects via host network.                                                                                                           |
| **Whisper Model**  | The`small` model (~1GB) is downloaded on first run and cached at `/opt/aireceptionist/whisper_model_cache/` on the host.                                                                            |
| **Audio Codec**    | Raw 8kHz 16-bit mono PCM. Ensure Yeastar and the VPS support this payload.                                                                                                                              |
| **Resource Usage** | Designed for 2 vCPU / 8 GB RAM. Monitor with`docker stats`.                                                                                                                                           |
| **Network Mode**   | Uses`network_mode: host` for direct RTP/audio handling.                                                                                                                                               |

### Recovery After Accidental Deletion

If `/opt/aireceptionist/postgres_data/` or `/opt/aireceptionist/whisper_model_cache/` is accidentally deleted:

```bash
# 1. Recreate directories
mkdir -p /opt/aireceptionist/{postgres_data,whisper_model_cache}

# 2. Restart containers
cd /opt/aireceptionist
docker compose up -d --build

# 3. Restore from latest backups
LATEST_DB=$(ls -t /opt/aireceptionist/backup/telephony_cdr_*.sql.gz | head -1)
gunzip -c "$LATEST_DB" | docker exec -i ai_telephony_db psql -U postgres ai_telephony

LATEST_WHISPER=$(ls -t /opt/aireceptionist/backup/whisper_cache_*.tar.gz | head -1)
tar xzf "$LATEST_WHISPER" -C /opt/aireceptionist/
```
