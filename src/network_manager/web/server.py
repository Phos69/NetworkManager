import ipaddress
import secrets

from flask import Flask, abort, jsonify, render_template, request, send_file

from .. import __version__
from ..icons import icon_path, list_available_icons
from .service import Service


def create_app(directory, ingress=False):
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024
    service = Service(directory, ingress=ingress)
    app.extensions["network_service"] = service
    csrf = secrets.token_urlsafe(32)

    @app.before_request
    def restrict_access():
        if ingress:
            if request.remote_addr != "172.30.32.2" or not request.headers.get("X-Remote-User-Id"):
                abort(403)
        else:
            host = request.host.partition(":")[0]
            if (
                host not in {"127.0.0.1", "localhost"}
                or not ipaddress.ip_address(request.remote_addr).is_loopback
            ):
                abort(403)
        if request.method == "POST":
            if not request.is_json:
                abort(403)
            if not secrets.compare_digest(request.headers.get("X-NM-Token", ""), csrf):
                return jsonify(
                    code="csrf_expired",
                    error="La pagina precede il riavvio del servizio. Ricaricare l’interfaccia.",
                ), 403

    @app.after_request
    def headers(response):
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'self'",
            }
        )
        if request.endpoint == "mdi_icon" and response.status_code == 200:
            response.headers["Cache-Control"] = "private, max-age=86400"
        return response

    @app.get("/")
    def index():
        return render_template("index.html", csrf=csrf, version=__version__)

    @app.get("/api/state")
    def state():
        return jsonify(service.state())

    @app.get("/api/operations")
    def operations():
        return jsonify(service.operations.snapshot())

    @app.get("/api/session")
    def session():
        return jsonify(token=csrf)

    @app.get("/api/icons")
    def icons():
        query = request.args.get("search", "").strip().casefold()[:80]
        offset = max(0, request.args.get("offset", 0, type=int))
        names = [name for name in list_available_icons() if query in name]
        end = offset + 80
        return jsonify(icons=names[offset:end], total=len(names), next_offset=end if end < len(names) else None)

    @app.get("/mdi/<name>.svg")
    def mdi_icon(name):
        if name not in list_available_icons():
            abort(404)
        return send_file(icon_path(name), mimetype="image/svg+xml")

    @app.post("/api/<action>")
    def command(action):
        data = request.get_json()
        if not isinstance(data, dict):
            abort(400)
        try:
            return jsonify(service.dispatch(action, data))
        except (KeyError, TypeError, AttributeError):
            return jsonify(error="Richiesta incompleta o profilo non valido."), 400
        except ValueError as exc:
            return jsonify(error=str(exc)), 409
        except Exception as exc:
            # Router errors may contain authentication cookies, HTML or tokens.
            return jsonify(
                error=f"Operazione non verificata ({type(exc).__name__}). "
                "Controllare credenziali, raggiungibilità e stato attuale dell’apparato."
            ), 502

    return app
