#!/usr/bin/env bash
# SUPOCLIP_SELFHEAL_REV=v4_nextserver_winmux
# =============================================================================
# SupoClip Universal Self-Heal, Recovery & Live Updater (WSL 1/2 & Ubuntu 22.04+)
# =============================================================================
# Checks ALL layers without double-installing existing components:
#   1. Secrets & SSLIP.IO configuration (Port 1978 + 443)
#   2. System packages (PostgreSQL, Redis, Python3, Node.js 20+, Deno, FFmpeg 8.1, bgutil)
#   3. Git repository sync (newest commit across main & arena/* branches)
#   4. PostgreSQL role/database & schema migrations
#   5. Python backend .venv health & packages
#   6. Next.js standalone frontend & Prisma engine (hash-cached, zero redundant builds)
#   7. Supervisor with 2-CPU-core cap, OpenRouter :free Smart-Router & Buffer
# =============================================================================
set -euo pipefail

export DEBIAN_FRONTEND=noninteractive
export PNPM_HOME="${PNPM_HOME:-/root/.local/share/pnpm}"
export PATH="/usr/local/bin:/opt/ffmpeg8/bin:${PNPM_HOME}:/pnpm:/root/.local/bin:/root/.cargo/bin:/root/.deno/bin:/usr/sbin:/usr/bin:/sbin:/bin:${PATH:-}"

APP_DIR="${APP_DIR:-/opt/supoclip}"
REPO_URL="${REPO_URL:-https://github.com/Woolvayne/supoclip.git}"
REPO_BRANCH="${REPO_BRANCH:-auto}"
MAX_CORES="${SUPOCLIP_MAX_CPU_CORES:-2}"
FORCE_REBUILD="${FORCE_REBUILD:-0}"
FORCE_FRONTEND_BUILD="${FORCE_FRONTEND_BUILD:-${FORCE_REBUILD}}"
SUPOCLIP_EXTERNAL_SUPERVISOR="${SUPOCLIP_EXTERNAL_SUPERVISOR:-0}"
USE_PORT_MUX="${USE_PORT_MUX:-0}"

# -----------------------------------------------------------------------------
# Frontend smoke test: the page has to be usable, not just HTTP 200.
# A build whose JS chunks are missing, or a page that renders the Next error
# boundary, still answers 200/307 - which is exactly how "the website says OK
# but never loads" happens. This checks content, error markers and one chunk.
# -----------------------------------------------------------------------------
frontend_page_ok() {
  local base="$1" label="${2:-Frontend}" page code asset asset_code
  page="$(mktemp)"
  code="$(curl -s -o "${page}" -w '%{http_code}' --max-time 10 -L "${base}/sign-in" || true)"
  if [[ -z "${code}" ]]; then
    code="000"
  fi
  if [[ ! "${code}" =~ ^(200|302|307|308)$ ]]; then
    echo "[WARNUNG] ${label}: /sign-in antwortet mit HTTP ${code}." >&2
    rm -f "${page}"
    return 1
  fi
  if [[ ! -s "${page}" ]]; then
    echo "[WARNUNG] ${label}: /sign-in liefert eine leere Seite." >&2
    rm -f "${page}"
    return 1
  fi
  if grep -qiE "__next_error__|application error: a (server|client)|module not found|we couldn(&#x27;|')t load|internal server error" "${page}"; then
    echo "[WARNUNG] ${label}: /sign-in liefert eine Fehlerseite statt der App:" >&2
    grep -oiE "(__next_error__|module not found|we couldn&#x27;t load[^<]{0,40}|internal server error|application error[^<]{0,40})" "${page}" | head -n 3 >&2 || true
    rm -f "${page}"
    return 1
  fi
  if ! grep -qi "supoclip" "${page}"; then
    echo "[WARNUNG] ${label}: /sign-in enthaelt keinen SupoClip-Inhalt." >&2
    head -c 300 "${page}" >&2 || true
    echo >&2
    rm -f "${page}"
    return 1
  fi
  asset="$(grep -oE '/_next/static/[^"]+\.js' "${page}" | head -n 1 || true)"
  rm -f "${page}"
  if [[ -n "${asset}" ]]; then
    asset_code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "${base}${asset}" || true)"
    if [[ "${asset_code}" != "200" ]]; then
      echo "[WARNUNG] ${label}: JS-Bundle ${asset} fehlt (HTTP ${asset_code:-000}); die Seite bliebe im Browser leer." >&2
      return 1
    fi
  fi
  return 0
}

stop_supoclip_processes() {
  pkill -f "[r]un_supervisor.sh" >/dev/null 2>&1 || true
  pkill -f "[p]ort1978_mux.js" >/dev/null 2>&1 || true
  pkill -f "[s]rc.workers.run_workers" >/dev/null 2>&1 || true
  pkill -f "[s]rc.workers.tasks.WorkerSettings" >/dev/null 2>&1 || true
  pkill -f "[s]rc.workers.cron_worker.CronWorkerSettings" >/dev/null 2>&1 || true
  pkill -f "[s]rc.workers.ai_worker.AIWorkerSettings" >/dev/null 2>&1 || true
  pkill -f "[s]upoclip_mcp.server" >/dev/null 2>&1 || true
  pkill -f "[u]vicorn src.main:app" >/dev/null 2>&1 || true
  pkill -f "^next-server" >/dev/null 2>&1 || true
  pkill -f "[s]erver-request-timeout.cjs" >/dev/null 2>&1 || true

  local port_pids=""
  if command -v ss >/dev/null 2>&1; then
    port_pids="$(ss -tlnp '( sport = :3107 or sport = :8000 or sport = :9100 )' 2>/dev/null | grep -oE 'pid=[0-9]+' | cut -d= -f2 | sort -u || true)"
    for p in ${port_pids}; do
      kill "${p}" >/dev/null 2>&1 || true
    done
  fi
  if command -v fuser >/dev/null 2>&1; then
    fuser -k 3107/tcp >/dev/null 2>&1 || true
    fuser -k 8000/tcp >/dev/null 2>&1 || true
    fuser -k 9100/tcp >/dev/null 2>&1 || true
  fi
  sleep 1

  if (echo >/dev/tcp/127.0.0.1/3107) >/dev/null 2>&1 || (echo >/dev/tcp/127.0.0.1/8000) >/dev/null 2>&1 || (echo >/dev/tcp/127.0.0.1/9100) >/dev/null 2>&1; then
    pkill -9 -f "^next-server" >/dev/null 2>&1 || true
    pkill -9 -f "[s]erver-request-timeout.cjs" >/dev/null 2>&1 || true
    pkill -9 -f "[u]vicorn src.main:app" >/dev/null 2>&1 || true
    pkill -9 -f "[s]upoclip_mcp.server" >/dev/null 2>&1 || true
    if command -v ss >/dev/null 2>&1; then
      port_pids="$(ss -tlnp '( sport = :3107 or sport = :8000 or sport = :9100 )' 2>/dev/null | grep -oE 'pid=[0-9]+' | cut -d= -f2 | sort -u || true)"
      for p in ${port_pids}; do
        kill -9 "${p}" >/dev/null 2>&1 || true
      done
    fi
    if command -v fuser >/dev/null 2>&1; then
      fuser -k -9 3107/tcp >/dev/null 2>&1 || true
      fuser -k -9 8000/tcp >/dev/null 2>&1 || true
      fuser -k -9 9100/tcp >/dev/null 2>&1 || true
    fi
    sleep 1
  fi
}

mkdir -p "${APP_DIR}" /var/lib/supoclip/uploads /var/lib/supoclip/clips /var/log/supoclip

# -----------------------------------------------------------------------------
# [Bereich A] Secrets & SSLIP.IO Konfiguration (Port 1978 + 443)
# -----------------------------------------------------------------------------
echo "==> [A/G] Pruefe Konfiguration, Secrets & sslip.io-Adresse (Port 1978)..."
SECRETS_FILE="${APP_DIR}/.secrets.env"
SECRETS_BACKUP="/root/.supoclip_secrets_backup.env"

