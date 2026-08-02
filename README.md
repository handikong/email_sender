# MACD Dip Scanner

Local web system for scanning S&P 500, Nasdaq-100, and a personal watchlist with the Futu-style MACD rules supplied in this project.

## Run

```bash
python3 app.py
```

Open http://127.0.0.1:8787.

The application uses only the Python standard library. Daily OHLCV data is retrieved from Yahoo Finance's public chart endpoint and cached in `data/scanner.db`.

## Notes

- Click **Refresh index lists** before the first full scan. It retrieves current S&P 500 constituents from Wikipedia and Nasdaq-100 constituents from Nasdaq. A compact fallback pool is present when a source is unavailable.
- A full universe scan makes several hundred public data requests. Yahoo can throttle unusually frequent scans; the app throttles requests through a bounded thread pool and keeps cached data.
- The MACD implementation uses the standard recursive EMA seed (first close). For a strict visual comparison with Futu, use the History page for the same symbol, daily timeframe and adjustment setting; vendor data, corporate-action adjustments and EMA warm-up can cause small differences.
- The server scans the full pool at `08:00` Beijing time every Monday through Friday. Scan results are saved to SQLite, and the dashboard displays the most recently completed scan only. Set `DAILY_SCAN_TIME=HH:MM` before starting it to use another Beijing time, or set it to an empty value to disable the scheduler.
- When email settings exist in SQLite, scheduled scans send an email only when they contain hits. Passwords are never exposed through HTTP responses or application logs; the local database is set to owner-only permissions.

## Linux deployment

The service has no third-party Python dependencies. It binds to `127.0.0.1:8787`, so expose it only through an authenticated reverse proxy or an SSH tunnel when remote access is needed.

1. Copy the project and create a dedicated service account:

```bash
sudo useradd --system --create-home --shell /usr/sbin/nologin macdscanner
sudo mkdir -p /opt/macd-dip-scanner
sudo rsync -a --delete ./ /opt/macd-dip-scanner/
sudo chown -R macdscanner:macdscanner /opt/macd-dip-scanner
```

2. Confirm Python 3.9 or newer is available, then configure SMTP interactively. The authorization code is prompted rather than placed in shell history:

```bash
python3 --version
sudo -u macdscanner -H bash -c 'cd /opt/macd-dip-scanner && python3 configure_email.py'
```

3. Create `/etc/systemd/system/macd-dip-scanner.service`:

```ini
[Unit]
Description=MACD Dip Scanner
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=macdscanner
Group=macdscanner
WorkingDirectory=/opt/macd-dip-scanner
Environment=PYTHONUNBUFFERED=1
Environment=TZ=Asia/Shanghai
ExecStart=/usr/bin/python3 /opt/macd-dip-scanner/app.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

4. Enable the service and inspect it:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now macd-dip-scanner
sudo systemctl status macd-dip-scanner
sudo journalctl -u macd-dip-scanner -f
```

The scheduled task runs at 08:00 Beijing time on weekdays. Results and mail settings remain in `data/scanner.db`, which is ignored by Git; back it up separately before upgrading or moving servers.
