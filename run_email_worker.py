"""
Standalone CLI Worker for Asynchronous Email Queue Processing (v0.9.14).
Usage:
    python run_email_worker.py                 # Single batch pass (PythonAnywhere Scheduled Task)
    python run_email_worker.py --batch 50      # Custom batch size
    python run_email_worker.py --loop --interval 15  # Persistent Always-On Task polling loop
"""
import argparse
import sys
import time

from app import create_app
from app.email_service import process_email_queue


def main():
    parser = argparse.ArgumentParser(description='Process pending EmailQueueJob rows.')
    parser.add_argument('--batch', type=int, default=25, help='Maximum jobs to process per pass')
    parser.add_argument('--loop', action='store_true', help='Run continuously in a polling loop')
    parser.add_argument('--interval', type=int, default=15, help='Seconds between passes in --loop mode')
    args = parser.parse_args()

    app = create_app()
    if args.loop:
        while True:
            with app.app_context():
                res = process_email_queue(batch_size=args.batch)
                if res['processed']:
                    print(f"[EmailWorker] processed={res['processed']} sent={res['sent']} retried={res['retried']} dead={res['dead_letter']}", flush=True)
            time.sleep(max(2, args.interval))
    else:
        with app.app_context():
            res = process_email_queue(batch_size=args.batch)
            print(f"[EmailWorker] processed={res['processed']} sent={res['sent']} retried={res['retried']} dead={res['dead_letter']}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