if [[ -f "${SECRETS_FILE}" ]]; then
  cp -fp "${SECRETS_FILE}" "${SECRETS_BACKUP}"
  chmod 600 "${SECRETS_BACKUP}"
  # shellcheck disable=SC1090
  source "${SECRETS_FILE}"
elif [[ -f "${SECRETS_BACKUP}" ]]; then
  cp -fp "${SECRETS_BACKUP}" "${SECRETS_FILE}"
  chmod 600 "${SECRETS_FILE}"
  # shellcheck disable=SC1090
  source "${SECRETS_FILE}"
fi

# Rescue existing keys from run_supervisor.sh or backend/.env if .secrets.env was missing
for candidate_env in "${APP_DIR}/backend/.env" "${APP_DIR}/run_supervisor.sh"; do
  if [[ -f "${candidate_env}" ]]; then
    if [[ -z "${OPENROUTER_KEY:-}" ]]; then
      RESCUED_OR="$(grep -Eo 'OPENROUTER_API_KEY=["'"'"']?sk-or-[A-Za-z0-9_-]+' "${candidate_env}" 2>/dev/null | head -n1 | cut -d= -f2 | tr -d '"'"'" || true)"
      [[ -n "${RESCUED_OR}" ]] && OPENROUTER_KEY="${RESCUED_OR}"
    fi
    if [[ -z "${PG_PASS:-}" ]]; then
      RESCUED_PG="$(grep -Eo 'postgresql(\+asyncpg)?://supoclip:[^@]+@127\.0\.0\.1' "${candidate_env}" 2>/dev/null | head -n1 | sed -E 's|.*://supoclip:([^@]+)@.*|\1|' || true)"
      [[ -n "${RESCUED_PG}" && "${RESCUED_PG}" != '${PG_PASS}' ]] && PG_PASS="${RESCUED_PG}"
    fi
  fi
done

# Groq-Key: die Transkription laeuft ueber Groq, also einen bereits hinterlegten
# Key uebernehmen, statt ihn erneut eintragen zu muessen. Groq-Keys beginnen
# immer mit "gsk_", egal unter welchem Variablennamen sie gespeichert wurden.
GROQ_KEY="${GROQ_KEY:-${GROQ_API_KEY:-}}"
if [[ -z "${GROQ_KEY:-}" ]]; then
  for candidate_env in "${SECRETS_FILE}" "${SECRETS_BACKUP}" "${APP_DIR}/backend/.env" "${APP_DIR}/.env" "${APP_DIR}/run_supervisor.sh"; do
    [[ -f "${candidate_env}" ]] || continue
    RESCUED_GROQ="$(grep -Eo 'gsk_[A-Za-z0-9_-]{20,}' "${candidate_env}" 2>/dev/null | head -n1 || true)"
    if [[ -n "${RESCUED_GROQ}" ]]; then
      GROQ_KEY="${RESCUED_GROQ}"
      echo "==> Vorhandenen Groq-Key aus ${candidate_env} uebernommen (Transkription)."
      break
    fi
  done
fi

# Der Key, den GroqKey-setzen.bat schreibt, liegt ausserhalb des Checkouts und
# ist damit die juengste bewusste Aktion des Nutzers: er gewinnt gegen einen
# eventuell alten/verbrannten Key aus .secrets.env (falscher Key = 401 = Rueckfall
# auf lokale Whisper-Transkription, also minutenlang statt sekundenlang).
GROQ_KEY_FILE_PATH="${GROQ_API_KEY_FILE:-/var/lib/supoclip/groq.key}"
if [[ -f "${GROQ_KEY_FILE_PATH}" ]]; then
  FILE_GROQ_KEY="$(grep -Eo 'gsk_[A-Za-z0-9_-]{20,}' "${GROQ_KEY_FILE_PATH}" 2>/dev/null | head -n1 || true)"
  if [[ -n "${FILE_GROQ_KEY}" && "${FILE_GROQ_KEY}" != "${GROQ_KEY:-}" ]]; then
    GROQ_KEY="${FILE_GROQ_KEY}"
    echo "==> Groq-Key aus ${GROQ_KEY_FILE_PATH} uebernommen (Transkription)."
  fi
fi

# Ein gespeicherter, aber ungueltiger Key ist die haeufigste Ursache fuer
# "Transkription dauert immer noch ewig": Groq antwortet 401, das Backend faellt
# still auf lokale Whisper-Transkription zurueck (Minuten statt Sekunden). Deshalb
# wird der Key hier einmal gegen die Groq-API geprueft und das Ergebnis deutlich
# gemeldet.
GROQ_KEY_STATE="unset"
if [[ -n "${GROQ_KEY:-}" ]]; then
  GROQ_HTTP_CODE="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 \
    -H "Authorization: Bearer ${GROQ_KEY}" https://api.groq.com/openai/v1/models 2>/dev/null || echo 000)"
  case "${GROQ_HTTP_CODE}" in
    200) GROQ_KEY_STATE="valid"; echo "==> Groq-Key geprueft: gueltig (Transkription in der Cloud)." ;;
    000|"") GROQ_KEY_STATE="offline"; echo "    [HINWEIS] Groq-API nicht erreichbar - Key ungeprueft." ;;
    401|403) GROQ_KEY_STATE="invalid"; echo "    [WARNUNG] Groq lehnt den Key ab (HTTP ${GROQ_HTTP_CODE}) - es wird LOKAL und langsam transkribiert."; echo "              Neuen Key: https://console.groq.com/keys  -  dann GroqKey-setzen.bat doppelklicken." ;;
    *) GROQ_KEY_STATE="http_${GROQ_HTTP_CODE}"; echo "    [HINWEIS] Groq antwortet mit HTTP ${GROQ_HTTP_CODE} - Key ungeprueft." ;;
  esac
fi

HOST_CORES_INFO="$(nproc 2>/dev/null || echo '?')"
echo "==> CPU: ${HOST_CORES_INFO} Kerne - der Render-Worker nutzt alle bis auf einen reservierten (max 8); bei hoechstens 2 Kernen wird x264 'veryfast' statt 'medium' verwendet."

