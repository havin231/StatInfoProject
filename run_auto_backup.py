"""
Standalone CLI runner for Scheduled Auto-Backup (for PythonAnywhere Tasks tab or local cron).
Usage:
    python run_auto_backup.py
    python run_auto_backup.py --force
"""
import sys
from app import create_app
from app.routes.analytics import run_scheduled_backup

if __name__ == '__main__':
    force_flag = '--force' in sys.argv
    app = create_app()
    with app.app_context():
        ok, msg, disk_path = run_scheduled_backup(force=force_flag)
        print(f"AutoBackup ok={ok} msg={msg} path={disk_path}")
    sys.exit(0 if ok else 1)
