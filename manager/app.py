"""
Quadient Inspire Flex - Demo & PoC Sandbox Studio
Web Server & Management API
"""
import html
import json
import os
import re
import sys
import threading
import time
from datetime import datetime
from flask import Flask, Response, render_template, request, jsonify, send_from_directory

# Add parent directory to path
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

from manager.services.acr_service import ACRService
from manager.services.ai_service import AIService, CloudAuth, CloudAuthError
from manager.services.docker_service import DockerService
from manager.services.env_service import EnvService, VERTICAL_CATEGORIES
from manager.services.self_update import SelfUpdateService
from manager.services.host_browser import HostBrowser
from manager.i18n import resolve_lang, localize_payload

app = Flask(
    __name__,
    template_folder=os.path.join(os.path.dirname(__file__), "templates"),
    static_folder=os.path.join(os.path.dirname(__file__), "static")
)

DATA_DIR = os.path.join(BASE_DIR, "manager", "data")
ENV_FILE = os.path.join(DATA_DIR, ".quadient_credentials.env")
if not os.path.exists(ENV_FILE) and os.path.exists(os.path.join(BASE_DIR, ".quadient_credentials.env")):
    ENV_FILE = os.path.join(BASE_DIR, ".quadient_credentials.env")

env_service = EnvService(BASE_DIR)
studio_updater = SelfUpdateService(DATA_DIR)
host_browser = HostBrowser()

# Only reachable as localhost: the port is published on 127.0.0.1, and checking the Host header also stops a web
# page from reaching the API by pointing its own domain at 127.0.0.1 (DNS rebinding).
# STUDIO_ALLOWED_HOSTS adds names, comma separated.
ALLOWED_HOSTS = {"localhost", "127.0.0.1", "[::1]"} | {
    h.strip().lower() for h in os.environ.get("STUDIO_ALLOWED_HOSTS", "").split(",") if h.strip()}

@app.before_request
def only_local_hosts():
    # Host without its port: "localhost:8090" -> "localhost", "[::1]:8090" -> "[::1]"
    name = re.sub(r":\d+$", "", (request.host or "").lower())
    if name not in ALLOWED_HOSTS:
        return Response("Forbidden host", status=403, mimetype="text/plain")

@app.after_request
def localize_response(response):
    lang = resolve_lang(request.headers.get("X-Studio-Lang"), request.headers.get("Accept-Language"))
    # Downloaded files (the settings backup) go out exactly as written
    if response.is_json and lang != "es-MX" and "attachment" not in response.headers.get("Content-Disposition", ""):
        response.set_data(json.dumps(localize_payload(response.get_json(), lang), ensure_ascii=False))
    return response

@app.route("/")
def index():
    return render_template("index.html", default_lang=os.environ.get("STUDIO_LANG", ""))

# ------------------------------------------------------------------------------
# 1. Config & Azure Credentials
# ------------------------------------------------------------------------------
@app.route("/api/config", methods=["GET"])
def get_config():
    creds = ACRService.get_credentials(ENV_FILE)
    is_onboarding_needed = not bool(creds.get("ACR_USERNAME") and creds.get("ACR_PASSWORD"))
    return jsonify({
        "credentials": {
            "registry": creds.get("ACR_REGISTRY", "quadientdistribution.azurecr.io"),
            "username": creds.get("ACR_USERNAME", ""),
            "has_password": bool(creds.get("ACR_PASSWORD")),
            "license_server": creds.get("CX_LIC_SERVER", ""),
            "version": creds.get("INSPIRE_VERSION", "17.5-latest")
        },
        "needs_onboarding": is_onboarding_needed,
        "firebase": env_service.get_firebase_status(),
        "das": env_service.get_das_status(),
        "banking": env_service.get_banking_settings(),
        "ai": env_service.get_ai_settings(),
        "host": env_service.get_host_settings(),
        "use_cases": env_service.get_use_case_catalog(),
        "das_demos": env_service.get_das_demos(),
        "verticals": VERTICAL_CATEGORIES
    })

