import argparse
import os
import sys
import webbrowser
from pathlib import Path
from threading import Timer

from waitress import serve

from .restore import import_first_start
from .server import create_app


def main():
    parser = argparse.ArgumentParser(description="Network Manager Web")
    parser.add_argument("--ingress", action="store_true")
    parser.add_argument("--open", action="store_true")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--port", type=int, default=8099)
    parser.add_argument("--check-package", action="store_true", help="Verifica offline del pacchetto installato")
    args = parser.parse_args()
    if args.check_package:
        from .package_check import check_package

        check_package()
        return
    directory = (
        os.environ.get("NM_DATA")
        or Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Network_Manager" / "web"
    )
    if args.ingress:
        import_first_start(directory)
    app = create_app(directory, args.ingress)
    host = "0.0.0.0" if args.ingress else "127.0.0.1"
    if not args.ingress:
        url = f"http://127.0.0.1:{args.port}/"
        print(f"Network Manager · {url}", flush=True)
        if args.open or (getattr(sys, "frozen", False) and not args.no_browser):
            Timer(1, webbrowser.open, args=(url,)).start()
    stop = app.extensions["network_service"].start_polling()
    try:
        serve(app, host=host, port=args.port, max_request_body_size=1024 * 1024)
    finally:
        stop.set()


if __name__ == "__main__":
    main()
