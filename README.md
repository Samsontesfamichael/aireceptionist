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
- Tailscale installed on VPS and your local machine (for testing/remote access)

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

## Step 3: Install Tailscale (Recommended for Testing/Remote Access)

Tailscale provides a secure, private network between your laptop and VPS without port forwarding.

**On the VPS:**
```bash
curl -fsSL https://tailscale.com/install.sh | sh
systemctl enable --now tailscaled
tailscale up
# Note the Tailscale IP (e.g., 100.71.202.75)
tailscale ip
```

**On your laptop:**
```bash
# Install Tailscale from https://tailscale.com/download
# Sign in with the same account
# Note your laptop's Tailscale IP
tailscale ip
```

---

## Step 4: Create Environment File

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

## Step 5: Start the Stack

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

## Step 6: Configure Firewall (UFW)

```bash
# Allow required ports
ufw allow 22/tcp      # SSH
ufw allow 5060/udp    # SIP signaling (Yeastar registration / production)
ufw allow 5070/udp    # SIP loopback listener (lab mode)
ufw allow 10000:20000/udp  # RTP audio range (adjust per Yeastar config)
ufw allow in on tailscale0 to any port 5060 proto udp   # allow SIP traffic specifically from your Tailscale network 
# Enable firewall
ufw enable
```

---

## Step 7: Testing with MicroSIP (Local Laptop)

Use MicroSIP on your laptop to test the AI Receptionist. This section covers both **registration** and **call flow**.

### 7.1 MicroSIP Account Configuration

Open MicroSIP → **Settings** → **Accounts** → **Add** and enter:

| Field | Value |
|-------|-------|
| Account name | `ai-vps` |
| SIP Server (Domain) | `100.71.202.75` (replace with your VPS Tailscale IP) |
| SIP Proxy | `100.71.202.75:5060` |
| Username | `700` (or your YEASTAR_EXT_NUM) |
| Password | `your_yeastar_extension_password` |
| Authorization user | leave blank (or same as Username if required) |
| Transport | UDP |
| Register | checked |
| Local SIP port | default (ephemeral) |
| STUN | leave blank (not needed over Tailscale) |

Click **Save** and watch MicroSIP status: it should show **Registered** or a green dot.

### 7.2 Verify Registration on VPS

```bash
# Watch ai-sip-handler logs while MicroSIP registers
docker compose logs --tail 200 --follow ai-sip-handler

# In another terminal, capture SIP packets to confirm registration
sudo tcpdump -nn -i any port 5060 -w /tmp/sip-try.pcap
# Let it run, then attempt registration from MicroSIP, then stop with Ctrl+C
# Inspect:
sudo tcpdump -nn -r /tmp/sip-try.pcap -A | sed -n '1,200p'
```

You should see:
- `REGISTER` from your laptop's Tailscale IP to `100.71.202.75`
- `401 Unauthorized` challenge
- Second `REGISTER` with credentials
- `200 OK` from the VPS

### 7.3 Test a Call

1. **Dial the AI extension** from MicroSIP:
   - Internal extension: `700` (or your configured extension)
   - Or SIP URI: `sip:700@100.71.202.75`

2. **Expected call flow**:
   - MicroSIP sends `INVITE` to VPS
   - ai-sip-handler answers with `200 OK`
   - Audio path is established (RTP)
   - You should hear the Amharic greeting: *"ሲምቦል ቴክኖሎጂስ ስለደወሉ እናመሰግናለን። በምንድን ነው ልረዳዎት የምችለው?"*
   - Speak after the greeting; the AI will transcribe, process, and respond via Azure TTS

### 7.4 MicroSIP Troubleshooting

| Symptom | Check |
|---------|-------|
| **Registration fails** | MicroSIP menu → View Log. Look for `401`, `403`, or timeout. Verify username/password and Tailscale IP. |
| **No packets on VPS** | Ensure laptop Tailscale is connected. Check `ufw` allows UDP 5060 from Tailscale interface. |
| **Call connects but no audio** | Check RTP ports. Ensure `network_mode: host` is set in docker-compose.yml. Verify `ss -ulpn \| grep 5060` on VPS. |
| **One-way audio** | Check firewall allows RTP range `10000:20000/udp`. Verify no NAT interference. |

---

## Step 8: Verify Deployment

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

## Step 9: Auto-Start on Boot

Docker containers use `restart: always`, so they will auto-start when Docker starts. Ensure Docker starts on boot:

```bash
systemctl enable docker
```

---

