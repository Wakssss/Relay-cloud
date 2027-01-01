"""CutVelo Local PC desktop bridge using canonical data/ and resilient background scheduler."""
import logging
import os
import signal
import socket
import sys
import threading
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit


def _resolve_port() -> int:
    raw = os.environ.get("CUTVELO_PORT") or os.environ.get("PORT") or "8767"
    try:
        port = int(str(raw).strip())
        if 1024 <= port <= 65535:
            return port
    except (TypeError, ValueError):
        pass
    return 8767


def _is_cutvelo_already_running(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2.5) as resp:
            return resp.status == 200 and b"cutvelo" in resp.read().lower()
    except Exception:
        return False


def main():
    os.environ.setdefault("RELAY_HIGH_RAM", "1")
    os.environ.setdefault("CUTVELO_HIGH_FPS", "1")
    os.environ.setdefault("CUTVELO_4K", "1")

    folder = Path(__file__).resolve().parent / "data"
    if not (folder / "publisher.sqlite3").is_file():
        raise SystemExit("Existing CutVelo data missing; refusing to create an empty installation.")

    log = (folder / "desktop-server.log").open("a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = log
    logging.basicConfig(stream=log, level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    from media_tools import check_media_tools, ensure_media_tools
    ensure_media_tools()
    mt = check_media_tools()
    if not mt["ok"]:
        logging.warning("FFmpeg/FFprobe missing or unexecutable on PATH — video rendering will fail until FFmpeg is installed.")
    else:
        logging.info("CutVelo Local PC media tools ready: %s (%s)", mt["version"], mt["filter_complex_flag"])

    from app import create_app
    from werkzeug.serving import WSGIRequestHandler, make_server

    class ResilientHandler(WSGIRequestHandler):
        timeout = 120

        def setup(self):
            super().setup()
            try:
                self.connection.settimeout(self.timeout)
            except OSError:
                pass

        def handle_one_request(self):
            try:
                super().handle_one_request()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError, socket.timeout):
                self.close_connection = True

        def log_request(self, code="-", size="-"):
            self.log("info", "%s %s %s", self.command, urlsplit(self.path).path, code)

    port = _resolve_port()
    app = create_app(folder)
    # Bind on all local interfaces so a paired iPhone on Wi-Fi can connect with X-Relay-Mobile-Token.
    # Unauthenticated non-localhost requests are blocked with HTTP 403 by app.local_boundary().
    try:
        server = make_server("0.0.0.0", port, app, threaded=True, request_handler=ResilientHandler)
        server.allow_reuse_address = True
    except OSError as exc:
        if _is_cutvelo_already_running(port):
            logging.info("CutVelo Local PC is already running on port %d — exiting duplicate launcher cleanly.", port)
            return
        logging.error("Port %d is busy and not responding as CutVelo (%s). Set CUTVELO_PORT to another port.", port, exc)
        raise SystemExit(1) from exc

    stop_event = threading.Event()

    def _shutdown(signum, _frame):
        logging.info("Received signal %s — shutting down CutVelo Local PC cleanly.", signum)
        stop_event.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _shutdown)
        except (ValueError, OSError, AttributeError):
            pass

    def scheduler():
        consecutive_errors = 0
        while not stop_event.is_set():
            had_error = False
            for name in ("run_schedules", "refresh_processing", "run_analytics_schedule", "scan_inbox", "run_campaign_alerts"):
                if stop_event.is_set():
                    break
                try:
                    fn = app.extensions.get(name)
                    if fn:
                        fn()
                except Exception:
                    had_error = True
                    app.logger.exception("Desktop scheduler task %s failed", name)
            consecutive_errors = (consecutive_errors + 1) if had_error else 0
            wait_sec = min(60, 15 * (2 ** min(consecutive_errors, 2))) if had_error else 15
            stop_event.wait(wait_sec)

    threading.Thread(target=scheduler, daemon=True, name="cutvelo-desktop-scheduler").start()
    logging.info("CutVelo Local PC bridge listening on http://127.0.0.1:%d", port)
    try:
        server.serve_forever()
    finally:
        stop_event.set()
        server.server_close()


if __name__ == "__main__":
    main()
