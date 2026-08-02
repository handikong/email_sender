#!/usr/bin/env bash
# Install this scanner as a root-owned systemd service in /root/code/email_sender.
set -euo pipefail

APP_DIR="/root/code/email_sender"
SERVICE_NAME="macd-dip-scanner"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"

if [[ "${EUID}" -ne 0 ]]; then
  echo "请使用 root 运行：sudo bash install_linux_service.sh"
  exit 1
fi

if [[ ! -f "${APP_DIR}/app.py" || ! -f "${APP_DIR}/configure_email.py" ]]; then
  echo "未找到应用文件，请确认项目位于 ${APP_DIR}。"
  exit 1
fi

cd "${APP_DIR}"
if [[ ! -x "${APP_DIR}/.venv/bin/python" ]]; then
  if ! python3 -m venv "${APP_DIR}/.venv"; then
    echo "正在安装 Python venv 支持包。"
    apt-get update
    apt-get install -y python3-venv
    python3 -m venv "${APP_DIR}/.venv"
  fi
fi

"${APP_DIR}/.venv/bin/python" -m pip install --disable-pip-version-check -r requirements.txt
"${APP_DIR}/.venv/bin/python" -m py_compile app.py configure_email.py
"${APP_DIR}/.venv/bin/python" -c 'import app; app.init_db()'

MAIL_CONFIGURED="$("${APP_DIR}/.venv/bin/python" -c 'import app; print("yes" if app.email_settings() else "no")')"
if [[ "${MAIL_CONFIGURED}" != "yes" ]]; then
  echo "首次部署，请配置 SMTP 邮件。"
  "${APP_DIR}/.venv/bin/python" configure_email.py
fi

install -d -m 700 "${APP_DIR}/data"
chmod 700 "${APP_DIR}"

cat > "${SERVICE_FILE}" <<'EOF'
[Unit]
Description=MACD Dip Scanner
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=root
Group=root
WorkingDirectory=/root/code/email_sender
Environment=PYTHONUNBUFFERED=1
Environment=TZ=Asia/Shanghai
ExecStart=/root/code/email_sender/.venv/bin/python /root/code/email_sender/app.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now "${SERVICE_NAME}"
echo
echo "部署完成。"
echo "网页地址：http://127.0.0.1:8787"
echo "查看状态：systemctl status ${SERVICE_NAME}"
echo "查看日志：journalctl -u ${SERVICE_NAME} -f"