DETECTED_IP="$(curl -fsSL --max-time 5 https://api.ipify.org 2>/dev/null || curl -fsSL --max-time 5 https://ifconfig.me 2>/dev/null || echo "${PUBLIC_IP:-127.0.0.1}")"
DETECTED_IP="$(echo "${DETECTED_IP}" | tr -d '[:space:]')"
if [[ "${DETECTED_IP}" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  PUBLIC_IP="${DETECTED_IP}"
else
  PUBLIC_IP="${PUBLIC_IP:-127.0.0.1}"
fi

HTTPS_PORT="${HTTPS_PORT:-1978}"
SSLIP_HOST="${PUBLIC_IP//./-}.sslip.io"
PRIMARY_URL="https://${SSLIP_HOST}:${HTTPS_PORT}"
STD_HTTPS_URL="https://${SSLIP_HOST}"

rand_hex() {
  openssl rand -hex 24 2>/dev/null || python3 -c "import secrets; print(secrets.token_hex(24))"
}

PG_PASS="${PG_PASS:-$(rand_hex)}"
AUTH_SEC="${AUTH_SEC:-$(rand_hex)}"
BACK_SEC="${BACK_SEC:-$(rand_hex)}"
MCP_SEC="${MCP_SEC:-$(rand_hex)}"
ENC_SEC="${ENC_SEC:-$(python3 -c 'import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())' 2>/dev/null || rand_hex)}"
OPENROUTER_KEY="${OPENROUTER_KEY:-${OPENROUTER_API_KEY:-}}"
FX_MODE="${FX_MODE:-off}"

cat <<EOF > "${SECRETS_FILE}"
PUBLIC_IP="${PUBLIC_IP}"
HTTPS_PORT="${HTTPS_PORT}"
SSLIP_HOST="${SSLIP_HOST}"
PG_PASS="${PG_PASS}"
AUTH_SEC="${AUTH_SEC}"
BACK_SEC="${BACK_SEC}"
MCP_SEC="${MCP_SEC}"
ENC_SEC="${ENC_SEC}"
OPENROUTER_KEY="${OPENROUTER_KEY}"
GROQ_KEY="${GROQ_KEY:-}"
FX_MODE="${FX_MODE}"
EOF
chmod 600 "${SECRETS_FILE}"
cp -fp "${SECRETS_FILE}" "${SECRETS_BACKUP}"
chmod 600 "${SECRETS_BACKUP}"
echo "    [OK] Adresse konfiguriert: ${PRIMARY_URL} (und ${STD_HTTPS_URL})"

# -----------------------------------------------------------------------------
# [Bereich B] Linux-Systempakete, FFmpeg 8.1, Node.js, Deno & bgutil pruefen
# -----------------------------------------------------------------------------
echo "==> [B/G] Pruefe Linux-Systempakete & Media-Tools (installiere NUR Fehlendes)..."
MISSING_PKGS=()
command -v curl >/dev/null 2>&1 || MISSING_PKGS+=(curl ca-certificates)
command -v git >/dev/null 2>&1 || MISSING_PKGS+=(git)
command -v xz >/dev/null 2>&1 || MISSING_PKGS+=(xz-utils)
command -v unzip >/dev/null 2>&1 || MISSING_PKGS+=(unzip)
command -v psql >/dev/null 2>&1 || MISSING_PKGS+=(postgresql postgresql-contrib)
command -v redis-server >/dev/null 2>&1 || MISSING_PKGS+=(redis-server)
command -v python3 >/dev/null 2>&1 || MISSING_PKGS+=(python3 python3-venv python3-pip)
python3 -m venv --help >/dev/null 2>&1 || MISSING_PKGS+=(python3-venv)
command -v fc-list >/dev/null 2>&1 || MISSING_PKGS+=(fontconfig fonts-dejavu-core fonts-liberation fonts-noto-color-emoji)

if (( ${#MISSING_PKGS[@]} > 0 )); then
  echo "    [REPAIR] Installiere fehlende Systempakete: ${MISSING_PKGS[*]}"
  apt-get update -qq
  apt-get install -y -qq "${MISSING_PKGS[@]}"
else
  echo "    [OK] Alle Basis-Systempakete (PostgreSQL, Redis, Python3, Git, Fonts) vorhanden."
fi

# Node.js >= 20 pruefen
NEED_NODE=0
if ! command -v node >/dev/null 2>&1; then
  NEED_NODE=1
else
  NODE_MAJOR="$(node -v | sed -E 's/^v([0-9]+).*/\1/' || echo 0)"
  if (( NODE_MAJOR < 18 )); then
    NEED_NODE=1
  fi
fi
if [[ "${NEED_NODE}" == "1" ]]; then
  echo "    [REPAIR] Installiere Node.js 20 LTS..."
  curl -fsSL https://deb.nodesource.com/setup_20.x | bash -
  apt-get install -y -qq nodejs
else
  echo "    [OK] Node.js vorhanden ($(node -v))."
fi

# Statisches FFmpeg 8.1 GPL pruefen
if [[ -f /usr/local/bin/ffmpeg ]] && head -c 2 /usr/local/bin/ffmpeg 2>/dev/null | grep -q '#!'; then
  rm -f /usr/local/bin/ffmpeg
fi
if ! /usr/local/bin/ffmpeg -version 2>/dev/null | grep -qE "version (n?[6789]|8\.)"; then
  echo "    [REPAIR] Installiere statisches FFmpeg 8.1 GPL..."
  mkdir -p /opt/ffmpeg8
  curl -fL --retry 3 \
    "https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/download/latest/ffmpeg-n8.1-latest-linux64-gpl-8.1.tar.xz" \
    -o /tmp/ffmpeg8.tar.xz
  tar -xJf /tmp/ffmpeg8.tar.xz -C /opt/ffmpeg8 --strip-components=1
  rm -f /tmp/ffmpeg8.tar.xz
  ln -sf /opt/ffmpeg8/bin/ffmpeg /usr/local/bin/ffmpeg
  ln -sf /opt/ffmpeg8/bin/ffprobe /usr/local/bin/ffprobe
else
  echo "    [OK] Statisches FFmpeg bereit ($(/usr/local/bin/ffmpeg -version | head -n 1 | awk '{print $1, $2, $3}'))."
fi

# Deno Runtime pruefen
if ! command -v deno >/dev/null 2>&1 && [[ ! -x /usr/local/bin/deno && ! -x /root/.deno/bin/deno ]]; then
  echo "    [REPAIR] Installiere Deno Runtime..."
  curl -fsSL https://deno.land/install.sh | DENO_INSTALL=/usr/local sh >/dev/null 2>&1 || true
else
  echo "    [OK] Deno Runtime vorhanden."
fi

# bgutil PO-Token Server pruefen
if [[ ! -f /opt/bgutil/server/build/main.js ]]; then
  echo "    [REPAIR] Baue bgutil YouTube PO-Token Server..."
  rm -rf /opt/bgutil
  if git clone --depth 1 --branch 1.2.2 https://github.com/Brainicism/bgutil-ytdlp-pot-provider.git /opt/bgutil >/dev/null 2>&1; then
    (cd /opt/bgutil/server && npm install --no-audit --no-fund >/dev/null 2>&1 && npx tsc >/dev/null 2>&1) || true
  fi
else
  echo "    [OK] bgutil PO-Token Server vorhanden."
fi

# -----------------------------------------------------------------------------
# [Bereich C] Git-Repository pruefen & mit neuestem Stand synchronisieren
# -----------------------------------------------------------------------------
echo "==> [C/G] Pruefe SupoClip-Repository in ${APP_DIR}..."
git config --global --add safe.directory "${APP_DIR}" >/dev/null 2>&1 || true
cd "${APP_DIR}"

if [[ ! -d "${APP_DIR}/.git" ]]; then
  echo "    [REPAIR] Initialisiere fehlendes Git-Repository in ${APP_DIR}..."
  git init -q
  git remote add origin "${REPO_URL}"
elif git remote get-url origin >/dev/null 2>&1; then
  git remote set-url origin "${REPO_URL}"
else
  git remote add origin "${REPO_URL}"
fi

PREV_HEAD="$(git rev-parse HEAD 2>/dev/null || echo "none")"

if [[ "${REPO_BRANCH}" == "auto" ]]; then
  git fetch --prune --depth 5 origin \
    "+refs/heads/main:refs/remotes/origin/main" \
    "+refs/heads/arena/*:refs/remotes/origin/arena/*"
  TARGET_REF="$(git for-each-ref --sort=-committerdate --format='%(refname:short)' refs/remotes/origin/main refs/remotes/origin/arena/ | head -n 1)"
  [[ -z "${TARGET_REF}" ]] && TARGET_REF="origin/main"
  LOCAL_BRANCH="${TARGET_REF#origin/}"
  git checkout -B "${LOCAL_BRANCH}" "${TARGET_REF}"
  git reset --hard "${TARGET_REF}"
else
  git fetch --depth 1 origin "${REPO_BRANCH}"
  git checkout -B "${REPO_BRANCH}" FETCH_HEAD
  git reset --hard FETCH_HEAD
  LOCAL_BRANCH="${REPO_BRANCH}"
fi

NEW_HEAD="$(git rev-parse HEAD)"
cp -fp "${SECRETS_BACKUP}" "${SECRETS_FILE}"
chmod 600 "${SECRETS_FILE}"

if [[ "${PREV_HEAD}" == "${NEW_HEAD}" ]]; then
  echo "    [OK] Code bereits auf dem allerneuesten Stand: ${LOCAL_BRANCH} @ $(git log -1 --format='%h')"
else
  echo "    [UPDATE] Aktualisiert auf: ${LOCAL_BRANCH} @ $(git log -1 --format='%h — %s')"
fi

# -----------------------------------------------------------------------------
# [Bereich D] PostgreSQL & Redis starten + Datenbank/Rolle pruefen
# -----------------------------------------------------------------------------
echo "==> [D/G] Pruefe PostgreSQL-Datenbank & Redis-Server..."
PG_VER="$(ls /etc/postgresql 2>/dev/null | sort -V | tail -n1 || true)"
if [[ -n "${PG_VER}" ]]; then
  pg_ctlcluster "${PG_VER}" main status >/dev/null 2>&1 || pg_ctlcluster "${PG_VER}" main start >/dev/null 2>&1 || service postgresql start >/dev/null 2>&1 || true
else
  service postgresql start >/dev/null 2>&1 || true
fi

if ! redis-cli -h 127.0.0.1 ping 2>/dev/null | grep -q PONG; then
  service redis-server start >/dev/null 2>&1 || redis-server --daemonize yes --bind 127.0.0.1 --port 6379 --dir /var/lib/supoclip >/dev/null 2>&1 || true
fi
echo "    [OK] PostgreSQL & Redis laufen."

# Rolle & Datenbank 'supoclip' sicherstellen (ohne bestehende Daten zu loeschen!)
su - postgres -c "psql -tc \"SELECT 1 FROM pg_roles WHERE rolname='supoclip'\" | grep -q 1 || psql -c \"CREATE USER supoclip WITH PASSWORD '${PG_PASS}';\"" >/dev/null 2>&1 || true
su - postgres -c "psql -c \"ALTER USER supoclip WITH PASSWORD '${PG_PASS}';\"" >/dev/null 2>&1 || true
su - postgres -c "psql -tc \"SELECT 1 FROM pg_database WHERE datname='supoclip'\" | grep -q 1 || psql -c \"CREATE DATABASE supoclip OWNER supoclip;\"" >/dev/null 2>&1 || true
su - postgres -c "psql -d supoclip -c \"DELETE FROM app_settings WHERE setting_key IN ('LLM', 'RERANK_LLM', 'AI_EDIT_MODEL', 'EDIT_PLAN_LLM', 'OLLAMA_BASE_URL', 'OLLAMA_API_KEY');\"" >/dev/null 2>&1 || true

USER_COUNT="$(su - postgres -c "psql -d supoclip -tAc 'SELECT count(*) FROM users;'" 2>/dev/null | tr -d '[:space:]' || echo "0")"
if [[ "${USER_COUNT}" =~ ^[0-9]+$ ]] && (( USER_COUNT > 0 )); then
  DISABLE_SIGN_UP_VAL="true"
  su - postgres -c "psql -d supoclip -c 'UPDATE users SET \"emailVerified\" = TRUE, \"updatedAt\" = CURRENT_TIMESTAMP WHERE \"emailVerified\" IS DISTINCT FROM TRUE;'" >/dev/null 2>&1 || true
else
  DISABLE_SIGN_UP_VAL="false"
fi

ASYNC_DB_URL="postgresql+asyncpg://supoclip:${PG_PASS}@127.0.0.1:5432/supoclip"
SYNC_DB_URL="postgresql://supoclip:${PG_PASS}@127.0.0.1:5432/supoclip"

# -----------------------------------------------------------------------------
# [Bereich E] Backend Python .venv & Pakete pruefen (NUR reparieren wenn noetig)
# -----------------------------------------------------------------------------
echo "==> [E/G] Pruefe Backend Python-Umgebung (.venv)..."

venv_install_pkgs() {
  local py_bin="${APP_DIR}/backend/.venv/bin/python"
  if command -v uv >/dev/null 2>&1; then
    uv pip install --python "${py_bin}" -q "$@"
    return $?
  fi
  if ! "${py_bin}" -m pip --version >/dev/null 2>&1; then
    "${py_bin}" -m ensurepip --upgrade >/dev/null 2>&1 || {
      apt-get update -qq && apt-get install -y -qq python3-venv python3-pip >/dev/null 2>&1 || true
      curl -fsSL https://bootstrap.pypa.io/get-pip.py | "${py_bin}" >/dev/null 2>&1 || true
    }
  fi
  "${py_bin}" -m pip install -q "$@"
}

VENV_OK=0
if [[ -x "${APP_DIR}/backend/.venv/bin/python" && -x "${APP_DIR}/backend/.venv/bin/uvicorn" && -x "${APP_DIR}/backend/.venv/bin/arq" ]]; then
  if "${APP_DIR}/backend/.venv/bin/python" -c "import fastapi, uvicorn, sqlalchemy, asyncpg, arq, redis, yt_dlp, pydantic_ai, cryptography, apify_client, cv2, numpy, assemblyai, srt" >/dev/null 2>&1; then
    VENV_OK=1
  fi
fi

if [[ "${VENV_OK}" == "1" ]]; then
  echo "    [OK] Python .venv vollstaendig – keine Neuinstallation noetig."
  YTDLP_STAMP="${APP_DIR}/backend/.venv/.ytdlp_updated_at"
  NOW_TS="$(date +%s)"
  LAST_YTDLP_TS="$(cat "${YTDLP_STAMP}" 2>/dev/null || echo 0)"
  if (( NOW_TS - LAST_YTDLP_TS > 86400 )); then
    timeout 45 bash -c '
      if command -v uv >/dev/null 2>&1; then
        uv pip install --python "'"${APP_DIR}"'/backend/.venv/bin/python" -q -U yt-dlp
      elif "'"${APP_DIR}"'/backend/.venv/bin/python" -m pip --version >/dev/null 2>&1; then
        "'"${APP_DIR}"'/backend/.venv/bin/python" -m pip install -q -U yt-dlp
      fi
    ' >/dev/null 2>&1 && echo "${NOW_TS}" > "${YTDLP_STAMP}" || true
  fi
else
  echo "    [REPAIR] Erstelle/repariere Python .venv & fehlende Backend-Pakete..."
  cd "${APP_DIR}/backend"
  if [[ ! -x .venv/bin/python ]]; then
    if command -v uv >/dev/null 2>&1; then
      uv venv .venv --seed
    else
      python3 -m venv .venv
    fi
  fi
  venv_install_pkgs --upgrade pip wheel setuptools || true
  venv_install_pkgs \
    fastapi "uvicorn>=0.27.0" "pydantic-ai>=1.107.7,<2" asyncpg "sqlalchemy>=2.0.25" \
    alembic python-dotenv "yt-dlp[default]" "bgutil-ytdlp-pot-provider==2.0.2" \
    openai-whisper greenlet opencv-python-headless srt-equalizer assemblyai srt \
    numpy aiofiles sse-starlette arq redis boto3 requests cryptography posthog \
    apify-client fonttools httpx
  date +%s > "${APP_DIR}/backend/.venv/.ytdlp_updated_at"
  echo "    [OK] Python .venv erfolgreich eingerichtet."
fi

if ! "${APP_DIR}/backend/.venv/bin/python" -c "import mcp" >/dev/null 2>&1; then
  echo "    [REPAIR] Installiere fehlendes MCP-Server-Paket einmalig in .venv..."
  venv_install_pkgs "mcp>=1.30.0,<2" || true
fi

(
  cd "${APP_DIR}/backend"
  DATABASE_URL="${ASYNC_DB_URL}" SELF_HOST=true AUTO_CONFIRM_EMAIL=true "${APP_DIR}/backend/.venv/bin/python" -c "
import asyncio
from src.database import init_db
asyncio.run(init_db())
print('    [OK] Datenbank-Schema & Auto-Email-Bestaetigung verifiziert.')
"
)

# -----------------------------------------------------------------------------
# [Bereich F] Frontend Next.js Standalone & Prisma pruefen
# -----------------------------------------------------------------------------
echo "==> [F/G] Pruefe Next.js Standalone-Frontend & Prisma..."
cd "${APP_DIR}/frontend"

FRONTEND_HASH="$(find "${APP_DIR}/frontend/src" "${APP_DIR}/frontend/messages" "${APP_DIR}/frontend/package.json" -not -path "*/src/generated/*" -type f -exec sha256sum {} + | sort | sha256sum | awk '{print $1}')"
EXISTING_STANDALONE="${APP_DIR}/frontend/.next/standalone"
if [[ -f "${EXISTING_STANDALONE}/frontend/server.js" ]]; then
  EXISTING_STANDALONE="${EXISTING_STANDALONE}/frontend"
fi
EXISTING_PRISMA_SO="$(ls "${EXISTING_STANDALONE}"/src/generated/prisma/libquery_engine-*.so.node 2>/dev/null | head -n1 || true)"

SKIP_FRONTEND_BUILD=0
if [[ "${FORCE_FRONTEND_BUILD}" != "1" \
   && -f "${EXISTING_STANDALONE}/server.js" \
   && -d "${EXISTING_STANDALONE}/.next/static" \
   && -d "${EXISTING_STANDALONE}/public" \
   && -n "${EXISTING_PRISMA_SO}" \
   && -f "${APP_DIR}/frontend/.next/.supoclip_frontend_hash" \
   && "$(cat "${APP_DIR}/frontend/.next/.supoclip_frontend_hash" 2>/dev/null || true)" == "${FRONTEND_HASH}" ]]; then
  SKIP_FRONTEND_BUILD=1
fi

if [[ "${SKIP_FRONTEND_BUILD}" == "1" ]]; then
  echo "    [OK] Frontend-Standalone vollstaendig & aktuell – kein Neubau noetig."
else
  echo "    [BUILD] Baue/aktualisiere Next.js Standalone-Frontend (schonend auf max. ${MAX_CORES} Kernen)..."
  # Pausiere Worker & alten Next-Server waehrend des Builds fuer freien RAM, CPU & Port 3107
  stop_supoclip_processes

  if command -v pnpm >/dev/null 2>&1; then
    PNPM_BIN=(pnpm)
  elif command -v corepack >/dev/null 2>&1 && corepack pnpm --version >/dev/null 2>&1; then
    PNPM_BIN=(corepack pnpm)
  else
    npm install -g pnpm@10.27.0
    PNPM_BIN=(pnpm)
  fi

  BUILD_LIMIT_PREFIX=()
  if command -v taskset >/dev/null 2>&1 && taskset -c 0,1 true >/dev/null 2>&1; then
    BUILD_LIMIT_PREFIX+=(taskset -c 0,1)
  fi
  if command -v nice >/dev/null 2>&1 && nice -n 10 true >/dev/null 2>&1; then
    BUILD_LIMIT_PREFIX+=(nice -n 10)
  fi

  LOCK_HASH="$(sha256sum "${APP_DIR}/frontend/package.json" "${APP_DIR}/frontend/pnpm-lock.yaml" "${APP_DIR}/frontend/prisma/schema.prisma" 2>/dev/null | sha256sum | awk '{print $1}')"
  PREV_LOCK_HASH="$(cat "${APP_DIR}/frontend/node_modules/.supoclip_lock_hash" 2>/dev/null || true)"
  SRC_PRISMA_SO="$(ls "${APP_DIR}/frontend/src/generated/prisma"/libquery_engine-*.so.node 2>/dev/null | head -n1 || true)"

  if [[ "${FORCE_REBUILD}" != "1" && "${LOCK_HASH}" == "${PREV_LOCK_HASH}" && -d "${APP_DIR}/frontend/node_modules/next" && -n "${SRC_PRISMA_SO}" ]]; then
    echo "    [FAST] node_modules & Prisma-Engine bereits vorhanden – ueberspringe pnpm install."
  else
    rm -rf /tmp/supoclip_prisma_bak
    if [[ -d "${APP_DIR}/frontend/src/generated/prisma" ]]; then
      cp -rf "${APP_DIR}/frontend/src/generated/prisma" /tmp/supoclip_prisma_bak
    fi

    "${PNPM_BIN[@]}" install --frozen-lockfile --ignore-scripts || "${PNPM_BIN[@]}" install --ignore-scripts
    DATABASE_URL="${SYNC_DB_URL}" "${PNPM_BIN[@]}" exec prisma generate || {
      if [[ -d /tmp/supoclip_prisma_bak ]]; then
        mkdir -p "${APP_DIR}/frontend/src/generated"
        cp -rf /tmp/supoclip_prisma_bak "${APP_DIR}/frontend/src/generated/prisma"
      fi
    }
    rm -rf /tmp/supoclip_prisma_bak
    echo "${LOCK_HASH}" > "${APP_DIR}/frontend/node_modules/.supoclip_lock_hash"
  fi

  DATABASE_URL="${SYNC_DB_URL}" "${PNPM_BIN[@]}" exec prisma db push --skip-generate >/dev/null 2>&1 || true

  if [[ "${FORCE_REBUILD}" == "1" ]]; then
    rm -rf "${APP_DIR}/frontend/.next"
  fi
  cp -f "${APP_DIR}/CHANGELOG.md" "${APP_DIR}/LICENSE" "${APP_DIR}/frontend/" 2>/dev/null || true

  (
    export NODE_ENV=production
    export NEXT_TELEMETRY_DISABLED=1
    export SKIP_LINT=1
    export NODE_OPTIONS="--max-old-space-size=2560"
    export NEXT_PUBLIC_SELF_HOST="true"
    export AUTO_CONFIRM_EMAIL="true"
    export NEXT_PUBLIC_AUTO_CONFIRM_EMAIL="true"
    export NEXT_PUBLIC_APP_URL="${PRIMARY_URL}"
    export NEXT_PUBLIC_API_URL="/direct-api"
    export NEXT_PUBLIC_SOCIAL_PUBLISHING="live"
    export DATABASE_URL="${SYNC_DB_URL}"
    export BETTER_AUTH_SECRET="${AUTH_SEC}"
    export BETTER_AUTH_URL="${PRIMARY_URL}"
    export BACKEND_AUTH_SECRET="${BACK_SEC}"
    export MCP_OAUTH_SECRET="${MCP_SEC}"
    export BACKEND_INTERNAL_URL="http://127.0.0.1:8000"
    export MCP_INTERNAL_URL="http://127.0.0.1:9100"
    ${BUILD_LIMIT_PREFIX[@]+"${BUILD_LIMIT_PREFIX[@]}"} "${PNPM_BIN[@]}" exec next build --no-lint
  )
  echo "${FRONTEND_HASH}" > "${APP_DIR}/frontend/.next/.supoclip_frontend_hash"

  STANDALONE_DIR="${APP_DIR}/frontend/.next/standalone"
  if [[ -f "${STANDALONE_DIR}/frontend/server.js" ]]; then
    STANDALONE_DIR="${STANDALONE_DIR}/frontend"
  fi

  rm -rf "${STANDALONE_DIR}/public" "${STANDALONE_DIR}/.next/static" "${STANDALONE_DIR}/src/generated/prisma" "${STANDALONE_DIR}/prisma"
  cp -rf "${APP_DIR}/frontend/public" "${STANDALONE_DIR}/public"
  mkdir -p "${STANDALONE_DIR}/.next"
  cp -rf "${APP_DIR}/frontend/.next/static" "${STANDALONE_DIR}/.next/static"
  mkdir -p "${STANDALONE_DIR}/src/generated"
  cp -rf "${APP_DIR}/frontend/src/generated/prisma" "${STANDALONE_DIR}/src/generated/prisma"
  cp -rf "${APP_DIR}/frontend/prisma" "${STANDALONE_DIR}/prisma"
  cp -f "${APP_DIR}/frontend/server-request-timeout.cjs" "${STANDALONE_DIR}/server-request-timeout.cjs"
  cp -f "${APP_DIR}/CHANGELOG.md" "${APP_DIR}/LICENSE" "${STANDALONE_DIR}/" 2>/dev/null || true
  echo "    [OK] Standalone-Frontend fertig gebaut in ${STANDALONE_DIR}"
fi

# -----------------------------------------------------------------------------
# [Bereich G] Supervisor & Smart-Port-1978-Multiplexer (HTTP->HTTPS + TLS)
# -----------------------------------------------------------------------------
echo "==> [G/G] Konfiguriere Smart-Port-${HTTPS_PORT}-Multiplexer & Supervisor..."

cat << 'PORTMUX' > /opt/supoclip/port1978_mux.js
const net = require("net");

const SSLIP_HOST = process.env.SSLIP_HOST || "127-0-0-1.sslip.io";
const PUBLIC_PORT = Number(process.env.HTTPS_PORT || 1978);
const TLS_BACKEND_PORT = Number(process.env.CADDY_INTERNAL_TLS_PORT || 1979);

const server = net.createServer({ allowHalfOpen: false }, (client) => {
  client.setNoDelay(true);
  client.setKeepAlive(true, 30000);

  const handshakeTimer = setTimeout(() => {
    client.destroy();
  }, 15000);

  client.once("data", (firstChunk) => {
    clearTimeout(handshakeTimer);
    if (!firstChunk || firstChunk.length === 0) {
      client.destroy();
      return;
    }

    // 0x16 = TLS ClientHello -> raw TCP tunnel to Caddy TLS on 127.0.0.1:1979
    if (firstChunk[0] === 0x16) {
      client.pause();
      const upstream = net.connect(TLS_BACKEND_PORT, "127.0.0.1", () => {
        upstream.setNoDelay(true);
        upstream.setKeepAlive(true, 30000);
        upstream.write(firstChunk);
        client.pipe(upstream);
        upstream.pipe(client);
        client.resume();
      });

      const cleanup = () => {
        if (!client.destroyed) client.destroy();
        if (!upstream.destroyed) upstream.destroy();
      };
      upstream.on("error", cleanup);
      client.on("error", cleanup);
      upstream.on("close", cleanup);
      client.on("close", cleanup);
      return;
    }

    // Plain HTTP request on port 1978 -> instant 301 redirect to https://<SSLIP_HOST>:1978<path>
    const reqHead = firstChunk.toString("latin1");
    const firstLine = (reqHead.split("\r\n")[0] || "");
    const match = firstLine.match(/^[A-Z]+\s+(\S+)/);
    const reqPath = match && match[1] && match[1].startsWith("/") ? match[1] : "/";
    const location = `https://${SSLIP_HOST}:${PUBLIC_PORT}${reqPath}`;
    const html = `<!doctype html><html><head><meta http-equiv="refresh" content="0;url=${location}"></head><body>Weiterleitung zu <a href="${location}">${location}</a>...</body></html>`;
    const resp =
      `HTTP/1.1 301 Moved Permanently\r\n` +
      `Location: ${location}\r\n` +
      `Content-Type: text/html; charset=utf-8\r\n` +
      `Content-Length: ${Buffer.byteLength(html)}\r\n` +
      `Cache-Control: no-store\r\n` +
      `Connection: close\r\n\r\n` +
      html;
    client.end(resp);
  });

  client.on("error", () => {
    clearTimeout(handshakeTimer);
  });
});

server.on("error", (err) => {
  console.error("[port1978-mux] error:", err.message);
  process.exit(1);
});

server.listen(PUBLIC_PORT, "0.0.0.0", () => {
  console.log(`[port1978-mux] 0.0.0.0:${PUBLIC_PORT} -> https://${SSLIP_HOST}:${PUBLIC_PORT} (TLS -> 127.0.0.1:${TLS_BACKEND_PORT})`);
});
PORTMUX

cat << SUPERVISOR_HEADER > /opt/supoclip/run_supervisor.sh
#!/usr/bin/env bash
set -u
DISABLE_SIGN_UP_DEFAULT="${DISABLE_SIGN_UP_VAL}"
USE_PORT_MUX_DEFAULT="${USE_PORT_MUX}"
SUPERVISOR_HEADER

cat << 'SUPERVISOR' >> /opt/supoclip/run_supervisor.sh

mkdir -p /var/log/supoclip
exec </dev/null >>/var/log/supoclip/supervisor.log 2>&1

export PATH="/usr/local/bin:/opt/ffmpeg8/bin:/root/.local/bin:/root/.cargo/bin:/root/.deno/bin:/usr/sbin:/usr/bin:/sbin:/bin:$PATH"
if [ -f /opt/supoclip/.secrets.env ]; then
  # shellcheck disable=SC1091
  source /opt/supoclip/.secrets.env
fi

HTTPS_PORT="${HTTPS_PORT:-1978}"
PG_VER=$(ls /etc/postgresql 2>/dev/null | sort -V | tail -n1 || true)
SSLIP_HOST="${SSLIP_HOST:-${PUBLIC_IP//./-}.sslip.io}"

SSLIP_PORT_URL="https://${SSLIP_HOST}:${HTTPS_PORT}"
SSLIP_STD_URL="https://${SSLIP_HOST}"
HTTP_SSLIP_PORT_URL="http://${SSLIP_HOST}:${HTTPS_PORT}"
IP_PORT_URL="https://${PUBLIC_IP}:${HTTPS_PORT}"
HTTP_IP_PORT_URL="http://${PUBLIC_IP}:${HTTPS_PORT}"
IP_PLAIN_URL="https://${PUBLIC_IP}"

MAIN_URL="${SSLIP_PORT_URL}"
API_URL="/direct-api"
ALL_ORIGINS="${SSLIP_PORT_URL},${SSLIP_STD_URL},${HTTP_SSLIP_PORT_URL},${IP_PORT_URL},${HTTP_IP_PORT_URL},${IP_PLAIN_URL}"

ASYNC_DB_URL="postgresql+asyncpg://supoclip:${PG_PASS}@127.0.0.1:5432/supoclip"
SYNC_DB_URL="postgresql://supoclip:${PG_PASS}@127.0.0.1:5432/supoclip"

STANDALONE_DIR="/opt/supoclip/frontend/.next/standalone"
if [ -f "${STANDALONE_DIR}/frontend/server.js" ]; then
  STANDALONE_DIR="${STANDALONE_DIR}/frontend"
fi
PRISMA_SO=$(ls "${STANDALONE_DIR}"/src/generated/prisma/libquery_engine-*.so.node 2>/dev/null | head -n1 || true)

# CPU-Kerne fuer den Worker. Der fruehere Fixwert von 2 hat auf jedem groesseren
# Server 75 % der Rechenleistung verschenkt - genau das macht "Rendern dauert
# ewig" aus. Standard: alle Kerne minus einer als Reserve fuer Frontend,
# Backend, Postgres und Redis (mindestens 1, hoechstens 8). Wer es anders will,
# setzt SUPOCLIP_MAX_CPU_CORES in .secrets.env.
HOST_CORES="$(nproc 2>/dev/null || echo 2)"
case "${HOST_CORES}" in ''|*[!0-9]*) HOST_CORES=2 ;; esac
(( HOST_CORES < 1 )) && HOST_CORES=1
DEFAULT_WORKER_CORES=$(( HOST_CORES > 1 ? HOST_CORES - 1 : 1 ))
(( DEFAULT_WORKER_CORES > 8 )) && DEFAULT_WORKER_CORES=8
MAX_CORES="${SUPOCLIP_MAX_CPU_CORES:-${DEFAULT_WORKER_CORES}}"
case "${MAX_CORES}" in ''|*[!0-9]*) MAX_CORES="${DEFAULT_WORKER_CORES}" ;; esac
(( MAX_CORES < 1 )) && MAX_CORES=1
(( MAX_CORES > HOST_CORES )) && MAX_CORES="${HOST_CORES}"
WORKER_CORE_LIST="0-$(( MAX_CORES - 1 ))"

WORKER_LIMIT_PREFIX=()
if command -v taskset >/dev/null 2>&1 && taskset -c "${WORKER_CORE_LIST}" true >/dev/null 2>&1; then
  WORKER_LIMIT_PREFIX+=(taskset -c "${WORKER_CORE_LIST}")
fi
if command -v nice >/dev/null 2>&1 && nice -n 10 true >/dev/null 2>&1; then
  WORKER_LIMIT_PREFIX+=(nice -n 10)
fi

export SELF_HOST=true
export SELF_HOST_VERBOSE_ERRORS=true
export NEXT_PUBLIC_SELF_HOST=true
export AUTO_CONFIRM_EMAIL=true
export NEXT_PUBLIC_AUTO_CONFIRM_EMAIL=true
export NODE_ENV=production
export NEXT_TELEMETRY_DISABLED=1
export PYTHONPATH=/opt/supoclip/backend
export PYTHONUNBUFFERED=1

export SUPOCLIP_MAX_CPU_CORES="${MAX_CORES}"
export OMP_NUM_THREADS="${MAX_CORES}"
export MKL_NUM_THREADS="${MAX_CORES}"
export OPENBLAS_NUM_THREADS="${MAX_CORES}"
export VECLIB_MAXIMUM_THREADS="${MAX_CORES}"
export NUMEXPR_NUM_THREADS="${MAX_CORES}"
export TORCH_NUM_THREADS="${MAX_CORES}"

# x264-Preset: "medium" (Standard, beste Qualitaet pro Dateigroesse) kostet auf
# zwei Kernen ein Vielfaches der Renderzeit. Auf kleinen Maschinen daher
# "veryfast" mit CRF 20 - sichtbar gleichwertig, aber deutlich schneller.
# Ueberschreibbar mit SUPOCLIP_X264_PRESET / SUPOCLIP_FINAL_CRF in .secrets.env.
if [[ -z "${SUPOCLIP_X264_PRESET:-}" ]]; then
  if (( MAX_CORES <= 2 )); then
    SUPOCLIP_X264_PRESET="veryfast"
    SUPOCLIP_FINAL_CRF="${SUPOCLIP_FINAL_CRF:-20}"
  else
    SUPOCLIP_X264_PRESET="medium"
  fi
fi
export SUPOCLIP_X264_PRESET
export SUPOCLIP_FINAL_CRF="${SUPOCLIP_FINAL_CRF:-19}"
echo "==> CPU: ${HOST_CORES} Kerne gefunden, Worker nutzt ${MAX_CORES} (${WORKER_CORE_LIST}), x264-Preset: ${SUPOCLIP_X264_PRESET} (CRF ${SUPOCLIP_FINAL_CRF})."

export DENO_DIR=/var/cache/supoclip-deno
export FX_RUNTIME="${FX_MODE:-off}"
export FX_DENO_BIN=/usr/local/bin/deno
export FX_LIBRARY_DIR=/opt/supoclip/backend/fx_library

# Groq's hosted Whisper is the default transcriber: the free plan covers 8 h of
# audio per day, and long sources are chunked under the 25 MB upload cap.
#
# Only pin the provider when this script can actually see a key. Writing
# "whisper" as a default was the reason a Groq key stored in the admin settings
# (or entered later in the UI) never took effect: the env var won, and every
# video was transcribed on the CPU - minutes per video instead of seconds.
if [[ -n "${GROQ_KEY:-}" ]]; then
  # Ein vorhandener Groq-Key gewinnt: die Transkription laeuft dann in der Cloud
  # statt minutenlang lokal, auch wenn eine alte Zuweisung noch "whisper" sagt.
  export TRANSCRIPTION_PROVIDER=groq
  echo "==> Transkription: groq (Key gefunden, Cloud)."
elif [[ "${TRANSCRIPTION_PROVIDER:-}" == "whisper" && -z "${SUPOCLIP_FORCE_LOCAL_WHISPER:-}" ]]; then
  # Alte Installationen tragen hier noch das fruehere "whisper"-Default. Ohne
  # ausdrueckliches Opt-in wird es entfernt, damit das Backend selbst entscheidet
  # (Standard: groq, inkl. Key aus den Admin-Einstellungen).
  unset TRANSCRIPTION_PROVIDER
  echo "==> Transkription: automatisch (groq, falls ein Key hinterlegt ist)."
elif [[ -n "${TRANSCRIPTION_PROVIDER:-}" ]]; then
  echo "==> Transkription: ${TRANSCRIPTION_PROVIDER} (aus der Konfiguration)."
else
  echo "==> Transkription: automatisch (groq, falls ein Key hinterlegt ist)."
fi
export TRANSCRIPTION_FALLBACK_PROVIDER="${TRANSCRIPTION_FALLBACK_PROVIDER:-whisper}"
export GROQ_API_KEY="${GROQ_KEY:-${GROQ_API_KEY:-}}"
export GROQ_TRANSCRIPTION_MODEL="${GROQ_TRANSCRIPTION_MODEL:-whisper-large-v3-turbo}"
export WHISPER_MODEL_SIZE=base
export TRANSCRIPTION_LANGUAGE=

export OPENROUTER_API_KEY="${OPENROUTER_KEY:-}"
export LLM="openrouter:openrouter/free"
export RERANK_LLM="openrouter:openrouter/free"
export AI_EDIT_MODEL="openrouter:openrouter/free"
export EDIT_PLAN_LLM="openrouter:openrouter/free"

export SOCIAL_PUBLISHING_ACCESS="all"
export SOCIAL_PUBLISHING_PROVIDERS="youtube,tiktok,instagram,buffer"
export BUFFER_ENABLED="true"
export BUFFER_DEFAULT_MODE="shareNow"
export APP_BASE_URL="${MAIN_URL}"
export SOCIAL_OAUTH_REDIRECT_BASE_URL="${MAIN_URL}"
if [ -z "${SOCIAL_PUBLIC_MEDIA_BASE_URL:-}" ]; then
  if curl -fsS --max-time 3 "${SSLIP_STD_URL}/direct-api/health/db" >/dev/null 2>&1; then
    export SOCIAL_PUBLIC_MEDIA_BASE_URL="${SSLIP_STD_URL}"
  else
    export SOCIAL_PUBLIC_MEDIA_BASE_URL="${MAIN_URL}"
  fi
fi

export MEDIA_STORAGE=local
export TEMP_DIR=/var/lib/supoclip/uploads
export OUTPUT_DIR=/var/lib/supoclip/clips
export MAX_VIDEO_UPLOAD_BYTES=1500000000
export YOUTUBE_MAX_HEIGHT=1080
export YOUTUBE_SOURCE_CACHE=off
export YOUTUBE_POT_PROVIDER_URL=http://127.0.0.1:4416
export MEDIA_CACHE_TTL_SECONDS=14400
export VIDEO_JOB_USER_CONCURRENCY=1
export WORKFLOWS_ACCESS=all

export REDIS_HOST=127.0.0.1
export REDIS_PORT=6379
export REDIS_PASSWORD=""
export BETTER_AUTH_SECRET="${AUTH_SEC}"
export BETTER_AUTH_URL="${MAIN_URL}"
export BETTER_AUTH_TRUSTED_ORIGINS="${ALL_ORIGINS}"
export BACKEND_AUTH_SECRET="${BACK_SEC}"
export MCP_OAUTH_SECRET="${MCP_SEC:-}"
export BACKEND_INTERNAL_URL="http://127.0.0.1:8000"
export MCP_INTERNAL_URL="http://127.0.0.1:9100"
export APP_SETTINGS_ENCRYPTION_KEY="${ENC_SEC}"
export NEXT_PUBLIC_APP_URL="${MAIN_URL}"
export NEXT_PUBLIC_API_URL="${API_URL}"
export CORS_ORIGINS="${ALL_ORIGINS}"
export DISABLE_SIGN_UP="${DISABLE_SIGN_UP_DEFAULT:-true}"
[ -n "$PRISMA_SO" ] && export PRISMA_QUERY_ENGINE_LIBRARY="$PRISMA_SO"

mkdir -p /var/log/supoclip

while true; do
  if [ -n "$PG_VER" ]; then
    pg_ctlcluster "$PG_VER" main status >/dev/null 2>&1 || pg_ctlcluster "$PG_VER" main start >/dev/null 2>&1 || service postgresql start >/dev/null 2>&1 || true
  else
    service postgresql start >/dev/null 2>&1 || true
  fi
  if ! redis-cli -h 127.0.0.1 ping 2>/dev/null | grep -q PONG; then
    service redis-server start >/dev/null 2>&1 || redis-server --daemonize yes --bind 127.0.0.1 --port 6379 --dir /var/lib/supoclip >/dev/null 2>&1 || true
  fi

  if [ -f /opt/bgutil/server/build/main.js ] \
     && ! pgrep -f "[b]gutil/server/build/main.js" >/dev/null 2>&1 \
     && ! (echo >/dev/tcp/127.0.0.1/4416) >/dev/null 2>&1; then
    (cd /opt/bgutil/server && node build/main.js --host 127.0.0.1 >>/var/log/supoclip/bgutil.log 2>&1 &)
  fi
  if ! pgrep -f "[u]vicorn src.main:app" >/dev/null 2>&1 \
     && ! (echo >/dev/tcp/127.0.0.1/8000) >/dev/null 2>&1; then
    (cd /opt/supoclip/backend && SUPOCLIP_MAX_CPU_CORES="" DATABASE_URL="$ASYNC_DB_URL" SUPOCLIP_SERVICE=backend .venv/bin/uvicorn src.main:app --host 0.0.0.0 --port 8000 >>/var/log/supoclip/backend.log 2>&1 &)
  fi
  if [ -d /opt/supoclip/mcp/src ] \
     && ! pgrep -f "[s]upoclip_mcp.server" >/dev/null 2>&1 \
     && ! (echo >/dev/tcp/127.0.0.1/9100) >/dev/null 2>&1; then
    (cd /opt/supoclip/backend && PYTHONPATH="/opt/supoclip/mcp/src:/opt/supoclip/backend" SUPOCLIP_MCP_TRANSPORT=http SUPOCLIP_MCP_HOST=0.0.0.0 SUPOCLIP_MCP_PORT=9100 SUPOCLIP_MCP_REQUIRE_BEARER_AUTH=true SUPOCLIP_API_URL="http://127.0.0.1:8000" SUPOCLIP_APP_URL="$MAIN_URL" SUPOCLIP_MCP_PUBLIC_URL="$MAIN_URL" MCP_OAUTH_SECRET="${MCP_SEC:-}" .venv/bin/python -m supoclip_mcp.server >>/var/log/supoclip/mcp.log 2>&1 &)
  fi
  if ! pgrep -f "[s]rc.workers.run_workers" >/dev/null 2>&1; then
    (cd /opt/supoclip/backend && ${WORKER_LIMIT_PREFIX[@]+"${WORKER_LIMIT_PREFIX[@]}"} env DATABASE_URL="$ASYNC_DB_URL" SUPOCLIP_SERVICE=worker .venv/bin/python -m src.workers.run_workers >>/var/log/supoclip/worker.log 2>&1 &)
  fi
  if ! pgrep -f "[s]rc.workers.ai_worker.AIWorkerSettings" >/dev/null 2>&1; then
    (cd /opt/supoclip/backend && ${WORKER_LIMIT_PREFIX[@]+"${WORKER_LIMIT_PREFIX[@]}"} env DATABASE_URL="$ASYNC_DB_URL" SUPOCLIP_SERVICE=ai-worker .venv/bin/arq src.workers.ai_worker.AIWorkerSettings >>/var/log/supoclip/ai-worker.log 2>&1 &)
  fi
  # A running next-server can still serve a broken page (missing chunks, error
  # boundary). Restart it after two consecutive "no page" answers.
  if pgrep -f "^next-server" >/dev/null 2>&1 || pgrep -f "[s]erver-request-timeout.cjs" >/dev/null 2>&1; then
    if curl -s --max-time 6 http://127.0.0.1:3107/sign-in 2>/dev/null | grep -qi "supoclip"; then
      FE_BAD=0
    else
      FE_BAD=$(( ${FE_BAD:-0} + 1 ))
      if [ "$FE_BAD" -ge 2 ]; then
        echo "[$(date -Is)] Frontend liefert keine Seite mehr - Next-Server wird neu gestartet." >>/var/log/supoclip/supervisor.log
        pkill -f "^next-server" >/dev/null 2>&1 || true
        pkill -f "[s]erver-request-timeout.cjs" >/dev/null 2>&1 || true
        FE_BAD=0
        sleep 2
      fi
    fi
  fi
  if ! pgrep -f "^next-server" >/dev/null 2>&1 \
     && ! pgrep -f "[s]erver-request-timeout.cjs" >/dev/null 2>&1 \
     && ! (echo >/dev/tcp/127.0.0.1/3107) >/dev/null 2>&1; then
    (cd "$STANDALONE_DIR" && DATABASE_URL="$SYNC_DB_URL" PORT=3107 HOSTNAME=0.0.0.0 node --require ./server-request-timeout.cjs server.js >>/var/log/supoclip/frontend.log 2>&1 &)
  fi
  if [ "${USE_PORT_MUX:-${USE_PORT_MUX_DEFAULT:-0}}" = "1" ] && [ -f /opt/supoclip/port1978_mux.js ] \
     && ! pgrep -f "[p]ort1978_mux.js" >/dev/null 2>&1 \
     && ! (echo >/dev/tcp/127.0.0.1/"$HTTPS_PORT") >/dev/null 2>&1; then
    (SSLIP_HOST="$SSLIP_HOST" HTTPS_PORT="$HTTPS_PORT" CADDY_INTERNAL_TLS_PORT=1979 node /opt/supoclip/port1978_mux.js >>/var/log/supoclip/port1978_mux.log 2>&1 &)
  fi

  sleep 10
done
SUPERVISOR
chmod +x /opt/supoclip/run_supervisor.sh

# Sauberer Neustart der App-Prozesse (inkl. next-server & Ports 3107/8000) mit frischen Logs
stop_supoclip_processes
: > /var/log/supoclip/frontend.log
: > /var/log/supoclip/backend.log

if [[ "${SUPOCLIP_EXTERNAL_SUPERVISOR}" == "1" ]]; then
  echo "    [OK] Supervisor-Skript bereit fuer persistenten Windows-WSL-Start."
  exit 0
fi

setsid /opt/supoclip/run_supervisor.sh >>/var/log/supoclip/supervisor.log 2>&1 </dev/null &

BACKEND_OK=0
FRONTEND_OK=0
for _ in $(seq 1 30); do
  if curl -fsS --max-time 3 http://127.0.0.1:8000/health/db >/dev/null 2>&1; then
    BACKEND_OK=1
  fi
  HTTP_CODE="$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 http://127.0.0.1:3107/sign-in || echo "000")"
  if [[ "${HTTP_CODE}" =~ ^(200|302|307|308)$ ]]; then
    FRONTEND_OK=1
  fi
  if [[ "${BACKEND_OK}" == "1" && "${FRONTEND_OK}" == "1" ]]; then
    break
  fi
  sleep 2
done

if ! frontend_page_ok "http://127.0.0.1:3107" "Frontend (:3107)"; then
  echo "[WARNUNG] Frontend liefert keine benutzbare Seite. Logauszug:" >&2
  tail -n 60 /var/log/supoclip/frontend.log 2>/dev/null || true
  echo "[INFO] Der naechste Lauf baut das Frontend komplett neu (FORCE_REBUILD=1)." >&2
  exit 1
fi

if [[ "${BACKEND_OK}" != "1" ]]; then
  echo "[WARNUNG] Backend (:8000) antwortet noch nicht." >&2
  tail -n 25 /var/log/supoclip/backend.log 2>/dev/null || true
  exit 1
fi
if [[ "${FRONTEND_OK}" != "1" ]]; then
  echo "[WARNUNG] Frontend (:3107) antwortet noch nicht." >&2
  tail -n 25 /var/log/supoclip/frontend.log 2>/dev/null || true
  exit 1
fi

echo "    [OK] WSL-Dienste aktiv: Backend (:8000) & Frontend (:3107) antworten fehlerfrei."