@app.route("/api/config", methods=["POST"])
def update_config():
    ok, msg = apply_azure_settings(request.json or {})
    return jsonify({"success": ok, "message": msg}), (200 if ok else 400)

def apply_azure_settings(data):
    """Saves the Azure Container Registry credentials, license server and default version, copies them to every
    environment and signs Docker in to the registry. Missing keys (or an empty password) keep the stored value."""
    creds = ACRService.get_credentials(ENV_FILE)
    
    if "registry" in data:
        creds["ACR_REGISTRY"] = data["registry"].strip()
    if "username" in data:
        creds["ACR_USERNAME"] = data["username"].strip()
    if "password" in data and data["password"]:
        creds["ACR_PASSWORD"] = data["password"].strip()
    if "license_server" in data:
        creds["CX_LIC_SERVER"] = data["license_server"].strip()
    if "version" in data:
        creds["INSPIRE_VERSION"] = data["version"].strip()

    # Save to persistent data directory
    target_env = os.path.join(DATA_DIR, ".quadient_credentials.env")
    ACRService.save_credentials(target_env, creds)
    # Also save to base dir for compatibility
    try:
        ACRService.save_credentials(os.path.join(BASE_DIR, ".quadient_credentials.env"), creds)
    except Exception:
        pass

    # Propagate credentials to all existing environments so license updates apply immediately
    try:
        for env in env_service.list_environments():
            env_file = env.get("env_file")
            if env_file and os.path.exists(env_file):
                env_creds = ACRService.get_credentials(env_file)
                # Each environment keeps its own Inspire version; the stored one is only the default for new ones
                env_creds.update({k: v for k, v in creds.items() if k != "INSPIRE_VERSION"})
                ACRService.save_credentials(env_file, env_creds)
    except Exception as e:
        app.logger.warning(f"Error propagando credenciales a ambientes existentes: {e}")

    # Authenticate Docker CLI client with Azure Container Registry
    login_ok = True
    login_msg = ""
    if creds.get("ACR_USERNAME") and creds.get("ACR_PASSWORD"):
        login_ok, login_msg = DockerService.login_registry(
            creds.get("ACR_REGISTRY", "quadientdistribution.azurecr.io"),
            creds.get("ACR_USERNAME"),
            creds.get("ACR_PASSWORD")
        )

    if not login_ok:
        return False, f"Configuración guardada, pero falló la autenticación con Azure Container Registry: {login_msg}"
    return True, "Configuración guardada y sesión iniciada exitosamente en Azure Container Registry"

@app.route("/api/config/firebase", methods=["POST"])
def update_firebase_config():
    data = request.json or {}
    ok, msg = env_service.save_firebase_settings(
        (data.get("service_account") or "").strip(),
        (data.get("web_config") or "").strip(),
        (data.get("vapid_key") or "").strip()
    )
    return jsonify({"success": ok, "message": msg, "firebase": env_service.get_firebase_status()}), (200 if ok else 400)

@app.route("/api/config/das", methods=["POST"])
def update_das_config():
    ok, msg = env_service.save_das_settings(request.json or {})
    return jsonify({"success": ok, "message": msg, "das": env_service.get_das_status()}), (200 if ok else 400)

@app.route("/api/config/host", methods=["POST"])
def update_host_config():
    ok, msg = env_service.save_host_settings(request.json or {})
    return jsonify({"success": ok, "message": msg, "host": env_service.get_host_settings()}), (200 if ok else 400)

# Folder picker for the fields that take a folder of this computer (as Docker sees it)
@app.route("/api/host/dirs", methods=["GET"])
def host_dirs():
    ok, msg, info = host_browser.list_dir(request.args.get("path", ""))
    return jsonify({"success": ok, "message": msg, **info}), (200 if ok else 400)

@app.route("/api/host/dirs", methods=["POST"])
def host_mkdir():
    data = request.get_json(silent=True) or {}
    ok, msg, path = host_browser.make_dir(str(data.get("parent") or ""), str(data.get("name") or ""))
    return jsonify({"success": ok, "message": msg, "path": path}), (200 if ok else 400)

