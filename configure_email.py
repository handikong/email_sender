#!/usr/bin/env python3
"""Interactively store SMTP settings in the scanner's owner-only local database."""
import getpass
import json

import app


def prompt(label, default=""):
    value = input(f"{label}{f' [{default}]' if default else ''}: ").strip()
    return value or default


app.init_db()
host = prompt("SMTP host", "smtp.qq.com")
port = int(prompt("SMTP port", "465"))
username = prompt("SMTP username")
password = getpass.getpass("SMTP authorization code/password: ")
sender = prompt("Sender address", username)
recipients = [item.strip() for item in prompt("Recipients, comma separated", sender).split(",") if item.strip()]
use_ssl = prompt("Use SSL (yes/no)", "yes").lower() in ("y", "yes", "true", "1")
use_tls = False if use_ssl else prompt("Use STARTTLS (yes/no)", "no").lower() in ("y", "yes", "true", "1")

with app.connection() as con:
    con.execute(
        """INSERT INTO email_settings(id,host,port,username,password,sender,recipients,use_ssl,use_tls)
           VALUES(1,?,?,?,?,?,?,?,?)
           ON CONFLICT(id) DO UPDATE SET host=excluded.host,port=excluded.port,username=excluded.username,
           password=excluded.password,sender=excluded.sender,recipients=excluded.recipients,use_ssl=excluded.use_ssl,use_tls=excluded.use_tls""",
        (host, port, username, password, sender, json.dumps(recipients), int(use_ssl), int(use_tls)),
    )
print("Email settings saved to data/scanner.db.")
