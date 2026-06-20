"""
E:\AeroVyu\watchdog.py – Crash Resilient Process Watchdog Daemon
===============================================================
Monitors and runs E:\AeroVyu\aerovyu\main.py production kernel launcher.
Restarts on crash (up to 3 per hour) and sends direct Telegram notifications.
"""
import sys
import os
import subprocess
import time
import urllib.request
import urllib.parse
from dotenv import load_dotenv

# Load configuration values from config/.env
load_dotenv("config/.env")

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN") or os.environ.get("AEROVYU_TELEGRAM_TOKEN")
TELEGRAM_ADMIN_CHAT_ID = os.environ.get("TELEGRAM_ADMIN_CHAT_ID")
if not TELEGRAM_ADMIN_CHAT_ID:
    whitelist = os.environ.get("AEROVYU_TELEGRAM_WHITELIST", "")
    if whitelist:
        TELEGRAM_ADMIN_CHAT_ID = whitelist.split(",")[0].strip()

def send_telegram_alert(text: str) -> None:
    """Sends a direct alert HTTP request to the configured admin user."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_ADMIN_CHAT_ID:
        print(f"Telegram Alert [UNSENT - UNCONFIGURED]: {text}")
        return

    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        data = urllib.parse.urlencode({
            "chat_id": TELEGRAM_ADMIN_CHAT_ID,
            "text": text
        }).encode("utf-8")
        
        req = urllib.request.Request(url, data=data, method="POST")
        proxy_handler = urllib.request.ProxyHandler({})
        opener = urllib.request.build_opener(proxy_handler)
        
        with opener.open(req, timeout=10.0) as resp:
            resp.read()
        print(f"Telegram alert successfully sent to {TELEGRAM_ADMIN_CHAT_ID}.")
    except Exception as e:
        print(f"Failed to send Telegram alert: {e}")

def main():
    print("=========================================================")
    print("      AeroVyu External Watchdog Daemon Starting          ")
    print("=========================================================")
    
    cmd = [sys.executable, "-m", "aerovyu.main"]
    restart_timestamps = []

    send_telegram_alert("🚀 AeroVyu Watchdog: Monitoring daemon active. Spawning production launcher...")

    while True:
        print(f"Watchdog: Starting child process: {' '.join(cmd)}")
        try:
            process = subprocess.Popen(cmd)
            exit_code = process.wait()
        except KeyboardInterrupt:
            print("\nWatchdog shutdown initiated by user (Ctrl+C). Cleaning up monitored process...")
            if 'process' in locals() and process:
                process.terminate()
                try:
                    process.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    process.kill()
            sys.exit(0)

        print(f"Watchdog: Monitored process exited with code {exit_code}.")

        if exit_code == 0:
            send_telegram_alert("ℹ️ AeroVyu Watchdog: Clean exit complete. Shutting down daemon.")
            break

        # Monitored process crashed unexpectedly
        now = time.time()
        # Keep only timestamps inside the last 1 hour (3600 seconds)
        restart_timestamps = [t for t in restart_timestamps if now - t < 3600.0]

        if len(restart_timestamps) >= 3:
            alert_msg = "🚨 Crash Watchdog Alert: AeroVyu has crashed 3 consecutive times in the last hour! Watchdog halting to prevent infinite crash loop."
            print(alert_msg)
            send_telegram_alert(alert_msg)
            sys.exit(1)

        restart_timestamps.append(now)
        alert_msg = f"⚠️ Crash Watchdog Alert: AeroVyu exited with code {exit_code}. Restarting in 5s... (Crash {len(restart_timestamps)}/3 this hour)"
        print(alert_msg)
        send_telegram_alert(alert_msg)
        time.sleep(5.0)

if __name__ == "__main__":
    main()