@app.route("/api/studio/update", methods=["GET"])
def studio_update_status():
    return jsonify({"success": True, "update": studio_updater.status(force=request.args.get("refresh") == "1")})

@app.route("/api/studio/update", methods=["POST"])
def studio_update_start():
    ok, msg = studio_updater.start_update()
    return jsonify({"success": ok, "message": msg}), (200 if ok else 400)

@app.route("/api/config/banking", methods=["POST"])
def update_banking_config():
    ok, msg = env_service.save_banking_settings(request.json or {})
    return jsonify({"success": ok, "message": msg, "banking": env_service.get_banking_settings()}), (200 if ok else 400)

@app.route("/api/config/ai", methods=["POST"])
def update_ai_config():
    ok, msg = env_service.save_ai_settings(request.json or {})
    return jsonify({"success": ok, "message": msg, "ai": env_service.get_ai_settings()}), (200 if ok else 400)

@app.route("/api/config/ai/test-gemini", methods=["POST"])
def test_gemini_config():
    """Checks the typed API key, or the stored one when the field is left blank."""
    data = request.json or {}
    api_key = (data.get("gemini_api_key") or "").strip() or env_service.ai_secret("gemini_api_key")
    ok, msg, models = AIService.test_gemini(api_key, (data.get("gemini_model") or "").strip())
    return jsonify({"success": ok, "message": msg, "models": models})

@app.route("/api/config/ai/test-mcp", methods=["POST"])
def test_mcp_config():
    data = request.json or {}
    token = (data.get("mcp_token") or "").strip() or env_service.ai_secret("mcp_token")
    ok, msg, info = AIService.test_mcp((data.get("mcp_url") or "").strip(), token)
    return jsonify({"success": ok, "message": msg, "mcp": info})

# Quadient Cloud sign-in of the AI wizard (cloud mode): Connect opens /connect in a pop-up, which sends the browser to
# the tenant's login; the tenant comes back to /callback, which keeps the refresh token and tells the opener
_cloud_pending: dict = {}
_cloud_lock = threading.Lock()


def _cloud_popup(ok: bool, message: str) -> Response:
    payload = json.dumps({"type": "ai-cloud-auth", "ok": ok, "message": message}).replace("</", "<\\/")
    page = f"""<!doctype html><html><head><meta charset="utf-8"><title>Quadient Cloud</title></head>
<body style="font-family:sans-serif;padding:2rem;color:#0f172a"><p>{html.escape(message)}</p><script>
try {{ window.opener && window.opener.postMessage({payload}, window.location.origin); }} catch (e) {{}}
setTimeout(() => window.close(), {1500 if ok else 8000});
</script></body></html>"""
    return Response(page, mimetype="text/html")


@app.route("/api/config/ai/cloud/connect", methods=["GET"])
def ai_cloud_connect():
    cloud_url = (request.args.get("cloud_url") or "").strip().rstrip("/")
    if not re.match(r"^https://[A-Za-z0-9.-]+(:\d+)?$", cloud_url):
        return _cloud_popup(False, "La URL de Quadient Cloud debe tener el formato https://<empresa>.quadientcloud.com")
    redirect_uri = request.host_url.rstrip("/") + "/api/config/ai/cloud/callback"
    try:
        url, pending = CloudAuth.start(cloud_url, redirect_uri)
    except CloudAuthError as e:
        return _cloud_popup(False, str(e))
    with _cloud_lock:
        now = time.time()
        for key in [k for k, v in _cloud_pending.items() if now - v["created"] > 900]:
            del _cloud_pending[key]
        _cloud_pending[pending["state"]] = {**pending, "created": now}
    return Response(status=302, headers={"Location": url})


