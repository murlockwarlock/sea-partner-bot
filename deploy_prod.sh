#!/usr/bin/env bash
set -euo pipefail

if [ -f "deploy.env" ]; then
  set -a
  . ./deploy.env
  set +a
fi

PROD_HOST="${PROD_HOST:-108.61.99.208}"
PROD_USER="${PROD_USER:-root}"
PROD_PATH="${PROD_PATH:-/root/sea-partner-bot}"
PYTHON_BIN="${PYTHON_BIN:-$PROD_PATH/.venv/bin/python}"
SERVICE_NAME="${SERVICE_NAME:-sea-partner-bot}"
SERVICE_NAMES="${SERVICE_NAMES:-sea-partner-bot sea-partner-bot@thailand}"

if [ -n "${PROD_PASSWORD:-}" ]; then
  export SSHPASS="$PROD_PASSWORD"
  export RSYNC_RSH="${RSYNC_RSH:-sshpass -e ssh -o StrictHostKeyChecking=no}"
  SSH_CMD="${SSH_CMD:-sshpass -e ssh -o StrictHostKeyChecking=no}"
fi

SSH_CMD="${SSH_CMD:-ssh}"

if [ -n "$(git status --porcelain)" ]; then
  printf 'Refusing to deploy a dirty worktree. Commit changes first.\n' >&2
  exit 1
fi
revision="$(git rev-parse HEAD)"

RUNTIME_FILES=(
  "main.py"
  "config.py"
)

RUNTIME_DIRS=(
  "bot"
  "database"
  "scheduler"
  "userbot"
)

RSYNC_PROTECT=(
  "--exclude=.env"
  "--exclude=.env.*"
  "--exclude=.venv/"
  "--exclude=venv/"
  "--exclude=*.db"
  "--exclude=*.db-*"
  "--exclude=*.log"
  "--exclude=*.session"
  "--exclude=logs/"
)

stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
printf '%s\n' "$revision" > "$stage/REVISION"

for file in "${RUNTIME_FILES[@]}"; do
  install -m 0644 "$file" "$stage/$file"
done

for dir in "${RUNTIME_DIRS[@]}"; do
  rsync -a \
    --exclude='__pycache__/' \
    --exclude='.DS_Store' \
    --exclude='*.pyc' \
    --exclude='*.pyo' \
    "$dir/" "$stage/$dir/"
done

rsync -az --delete "${RSYNC_PROTECT[@]}" "$stage/" "$PROD_USER@$PROD_HOST:$PROD_PATH/"

$SSH_CMD "$PROD_USER@$PROD_HOST" 'bash -s' <<REMOTE
set -euo pipefail
cd "$PROD_PATH"

find . \\
  \\( -path './.venv' -o -path './venv' -o -path './logs' \\) -prune -o \\
  -type d -name '__pycache__' -exec rm -rf {} +

banned=\$(find . \\
  \\( -path './.venv' -o -path './venv' -o -path './logs' \\) -prune -o \\
  \\( \\
  -name '*.md' -o \\
  -name 'test_*.py' -o \\
  -name '__pycache__' -o \\
  -name '.pytest_cache' -o \\
  -name '.DS_Store' -o \\
  -iname '*codex*' \\
  \\) -print | sort)

if [ -n "\$banned" ]; then
  printf 'Refusing dirty production tree. Banned files remain:\\n%s\\n' "\$banned" >&2
  exit 1
fi

unexpected=\$(find . -maxdepth 1 -mindepth 1 \\
  ! -name '.env' \\
  ! -name '.env.*' \\
  ! -name '.venv' \\
  ! -name 'venv' \\
  ! -name 'main.py' \\
  ! -name 'config.py' \\
  ! -name 'REVISION' \\
  ! -name 'bot' \\
  ! -name 'database' \\
  ! -name 'scheduler' \\
  ! -name 'userbot' \\
  ! -name 'logs' \\
  ! -name '*.db' \\
  ! -name '*.db-*' \\
  ! -name '*.log' \\
  ! -name '*.session' \\
  -print | sort)

if [ -n "\$unexpected" ]; then
  printf 'Refusing dirty production tree. Unexpected top-level files remain:\\n%s\\n' "\$unexpected" >&2
  exit 1
fi

"$PYTHON_BIN" -m py_compile \\
  main.py \\
  config.py \\
  bot/*.py \\
  bot/handlers/*.py \\
  bot/keyboards/*.py \\
  database/*.py \\
  scheduler/*.py \\
  userbot/*.py

find . \\
  \\( -path './.venv' -o -path './venv' -o -path './logs' \\) -prune -o \\
  -type d -name '__pycache__' -exec rm -rf {} +

post_compile_banned=\$(find . \\
  \\( -path './.venv' -o -path './venv' -o -path './logs' \\) -prune -o \\
  \\( \\
  -name '*.md' -o \\
  -name 'test_*.py' -o \\
  -name '__pycache__' -o \\
  -name '.pytest_cache' -o \\
  -name '.DS_Store' -o \\
  -iname '*codex*' \\
  \\) -print | sort)

if [ -n "\$post_compile_banned" ]; then
  printf 'Refusing dirty production tree after compile:\\n%s\\n' "\$post_compile_banned" >&2
  exit 1
fi

cat > "/etc/systemd/system/sea-partner-bot@.service" <<UNIT
[Unit]
Description=SEA Partner Bot (%i)
After=network.target

[Service]
Type=simple
User=root
WorkingDirectory=$PROD_PATH
EnvironmentFile=$PROD_PATH/.env.%i
ExecStart=$PYTHON_BIN $PROD_PATH/main.py
Restart=always
RestartSec=5
Environment=PYTHONDONTWRITEBYTECODE=1
Environment=PYTHONIOENCODING=utf-8
Environment=LANG=C.UTF-8
Environment=LC_ALL=C.UTF-8

[Install]
WantedBy=multi-user.target
UNIT

mkdir -p "/etc/systemd/system/$SERVICE_NAME.service.d"
cat > "/etc/systemd/system/$SERVICE_NAME.service.d/10-no-bytecode.conf" <<'UNIT'
[Service]
Environment=PYTHONDONTWRITEBYTECODE=1
Environment=PYTHONIOENCODING=utf-8
Environment=LANG=C.UTF-8
Environment=LC_ALL=C.UTF-8
UNIT
systemctl daemon-reload
for service in $SERVICE_NAMES; do
  if systemctl cat "\$service.service" >/dev/null 2>&1; then
    systemctl restart "\$service.service"
  fi
done
sleep 3

find . \\
  \\( -path './.venv' -o -path './venv' -o -path './logs' \\) -prune -o \\
  -type d -name '__pycache__' -exec rm -rf {} +

final_banned=\$(find . \\
  \\( -path './.venv' -o -path './venv' -o -path './logs' \\) -prune -o \\
  \\( \\
  -name '*.md' -o \\
  -name 'test_*.py' -o \\
  -name '__pycache__' -o \\
  -name '.pytest_cache' -o \\
  -name '.DS_Store' -o \\
  -iname '*codex*' \\
  \\) -print | sort)

if [ -n "\$final_banned" ]; then
  printf 'Refusing dirty production tree after restart:\\n%s\\n' "\$final_banned" >&2
  exit 1
fi

for service in $SERVICE_NAMES; do
  if systemctl cat "\$service.service" >/dev/null 2>&1; then
    systemctl is-active "\$service.service"
  fi
done
REMOTE
