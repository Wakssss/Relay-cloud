"""Hidden desktop service using the canonical source/data and existing scheduler."""
import logging
import os
import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit

if __name__=='__main__':
    os.environ.setdefault('RELAY_HIGH_RAM', '1')
    os.environ.setdefault('CUTVELO_HIGH_FPS', '1')
    os.environ.setdefault('CUTVELO_4K', '1')
    folder=Path(__file__).resolve().parent/'data'
    if not (folder/'publisher.sqlite3').is_file():raise SystemExit('Existing CutVelo data missing; refusing to create an empty installation.')
    log=(folder/'desktop-server.log').open('a',encoding='utf-8',buffering=1)
    sys.stdout=sys.stderr=log
    logging.basicConfig(stream=log,level=logging.INFO)
    from app import create_app
    from werkzeug.serving import WSGIRequestHandler,make_server
    class PrivateHandler(WSGIRequestHandler):
        def log_request(self,code='-',size='-'):self.log('info','%s %s %s',self.command,urlsplit(self.path).path,code)
    app=create_app(folder)
    # Bind on all local interfaces so a paired iPhone on Wi-Fi can connect with X-Relay-Mobile-Token.
    # Unauthenticated non-localhost requests are blocked with HTTP 403 by app.local_boundary().
    server=make_server('0.0.0.0',8767,app,threaded=True,request_handler=PrivateHandler)
    def scheduler():
        while True:
            for name in ('run_schedules','refresh_processing','run_analytics_schedule','scan_inbox'):
                try:app.extensions[name]()
                except Exception:app.logger.exception('Desktop scheduler check failed')
            threading.Event().wait(15)
    threading.Thread(target=scheduler,daemon=True,name='cutvelo-desktop-scheduler').start()
    server.serve_forever()