@app.route("/api/config/ai/cloud/callback", methods=["GET"])
def ai_cloud_callback():
    with _cloud_lock:
        pending = _cloud_pending.pop(request.args.get("state") or "", None)
    if not pending:
        return _cloud_popup(False, "La solicitud de inicio de sesión expiró; vuelve a pulsar Conectar.")
    if request.args.get("error"):
        detail = request.args.get("error_description") or request.args.get("error")
        return _cloud_popup(False, f"Quadient Cloud no autorizó la conexión: {detail}")
    try:
        tokens = CloudAuth.finish(pending, request.args.get("code") or "")
    except CloudAuthError as e:
        return _cloud_popup(False, str(e))
    account = CloudAuth.account(pending["cloud_url"], tokens["access_token"])
    env_service.save_ai_cloud_connection(pending["cloud_url"], pending["client_id"], tokens["refresh_token"], account)
    return _cloud_popup(True, f"Conectado a Quadient Cloud{': ' + account if account else ''}")


@app.route("/api/config/ai/cloud/disconnect", methods=["POST"])
def ai_cloud_disconnect():
    env_service.save_ai_cloud_connection("", "", "", "")
    return jsonify({"success": True, "message": "Quadient Cloud desconectado", "ai": env_service.get_ai_settings()})

@app.route("/api/banking/users", methods=["GET"])
def banking_users():
    return jsonify({"success": True, **env_service.get_banking_users()})

@app.route("/api/banking/users", methods=["POST"])
def save_banking_user():
    ok, msg = env_service.save_banking_user(request.get_json(silent=True) or {})
    return jsonify({"success": ok, "message": msg}), (200 if ok else 400)