## Step 10: Nightly Database Backup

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
| STT       | Faster-Whisper `small` model, CPU-bound (2 threads), int8 quantized |
| LLM       | Google Gemini 1.5 Flash with Amharic system instruction              |
| TTS       | Azure Speech `am-ET-MekdesNeural`, Raw 8kHz 16-bit Mono PCM         |
| SIP       | PJSIP UDP transport (port 5060 production, 5070 lab)                 |
| Database  | PostgreSQL `call_detail_records` table with CDR logging             |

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

## Testing Checklist

Use this checklist to verify the full call flow before going live:

- [ ] Docker containers are up: `docker compose ps`
- [ ] ai-sip-handler logs show model loaded and DB initialized
- [ ] MicroSIP registers successfully (green dot / "Registered")
- [ ] `tcpdump` on VPS shows REGISTER/401/200 exchange
- [ ] Outbound call from MicroSIP to extension `700` reaches ai-sip-handler
- [ ] Amharic greeting plays on inbound call
- [ ] Speaking after greeting triggers STT transcription in logs
- [ ] Gemini response appears in logs
- [ ] Azure TTS response plays back to caller
- [ ] Call ends and CDR is written to PostgreSQL

---

## Production Changes

After testing is complete, update the following before going live:

### Environment Variables

```bash
# /opt/aireceptionist/.env
DEPLOYMENT_MODE=YEASTAR_PRODUCTION
YEASTAR_PBX_IP=<your_production_pbx_ip>
YEASTAR_EXT_NUM=<production_extension>
YEASTAR_PASSWORD=<secure_password>
GEMINI_API_KEY=<production_key>
AZURE_SPEECH_KEY=<production_key>
AZURE_SPEECH_REGION=<azure_region>
DB_PASSWORD=<strong_db_password>
```

### Network & Firewall

```bash
# Restrict SIP access to Yeastar PBX IP only
ufw delete allow 5060/udp
ufw allow from <yeastar_pbx_ip> to any port 5060 proto udp

# If not using Tailscale in production, remove Tailscale rule
ufw delete allow in on tailscale0 to any port 5060 proto udp

# Enable fail2ban for SIP brute-force protection
apt install -y fail2ban
cat > /etc/fail2ban/jail.local << 'EOF'
[sshd]
enabled = true
port = 22

[sip]
enabled = true
port = 5060
protocol = udp
maxretry = 3
EOF
systemctl restart fail2ban
```

### Resource Limits

Add resource constraints to `docker-compose.yml` under `ai-sip-handler`:

```yaml
services:
  ai-sip-handler:
    deploy:
      resources:
        limits:
          cpus: "1.5"
          memory: 4G
        reservations:
          cpus: "1.0"
          memory: 2G
```

### Monitoring

```bash
# Install basic monitoring
apt install -y htop iotop

# Set up log rotation
cat > /etc/logrotate.d/aireceptionist << 'EOF'
/opt/aireceptionist/logs/*.log {
    daily
    rotate 14
    compress
    missingok
    notifempty
}
EOF

# Health check endpoint (optional)
# Add to ai_handler.py or use a simple script to verify container health
```

### Backup Verification

```bash
# Test backup script manually
/opt/aireceptionist/backup/db_backup.sh

# Verify backup file exists
ls -lh /opt/aireceptionist/backup/

# Test restore procedure (in staging first!)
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
| **Database**       | PostgreSQL runs on `127.0.0.1:5432` inside the container. The app connects via host network.                                                                                                           |
| **Whisper Model**  | The `small` model (~1GB) is downloaded on first run and cached at `/opt/aireceptionist/whisper_model_cache/` on the host.                                                                            |
| **Audio Codec**    | Raw 8kHz 16-bit mono PCM. Ensure Yeastar and the VPS support this payload.                                                                                                                              |
| **Resource Usage** | Designed for 2 vCPU / 8 GB RAM. Monitor with `docker stats`.                                                                                                                                           |
| **Network Mode**   | Uses `network_mode: host` for direct RTP/audio handling.                                                                                                                                               |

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

---

## Common SIP Error Responses

| Response | Meaning | Action |
|----------|---------|--------|
| `401 Unauthorized` | Normal first challenge; client should re-send credentials | Wait for second REGISTER with credentials |
| `407 Proxy Authentication Required` | Proxy auth challenge | Client should re-send with proxy credentials |
| `403 Forbidden` | Credentials wrong | Check username/password in MicroSIP and `.env` |
| `404 Not Found` | Extension/domain not found | Verify SIP Server IP and extension number |
| No packets on VPS | MicroSIP pointing to wrong IP, Tailscale not connected, or firewall blocking | Check Tailscale connectivity and `ufw` rules |

---

## License

Internal use - Symbol Technologies AI Receptionist