@app.route("/api/banking/statements", methods=["POST"])
def banking_statements():
    ok, msg, data = env_service.generate_statements(request.get_json(silent=True) or {})
    if not ok:
        return jsonify({"success": False, "message": msg}), 400
    name = f"estados-de-cuenta-{datetime.now().strftime('%Y%m%d-%H%M')}.json"
    return Response(json.dumps(data, indent=2, ensure_ascii=False), mimetype="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})

@app.route("/api/config/das-demos", methods=["POST"])
def save_das_demo():
    ok, msg = env_service.save_das_demo(request.json or {})
    return jsonify({"success": ok, "message": msg, "das_demos": env_service.get_das_demos(),
                    "use_cases": env_service.get_use_case_catalog()}), (200 if ok else 400)

@app.route("/api/config/das-demos/<demo_id>", methods=["DELETE"])
def delete_das_demo(demo_id):
    ok, msg = env_service.delete_das_demo(demo_id)
    return jsonify({"success": ok, "message": msg, "das_demos": env_service.get_das_demos(),
                    "use_cases": env_service.get_use_case_catalog()}), (200 if ok else 404)

@app.route("/api/config/test", methods=["POST"])
def test_config():
    data = request.json or {}
    reg = data.get("registry", "quadientdistribution.azurecr.io").strip()
    user = data.get("username", "").strip()
    pwd = data.get("password", "").strip()
    
    # Fallback to existing password if not provided in test
    if not pwd:
        creds = ACRService.get_credentials(ENV_FILE)
        pwd = creds.get("ACR_PASSWORD", "")

    ok, msg = ACRService.test_credentials(reg, user, pwd)
    if ok and pwd:
        docker_ok, docker_msg = DockerService.login_registry(reg, user, pwd)
        if not docker_ok:
            return jsonify({"success": False, "message": f"Token Azure validado, pero Docker login falló: {docker_msg}"})
        return jsonify({"success": True, "message": f"{msg} y Docker Engine autenticado"})
    return jsonify({"success": ok, "message": msg})

# ------------------------------------------------------------------------------
# 2. Environments / Demos Management
# ------------------------------------------------------------------------------
@app.route("/api/environments", methods=["GET"])
def list_environments():
    envs = env_service.list_environments()
    return jsonify({"environments": envs, "total": len(envs)})

@app.route("/api/environments", methods=["POST"])
def create_environment():
    data = request.json or {}
    ok, msg, new_env = env_service.create_environment(data)
    if ok:
        return jsonify({"success": True, "message": msg, "environment": new_env})
    return jsonify({"success": False, "message": msg}), 400

@app.route("/api/environments/<env_id>", methods=["GET"])
def get_environment(env_id):
    env = env_service.get_environment(env_id)
    if not env:
        return jsonify({"success": False, "message": "Ambiente no encontrado"}), 404
    return jsonify({"success": True, "environment": env})

@app.route("/api/environments/<env_id>/logo", methods=["GET"])
def environment_logo(env_id):
    logo = env_service.get_logo(env_id)
    if not logo:
        return jsonify({"success": False, "message": "Este ambiente no tiene logo"}), 404
    mime, content = logo
    response = app.response_class(content, mimetype=mime)
    # Uploaded SVGs may carry scripts: never let them run if the URL is opened directly
    response.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "private, max-age=86400"
    return response

@app.route("/api/environments/<env_id>", methods=["PUT"])
def update_environment(env_id):
    data = request.json or {}
    ok, msg = env_service.update_environment(env_id, data)
    if ok:
        return jsonify({"success": True, "message": msg})
    return jsonify({"success": False, "message": msg}), 400

@app.route("/api/environments/<env_id>/script", methods=["PUT"])
def save_environment_script(env_id):
    ok, msg = env_service.save_script(env_id, (request.get_json(silent=True) or {}).get("script"))
    return jsonify({"success": ok, "message": msg}), (200 if ok else 400)

@app.route("/api/environments/<env_id>/layout", methods=["PUT"])
def save_environment_layout(env_id):
    ok, msg = env_service.save_layout(env_id, (request.json or {}).get("layout") or {})
    return jsonify({"success": ok, "message": msg}), (200 if ok else 400)

@app.route("/api/environments/<env_id>/layout", methods=["DELETE"])
def reset_environment_layout(env_id):
    ok, msg = env_service.save_layout(env_id, None)
    return jsonify({"success": ok, "message": msg}), (200 if ok else 404)

@app.route("/api/environments/<env_id>", methods=["DELETE"])
def delete_environment(env_id):
    remove_vols = request.args.get("remove_volumes", "false").lower() == "true"
    ok, msg = env_service.delete_environment(env_id, remove_volumes=remove_vols)
    if ok:
        return jsonify({"success": True, "message": msg})
    return jsonify({"success": False, "message": msg}), 400

@app.route("/api/environments/<env_id>/resources", methods=["GET"])
def environment_resources(env_id):
    ok, msg, info = env_service.check_resources(env_id)
    return jsonify({"success": ok, "message": msg, "resources": info}), (200 if ok else 404)

@app.route("/api/environments/<env_id>/activate", methods=["POST"])
def activate_demo(env_id):
    data = request.json or {}
    exclusive = data.get("exclusive", True) # Default to true for RAM saving
    ok, msg = env_service.activate_demo(env_id, exclusive=exclusive)
    return jsonify({"success": ok, "message": msg})

@app.route("/api/environments/<env_id>/scaler-config", methods=["GET"])
def export_scaler_config(env_id):
    ok, msg, config = env_service.export_scaler_config(env_id)
    if not ok:
        return jsonify({"success": False, "message": msg}), 400
    name = f"scaler-config-{env_id}-{datetime.now().strftime('%Y%m%d-%H%M')}.json"
    return Response(json.dumps(config, indent=2, ensure_ascii=False), mimetype="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})

@app.route("/api/environments/<env_id>/scaler-config", methods=["POST"])
def import_scaler_config(env_id):
    data = request.get_json(silent=True) or {}
    ok, msg = env_service.import_scaler_config(env_id, data.get("config"), data.get("modules"))
    return jsonify({"success": ok, "message": msg}), (200 if ok else 400)

@app.route("/api/environments/<env_id>/icm-variables", methods=["GET"])
def export_icm_variables(env_id):
    ok, msg, variables = env_service.export_icm_variables(env_id)
    if not ok:
        return jsonify({"success": False, "message": msg}), 400
    name = f"ICMEnvVars-{env_id}-{datetime.now().strftime('%Y%m%d-%H%M')}.json"
    return Response(json.dumps(variables, indent=2, ensure_ascii=False), mimetype="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})

@app.route("/api/environments/<env_id>/icm-variables", methods=["POST"])
def import_icm_variables(env_id):
    data = request.get_json(silent=True) or {}
    ok, msg = env_service.import_icm_variables(env_id, data.get("variables"), str(data.get("behavior") or ""))
    return jsonify({"success": ok, "message": msg}), (200 if ok else 400)

@app.route("/api/environments/<env_id>/upgrade", methods=["POST"])
def upgrade_environment_version(env_id):
    ok, msg = env_service.upgrade_version(env_id, str((request.json or {}).get("version") or ""))
    return jsonify({"success": ok, "message": msg}), (200 if ok else 400)

@app.route("/api/inspire-versions", methods=["GET"])
def list_inspire_versions():
    ok, msg, versions = env_service.get_inspire_versions()
    return jsonify({"success": ok, "message": msg, "versions": versions}), (200 if ok else 400)

@app.route("/api/environments/<env_id>/progress", methods=["GET"])
def activation_progress(env_id):
    return jsonify({"success": True, "progress": env_service.get_progress(env_id)})

@app.route("/api/environments/<env_id>/export", methods=["POST"])
def export_environment(env_id):
    ok, msg, info = env_service.export_environment(env_id)
    return jsonify({"success": ok, "message": msg, "export": info}), (200 if ok else 400)

@app.route("/api/exports/<token>", methods=["GET"])
def download_export(token):
    path = env_service.export_path(token)
    if not path:
        return jsonify({"success": False, "message": "El paquete ya no está disponible: expórtalo de nuevo"}), 404
    name = re.sub(r"[^A-Za-z0-9_.-]+", "-", request.args.get("name", "") or "ambiente.zip")
    name = name if name.endswith(".zip") else f"{name}.zip"

    def stream():
        # The package (it can weigh gigabytes) is removed once it was sent whole; an interrupted download
        # can be retried, and packages nobody took are cleared after a day
        sent_all = False
        try:
            with open(path, "rb") as f:
                while True:
                    chunk = f.read(1024 * 1024)
                    if not chunk:
                        break
                    yield chunk
            sent_all = True
        finally:
            if sent_all and os.path.exists(path):
                os.remove(path)

    return Response(stream(), mimetype="application/zip", headers={
        "Content-Disposition": f'attachment; filename="{name}"',
        "Content-Length": str(os.path.getsize(path)),
        "Cache-Control": "no-store",
    })

@app.route("/api/environments/import", methods=["POST"])
def import_environment():
    upload = request.files.get("file")
    if not upload:
        return jsonify({"success": False, "message": "El archivo no es un paquete de ambiente válido"}), 400
    import tempfile
    fd, path = tempfile.mkstemp(suffix=".zip")
    os.close(fd)
    try:
        upload.save(path)
        ok, msg, env = env_service.import_environment(path, request.form.get("name", ""), request.form.get("job", ""))
    finally:
        os.remove(path)
    return jsonify({"success": ok, "message": msg, "environment": env}), (200 if ok else 400)

@app.route("/api/environments/<env_id>/clone", methods=["POST"])
def clone_environment(env_id):
    ok, msg, env = env_service.clone_environment(env_id, request.json or {})
    return jsonify({"success": ok, "message": msg, "environment": env}), (200 if ok else 400)

@app.route("/api/environments/<env_id>/stop", methods=["POST"])
def stop_demo(env_id):
    ok, msg = env_service.stop_demo(env_id)
    return jsonify({"success": ok, "message": msg})

# ------------------------------------------------------------------------------
# 3. Individual Container Actions & Logs
# ------------------------------------------------------------------------------
@app.route("/api/containers/<container_name>/action", methods=["POST"])
def container_action(container_name):
    data = request.json or {}
    action = data.get("action", "restart")
    ok, msg = DockerService.container_action(container_name, action)
    return jsonify({"success": ok, "message": msg})

@app.route("/api/containers/<container_name>/logs", methods=["GET"])
def container_logs(container_name):
    try:
        tail = max(1, min(int(request.args.get("tail", 150)), 5000))
    except ValueError:
        return jsonify({"success": False, "message": "Parámetro 'tail' inválido"}), 400
    logs = DockerService.container_logs(container_name, tail=tail)
    return jsonify({"success": True, "logs": logs})

@app.route("/api/containers/<container_name>/stats", methods=["GET"])
def container_stats(container_name):
    stats = DockerService.get_container_stats(container_name)
    return jsonify({"success": True, "stats": stats})

# ------------------------------------------------------------------------------
# 4. Azure Registry Versions & Tags
# ------------------------------------------------------------------------------
@app.route("/api/acr/versions", methods=["GET"])
def get_acr_versions():
    creds = ACRService.get_credentials(ENV_FILE)
    reg = creds.get("ACR_REGISTRY", "quadientdistribution.azurecr.io")
    user = creds.get("ACR_USERNAME", "")
    pwd = creds.get("ACR_PASSWORD", "")
    
    if not user or not pwd:
        return jsonify({"success": False, "message": "Credenciales de Azure no configuradas"})
    
    info = ACRService.get_recommended_versions(reg, user, pwd)
    return jsonify({"success": True, "data": info})

# ------------------------------------------------------------------------------
# 5. Settings backup: export everything under Settings to one file and restore it on another machine
#    (environments and their Flex data are not included; Inspire content is exported from ICM)
# ------------------------------------------------------------------------------
SETTINGS_FORMAT = "inspire-flex-studio-settings"

@app.route("/api/settings/export", methods=["GET"])
def export_settings():
    creds = ACRService.get_credentials(ENV_FILE)
    doc = {
        "format": SETTINGS_FORMAT,
        "format_version": 1,
        "exported_at": datetime.now().isoformat(timespec="seconds"),
        "azure": {
            "registry": creds.get("ACR_REGISTRY", ""),
            "username": creds.get("ACR_USERNAME", ""),
            "password": creds.get("ACR_PASSWORD", ""),
            "license_server": creds.get("CX_LIC_SERVER", ""),
            "version": creds.get("INSPIRE_VERSION", ""),
        },
        **env_service.export_settings(),
    }
    name = f"studio-ajustes-{datetime.now().strftime('%Y%m%d-%H%M')}.json"
    return Response(json.dumps(doc, indent=2, ensure_ascii=False), mimetype="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})

@app.route("/api/settings/import", methods=["POST"])
def import_settings():
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or data.get("format") != SETTINGS_FORMAT:
        return jsonify({"success": False, "message": "El archivo no es un respaldo de ajustes del Studio"}), 400
    results = []
    azure = data.get("azure")
    if isinstance(azure, dict) and azure.get("username"):
        ok, msg = apply_azure_settings({k: str(azure.get(k) or "") for k in ("registry", "username", "password", "license_server", "version") if k in azure})
        results.append({"section": "azure", "ok": ok, "message": msg})
    results.extend(env_service.import_settings(data))
    all_ok = all(r["ok"] for r in results)
    return jsonify({
        "success": all_ok,
        "message": "Ajustes importados" if all_ok else "Ajustes importados con errores en algunas secciones",
        "results": results,
    }), 200

# ------------------------------------------------------------------------------
# 6. Volumes
# ------------------------------------------------------------------------------
@app.route("/api/volumes", methods=["GET"])
def list_volumes():
    vols = DockerService.get_volumes_info()
    return jsonify({"success": True, "volumes": vols})

@app.route("/api/volumes/<path:volume_name>", methods=["DELETE"])
def delete_volume(volume_name):
    try:
        ok, msg = DockerService.delete_volume(volume_name)
        status_code = 200 if ok else 400
        return jsonify({"success": ok, "message": msg}), status_code
    except Exception as e:
        return jsonify({"success": False, "message": f"Error al eliminar volumen: {str(e)}"}), 500

@app.route("/api/environments/<env_id>/volumes", methods=["GET"])
def get_env_volumes(env_id):
    vols = env_service.get_environment_volumes(env_id)
    return jsonify({"success": True, "volumes": vols})

if __name__ == "__main__":
    port = int(os.environ.get("STUDIO_PORT", 8090))
    print(f"[*] Iniciando Quadient Demo & PoC Studio en http://0.0.0.0:{port}")
    # threaded: activations block for minutes while the UI polls their progress
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)
