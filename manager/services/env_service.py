"""
Environment Service
Manages Demo & PoC Sandboxes organized by industry verticals.
"""
import base64
import copy
import os
import json
import re
import shlex
import shutil
from datetime import datetime
import time
import socket
import threading
from typing import Dict, List, Optional, Any, Tuple
from .docker_service import DockerService
from .acr_service import ACRService

VERTICAL_CATEGORIES = [
    {"id": "insurance", "name": "Seguros", "icon": "shield-check", "color": "blue"},
    {"id": "financials", "name": "Banca y Finanzas", "icon": "bank", "color": "emerald"},
    {"id": "telco", "name": "Telecomunicaciones", "icon": "signal", "color": "purple"},
    {"id": "healthcare", "name": "Salud", "icon": "heart-pulse", "color": "rose"},
    {"id": "retail", "name": "Retail & Consumo", "icon": "shopping-bag", "color": "amber"},
    {"id": "poc", "name": "PoC Cliente Específico", "icon": "briefcase", "color": "indigo"},
    {"id": "other", "name": "General / Otra", "icon": "layers", "color": "slate"}
]

# Environment ids end up in paths, compose project names and shell commands
ENV_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
# Docker image tag grammar
VERSION_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$")

# ICM folder outside the company root that Interactive's Production Server may read (ALLOW_DIRECTORIES,
# subfolders included). ProductionConfigurations holds the shared ChannelOutputDelivery.wfd; without it
# Interactive production fails with "Critical error 8514 ... Check allowed directories".
DEFAULT_INTERACTIVE_ALLOWED_DIR = "icm://Interactive/ProductionConfigurations"
# Goes into the compose YAML inside double quotes: no quotes, backslashes, $ (compose interpolation) or newlines
ALLOWED_DIR_RE = re.compile(r'^icm://[^"\\$`\r\n]{1,300}$')


def _clean_allowed_dir(value: Any) -> str:
    """Validates the Interactive allowed ICM directory; empty means only the company root."""
    value = str(value or "").strip().rstrip("/")
    if value and not ALLOWED_DIR_RE.match(value):
        raise ValueError("La carpeta permitida de Interactive debe tener el formato icm://Interactive/<carpeta>")
    return value

# Per-environment look and feel of the use cases (logo + three colors)
BRAND_COLOR_KEYS = ("primary", "secondary", "tertiary")
HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
LOGO_DATA_URL_RE = re.compile(r"^data:image/(png|jpeg|webp|gif|svg\+xml);base64,([A-Za-z0-9+/]+={0,2})$")
# The logo reaches the use-cases container as an environment variable; Linux caps each one at 128 KiB
MAX_LOGO_DATA_URL = 120_000


FIREBASE_WEB_KEYS = ("apiKey", "authDomain", "projectId", "storageBucket", "messagingSenderId", "appId", "measurementId")


def _parse_firebase_web_config(raw: str) -> Dict[str, str]:
    """Accepts either JSON or the `const firebaseConfig = {...}` snippet copied from Firebase Console."""
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return {k: str(data[k]) for k in FIREBASE_WEB_KEYS if data.get(k)}
    except ValueError:
        pass
    pairs = dict(re.findall(r"""(\w+)\s*:\s*["']([^"']*)["']""", raw))
    return {k: pairs[k] for k in FIREBASE_WEB_KEYS if pairs.get(k)}


def _is_windows_path(path: str) -> bool:
    return bool(re.match(r"^[a-zA-Z]:[/\\]", path)) or path.startswith("\\\\")


def _normalize_host_path(path: str) -> str:
    """Normalizes a user-supplied host path. Raises ValueError for paths that
    cannot be safely embedded in docker-compose YAML."""
    if any(ch in path for ch in ('"', "\n", "\r", "$")):
        raise ValueError(f"Ruta de host inválida: {path!r}")
    # Docker (Desktop on WSL 2, or an engine inside WSL) refuses C:/... sources: it sees the Windows drives under
    # /mnt/<letter>, so C:\Inspire\Demos becomes /mnt/c/Inspire/Demos
    drive = re.match(r"^([a-zA-Z]):[/\\](.*)$", path)
    if drive:
        rest = drive.group(2).replace("\\", "/").strip("/")
        return f"/mnt/{drive.group(1).lower()}" + (f"/{rest}" if rest else "")
    if _is_windows_path(path):
        return path.replace("\\", "/").rstrip("/")
    return os.path.abspath(path)


def _prepare_host_dir(host_path: str, mount: str, subdirs: str) -> Tuple[int, str, str]:
    """Creates directories on the host through a throwaway alpine container."""
    return DockerService._run_cmd(
        f"docker run --rm --security-opt label=disable "
        f"-v {shlex.quote(host_path + ':' + mount)} alpine "
        f"sh -c {shlex.quote(f'mkdir -p {subdirs} && chmod -R 777 {mount}')}",
        timeout=30
    )


# Use cases that sign in to the Quadient Cloud app of Settings › Quadient Cloud (they share its DAS_* settings)
DAS_CASES = ("das-inbox", "das-banking")
# Scaler administrator the environments are created with (scaler-prepare); used for its Integration API
SCALER_API_USER, SCALER_API_PASS = "system", "Password12345*"
SCALER_API = "http://localhost:30600"
SCALER_CONFIG_PATH = "/api/integration/v2/configurations"
# ICM environment variables, served by Scaler; importBehavior values taken from Scaler 17.6 (IcmEnvironmentImportBehavior)
ICM_VARIABLES_PATH = "/api/content/v1/inspireEnvironments"
ICM_IMPORT_BEHAVIORS = ("AppendOnly", "AppendOrOverwrite", "Replace")

# Inspire images every environment runs; a version is complete when all of them are published
CORE_REPOS = ("flex/icm", "flex/ips", "flex/interactive", "flex/scaler")
# Metadata (name, value) of the documents the online banking case lists as monthly statements
DEFAULT_STATEMENTS_FILTER = ("DocType", "accstt")

# AI document wizard: Designer runs outside Docker (WinApps, a VM or this computer) and publishes its MCP port on the
# host, which containers reach as host.docker.internal
# designer_shared_dir: the environment's shared folder as Designer sees it (empty = its host path, Designer on this
# computer); Claude, signed in with a token from `claude setup-token`, drives Designer
# The Scaler endpoint that produces the PDF is set in the wizard itself (kept in the use-cases data volume)
# mode "cloud" builds Content Author templates in Quadient Cloud (Evolve) instead of WFDs in Designer: the Studio signs in
# to the tenant with OAuth (Settings › AI › Connect) and keeps the refresh token; base templates come from
# cloud_bt_folder (one per vertical, each with its demo data definition) and the drafts go to cloud_folder
AI_DEFAULTS = {"gemini_model": "", "mcp_url": "http://host.docker.internal:8080/mcp", "icm_folder": "icm://ai/",
               "claude_model": "sonnet", "designer_shared_dir": "", "mode": "designer", "cloud_url": "",
               "cloud_client_id": "", "cloud_account": "", "cloud_bt_folder": "", "cloud_folder": ""}
AI_SECRETS = ("gemini_api_key", "mcp_token", "claude_token", "cloud_refresh_token")
AI_MODES = ("designer", "cloud")
CLOUD_URL_RE = re.compile(r"^https://[A-Za-z0-9.-]+(:\d+)?$")
# Content Author folder: segments of letters, digits, spaces, dots, dashes and underscores, separated by "/"
CLOUD_FOLDER_RE = re.compile(r"^[^/\\:*?\"<>|]+(/[^/\\:*?\"<>|]+)*$")

# Keys of groups, use case tiles (uc-<case id>) and layers in a services view design
KEY_RE = re.compile(r"^[a-z0-9-]{1,64}$")


class EnvService:
    def __init__(self, base_dir: str):
        self.base_dir = os.path.abspath(base_dir)
        self.data_dir = os.path.join(self.base_dir, "manager", "data")
        self.envs_file = os.path.join(self.data_dir, "environments.json")
        self.envs_dir = os.path.join(self.base_dir, "manager", "environments")
        self.root_compose = os.path.join(self.base_dir, "docker-compose.yml")
        self.firebase_key_file = os.path.join(self.data_dir, "firebase-service-account.json")
        self.firebase_web_file = os.path.join(self.data_dir, "firebase-web.json")
        self.das_file = os.path.join(self.data_dir, "das-cloud.json")
        self.das_demos_file = os.path.join(self.data_dir, "das-demos.json")
        self.banking_file = os.path.join(self.data_dir, "banking.json")
        # Users for the statements generator: seen in the running demos plus the ones added by hand
        self.banking_users_file = os.path.join(self.data_dir, "banking-users.json")
        self.host_file = os.path.join(self.data_dir, "host.json")
        self.ai_file = os.path.join(self.data_dir, "ai-designer.json")
        self._detected_host: Tuple[float, Optional[str]] = (0.0, None)
        self.use_cases_dir = os.path.join(self.base_dir, "use-cases")
        self.root_env = os.path.join(self.data_dir, ".quadient_credentials.env")
        if not os.path.exists(self.root_env) and os.path.exists(os.path.join(self.base_dir, ".quadient_credentials.env")):
            self.root_env = os.path.join(self.base_dir, ".quadient_credentials.env")
        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(self.envs_dir, exist_ok=True)
        # In-flight activations: env_id -> {"step", "total", "label"}; polled by the UI
        self._progress: Dict[str, Dict[str, Any]] = {}
        self._progress_lock = threading.Lock()
        # One use-cases recreation at a time per environment: two overlapping `up --force-recreate` runs leave a
        # renamed container stuck in "Created" and the environment without its use cases
        self._use_cases_locks: Dict[str, threading.Lock] = {}
        self._use_cases_locks_guard = threading.Lock()

    def _read_json(self, path: str) -> Optional[Dict[str, Any]]:
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None

    def _write_secret_json(self, path: str, data: Dict[str, Any]) -> None:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.chmod(path, 0o600)

    def get_firebase_status(self) -> Dict[str, Any]:
        """Reports which Firebase settings are stored for the push inbox, without exposing secrets."""
        key = self._read_json(self.firebase_key_file) or {}
        web = self._read_json(self.firebase_web_file) or {}
        web_config = web.get("config") or {}
        return {
            "configured": bool(key and web_config and web.get("vapid_key")),
            "service_account": bool(key),
            "project_id": key.get("project_id", ""),
            "client_email": key.get("client_email", ""),
            "web_config": bool(web_config),
            "web_project_id": web_config.get("projectId", ""),
            "vapid_key": bool(web.get("vapid_key")),
        }

    def save_firebase_settings(self, service_account: str, web_config: str, vapid_key: str, apply: bool = True) -> Tuple[bool, str]:
        """Validates and stores the user's own Firebase project for the push inbox.

        Empty fields keep the stored value, so a single piece can be replaced later."""
        key = self._read_json(self.firebase_key_file)
        web = self._read_json(self.firebase_web_file) or {}

        if service_account:
            try:
                key = json.loads(service_account)
            except ValueError:
                return False, "La cuenta de servicio no es un JSON válido"
            if not isinstance(key, dict) or key.get("type") != "service_account" or not key.get("private_key") or not key.get("client_email"):
                return False, "El JSON no corresponde a una cuenta de servicio de Firebase (falta type, private_key o client_email)"

        if web_config:
            parsed = _parse_firebase_web_config(web_config)
            missing = [k for k in ("apiKey", "projectId", "messagingSenderId", "appId") if not parsed.get(k)]
            if missing:
                return False, f"A la configuración web le faltan campos: {', '.join(missing)}"
            web["config"] = parsed

        if vapid_key:
            if not re.match(r"^[A-Za-z0-9_-]{80,100}$", vapid_key):
                return False, "La VAPID key no tiene el formato esperado (clave pública de Cloud Messaging > Web Push certificates)"
            web["vapid_key"] = vapid_key

        if not key or not web.get("config") or not web.get("vapid_key"):
            return False, "Faltan datos: se necesitan la cuenta de servicio, la configuración web y la VAPID key"
        if key.get("project_id") != web["config"].get("projectId"):
            return False, (f"La cuenta de servicio es del proyecto '{key.get('project_id')}' pero la configuración web "
                           f"es de '{web['config'].get('projectId')}'; deben ser del mismo proyecto de Firebase")

        self._write_secret_json(self.firebase_key_file, key)
        self._write_secret_json(self.firebase_web_file, web)
        if apply:
            self._apply_use_case_settings("push-inbox")
        return True, f"Firebase configurado con el proyecto {key.get('project_id')}"

    def get_das_status(self) -> Dict[str, Any]:
        """Quadient Cloud application of the DAS cases (Digital Advantage Inbox, online banking). Its users are
        Quadient Cloud accounts (user store with Inspire Authentication); they sign in or create one in the case."""
        das = self._read_json(self.das_file) or {}
        return {
            "configured": bool(das.get("cloud_url") and das.get("app_id") and das.get("client_id")),
            "cloud_url": das.get("cloud_url", ""),
            "app_id": das.get("app_id", ""),
            "client_id": das.get("client_id", ""),
        }

    def save_das_settings(self, data: Dict[str, Any], apply: bool = True) -> Tuple[bool, str]:
        """Validates and stores the Quadient Cloud application the DAS cases sign in to."""
        cloud_url = str(data.get("cloud_url") or "").strip().rstrip("/")
        if not re.match(r"^https://[A-Za-z0-9.-]+(:\d+)?$", cloud_url):
            return False, "La URL de Quadient Cloud debe tener el formato https://<empresa>.quadientcloud.eu"
        app_id = str(data.get("app_id") or "").strip()
        if not app_id.isdigit():
            return False, "El Application ID debe ser numérico"
        client_id = str(data.get("client_id") or "").strip()
        if not client_id:
            return False, "Falta el Client ID de la aplicación"

        self._write_secret_json(self.das_file, {"cloud_url": cloud_url, "app_id": app_id, "client_id": client_id})
        if apply:
            self._apply_use_case_settings(*DAS_CASES)
        return True, f"Quadient Cloud configurado ({cloud_url})"

    def _detect_host_address(self) -> Optional[str]:
        """LAN IP of the machine running Docker, from the source address of its default route (seen from the host
        network). Docker Desktop runs containers in a VM whose address isn't the computer's, so there it is None."""
        cached_at, cached = self._detected_host
        if time.time() - cached_at < 300:
            return cached
        address = None
        code, out, _ = DockerService._run_cmd("docker info --format '{{.OperatingSystem}}'", timeout=15)
        if code == 0 and "docker desktop" not in out.lower():
            code, out, _ = DockerService._run_cmd(
                "docker run --rm --network host alpine sh -c 'ip -4 route get 1.1.1.1'", timeout=60)
            match = re.search(r"\bsrc\s+(\d+\.\d+\.\d+\.\d+)", out) if code == 0 else None
            address = match.group(1) if match else None
        self._detected_host = (time.time(), address)
        return address

    def get_host_settings(self) -> Dict[str, Any]:
        """Address other machines (ICM clients, FTP clients) use to reach this computer: the one typed in Settings,
        otherwise the detected one."""
        configured = str((self._read_json(self.host_file) or {}).get("host_address") or "")
        return {"configured": configured, "detected": self._detect_host_address()}

    def save_host_settings(self, data: Dict[str, Any]) -> Tuple[bool, str]:
        address = str(data.get("host_address") or "").strip()
        if address and not re.match(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$", address):
            return False, "Escribe una IP o un nombre de equipo, sin http:// ni puerto"
        self._write_secret_json(self.host_file, {"host_address": address})
        return True, "Dirección del host guardada" if address else "Se usará la dirección detectada"

    def _use_cases_call(self, env: Dict[str, Any], method: str, path: str, body: Optional[Dict[str, Any]] = None,
                        timeout: int = 30) -> Tuple[bool, Any]:
        """Calls the use-cases server of a running environment from inside its container (docker exec), where
        its local-only APIs answer. Returns (ok, parsed JSON or error text)."""
        container = env["project_name"] + "-use-cases"
        script = ("let b='';process.stdin.on('data',d=>b+=d).on('end',()=>fetch('http://127.0.0.1:3000'+process.argv[1],"
                  "{method:process.argv[2],headers:{'content-type':'application/json'},body:process.argv[2]==='GET'?undefined:b})"
                  ".then(async r=>{process.stdout.write(await r.text());process.exitCode=r.ok?0:2},"
                  "e=>{process.stderr.write(String(e));process.exitCode=1}))")
        code, out, err = DockerService._run_cmd(
            f"docker exec -i {shlex.quote(container)} node -e {shlex.quote(script)} {shlex.quote(path)} {shlex.quote(method)}",
            input_data=json.dumps(body or {}), timeout=timeout)
        try:
            data = json.loads(out) if out else None
        except ValueError:
            data = None
        if code != 0:
            return False, (data or {}).get("error") if isinstance(data, dict) else (err or out or "sin respuesta")
        return True, data

    def _banking_envs(self) -> List[Dict[str, Any]]:
        """Running environments with the online banking or the inbox (their users are the same Quadient Cloud ones)."""
        out = []
        for env in self.list_environments():
            if not env.get("compose_file") or not set(env.get("use_cases") or []) & set(DAS_CASES):
                continue
            code, running, _ = DockerService._run_cmd(f"docker inspect --format='{{{{.State.Running}}}}' {shlex.quote(env['project_name'] + '-use-cases')}")
            if code == 0 and running.strip() == "true":
                out.append(env)
        return out

    def get_banking_users(self) -> Dict[str, Any]:
        """Users for sample statements: the ones that signed in or registered in a running demo (remembered here
        afterwards) plus the ones added by hand. {users: [{userId, name, email, username, source}], running: n}"""
        stored = self._read_json(self.banking_users_file) or {}
        users = {u["userId"]: u for u in stored.get("users", []) if isinstance(u, dict) and u.get("userId")}
        envs = self._banking_envs()
        for env in envs:
            case = "das-banking" if "das-banking" in env["use_cases"] else "das-inbox"
            ok, data = self._use_cases_call(env, "GET", f"/{case}/api/known-users")
            if not ok or not isinstance(data, dict):
                continue
            for seen in data.get("users", []):
                subject = str(seen.get("subject") or "").strip()
                if not subject:
                    continue
                name = " ".join(x for x in (seen.get("firstName"), seen.get("lastName")) if x) or seen.get("username") or ""
                previous = users.get(subject, {})
                users[subject] = {**previous, "userId": subject, "username": seen.get("username") or previous.get("username", ""),
                                  "name": previous.get("name") or name, "email": seen.get("email") or previous.get("email", ""),
                                  "source": previous.get("source") or "seen"}
        listing = sorted(users.values(), key=lambda u: (u.get("name") or u.get("username") or u["userId"]).lower())
        self._write_secret_json(self.banking_users_file, {"users": listing})
        return {"users": listing, "running": len(envs)}

    def save_banking_user(self, data: Dict[str, Any]) -> Tuple[bool, str]:
        """Adds or renames a user by hand ({userId, name, email}); {userId, remove: true} takes it out."""
        user_id = str(data.get("userId") or "").strip()
        if not re.match(r"^[A-Za-z0-9._@:|-]{1,120}$", user_id):
            return False, "ID de usuario inválido"
        stored = self._read_json(self.banking_users_file) or {}
        users = [u for u in stored.get("users", []) if isinstance(u, dict) and u.get("userId") != user_id]
        if not data.get("remove"):
            previous = next((u for u in stored.get("users", []) if isinstance(u, dict) and u.get("userId") == user_id), {})
            users.append({**previous, "userId": user_id, "name": str(data.get("name") or "").strip()[:120],
                          "email": str(data.get("email") or previous.get("email") or "").strip()[:200],
                          "source": previous.get("source") or "manual"})
        self._write_secret_json(self.banking_users_file, {"users": users})
        return True, "Usuario guardado" if not data.get("remove") else "Usuario quitado"

    def generate_statements(self, data: Dict[str, Any]) -> Tuple[bool, str, Any]:
        """Monthly statements of the sample bank as JSON, built by the online banking of a running environment so
        they match what each user sees in the portal."""
        users = [u for u in (data.get("users") or []) if isinstance(u, dict) and str(u.get("userId") or "").strip()]
        if not users:
            return False, "Elige al menos un usuario", None
        env = next((e for e in self._banking_envs() if "das-banking" in e["use_cases"]), None)
        if not env:
            return False, "Activa un ambiente que tenga el caso de uso Banca en línea", None
        ok, result = self._use_cases_call(env, "POST", "/das-banking/api/statements",
                                          {"users": users[:200], "months": data.get("months") or 3}, timeout=60)
        if not ok:
            return False, f"Banca en línea no generó los estados de cuenta: {result}", None
        return True, "", result

    def get_banking_settings(self) -> Dict[str, str]:
        """Online banking case: the metadata that marks the monthly statements among the DAS documents.
        It signs in with the Quadient Cloud app of the Digital Advantage Inbox settings."""
        banking = self._read_json(self.banking_file)
        if banking is None:
            # Stored with the Quadient Cloud settings before they had their own section
            das = self._read_json(self.das_file) or {}
            banking = {k: das[k] for k in ("statements_meta_name", "statements_meta_value") if k in das}
        return {
            "statements_meta_name": banking.get("statements_meta_name", DEFAULT_STATEMENTS_FILTER[0]),
            "statements_meta_value": banking.get("statements_meta_value", DEFAULT_STATEMENTS_FILTER[1]),
        }

    def save_banking_settings(self, data: Dict[str, Any], apply: bool = True) -> Tuple[bool, str]:
        """An empty metadata name lists every document as a statement."""
        meta_name = str(data.get("statements_meta_name") or "").strip()[:60]
        meta_value = str(data.get("statements_meta_value") or "").strip()[:120]
        if meta_name and not meta_value:
            return False, "Indica el valor del metadato de los estados de cuenta"
        self._write_secret_json(self.banking_file, {
            "statements_meta_name": meta_name, "statements_meta_value": meta_value if meta_name else "",
        })
        if apply:
            self._apply_use_case_settings("das-banking")
        return True, "Banca en línea configurada"

    def _ai_settings(self) -> Dict[str, str]:
        stored = self._read_json(self.ai_file) or {}
        return {**AI_DEFAULTS, **{k: str(v) for k, v in stored.items() if isinstance(v, str)}}

    def get_ai_settings(self) -> Dict[str, Any]:
        """AI document wizard: Gemini, the Inspire Designer MCP server, the ICM folder for the generated WFDs and the
        Scaler endpoint that produces the PDF. Secrets are reported only as present or not."""
        ai = self._ai_settings()
        out: Dict[str, Any] = {k: v for k, v in ai.items() if k not in AI_SECRETS}
        out.update({f"has_{k}": bool(ai.get(k)) for k in AI_SECRETS})
        out["cloud_connected"] = bool(ai.get("cloud_refresh_token") and ai.get("cloud_client_id"))
        if ai.get("mode") == "cloud":
            out["configured"] = bool(ai.get("claude_token") and out["cloud_connected"] and ai.get("cloud_bt_folder")
                                     and ai.get("cloud_folder"))
        else:
            out["configured"] = bool(ai.get("claude_token") and ai.get("mcp_url"))
        return out

    def ai_secret(self, key: str) -> str:
        """Stored secret for a connection test run without retyping it."""
        return self._ai_settings().get(key, "") if key in AI_SECRETS else ""

    def save_ai_settings(self, data: Dict[str, Any], apply: bool = True) -> Tuple[bool, str]:
        """An empty secret keeps the stored one; clear_<secret> removes it."""
        current = self._ai_settings()
        value = lambda key, limit: str(data.get(key) or "").strip()[:limit]

        model = value("gemini_model", 100)
        if model and not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*$", model):
            return False, "El modelo de Gemini es un nombre como gemini-2.5-flash, sin espacios"
        mcp_url = value("mcp_url", 300)
        if mcp_url and not re.match(r"^https?://[^\s/]+(/\S*)?$", mcp_url):
            return False, "La URL del servidor MCP debe empezar con http:// o https://"
        icm_folder = value("icm_folder", 300) or AI_DEFAULTS["icm_folder"]
        if not icm_folder.startswith("icm://"):
            return False, "La carpeta de ICM debe empezar con icm://"
        if not icm_folder.endswith("/"):
            icm_folder += "/"
        claude_model = value("claude_model", 100) or AI_DEFAULTS["claude_model"]
        if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._\[\]-]*$", claude_model):
            return False, "El modelo de Claude es un nombre como sonnet, opus o claude-sonnet-5-5, sin espacios"
        designer_shared_dir = value("designer_shared_dir", 300)
        mode = value("mode", 20) or AI_DEFAULTS["mode"]
        if mode not in AI_MODES:
            return False, "El modo del asistente es designer o cloud"
        cloud_url = value("cloud_url", 200).rstrip("/")
        if cloud_url and not CLOUD_URL_RE.match(cloud_url):
            return False, "La URL de Quadient Cloud debe tener el formato https://<empresa>.quadientcloud.com"
        folders = {}
        for key in ("cloud_bt_folder", "cloud_folder"):
            folder = value(key, 300).strip("/").strip()
            if folder and not CLOUD_FOLDER_RE.match(folder):
                return False, f"Carpeta de Content Author no válida: {folder}"
            folders[key] = folder

        ai = {
            "gemini_model": model, "mcp_url": mcp_url, "icm_folder": icm_folder,
            "claude_model": claude_model, "designer_shared_dir": designer_shared_dir,
            "mode": mode, "cloud_url": cloud_url, **folders,
        }
        # The connection belongs to a tenant: another URL drops it
        same_tenant = cloud_url == current.get("cloud_url", "")
        ai["cloud_client_id"] = current.get("cloud_client_id", "") if same_tenant else ""
        ai["cloud_account"] = current.get("cloud_account", "") if same_tenant else ""
        if "cloud_client_id" in data and isinstance(data.get("cloud_client_id"), str):
            # Restoring a backup: the connection comes with it
            ai["cloud_client_id"] = value("cloud_client_id", 2000)
            ai["cloud_account"] = value("cloud_account", 300)
        for key in AI_SECRETS:
            ai[key] = "" if data.get(f"clear_{key}") else (value(key, 4000) or current.get(key, ""))
        if not same_tenant and not data.get("cloud_refresh_token"):
            ai["cloud_refresh_token"] = ""
        if ai["mcp_token"].startswith("sk-ant-"):
            return False, "Ese token es de Claude: pégalo en el campo Token de Claude Code, no en el del servidor MCP"
        self._write_secret_json(self.ai_file, ai)
        if apply:
            self._apply_use_case_settings("ai-designer")
        return True, "Asistente de documentos con IA configurado"

    def save_ai_cloud_connection(self, cloud_url: str, client_id: str, refresh_token: str, account: str) -> None:
        """Keeps the Quadient Cloud sign-in of Settings › AI › Connect (empty values disconnect)."""
        ai = self._ai_settings()
        ai.update({"cloud_url": cloud_url or ai.get("cloud_url", ""), "cloud_client_id": client_id,
                   "cloud_refresh_token": refresh_token, "cloud_account": account})
        self._write_secret_json(self.ai_file, ai)
        self._apply_use_case_settings("ai-designer")

    def get_das_demos(self) -> List[Dict[str, Any]]:
        """Custom demos: documents of Quadient Cloud applications with anonymous access, one use case each."""
        demos = (self._read_json(self.das_demos_file) or {}).get("demos")
        return [d for d in demos if isinstance(d, dict) and d.get("id")] if isinstance(demos, list) else []

    def save_das_demo(self, data: Dict[str, Any]) -> Tuple[bool, str]:
        """Creates a demo, or updates the one whose id is given. Saving restarts the running environments that use it."""
        demos = self.get_das_demos()
        demo_id = str(data.get("id") or "").strip()
        if demo_id and not any(d["id"] == demo_id for d in demos):
            return False, "Demo no encontrada"

        ok, msg, fields = self._clean_demo_fields(data)
        if not ok:
            return False, msg
        name = fields["name"]

        if not demo_id:
            import unicodedata
            slug = re.sub(r"[^a-z0-9]+", "-", unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii").lower()).strip("-")[:40].strip("-")
            base = f"demo-{slug or 'documento'}"
            demo_id, n = base, 2
            while any(d["id"] == demo_id for d in demos):
                demo_id, n = f"{base}-{n}", n + 1

        demo = {"id": demo_id, **fields}
        demos = [demo if d["id"] == demo_id else d for d in demos] if any(d["id"] == demo_id for d in demos) else demos + [demo]
        self._write_secret_json(self.das_demos_file, {"demos": demos})
        self._apply_use_case_settings(demo_id)
        return True, f"Demo '{name}' guardada"

    @staticmethod
    def _clean_demo_fields(data: Dict[str, Any]) -> Tuple[bool, str, Dict[str, str]]:
        """Validates the fields of a custom demo (everything but its id)."""
        name = str(data.get("name") or "").strip()
        if not name:
            return False, "El nombre de la demo es obligatorio", {}
        cloud_url = str(data.get("cloud_url") or "").strip().rstrip("/")
        if not re.match(r"^https://[A-Za-z0-9.-]+(:\d+)?$", cloud_url):
            return False, "La URL de Quadient Cloud debe tener el formato https://<empresa>.quadientcloud.eu", {}
        app_id = str(data.get("app_id") or "").strip()
        if not app_id.isdigit():
            return False, "El Application ID debe ser numérico", {}
        client_id = str(data.get("client_id") or "").strip()
        if not client_id:
            return False, "Falta el Client ID de la aplicación", {}
        document_id = str(data.get("document_id") or "").strip()
        if not document_id:
            return False, "Falta el Document ID", {}
        return True, "", {
            "name": name, "description": str(data.get("description") or "").strip(),
            "cloud_url": cloud_url, "app_id": app_id, "client_id": client_id, "document_id": document_id,
        }

    def export_settings(self) -> Dict[str, Any]:
        """Settings (except Azure, which app.py adds) as one portable document. It carries secrets: the Firebase
        service account and the Quadient Cloud API key. Environments and their data are not included."""
        out: Dict[str, Any] = {}
        key = self._read_json(self.firebase_key_file)
        web = self._read_json(self.firebase_web_file)
        if key or web:
            out["firebase"] = {"service_account": key, "web": web}
        das = self._read_json(self.das_file)
        if das:
            # Only the application; files saved before the users moved to Quadient Cloud may still carry the old ones
            out["quadient_cloud"] = {k: das[k] for k in ("cloud_url", "app_id", "client_id") if k in das}
        out["banking"] = self.get_banking_settings()
        ai = self._read_json(self.ai_file)
        if ai:
            out["ai_designer"] = ai
        out["custom_demos"] = self.get_das_demos()
        return out

    def import_settings(self, data: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Restores the sections a settings document carries; the others stay as they are. Each section is checked
        with the same rules as its form and reported on its own ({section, ok, message}); the use cases of the
        environments are restarted once at the end."""
        results: List[Dict[str, Any]] = []
        touched: List[str] = []

        firebase = data.get("firebase")
        if isinstance(firebase, dict):
            web = firebase.get("web") if isinstance(firebase.get("web"), dict) else {}
            ok, msg = self.save_firebase_settings(
                json.dumps(firebase["service_account"]) if isinstance(firebase.get("service_account"), dict) else "",
                json.dumps(web["config"]) if isinstance(web.get("config"), dict) else "",
                str(web.get("vapid_key") or ""), apply=False)
            results.append({"section": "firebase", "ok": ok, "message": msg})
            if ok:
                touched.append("push-inbox")

        das = data.get("quadient_cloud")
        if isinstance(das, dict):
            ok, msg = self.save_das_settings(das, apply=False)
            results.append({"section": "quadient_cloud", "ok": ok, "message": msg})
            if ok:
                touched.extend(DAS_CASES)

        banking = data.get("banking")
        if isinstance(banking, dict):
            ok, msg = self.save_banking_settings(banking, apply=False)
            results.append({"section": "banking", "ok": ok, "message": msg})
            if ok:
                touched.append("das-banking")

        ai = data.get("ai_designer")
        if isinstance(ai, dict):
            # Secrets missing from the file are cleared, not kept: the backup is the whole section
            ok, msg = self.save_ai_settings({**ai, **{f"clear_{k}": not ai.get(k) for k in AI_SECRETS}}, apply=False)
            results.append({"section": "ai_designer", "ok": ok, "message": msg})
            if ok:
                touched.append("ai-designer")

        demos = data.get("custom_demos")
        if isinstance(demos, list):
            # Same id replaces, new ids are added, demos that only exist here are kept
            current = {d["id"]: d for d in self.get_das_demos()}
            imported, skipped = 0, 0
            for raw in demos:
                demo_id = str((raw or {}).get("id") or "") if isinstance(raw, dict) else ""
                ok, _msg, fields = self._clean_demo_fields(raw) if re.match(r"^demo-[a-z0-9-]{1,60}$", demo_id) else (False, "", {})
                if not ok:
                    skipped += 1
                    continue
                current[demo_id] = {"id": demo_id, **fields}
                imported += 1
                touched.append(demo_id)
            self._write_secret_json(self.das_demos_file, {"demos": list(current.values())})
            message = f"{imported} demos importadas" + (f", {skipped} con datos inválidos omitidas" if skipped else "")
            results.append({"section": "custom_demos", "ok": skipped == 0, "message": message})

        if touched:
            self._apply_use_case_settings(*dict.fromkeys(touched))
        return results

    def delete_das_demo(self, demo_id: str) -> Tuple[bool, str]:
        """Removes the demo and takes it out of every environment that used it."""
        demos = self.get_das_demos()
        demo = next((d for d in demos if d["id"] == demo_id), None)
        if not demo:
            return False, "Demo no encontrada"
        self._write_secret_json(self.das_demos_file, {"demos": [d for d in demos if d["id"] != demo_id]})

        envs = self.list_environments()
        affected = [e for e in envs if demo_id in (e.get("use_cases") or [])]
        for env in affected:
            env["use_cases"] = [c for c in env["use_cases"] if c != demo_id]
        if affected:
            self._save_environments(envs)
        for env in affected:
            self._rewrite_compose(env)
            if env["use_cases"]:
                self._apply_use_cases_live(env)
            else:
                # The compose file no longer has the use-cases service
                DockerService._run_cmd(f"docker rm -f {shlex.quote(env['project_name'] + '-use-cases')}")
        return True, f"Demo '{demo['name']}' eliminada"

    def _apply_use_case_settings(self, *case_ids: str) -> None:
        """Hands the new settings to every environment's use-cases container (each one carries the settings of all
        cases), live when it's running. case_ids names the cases the change is about."""
        for env in self.list_environments():
            if env.get("use_cases") and env.get("compose_file"):
                self._apply_use_cases_live(env)

    def get_use_case_catalog(self) -> List[Dict[str, Any]]:
        """Use cases bundled in use-cases/cases/<id>/case.json, in display order."""
        catalog = []
        cases_dir = os.path.join(self.use_cases_dir, "cases")
        if not os.path.isdir(cases_dir):
            return catalog
        for case_id in os.listdir(cases_dir):
            meta = self._read_json(os.path.join(cases_dir, case_id, "case.json"))
            # Virtual cases (das-demo) publish their entries below instead of themselves
            if not meta or meta.get("virtual"):
                continue
            catalog.append({
                "id": case_id,
                "name": meta.get("name", case_id),
                "description": meta.get("description", ""),
                "icon": meta.get("icon", ""),
                "requires": meta.get("requires", []),
                "order": meta.get("order", 100),
                # Translations of name/description by language, from case.json (Spanish is the base text)
                "i18n": meta.get("i18n", {}),
            })
        for demo in self.get_das_demos():
            catalog.append({
                "id": demo["id"],
                "name": demo.get("name", demo["id"]),
                "description": demo.get("description", ""),
                "icon": "📄",
                "requires": [],
                "order": 1000,
                "custom": True,
            })
        return sorted(catalog, key=lambda c: (c["order"], c["id"]))

    def _clean_use_cases(self, requested: Any) -> List[str]:
        """Keeps only known use case ids, in catalog order."""
        if not isinstance(requested, list):
            return []
        wanted = {str(x) for x in requested}
        return [c["id"] for c in self.get_use_case_catalog() if c["id"] in wanted]

    def _migrate_legacy_use_cases(self, env: Dict[str, Any], envs: List[Dict[str, Any]]) -> bool:
        """Folds the old standalone CSV Studio / push-inbox services into the use-cases container."""
        changed = False
        if "use_cases" not in env:
            cases = []
            if env.get("enable_kafka"):
                cases.append("kafka-csv")
            if env.get("enable_inbox"):
                cases.append("push-inbox")
            env["use_cases"] = cases
            changed = True
        if "enable_inbox" in env:
            env.pop("enable_inbox")
            changed = True
        ports = env.setdefault("ports", {})
        if "use_cases" not in ports:
            # The old inbox port keeps existing bookmarks and Scaler connectors working
            if ports.get("inbox"):
                ports["use_cases"] = ports["inbox"]
            else:
                # Called while listing environments, so get_used_ports() would recurse
                used = {p for e in envs for p in e.get("ports", {}).values() if isinstance(p, int)}
                used.add(8090)
                try:
                    used.update(DockerService.get_all_bound_ports())
                except Exception:
                    pass
                port = 3000 + ((ports.get("interactive", 30701) - 30701) % 50)
                while port in used:
                    port += 1
                ports["use_cases"] = port
            changed = True
        for legacy in ("inbox", "csv_studio"):
            if legacy in ports:
                ports.pop(legacy)
                changed = True
        return changed

    def _use_cases_env_lines(self, target_dir: str) -> List[str]:
        """Settings of every use case (Firebase, Quadient Cloud, custom demos) and the environment's branding, as
        KEY=value lines. The container loads all its cases, so turning one on needs no restart."""
        lines = self._firebase_env_lines() + self._das_env_lines() + self._ai_env_lines()
        demos = self.get_das_demos()
        if demos:
            lines.append("DAS_DEMOS=" + base64.b64encode(json.dumps(demos).encode("utf-8")).decode("ascii"))
        return lines + self._branding_env_lines(target_dir)

    def _write_use_cases_env(self, target_dir: str, use_cases: List[str]) -> None:
        """Writes use-cases.env (read when the container is created); secrets travel here, never in the compose file."""
        lines = ["# Generated by Studio Manager"] + self._use_cases_env_lines(target_dir)
        path = os.path.join(target_dir, "use-cases.env")
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        os.chmod(path, 0o600)
        # Superseded by use-cases.env
        legacy = os.path.join(target_dir, "inbox.env")
        if os.path.exists(legacy):
            os.remove(legacy)

    def _firebase_env_lines(self) -> List[str]:
        lines = []
        if os.path.exists(self.firebase_key_file):
            with open(self.firebase_key_file, "rb") as f:
                lines.append("FIREBASE_SERVICE_ACCOUNT_KEY=" + base64.b64encode(f.read()).decode("ascii"))
        web = self._read_json(self.firebase_web_file) or {}
        if web.get("config"):
            lines.append("FIREBASE_WEB_CONFIG=" + base64.b64encode(json.dumps(web["config"]).encode("utf-8")).decode("ascii"))
        if web.get("vapid_key"):
            lines.append("FIREBASE_VAPID_KEY=" + web["vapid_key"])
        return lines

    def _das_env_lines(self) -> List[str]:
        das = self._read_json(self.das_file) or {}
        if not das:
            return []
        banking = self.get_banking_settings()
        return [
            "DAS_CLOUD_URL=" + das.get("cloud_url", ""),
            "DAS_APP_ID=" + str(das.get("app_id", "")),
            "DAS_CLIENT_ID=" + das.get("client_id", ""),
            "DAS_STATEMENTS_META_NAME=" + banking["statements_meta_name"],
            "DAS_STATEMENTS_META_VALUE=" + banking["statements_meta_value"],
        ]

    def _ai_env_lines(self) -> List[str]:
        if not os.path.exists(self.ai_file):
            return []
        ai = self._ai_settings()
        keys = ("gemini_api_key", "gemini_model", "mcp_url", "mcp_token", "icm_folder",
                "claude_token", "claude_model", "designer_shared_dir", "mode", "cloud_url", "cloud_client_id",
                "cloud_refresh_token", "cloud_bt_folder", "cloud_folder")
        return [f"AI_{k.upper()}={ai.get(k, '')}" for k in keys]

    def _branding_file(self, target_dir: str) -> str:
        return os.path.join(target_dir, "branding.json")

    def _read_branding(self, target_dir: str) -> Dict[str, Any]:
        """{"colors": {primary, secondary, tertiary} | None, "logo": data URL | ""}"""
        data = self._read_json(self._branding_file(target_dir)) or {}
        colors = data.get("colors")
        return {
            "colors": colors if isinstance(colors, dict) and all(HEX_COLOR_RE.match(str(colors.get(k, ""))) for k in BRAND_COLOR_KEYS) else None,
            "logo": data.get("logo") if isinstance(data.get("logo"), str) else "",
        }

    def _save_branding(self, target_dir: str, requested: Any) -> Tuple[bool, str, bool]:
        """Validates and stores the branding sent by the UI; returns (ok, message, changed).

        colors: {primary, secondary, tertiary} as #rrggbb, or null for the use cases' own colors.
        logo: data URL to replace it, "" to remove it, absent to keep the stored one."""
        if not isinstance(requested, dict):
            return True, "", False
        current = self._read_branding(target_dir)
        branding = dict(current)
        if "colors" in requested:
            colors = requested["colors"]
            if colors is None:
                branding["colors"] = None
            elif isinstance(colors, dict) and all(HEX_COLOR_RE.match(str(colors.get(k, ""))) for k in BRAND_COLOR_KEYS):
                branding["colors"] = {k: str(colors[k]).lower() for k in BRAND_COLOR_KEYS}
            else:
                return False, "Los colores deben tener el formato #RRGGBB (primario, secundario y terciario)", False
        if "logo" in requested and requested["logo"] is not None:
            logo = str(requested["logo"]).strip()
            if logo:
                match = LOGO_DATA_URL_RE.match(logo)
                if not match:
                    return False, "El logo debe ser una imagen PNG, JPG, SVG, WebP o GIF", False
                if len(logo) > MAX_LOGO_DATA_URL:
                    return False, "El logo es demasiado grande; usa una imagen de menos de 85 KB", False
                try:
                    base64.b64decode(match.group(2), validate=True)
                except ValueError:
                    return False, "El logo no es una imagen válida", False
            branding["logo"] = logo
        if branding == current:
            return True, "", False
        os.makedirs(target_dir, exist_ok=True)
        with open(self._branding_file(target_dir), "w", encoding="utf-8") as f:
            json.dump(branding, f)
        return True, "", True

    def get_branding_summary(self, env: Dict[str, Any]) -> Dict[str, Any]:
        """Branding for the UI: the logo itself is served by get_logo(); logo_rev busts the browser cache."""
        target_dir = os.path.join(self.envs_dir, env["id"])
        branding = self._read_branding(target_dir)
        rev = 0
        if branding["logo"]:
            try:
                rev = int(os.path.getmtime(self._branding_file(target_dir)))
            except OSError:
                pass
        return {"colors": branding["colors"], "has_logo": bool(branding["logo"]), "logo_rev": rev}

    def get_logo(self, env_id: str) -> Optional[Tuple[str, bytes]]:
        """(mime type, bytes) of the environment's logo, or None."""
        if not ENV_ID_RE.match(env_id or ""):
            return None
        match = LOGO_DATA_URL_RE.match(self._read_branding(os.path.join(self.envs_dir, env_id))["logo"])
        if not match:
            return None
        return f"image/{match.group(1)}", base64.b64decode(match.group(2))

    def _branding_env_lines(self, target_dir: str) -> List[str]:
        branding = self._read_branding(target_dir)
        lines = []
        if branding["colors"]:
            # Without the "#": env files could read it as the start of a comment
            lines.extend(f"BRAND_{k.upper()}={branding['colors'][k].lstrip('#')}" for k in BRAND_COLOR_KEYS)
        if branding["logo"]:
            lines.append("BRAND_LOGO=" + branding["logo"])
        return lines

    # Approximate memory each service takes once started (MB), and the download size of its image (GB)
    SERVICE_MEMORY_MB = {"icm": 500, "postgres": 200, "scaler": 1000, "ips": 80, "interactive": 1000,
                         "interactive-ips": 80, "kafka": 450, "ftp": 20, "use-cases": 60}
    IMAGE_SIZE_GB = {"icm": 1.1, "scaler": 2.1, "ips": 2.0, "interactive": 4.6}

    def check_resources(self, env_id: str) -> Tuple[bool, str, Dict[str, Any]]:
        """Memory and disk an environment needs to start, against what this computer (or Docker Desktop's VM) has
        free: available memory plus what the other demos release when they stop (only one runs at a time), and
        free disk for the images it still has to download."""
        env = next((e for e in self.list_environments() if e["id"] == env_id), None)
        if not env:
            return False, "Ambiente no encontrado", {}
        services = ["icm", "postgres"]
        if env.get("enable_scaler", True):
            services += ["scaler", "ips"]
        if env.get("enable_interactive", True):
            services += ["interactive", "interactive-ips"]
        if env.get("enable_kafka"):
            services.append("kafka")
        if env.get("enable_ftp"):
            services.append("ftp")
        if env.get("use_cases"):
            services.append("use-cases")
        needed_mb = sum(self.SERVICE_MEMORY_MB[s] for s in services)

        available_mb = None
        try:
            with open("/proc/meminfo", encoding="utf-8") as f:
                info = {line.split(":")[0]: int(line.split()[1]) for line in f if line.split()[1:2]}
            available_mb = info.get("MemAvailable", 0) // 1024
            total_mb = info.get("MemTotal", 0) // 1024
        except (OSError, ValueError, IndexError):
            total_mb = None
        # Memory of running demo containers (this one included): stopping the others gives it back
        released_mb = 0
        code, out, _ = DockerService._run_cmd("docker stats --no-stream --format '{{.Name}}\t{{.MemUsage}}'", timeout=30)
        if code == 0:
            projects = {e["project_name"] for e in self.list_environments() if e.get("project_name")}
            units = {"B": 1 / 1048576, "KiB": 1 / 1024, "MiB": 1, "GiB": 1024, "kB": 1 / 1000, "MB": 1, "GB": 1000}
            for line in out.splitlines():
                name, _, usage = line.partition("\t")
                m = re.match(r"([\d.]+)\s*([A-Za-z]+)", usage.strip())
                if m and any(name.startswith(p + "-") for p in projects):
                    released_mb += float(m.group(1)) * units.get(m.group(2), 0)
        free_disk_gb = round(shutil.disk_usage("/").free / 1024 ** 3, 1)
        version = env.get("version") or ""
        to_download = []
        for image in sorted({"icm", "scaler", "ips", "interactive"} & set(services)):
            code, _, _ = DockerService._run_cmd(
                f"docker image inspect {shlex.quote(f'quadientdistribution.azurecr.io/flex/{image}:{version}')}", timeout=20)
            if code != 0:
                to_download.append(image)
        download_gb = round(sum(self.IMAGE_SIZE_GB[i] for i in to_download), 1)
        usable_mb = (available_mb + int(released_mb)) if available_mb is not None else None
        warnings = []
        if usable_mb is not None and usable_mb < needed_mb:
            warnings.append("memory")
        if download_gb and free_disk_gb < download_gb + 2:
            warnings.append("disk")
        return True, "", {
            "needed_mb": needed_mb, "available_mb": available_mb, "released_mb": int(released_mb), "usable_mb": usable_mb,
            "total_mb": total_mb, "free_disk_gb": free_disk_gb, "download_gb": download_gb, "warnings": warnings}

    def _push_use_cases_runtime(self, env: Dict[str, Any]) -> bool:
        """Hands the running use-cases container its current configuration without restarting it: writes
        runtime/config.json inside it and waits until /api/health reports that version. False when the container
        isn't running or its server is older than this feature (then it has to be recreated)."""
        container = env["project_name"] + "-use-cases"
        code, out, _ = DockerService._run_cmd(f"docker inspect --format='{{{{.State.Running}}}}' {shlex.quote(container)}")
        if code != 0 or out.strip() != "true":
            return False
        values = {}
        for line in self._use_cases_env_lines(os.path.dirname(env["compose_file"])):
            key, _, value = line.partition("=")
            values[key] = value
        rev = str(time.time_ns())
        payload = json.dumps({"rev": rev, "enabled": env.get("use_cases") or [], "env": values})
        code, _, err = DockerService._run_cmd(
            f"docker exec -i {shlex.quote(container)} sh -c "
            + shlex.quote("mkdir -p /app/runtime && cat > /app/runtime/config.tmp && mv /app/runtime/config.tmp /app/runtime/config.json"),
            input_data=payload, timeout=20)
        if code != 0:
            print(f"[use-cases] No se pudo copiar la configuración a {container}: {err}")
            return False
        probe = ("fetch('http://127.0.0.1:3000/api/health').then(r => r.json())"
                 ".then(h => process.stdout.write(String(h.rev)), () => process.stdout.write(''))")
        deadline = time.time() + 6
        while time.time() < deadline:
            time.sleep(0.5)
            code, out, _ = DockerService._run_cmd(f"docker exec {shlex.quote(container)} node -e {shlex.quote(probe)}", timeout=10)
            if code == 0 and out.strip() == rev:
                return True
        return False

    def _apply_use_cases_live(self, env: Dict[str, Any], on_restart=None) -> str:
        """Brings a running use-cases container up to date: "live" when it took the change without restarting,
        "recreated" when it had to be recreated (older container), "" when it isn't running."""
        self._write_use_cases_env(os.path.dirname(env["compose_file"]), env.get("use_cases") or [])
        if self._push_use_cases_runtime(env):
            return "live"
        code, out, _ = DockerService._run_cmd(f"docker inspect --format='{{{{.State.Running}}}}' {shlex.quote(env['project_name'] + '-use-cases')}")
        if code != 0 or out.strip() != "true":
            return ""
        if on_restart:
            on_restart()
        self._recreate_use_cases(env)
        return "recreated"

    def _recreate_use_cases(self, env: Dict[str, Any]) -> None:
        """The container reads use-cases.env only when it is created, so a restart would keep the old values.
        A call that arrives while another one runs waits for it and then recreates again with the latest file."""
        project_name = env["project_name"]
        with self._use_cases_locks_guard:
            lock = self._use_cases_locks.setdefault(project_name, threading.Lock())
        with lock:
            self._recreate_use_cases_locked(env, project_name)

    def _recreate_use_cases_locked(self, env: Dict[str, Any], project_name: str) -> None:
        code, out, _ = DockerService._run_cmd(f"docker inspect --format='{{{{.State.Running}}}}' {shlex.quote(project_name + '-use-cases')}")
        if code != 0 or out.strip() != "true":
            return
        target_dir = os.path.dirname(env["compose_file"])
        env_file = env.get("env_file", "")
        env_flag = f"--env-file {shlex.quote(env_file)} " if env_file and os.path.exists(env_file) else ""
        code, out, err = DockerService._run_cmd(
            f"docker compose -f {shlex.quote(env['compose_file'])} -p {shlex.quote(project_name)} "
            f"{env_flag}up -d --no-deps --force-recreate use-cases",
            timeout=120, cwd=target_dir)
        if code != 0:
            print(f"[use-cases] No se pudo recrear {project_name}-use-cases: {err or out}")

    def get_progress(self, env_id: str) -> Optional[Dict[str, Any]]:
        with self._progress_lock:
            p = self._progress.get(env_id)
            return {**p, "log": list(p["log"])} if p and p.get("log") else (dict(p) if p else None)

    def _set_progress(self, env_id: str, step: int, total: int, label: str, restarting: bool = False,
                      downloading: bool = False):
        """restarting marks a step that restarts a container, which the Studio highlights so people know to wait;
        downloading marks an image download, for which the Studio warns that it depends on the connection."""
        with self._progress_lock:
            log = (self._progress.get(env_id) or {}).get("log")
            self._progress[env_id] = {"step": step, "total": total, "label": label, **({"log": log} if log else {}),
                                      **({"restarting": True} if restarting else {}),
                                      **({"downloading": True} if downloading else {})}

    def _progress_logger(self, env_id: str):
        """on_line for DockerService.run_streaming: keeps the last output lines in the progress."""
        def on_line(line: str) -> None:
            with self._progress_lock:
                progress = self._progress.get(env_id)
                if progress is not None:
                    progress["log"] = (progress.get("log") or [])[-11:] + [line[:200]]
        return on_line

    def _compose_base(self, target: Dict[str, Any]) -> str:
        return (f"docker compose -f {shlex.quote(target['compose_file'])} -p {shlex.quote(target['project_name'])} "
                f"--env-file {shlex.quote(target['env_file'])}")

    def _missing_images(self, target: Dict[str, Any]) -> List[str]:
        """Registry images of the environment that this computer does not have yet (built ones are left out)."""
        cwd = os.path.dirname(os.path.abspath(target["compose_file"]))
        code, out, _ = DockerService._run_cmd(f"{self._compose_base(target)} config --format json", timeout=60, cwd=cwd)
        if code != 0:
            return []
        try:
            services = (json.loads(out).get("services") or {}).values()
        except (ValueError, AttributeError):
            return []
        images = sorted({s["image"] for s in services if isinstance(s, dict) and s.get("image") and not s.get("build")})
        return [img for img in images
                if DockerService._run_cmd(f"docker image inspect {shlex.quote(img)}", timeout=30)[0] != 0]

    def _pull_images(self, env_id: str, target: Dict[str, Any]) -> Tuple[bool, str]:
        """Downloads the environment's images, with their output in the progress; no short limit, they weigh GBs."""
        cmd = f"docker compose --progress plain {self._compose_base(target)[len('docker compose '):]} pull --ignore-buildable"
        code, out = DockerService.run_streaming(cmd, self._progress_logger(env_id), timeout=3600,
                                                cwd=os.path.dirname(os.path.abspath(target["compose_file"])))
        return code == 0, out

    def _ensure_default_env(self):
        """Deprecated: environments are now created explicitly by the user."""
        pass

    def list_environments(self) -> List[Dict[str, Any]]:
        if os.path.exists(self.envs_file):
            # A corrupt file must raise: returning [] here would make the next
            # _save_environments() wipe every environment.
            with open(self.envs_file, "r", encoding="utf-8") as f:
                envs = json.load(f)
            try:

                # Filter out 'default' environment completely
                envs = [e for e in envs if e.get("id") != "default"]

                # Path healing for environments if base path changed
                changed = False
                for env in envs:
                    env_id = env.get("id")
                    if not env_id:
                        continue
                    if self._migrate_legacy_use_cases(env, envs):
                        changed = True
                        if os.path.exists(env.get("compose_file", "")):
                            self._rewrite_compose(env)
                    curr_compose = env.get("compose_file", "")
                    if not os.path.exists(curr_compose):
                        healed_compose = os.path.join(self.envs_dir, env_id, "docker-compose.yml")
                        if os.path.exists(healed_compose):
                            env["compose_file"] = healed_compose
                            changed = True

                    curr_env_file = env.get("env_file", "")
                    if not os.path.exists(curr_env_file):
                        healed_env = os.path.join(self.envs_dir, env_id, ".env")
                        if os.path.exists(healed_env):
                            env["env_file"] = healed_env
                            changed = True

                    # Dynamically check real running status from docker
                    containers = DockerService.get_containers_for_project(env["project_name"])

                    # Check if scaler and interactive are started (running)
                    scaler_started = any(c.get("service") == "scaler" and c.get("state") == "running" for c in containers)
                    interactive_started = any(c.get("service") == "interactive" and c.get("state") == "running" for c in containers)

                    # Once scaler and interactive are started or prepare completed successfully, hide prepare one-shot containers
                    filtered_containers = []
                    for c in containers:
                        svc = c.get("service", "")
                        name = c.get("name", "")
                        is_scaler_prep = (svc == "scaler-prepare" or "-scaler-prepare" in name)
                        is_inter_prep = (svc == "interactive-prepare" or "-interactive-prepare" in name)

                        if is_scaler_prep:
                            is_success = c.get("state") == "exited" and "Exited (0)" in c.get("status", "")
                            if scaler_started or is_success:
                                continue
                        elif is_inter_prep:
                            is_success = c.get("state") == "exited" and "Exited (0)" in c.get("status", "")
                            if interactive_started or is_success:
                                continue

                        filtered_containers.append(c)

                    env["containers"] = filtered_containers
                    running_count = sum(1 for c in filtered_containers if c.get("state") == "running")
                    total_count = len(filtered_containers)
                    if running_count > 0:
                        # "running" only when every service is up; one exited container
                        # (e.g. Interactive) must not look healthy during a demo
                        env["status"] = "running" if running_count == total_count else "partial"
                    else:
                        env["status"] = "stopped"
                    env["activation"] = self.get_progress(env_id)
                    env["branding"] = self.get_branding_summary(env)
                    env["active_containers"] = running_count
                    env["total_containers"] = total_count

                    # Ensure storage_path and volume_locations exist for UI
                    if "storage_path" not in env or not env.get("volume_locations"):
                        vols = env.get("volumes", {})
                        locations = {}
                        has_custom = False
                        custom_base = None
                        for k, vname in vols.items():
                            v_det = DockerService.get_volume_details(vname)
                            h_path = v_det.get("host_path", "")
                            locations[k] = h_path
                            if v_det.get("is_custom"):
                                has_custom = True
                                custom_base = os.path.dirname(h_path)
                        env["storage_path"] = custom_base if has_custom else "docker_default"
                        env["volume_locations"] = locations

                if changed:
                    self._save_environments(envs)
            except Exception:
                # Runtime enrichment is best-effort; keep the persisted data
                pass
            return envs
        return []

    def _save_environments(self, envs: List[Dict[str, Any]]):
        # Strip runtime fields before saving
        clean_envs = []
        for e in envs:
            item = dict(e)
            item.pop("containers", None)
            item.pop("status", None)
            item.pop("active_containers", None)
            item.pop("total_containers", None)
            item.pop("activation", None)
            item.pop("branding", None)
            clean_envs.append(item)
        tmp_file = self.envs_file + ".tmp"
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(clean_envs, f, indent=2, ensure_ascii=False)
        os.replace(tmp_file, self.envs_file)

    def get_environment(self, env_id: str) -> Optional[Dict[str, Any]]:
        envs = self.list_environments()
        for e in envs:
            if e["id"] == env_id:
                return e
        return None

    def get_used_ports(self) -> set:
        """Returns set of all ports used across all environments and running containers."""
        used = set()
        envs = self.list_environments()
        for e in envs:
            for p in e.get("ports", {}).values():
                if isinstance(p, int):
                    used.add(p)
        # Studio manager port
        used.add(8090)
        # Ports from running docker containers
        try:
            bound = DockerService.get_all_bound_ports()
            used.update(bound)
        except Exception:
            pass
        return used

    def allocate_next_ports(self) -> Dict[str, int]:
        """Calculates next non-conflicting port set for a new environment."""
        used_ports = self.get_used_ports()

        # Step by 10 to ensure wide non-overlapping margins
        offset = 10
        while True:
            candidate_ports = {
                "interactive": 30701 + offset,
                "scaler": 30600 + offset,
                "scaler_ips": 30354 + offset,
                "icm": 30353 + offset,
                "postgres": 5432 + offset,
                "kafka": 9092 + (offset % 50),
                "use_cases": 3000 + (offset % 50),
                "ftp": 21 if 21 not in used_ports and offset == 10 else 2121 + (offset % 50),
                "ftp_pasv_min": 21100 + (offset * 10),
                "ftp_pasv_max": 21105 + (offset * 10)
            }
            if not any(candidate_ports[k] in used_ports for k in ["interactive", "scaler", "scaler_ips", "icm", "postgres", "kafka", "use_cases", "ftp"]):
                return candidate_ports
            offset += 10

    def create_environment(self, data: Dict[str, Any]) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        name = data.get("name", "").strip()
        if not name:
            return False, "El nombre del ambiente es obligatorio", None

        import unicodedata
        env_id = data.get("id", "").strip().lower()
        if not env_id:
            normalized = unicodedata.normalize('NFKD', name).encode('ascii', 'ignore').decode('utf-8')
            env_id = re.sub(r"[^a-z0-9_-]", "-", normalized.lower()).strip("-")
            env_id = re.sub(r"-+", "-", env_id)
        if not ENV_ID_RE.match(env_id):
            return False, "Identificador de ambiente inválido (solo minúsculas, números, '-' y '_')", None

        envs = self.list_environments()
        if any(e["id"] == env_id for e in envs):
            env_id = f"{env_id}-{int(datetime.now().timestamp()) % 1000}"

        vertical = data.get("vertical", "Seguros")
        vertical_id = data.get("vertical_id", "insurance")
        description = data.get("description", "")
        version = (data.get("version") or "17.5-latest").strip()
        if not VERSION_RE.match(version):
            return False, f"Versión inválida: {version!r}", None

        enable_interactive = bool(data.get("enable_interactive", True))
        enable_scaler = bool(data.get("enable_scaler", True))
        scaler_sharedfolder = data.get("scaler_sharedfolder", "").strip() if enable_scaler else ""
        scaler_jobs_dir = data.get("scaler_jobs_dir", "").strip() if enable_scaler else ""
        try:
            interactive_allowed_dir = _clean_allowed_dir(data.get("interactive_allowed_dir", DEFAULT_INTERACTIVE_ALLOWED_DIR))
        except ValueError as e:
            return False, str(e), None
        enable_kafka = bool(data.get("enable_kafka", False))
        use_cases = self._clean_use_cases(data.get("use_cases", []))
        enable_ftp = bool(data.get("enable_ftp", False))
        # Folder on this computer holding the demo mode users.json and pictures (empty = a Docker volume)
        demo_mode_dir = (data.get("demo_mode_dir") or "").strip() if (enable_interactive and data.get("demo_mode")) else ""

        # Handle custom requested port
        req_inter_port = data.get("interactive_port")
        if not req_inter_port and "ports" in data and isinstance(data["ports"], dict):
            req_inter_port = data["ports"].get("interactive")

        if req_inter_port:
            try:
                p_inter = int(req_inter_port)
                offset = p_inter - 30701
                if offset < 0:
                    return False, f"El puerto de Interactive debe ser mayor o igual a 30701 (recibido: {p_inter})", None
                ports = {
                    "interactive": p_inter,
                    "scaler": 30600 + offset,
                    "scaler_ips": 30354 + offset,
                    "icm": 30353 + offset,
                    "postgres": 5432 + offset,
                    "kafka": 9092 + (offset % 50),
                    "use_cases": 3000 + (offset % 50),
                    "ftp": 21 if 21 not in self.get_used_ports() else 2121 + (offset % 50),
                    "ftp_pasv_min": 21100 + (offset * 10),
                    "ftp_pasv_max": 21105 + (offset * 10)
                }
                # Check for conflicts
                used_ports = self.get_used_ports()
                conflicts = [p for p in ports.values() if p in used_ports]
                if conflicts:
                    return False, f"Conflicto de puertos: los puertos {conflicts} ya están asignados o en uso en el host. Por favor selecciona otro puerto o déjalo en blanco para auto-asignación.", None
            except ValueError:
                return False, "Puerto de Interactive inválido", None
        else:
            ports = self.allocate_next_ports()

        project_name = f"flex-{env_id}"

        # Storage path handling
        raw_storage = data.get("storage_path", "").strip()
        custom_storage_dir = None
        try:
            if raw_storage:
                norm = _normalize_host_path(raw_storage)
                if not norm.lower().endswith(f"/{env_id.lower()}"):
                    norm = f"{norm}/{env_id}"
                custom_storage_dir = norm
            if enable_scaler and scaler_sharedfolder:
                scaler_sharedfolder = _normalize_host_path(scaler_sharedfolder)
            if enable_scaler and scaler_jobs_dir:
                scaler_jobs_dir = _normalize_host_path(scaler_jobs_dir)
            if demo_mode_dir:
                demo_mode_dir = _normalize_host_path(demo_mode_dir)
        except ValueError as e:
            return False, str(e), None

        if demo_mode_dir:
            code, out, err = _prepare_host_dir(demo_mode_dir, "/demo", "/demo")
            if code != 0:
                return False, f"Error al preparar la carpeta del modo demo en el host '{demo_mode_dir}': {err or out}", None

        if custom_storage_dir:
            # Create host directories and assign open permissions
            code, out, err = _prepare_host_dir(
                custom_storage_dir, "/base",
                "/base/pgdata /base/icmdata /base/filestore /base/demomode /base/sharedfolder /base/jobsdir"
            )
            if code != 0:
                return False, f"Error al inicializar la carpeta en el host '{custom_storage_dir}': {err or out}", None

        # Scaler sharedfolder host setup if custom path specified
        if enable_scaler and scaler_sharedfolder:
            code, out, err = _prepare_host_dir(scaler_sharedfolder, "/share", "/share")
            if code != 0:
                return False, f"Error al inicializar la carpeta compartida de Scaler en el host '{scaler_sharedfolder}': {err or out}", None

        # Scaler jobs directory host setup if custom path specified
        if enable_scaler and scaler_jobs_dir:
            code, out, err = _prepare_host_dir(scaler_jobs_dir, "/jobs", "/jobs")
            if code != 0:
                return False, f"Error al inicializar la carpeta Jobs de Scaler en el host '{scaler_jobs_dir}': {err or out}", None

        # Setup environment directory
        target_dir = os.path.join(self.envs_dir, env_id)
        os.makedirs(target_dir, exist_ok=True)
        compose_file = os.path.join(target_dir, "docker-compose.yml")
        env_file = os.path.join(target_dir, ".env")

        ok, msg, _ = self._save_branding(target_dir, data.get("branding"))
        if not ok:
            return False, msg, None

        # Copy credentials from root
        root_creds = ACRService.get_credentials(self.root_env)
        root_creds["INSPIRE_VERSION"] = version
        ACRService.save_credentials(env_file, root_creds)

        # Demo Mode handling
        demo_mode = bool(data.get("demo_mode", False))
        demo_mode_src = os.path.join(self.base_dir, "Inspire", "demo-mode")
        if not os.path.exists(demo_mode_src):
            demo_mode_src = os.path.join(self.base_dir, "demo-mode")

        env_demo_mode_dir = os.path.join(target_dir, "demo-mode")
        if demo_mode and os.path.exists(demo_mode_src):
            if os.path.exists(env_demo_mode_dir):
                shutil.rmtree(env_demo_mode_dir)
            shutil.copytree(demo_mode_src, env_demo_mode_dir)

        # Generate custom docker-compose.yml
        compose_content = self._render_compose_template(
            env_id, project_name, ports, version, demo_mode=demo_mode, target_dir=target_dir,
            custom_storage_dir=custom_storage_dir, enable_interactive=enable_interactive,
            enable_scaler=enable_scaler, scaler_sharedfolder=scaler_sharedfolder,
            scaler_jobs_dir=scaler_jobs_dir, demo_mode_dir=demo_mode_dir,
            enable_kafka=enable_kafka, use_cases=use_cases, enable_ftp=enable_ftp,
            interactive_allowed_dir=interactive_allowed_dir
        )
        with open(compose_file, "w", encoding="utf-8") as f:
            f.write(compose_content)

        new_env = {
            "id": env_id,
            "name": name,
            "vertical": vertical,
            "vertical_id": vertical_id,
            "description": description,
            "version": version,
            "demo_mode": demo_mode,
            "demo_mode_dir": demo_mode_dir,
            "enable_interactive": enable_interactive,
            "enable_scaler": enable_scaler,
            "scaler_sharedfolder": scaler_sharedfolder,
            "scaler_jobs_dir": scaler_jobs_dir,
            "interactive_allowed_dir": interactive_allowed_dir,
            "enable_kafka": enable_kafka,
            "use_cases": use_cases,
            "enable_ftp": enable_ftp,
            "project_name": project_name,
            "compose_file": compose_file,
            "env_file": env_file,
            "ports": ports,
            "storage_path": custom_storage_dir or "docker_default",
            "volume_locations": {
                "pgdata": f"{custom_storage_dir}/pgdata" if custom_storage_dir else f"/var/lib/docker/volumes/{project_name}_pgdata_{env_id}/_data",
                "icmdata": f"{custom_storage_dir}/icmdata" if custom_storage_dir else f"/var/lib/docker/volumes/{project_name}_icmdata_{env_id}/_data",
                **({"filestore": f"{custom_storage_dir}/filestore" if custom_storage_dir else f"/var/lib/docker/volumes/{project_name}_filestore_{env_id}/_data"} if enable_interactive else {}),
                **({"demomode": demo_mode_dir or (f"{custom_storage_dir}/demomode" if custom_storage_dir else f"/var/lib/docker/volumes/{project_name}_demomode_{env_id}/_data")} if (enable_interactive and demo_mode) else {}),
                **({"sharedfolder": scaler_sharedfolder if scaler_sharedfolder else (f"{custom_storage_dir}/sharedfolder" if custom_storage_dir else f"/var/lib/docker/volumes/{project_name}_sharedfolder_{env_id}/_data")} if enable_scaler else {}),
                **({"jobsdir": scaler_jobs_dir if scaler_jobs_dir else (f"{custom_storage_dir}/jobsdir" if custom_storage_dir else f"/var/lib/docker/volumes/{project_name}_jobsdir_{env_id}/_data")} if enable_scaler else {}),
                **({"ftpdata": f"/var/lib/docker/volumes/{project_name}_ftpdata_{env_id}/_data"} if enable_ftp else {})
            },
            "volumes": {
                "pgdata": f"{project_name}_pgdata_{env_id}",
                "icmdata": f"{project_name}_icmdata_{env_id}",
                **({"filestore": f"{project_name}_filestore_{env_id}"} if enable_interactive else {}),
                **({"demomode": f"{project_name}_demomode_{env_id}"} if (enable_interactive and demo_mode) else {}),
                **({"sharedfolder": f"{project_name}_sharedfolder_{env_id}"} if enable_scaler else {}),
                **({"jobsdir": f"{project_name}_jobsdir_{env_id}"} if enable_scaler else {}),
                **({"ftpdata": f"{project_name}_ftpdata_{env_id}"} if enable_ftp else {})
            },
            "is_default": False,
            "initialized": False,
            "created_at": datetime.now().isoformat(),
            "last_active": datetime.now().isoformat()
        }

        envs.append(new_env)
        self._save_environments(envs)
        return True, "Ambiente creado exitosamente", new_env

    # Options a clone takes from its source. Folders on this computer (storage path, Scaler and demo mode folders)
    # are not shared: the clone keeps its data in its own Docker volumes, with a copy of the source's content.
    CLONE_FIELDS = ("vertical", "vertical_id", "description", "version", "enable_interactive", "enable_scaler",
                    "interactive_allowed_dir", "enable_kafka", "use_cases", "enable_ftp", "demo_mode")

    @staticmethod
    def _volume_exists(name: str) -> bool:
        code, _, _ = DockerService._run_cmd(f"docker volume inspect {shlex.quote(name)}", timeout=15)
        return code == 0

    def clone_environment(self, env_id: str, data: Dict[str, Any]) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Creates a new environment with the options and data of `env_id`: its settings, branding, demo script and
        services layout, and a copy of each of its Docker volumes (Postgres, ICM, Interactive files, Scaler folders...).
        A running source is stopped while its volumes are copied, so the databases are consistent, and started again."""
        src = self.get_environment(env_id)
        if not src:
            return False, "Ambiente no encontrado", None
        name = str(data.get("name") or "").strip()
        if not name:
            return False, "El nombre del ambiente es obligatorio", None
        if self.get_progress(env_id):
            return False, "El ambiente está ocupado: espera a que termine la operación en curso", None

        payload = {k: src[k] for k in self.CLONE_FIELDS if k in src}
        payload["name"] = name
        ok, msg, new_env = self.create_environment(payload)
        if not ok:
            return False, msg, None
        new_id, new_project = new_env["id"], new_env["project_name"]

        # Volumes to copy: the ones the clone declares, plus the use cases data when it has use cases
        pairs = [(key, src.get("volumes", {}).get(key), vol) for key, vol in new_env["volumes"].items()]
        if new_env.get("use_cases"):
            pairs.append(("usecasesdata", f"{src['project_name']}_usecasesdata_{env_id}", f"{new_project}_usecasesdata_{new_id}"))
        pairs = [(k, s, t) for k, s, t in pairs if s and self._volume_exists(s)]

        was_running = src.get("status") in ("running", "partial")
        total = 2 + len(pairs) + (1 if was_running else 0)
        step = 0

        def progress(label: str) -> None:
            nonlocal step
            step += 1
            self._set_progress(env_id, step, total, label)

        failure = ""
        try:
            progress("Copiando la configuración")
            src_dir, new_dir = os.path.dirname(src["compose_file"]), os.path.dirname(new_env["compose_file"])
            if os.path.exists(self._branding_file(src_dir)):
                shutil.copy2(self._branding_file(src_dir), self._branding_file(new_dir))
            if os.path.isdir(os.path.join(src_dir, "demo-mode")):
                shutil.rmtree(os.path.join(new_dir, "demo-mode"), ignore_errors=True)
                shutil.copytree(os.path.join(src_dir, "demo-mode"), os.path.join(new_dir, "demo-mode"))

            if was_running:
                progress("Deteniendo el ambiente original para copiar sus datos")
                ok, out = DockerService.compose_stop(src["compose_file"], src["project_name"])
                if not ok:
                    raise RuntimeError(f"No se pudo detener el ambiente original: {out}")

            for key, source, target in pairs:
                progress(f"Copiando datos: {key}")
                # Labelled as the clone's compose volume, so compose adopts it instead of warning it exists
                DockerService._run_cmd(
                    f"docker volume create --label com.docker.compose.project={shlex.quote(new_project)} "
                    f"--label com.docker.compose.volume={shlex.quote(f'{key}_{new_id}')} {shlex.quote(target)}", timeout=30)
                code, out, err = DockerService._run_cmd(
                    f"docker run --rm --security-opt label=disable -v {shlex.quote(source + ':/from:ro')} -v {shlex.quote(target + ':/to')} "
                    f"alpine sh -c 'cp -a /from/. /to/'", timeout=3600)
                if code != 0:
                    raise RuntimeError(f"No se pudo copiar el volumen {key}: {err or out}")
        except Exception as e:
            failure = str(e)
        finally:
            if was_running:
                self._set_progress(env_id, total, total, "Iniciando de nuevo el ambiente original")
                DockerService.compose_up(src["compose_file"], src["env_file"], src["project_name"])
            with self._progress_lock:
                self._progress.pop(env_id, None)

        if failure:
            self.delete_environment(new_id, remove_volumes=True)
            return False, failure, None

        envs = self.list_environments()
        target_env = next((e for e in envs if e["id"] == new_id), None)
        if target_env:
            # The copied databases are already prepared: activating the clone must not initialize it again
            target_env["initialized"] = True
            for key in ("script", "layout"):
                if key in src:
                    target_env[key] = src[key]
            self._save_environments(envs)
        return True, "Ambiente clonado", target_env

    # ------------------------------------------------------------------ export / import to another computer
    EXPORT_FORMAT = "inspire-flex-studio-environment"
    EXPORT_VOLUME_KEYS = ("pgdata", "icmdata", "filestore", "demomode", "sharedfolder", "jobsdir", "ftpdata", "usecasesdata")

    def _source_volumes(self, env: Dict[str, Any]) -> List[Tuple[str, str]]:
        """(key, Docker volume) of each data volume of `env` that exists, the use cases data included."""
        vols = dict(env.get("volumes") or {})
        if env.get("use_cases"):
            vols["usecasesdata"] = f"{env['project_name']}_usecasesdata_{env['id']}"
        return [(k, v) for k, v in vols.items() if k in self.EXPORT_VOLUME_KEYS and v and self._volume_exists(v)]

    def _create_compose_volume(self, env: Dict[str, Any], key: str, name: str) -> None:
        # Labelled as the environment's compose volume, so compose adopts it instead of warning it exists
        DockerService._run_cmd(
            f"docker volume create --label com.docker.compose.project={shlex.quote(env['project_name'])} "
            f"--label com.docker.compose.volume={shlex.quote(key + '_' + env['id'])} {shlex.quote(name)}", timeout=30)

    @staticmethod
    def _exports_dir() -> str:
        import tempfile
        path = os.path.join(tempfile.gettempdir(), "studio-exports")
        os.makedirs(path, exist_ok=True)
        # Packages nobody downloaded are not kept for more than a day
        for name in os.listdir(path):
            full = os.path.join(path, name)
            try:
                if time.time() - os.path.getmtime(full) > 86400:
                    os.remove(full)
            except OSError:
                pass
        return path

    def export_path(self, token: str) -> Optional[str]:
        if not re.fullmatch(r"[0-9a-f]{32}", token or ""):
            return None
        path = os.path.join(self._exports_dir(), f"{token}.zip")
        return path if os.path.isfile(path) else None

    def export_environment(self, env_id: str) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Packs an environment into a zip another Studio can import: manifest.json (options, demo script, services
        layout), branding.json, demo-mode/ and volumes/<key>.tar.gz. Azure credentials are not included.
        A running environment is stopped while its volumes are read, so the databases are consistent."""
        import uuid
        import zipfile
        env = self.get_environment(env_id)
        if not env:
            return False, "Ambiente no encontrado", None
        if self.get_progress(env_id):
            return False, "El ambiente está ocupado: espera a que termine la operación en curso", None

        volumes = self._source_volumes(env)
        was_running = env.get("status") in ("running", "partial")
        total = 2 + len(volumes) + (1 if was_running else 0)
        step = 0

        def progress(label: str) -> None:
            nonlocal step
            step += 1
            self._set_progress(env_id, step, total, label)

        token = uuid.uuid4().hex
        out_dir = self._exports_dir()
        zip_path = os.path.join(out_dir, f"{token}.zip")
        failure = ""
        try:
            progress("Preparando el paquete")
            env_dir = os.path.dirname(env["compose_file"])
            manifest = {
                "format": self.EXPORT_FORMAT, "format_version": 1,
                "exported_at": datetime.now().isoformat(timespec="seconds"),
                "environment": {k: env[k] for k in ("name",) + self.CLONE_FIELDS + ("script", "layout") if k in env},
                "volumes": [k for k, _ in volumes],
            }
            with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
                zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
                if os.path.exists(self._branding_file(env_dir)):
                    zf.write(self._branding_file(env_dir), "branding.json")
                demo_dir = os.path.join(env_dir, "demo-mode")
                for root, _, files in os.walk(demo_dir):
                    for f in files:
                        full = os.path.join(root, f)
                        zf.write(full, "demo-mode/" + os.path.relpath(full, demo_dir).replace(os.sep, "/"))

                if was_running:
                    progress("Deteniendo el ambiente para leer sus datos")
                    ok, out = DockerService.compose_stop(env["compose_file"], env["project_name"])
                    if not ok:
                        raise RuntimeError(f"No se pudo detener el ambiente: {out}")

                for key, vol in volumes:
                    progress(f"Empacando datos: {key}")
                    part = os.path.join(out_dir, f"{token}-{key}.tar.gz")
                    try:
                        ok, err = DockerService.run_to_file(
                            f"docker run --rm --security-opt label=disable -v {shlex.quote(vol + ':/from:ro')} "
                            f"alpine tar -C /from -czf - .", part)
                        if not ok:
                            raise RuntimeError(f"No se pudo empacar el volumen {key}: {err}")
                        # Already compressed: stored as is
                        zf.write(part, f"volumes/{key}.tar.gz", compress_type=zipfile.ZIP_STORED)
                    finally:
                        if os.path.exists(part):
                            os.remove(part)
        except Exception as e:
            failure = str(e)
        finally:
            if was_running:
                self._set_progress(env_id, total, total, "Iniciando de nuevo el ambiente")
                DockerService.compose_up(env["compose_file"], env["env_file"], env["project_name"])
            with self._progress_lock:
                self._progress.pop(env_id, None)

        if failure:
            if os.path.exists(zip_path):
                os.remove(zip_path)
            return False, failure, None
        safe = re.sub(r"[^A-Za-z0-9_-]+", "-", env["name"]).strip("-") or env_id
        return True, "Ambiente exportado", {
            "token": token, "size": os.path.getsize(zip_path),
            "filename": f"{safe}-{datetime.now().strftime('%Y%m%d-%H%M')}.zip",
        }

    def import_environment(self, zip_path: str, name: str = "", job: str = "") -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Creates an environment from a zip made by export_environment, with its own ports and Docker volumes."""
        import zipfile
        key = f"import-{job}" if re.fullmatch(r"[A-Za-z0-9]{6,40}", job or "") else "import"
        try:
            zf = zipfile.ZipFile(zip_path)
        except (zipfile.BadZipFile, OSError):
            return False, "El archivo no es un paquete de ambiente válido", None
        with zf:
            try:
                manifest = json.loads(zf.read("manifest.json"))
            except (KeyError, ValueError):
                return False, "El archivo no es un paquete de ambiente válido", None
            if manifest.get("format") != self.EXPORT_FORMAT or not isinstance(manifest.get("environment"), dict):
                return False, "El archivo no es un paquete de ambiente válido", None
            src = manifest["environment"]
            members = set(zf.namelist())
            volumes = [k for k in manifest.get("volumes") or []
                       if k in self.EXPORT_VOLUME_KEYS and f"volumes/{k}.tar.gz" in members]

            payload = {k: src[k] for k in self.CLONE_FIELDS if k in src}
            payload["name"] = (name or "").strip() or str(src.get("name") or "").strip()
            total = 2 + len(volumes)
            self._set_progress(key, 1, total, "Creando el ambiente")
            ok, msg, new_env = self.create_environment(payload)
            if not ok:
                with self._progress_lock:
                    self._progress.pop(key, None)
                return False, msg, None

            new_dir = os.path.dirname(new_env["compose_file"])
            failure = ""
            try:
                if "branding.json" in members:
                    with open(self._branding_file(new_dir), "wb") as f:
                        f.write(zf.read("branding.json"))
                demo_files = [m for m in members if m.startswith("demo-mode/") and not m.endswith("/")]
                if demo_files:
                    demo_dir = os.path.join(new_dir, "demo-mode")
                    shutil.rmtree(demo_dir, ignore_errors=True)
                    for m in demo_files:
                        rel = os.path.normpath(m[len("demo-mode/"):])
                        if rel.startswith("..") or os.path.isabs(rel):
                            continue
                        dest = os.path.join(demo_dir, rel)
                        os.makedirs(os.path.dirname(dest), exist_ok=True)
                        with open(dest, "wb") as f:
                            f.write(zf.read(m))

                vol_names = dict(new_env["volumes"])
                vol_names["usecasesdata"] = f"{new_env['project_name']}_usecasesdata_{new_env['id']}"
                for i, k in enumerate(volumes):
                    self._set_progress(key, 2 + i, total, f"Restaurando datos: {k}")
                    target = vol_names.get(k)
                    if not target:
                        continue
                    self._create_compose_volume(new_env, k, target)
                    with zf.open(f"volumes/{k}.tar.gz") as stream:
                        ok, err = DockerService.run_with_input(
                            f"docker run --rm -i --security-opt label=disable -v {shlex.quote(target + ':/to')} "
                            f"alpine tar -C /to -xzf -", stream)
                    if not ok:
                        raise RuntimeError(f"No se pudo restaurar el volumen {k}: {err}")
            except Exception as e:
                failure = str(e)
            finally:
                with self._progress_lock:
                    self._progress.pop(key, None)

        if failure:
            self.delete_environment(new_env["id"], remove_volumes=True)
            return False, failure, None

        envs = self.list_environments()
        target_env = next((e for e in envs if e["id"] == new_env["id"]), None)
        if target_env:
            # With its databases restored the environment is already prepared; an empty one still needs it
            target_env["initialized"] = "pgdata" in volumes
            self._save_environments(envs)
        # Through their own validation: the package comes from another computer
        if isinstance(src.get("script"), dict):
            self.save_script(new_env["id"], src["script"])
        if isinstance(src.get("layout"), dict):
            self.save_layout(new_env["id"], src["layout"])
        return True, "Ambiente importado", self.get_environment(new_env["id"])

    def save_script(self, env_id: str, script: Any) -> Tuple[bool, str]:
        """Demo script of an environment: {steps: [{text, link}], users: [{label, username, password}]}.
        link is "case:<use case id>" (opens that use case) or an http(s) address; empty for none."""
        envs = self.list_environments()
        target = next((e for e in envs if e["id"] == env_id), None)
        if not target:
            return False, "Ambiente no encontrado"
        if not isinstance(script, dict):
            return False, "Guion inválido"

        def text(value: Any, limit: int) -> str:
            return str(value or "").strip()[:limit]

        steps, users = script.get("steps") or [], script.get("users") or []
        if not (isinstance(steps, list) and isinstance(users, list)) or len(steps) > 60 or len(users) > 20:
            return False, "Guion inválido"
        clean_steps = []
        for step in steps:
            if not isinstance(step, dict) or not text(step.get("text"), 300):
                continue
            link = text(step.get("link"), 500)
            if link and not (re.match(r"^case:[a-z0-9-]{1,64}$", link) or re.match(r"^https?://[^\s\"'<>]{1,490}$", link, re.I)):
                return False, f"Enlace inválido en el paso: {text(step.get('text'), 60)}"
            clean_steps.append({"text": text(step.get("text"), 300), "link": link})
        clean_users = []
        for user in users:
            if not isinstance(user, dict) or not text(user.get("username"), 120):
                continue
            clean_users.append({"label": text(user.get("label"), 60), "username": text(user.get("username"), 120),
                                "password": text(user.get("password"), 120)})
        if clean_steps or clean_users:
            target["script"] = {"steps": clean_steps, "users": clean_users}
        else:
            target.pop("script", None)
        self._save_environments(envs)
        return True, "Guion guardado"

    def save_layout(self, env_id: str, layout: Optional[Dict[str, Any]]) -> Tuple[bool, str]:
        """Stores the services view design of an environment: positions of groups and layers
        ({nodes|zones: {key: {x,y,w,h}}}), the order of the use case tiles inside their group ([key]), its arrows ([{from, to, label, bidir, style, animate}]) and the groups
        added by hand ({custom: {key: {title, subtitle, icon, color, links: [{label, url}]}}}). None removes it and the view goes back to
        the automatic layout."""
        envs = self.list_environments()
        target = next((e for e in envs if e["id"] == env_id), None)
        if not target:
            return False, "Ambiente no encontrado"
        if layout is None:
            target.pop("layout", None)
            self._save_environments(envs)
            return True, "Diseño restablecido"

        def clean(section: Any) -> Optional[Dict[str, Dict[str, int]]]:
            if not isinstance(section, dict) or len(section) > 50:
                return None
            out = {}
            for key, rect in section.items():
                if not (isinstance(key, str) and KEY_RE.match(key) and isinstance(rect, dict)):
                    return None
                values = {}
                for field in ("x", "y", "w", "h"):
                    value = rect.get(field, 0)
                    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 20000:
                        return None
                    values[field] = int(round(value))
                out[key] = values
            return out

        def text(value: Any, limit: int) -> Optional[str]:
            return value.strip()[:limit] if isinstance(value, str) else ("" if value is None else None)

        def clean_custom(section: Any) -> Optional[Dict[str, Dict[str, str]]]:
            if not isinstance(section, dict) or len(section) > 30:
                return None
            out = {}
            for key, group in section.items():
                if not (isinstance(key, str) and re.match(r"^custom-[a-z0-9]{1,20}$", key) and isinstance(group, dict)):
                    return None
                title, subtitle = text(group.get("title"), 60), text(group.get("subtitle"), 500)
                icon, color = str(group.get("icon") or "box"), str(group.get("color") or "")
                if not title or subtitle is None or not re.match(r"^[a-z0-9-]{1,40}$", icon) or not re.match(r"^#[0-9a-fA-F]{6}$", color):
                    return None
                # Links: name + web address (http/https only), up to 6
                raw_links = group.get("links", [])
                if not isinstance(raw_links, list) or len(raw_links) > 6:
                    return None
                links = []
                for link in raw_links:
                    url = str((link or {}).get("url") or "").strip() if isinstance(link, dict) else ""
                    label = text((link or {}).get("label"), 60) if isinstance(link, dict) else None
                    if label is None or not re.match(r"^https?://[^\s\"'<>]{1,500}$", url, re.I):
                        return None
                    links.append({"label": label, "url": url})
                out[key] = {"title": title, "subtitle": subtitle, "icon": icon, "color": color, "links": links}
            return out

        def clean_zone_meta(section: Any) -> Optional[Dict[str, Dict[str, Any]]]:
            # Groups (boxes): renamed or hidden automatic ones and custom ones
            if not isinstance(section, dict) or len(section) > 40:
                return None
            out = {}
            for key, meta in section.items():
                if not (isinstance(key, str) and KEY_RE.match(key) and isinstance(meta, dict)):
                    return None
                title = text(meta.get("title"), 60)
                if title is None:
                    return None
                out[key] = {k: v for k, v in (("title", title), ("hidden", bool(meta.get("hidden"))), ("custom", bool(meta.get("custom")))) if v}
            return out

        def clean_edges(section: Any) -> Optional[List[Dict[str, Any]]]:
            if not isinstance(section, list) or len(section) > 100:
                return None
            out = []
            for edge in section:
                if not isinstance(edge, dict):
                    return None
                start, end, label = edge.get("from"), edge.get("to"), text(edge.get("label"), 60)
                if not (isinstance(start, str) and isinstance(end, str) and KEY_RE.match(start) and KEY_RE.match(end)) or label is None:
                    return None
                clean_edge = {"from": start, "to": end, "label": label, "bidir": bool(edge.get("bidir")),
                              "style": "platform" if edge.get("style") == "platform" else "hub", "animate": bool(edge.get("animate"))}
                # Side each end is attached to; without it the side is worked out from the positions
                for side_key in ("fromSide", "toSide"):
                    if edge.get(side_key) in ("top", "right", "bottom", "left"):
                        clean_edge[side_key] = edge[side_key]
                out.append(clean_edge)
            return out

        layout = layout or {}
        nodes = clean(layout.get("nodes"))
        zones = clean(layout.get("zones", {}))
        custom = clean_custom(layout.get("custom", {}))
        edges = clean_edges(layout.get("edges", []))
        tiles = layout.get("tiles", [])
        if not (isinstance(tiles, list) and len(tiles) <= 100 and all(isinstance(k, str) and KEY_RE.match(k) for k in tiles)):
            tiles = None
        zone_meta = clean_zone_meta(layout.get("zoneMeta", {}))
        if nodes is None or zones is None or custom is None or edges is None or tiles is None or zone_meta is None:
            return False, "Diseño inválido"
        target["layout"] = {"nodes": nodes, "zones": zones, "tiles": tiles, "custom": custom, "edges": edges, "zoneMeta": zone_meta}
        self._save_environments(envs)
        return True, "Diseño guardado"

    def update_environment(self, env_id: str, data: Dict[str, Any]) -> Tuple[bool, str]:
        envs = self.list_environments()
        target = None
        for e in envs:
            if e["id"] == env_id:
                target = e
                break
        if not target:
            return False, "Ambiente no encontrado"
        original = copy.deepcopy(target)

        ok, msg, branding_changed = self._save_branding(os.path.dirname(target["compose_file"]), data.get("branding"))
        if not ok:
            return False, msg

        if "name" in data:
            target["name"] = data["name"].strip()
        if "description" in data:
            target["description"] = data["description"].strip()
        if "vertical" in data:
            target["vertical"] = data["vertical"]
        if "vertical_id" in data:
            target["vertical_id"] = data["vertical_id"]
        if "version" in data and data["version"]:
            new_ver = data["version"].strip()
            if not VERSION_RE.match(new_ver):
                return False, f"Versión inválida: {new_ver!r}"
            target["version"] = new_ver
            # Update .env in environment directory
            if os.path.exists(target["env_file"]):
                creds = ACRService.get_credentials(target["env_file"])
                creds["INSPIRE_VERSION"] = new_ver
                ACRService.save_credentials(target["env_file"], creds)

        # Allocate ports if missing
        ports = target.setdefault("ports", {})
        used_ports = self.get_used_ports()
        offset = ports.get("interactive", 30701) - 30701
        if "kafka" not in ports:
            ports["kafka"] = 9092 + (offset % 50)
            while ports["kafka"] in used_ports:
                ports["kafka"] += 1
        if "ftp" not in ports:
            ports["ftp"] = 21 if 21 not in used_ports else 2121 + (offset % 50)
            while ports["ftp"] in used_ports:
                ports["ftp"] += 1
        if "ftp_pasv_min" not in ports:
            ports["ftp_pasv_min"] = 21100 + (offset * 10)
        if "ftp_pasv_max" not in ports:
            ports["ftp_pasv_max"] = 21105 + (offset * 10)

        # Demo mode
        if "demo_mode" in data:
            new_demo = bool(data["demo_mode"])
            target["demo_mode"] = new_demo
            if new_demo:
                target.setdefault("volumes", {})["demomode"] = f"{target['project_name']}_demomode_{env_id}"
                target.setdefault("volume_locations", {})["demomode"] = self._demo_mode_location(target)
            else:
                target.get("volumes", {}).pop("demomode", None)
                target.get("volume_locations", {}).pop("demomode", None)

        # Demo mode folder on this computer (empty = back to a Docker volume)
        if "demo_mode_dir" in data:
            d_dir = (data.get("demo_mode_dir") or "").strip()
            if d_dir:
                try:
                    d_dir = _normalize_host_path(d_dir)
                except ValueError as e:
                    return False, str(e)
                code, out, err = _prepare_host_dir(d_dir, "/demo", "/demo")
                if code != 0:
                    return False, f"Error al preparar la carpeta del modo demo en el host '{d_dir}': {err or out}"
            target["demo_mode_dir"] = d_dir
            if target.get("demo_mode"):
                target.setdefault("volume_locations", {})["demomode"] = self._demo_mode_location(target)

        # Interactive stack
        if "enable_interactive" in data:
            target["enable_interactive"] = bool(data["enable_interactive"])
            if target["enable_interactive"]:
                target.setdefault("volumes", {})["filestore"] = f"{target['project_name']}_filestore_{env_id}"
                target.setdefault("volume_locations", {})["filestore"] = f"/var/lib/docker/volumes/{target['project_name']}_filestore_{env_id}/_data"
            else:
                target.get("volumes", {}).pop("filestore", None)
                target.get("volume_locations", {}).pop("filestore", None)

        # Scaler sharedfolder setup
        if "scaler_sharedfolder" in data:
            s_folder = data["scaler_sharedfolder"].strip()
            if s_folder:
                try:
                    s_folder = _normalize_host_path(s_folder)
                except ValueError as e:
                    return False, str(e)
            target["scaler_sharedfolder"] = s_folder
            if target.get("enable_scaler") and s_folder:
                _prepare_host_dir(s_folder, "/share", "/share")

        # Scaler jobs directory setup
        if "scaler_jobs_dir" in data:
            j_dir = data["scaler_jobs_dir"].strip()
            if j_dir:
                try:
                    j_dir = _normalize_host_path(j_dir)
                except ValueError as e:
                    return False, str(e)
            target["scaler_jobs_dir"] = j_dir
            if target.get("enable_scaler") and j_dir:
                _prepare_host_dir(j_dir, "/jobs", "/jobs")

        # ICM folder outside the company root that Interactive production may read
        if "interactive_allowed_dir" in data:
            try:
                target["interactive_allowed_dir"] = _clean_allowed_dir(data["interactive_allowed_dir"])
            except ValueError as e:
                return False, str(e)

        # Scaler stack
        if "enable_scaler" in data:
            target["enable_scaler"] = bool(data["enable_scaler"])
            if target["enable_scaler"]:
                target.setdefault("volumes", {})["sharedfolder"] = f"{target['project_name']}_sharedfolder_{env_id}"
                s_folder = target.get("scaler_sharedfolder", "")
                target.setdefault("volume_locations", {})["sharedfolder"] = s_folder if s_folder else f"/var/lib/docker/volumes/{target['project_name']}_sharedfolder_{env_id}/_data"

                target.setdefault("volumes", {})["jobsdir"] = f"{target['project_name']}_jobsdir_{env_id}"
                j_dir = target.get("scaler_jobs_dir", "")
                target.setdefault("volume_locations", {})["jobsdir"] = j_dir if j_dir else f"/var/lib/docker/volumes/{target['project_name']}_jobsdir_{env_id}/_data"
            else:
                target.get("volumes", {}).pop("sharedfolder", None)
                target.get("volume_locations", {}).pop("sharedfolder", None)
                target.get("volumes", {}).pop("jobsdir", None)
                target.get("volume_locations", {}).pop("jobsdir", None)

        # Kafka stack
        if "enable_kafka" in data:
            target["enable_kafka"] = bool(data["enable_kafka"])

        # Use cases container
        if "use_cases" in data:
            target["use_cases"] = self._clean_use_cases(data["use_cases"])

        # FTP server
        if "enable_ftp" in data:
            target["enable_ftp"] = bool(data["enable_ftp"])
            if target["enable_ftp"]:
                target.setdefault("volumes", {})["ftpdata"] = f"{target['project_name']}_ftpdata_{env_id}"
                target.setdefault("volume_locations", {})["ftpdata"] = f"/var/lib/docker/volumes/{target['project_name']}_ftpdata_{env_id}/_data"
            else:
                target.get("volumes", {}).pop("ftpdata", None)
                target.get("volume_locations", {}).pop("ftpdata", None)

        self._rewrite_compose(target)
        is_running = target.get("status") in ["running", "partial"]

        ok, msg = self._rebind_host_volumes(target)
        if not ok:
            # Nothing is saved: put the previous compose back and bring back any container already removed
            self._rewrite_compose(original)
            if is_running:
                DockerService.compose_up(original["compose_file"], original["env_file"], original["project_name"])
            return False, msg

        # If environment is currently running, apply changes live with docker compose up; the steps and the
        # last lines of its output go to the progress the Studio shows while it waits
        if not is_running:
            self._save_environments(envs)
            return True, "Ambiente y configuración de servicios actualizados correctamente"
        # Use cases turned on or off, look & feel, name: the use-cases container takes them without restarting
        containers_changed = any(original.get(k) != target.get(k) for k in (
            "enable_interactive", "enable_scaler", "scaler_sharedfolder", "scaler_jobs_dir", "enable_kafka",
            "enable_ftp", "demo_mode", "demo_mode_dir", "version", "interactive_allowed_dir")) or bool(original.get("use_cases")) != bool(target.get("use_cases"))
        if not containers_changed:
            self._save_environments(envs)
            if not target.get("use_cases"):
                return True, "Ambiente y configuración de servicios actualizados correctamente"
            try:
                self._set_progress(env_id, 1, 2, "Actualizando los casos de uso")
                how = self._apply_use_cases_live(target, lambda: self._set_progress(
                    env_id, 1, 2, "Reiniciando el contenedor de casos de uso: espera unos segundos", restarting=True))
            finally:
                with self._progress_lock:
                    self._progress.pop(env_id, None)
            if how == "recreated":
                return True, "Casos de uso actualizados (se reinició su contenedor)"
            return True, "Casos de uso actualizados sin reiniciar"
        total = 3
        try:
            self._set_progress(env_id, 1, total, "Aplicando los cambios en los contenedores", restarting=True)
            if target.get("demo_mode"):
                self._ensure_demo_mode_volume(target)
            ok, out = self._compose_up_logged(env_id, target)
            if ok and target.get("use_cases"):
                # compose recreates the container when its settings changed; otherwise it gets them live
                self._apply_use_cases_live(target, lambda: self._set_progress(
                    env_id, 2, total, "Reiniciando el contenedor de casos de uso: espera unos segundos", restarting=True))
                self._set_progress(env_id, 2, total, "Esperando a que el portal de casos de uso arranque")
                self._wait_running(f"{target['project_name']}-use-cases", 60)
            self._set_progress(env_id, 3, total, "Listo")
        finally:
            with self._progress_lock:
                self._progress.pop(env_id, None)
        self._save_environments(envs)
        if not ok:
            last = "\n".join(out.splitlines()[-6:])
            return False, f"La configuración se guardó, pero Docker no pudo aplicar los cambios: {last}"
        return True, "Ambiente y configuración de servicios actualizados correctamente"

    def _compose_up_logged(self, env_id: str, target: Dict[str, Any]) -> Tuple[bool, str]:
        """docker compose up -d for the whole environment, keeping its last output lines in the progress."""
        cmd = f"docker compose --progress plain {self._compose_base(target)[len('docker compose '):]} up -d --remove-orphans"
        code, out = DockerService.run_streaming(cmd, self._progress_logger(env_id), timeout=900, cwd=os.path.dirname(os.path.abspath(target["compose_file"])))
        return code == 0, out

    @staticmethod
    def _wait_running(container: str, seconds: int) -> bool:
        deadline = time.time() + seconds
        while time.time() < deadline:
            code, out, _ = DockerService._run_cmd(f"docker inspect --format='{{{{.State.Running}}}}' {shlex.quote(container)}")
            if code == 0 and out.strip() == "true":
                return True
            time.sleep(1)
        return False

    def _host_volume_targets(self, target: Dict[str, Any]) -> Dict[str, Optional[str]]:
        """Volume name -> host folder it must be bound to (None = Docker-managed): the Scaler folders and the
        demo mode folder, each only when its service is on."""
        storage = target.get("storage_path")
        custom = storage if storage and storage != "docker_default" else None
        fields = []
        if target.get("enable_scaler", True):
            fields += [("sharedfolder", "scaler_sharedfolder"), ("jobsdir", "scaler_jobs_dir")]
        if target.get("enable_interactive", True) and target.get("demo_mode"):
            fields.append(("demomode", "demo_mode_dir"))
        targets = {}
        for key, field in fields:
            path = target.get(field, "") or (f"{custom}/{key}" if custom else None)
            targets[f"{target['project_name']}_{key}_{target['id']}"] = path
        return targets

    def _demo_mode_location(self, target: Dict[str, Any]) -> str:
        """Where the demo mode files are on this computer: the chosen folder, or the volume's own folder."""
        storage = target.get("storage_path")
        custom = storage if storage and storage != "docker_default" else None
        return target.get("demo_mode_dir") or (f"{custom}/demomode" if custom else
                                               f"/var/lib/docker/volumes/{target['project_name']}_demomode_{target['id']}/_data")

    def _rebind_host_volumes(self, target: Dict[str, Any]) -> Tuple[bool, str]:
        """Scaler folders and the demo mode folder are named volumes bound to a host path. Docker fixes that
        path when the volume is created and compose won't recreate it unattended, so a changed folder only
        takes effect once the volume is removed and compose creates it again with the new path."""
        for volume, wanted in self._host_volume_targets(target).items():
            code, out, _ = DockerService._run_cmd(f"docker volume inspect {shlex.quote(volume)}")
            if code != 0:
                continue  # Not created yet: compose will create it with the new path
            try:
                current = (json.loads(out)[0].get("Options") or {}).get("device") or None
            except (ValueError, IndexError, AttributeError):
                current = None
            if current == (wanted or None):
                continue

            # A Docker-managed volume would lose its files when removed: copy them to the new folder
            # first, file by file so nothing already in that folder is overwritten (busybox `cp -n`
            # skips the whole tree once the top directory exists)
            if not current and wanted:
                copy_script = (
                    'cd /from && find . -type d -exec mkdir -p "/to/{}" \\; && '
                    'find . ! -type d -exec sh -c \'for f; do [ -e "/to/$f" ] || [ -L "/to/$f" ] || cp -a "$f" "/to/$f"; done\' _ {} +'
                )
                code, out, err = DockerService._run_cmd(
                    f"docker run --rm --security-opt label=disable "
                    f"-v {shlex.quote(volume + ':/from')} -v {shlex.quote(wanted + ':/to')} alpine "
                    f"sh -c {shlex.quote(copy_script)}",
                    timeout=600
                )
                if code != 0:
                    return False, f"No se pudo copiar el contenido del volumen {volume} a '{wanted}': {err or out}"

            # Containers holding the volume (scaler, ips) are recreated by compose afterwards
            code, out, _ = DockerService._run_cmd(f"docker ps -a -q --filter volume={shlex.quote(volume)}")
            for cid in out.split() if code == 0 else []:
                DockerService._run_cmd(f"docker rm -f {shlex.quote(cid)}")
            code, out, err = DockerService._run_cmd(f"docker volume rm {shlex.quote(volume)}")
            if code != 0:
                return False, f"No se pudo recrear el volumen {volume} con la nueva carpeta: {err or out}"
        return True, ""

    def _rewrite_compose(self, target: Dict[str, Any]) -> None:
        """Re-renders docker-compose.yml from the stored environment settings."""
        compose_content = self._render_compose_template(
            target["id"], target["project_name"], target["ports"], target.get("version", "17.5-latest"),
            demo_mode=target.get("demo_mode", False),
            target_dir=os.path.dirname(target["compose_file"]),
            custom_storage_dir=target.get("storage_path") if target.get("storage_path") != "docker_default" else None,
            enable_interactive=target.get("enable_interactive", True),
            enable_scaler=target.get("enable_scaler", True),
            scaler_sharedfolder=target.get("scaler_sharedfolder", ""),
            scaler_jobs_dir=target.get("scaler_jobs_dir", ""),
            demo_mode_dir=target.get("demo_mode_dir", ""),
            enable_kafka=target.get("enable_kafka", False),
            use_cases=target.get("use_cases", []),
            enable_ftp=target.get("enable_ftp", False),
            # Environments created before this setting existed get the default
            interactive_allowed_dir=target.get("interactive_allowed_dir", DEFAULT_INTERACTIVE_ALLOWED_DIR)
        )
        with open(target["compose_file"], "w", encoding="utf-8") as f:
            f.write(compose_content)

    def delete_environment(self, env_id: str, remove_volumes: bool = False) -> Tuple[bool, str]:
        envs = self.list_environments()
        target = None
        for e in envs:
            if e["id"] == env_id:
                target = e
                break
        if not target:
            return False, "Ambiente no encontrado"

        # Stop & down containers
        project_name = target["project_name"]
        DockerService.compose_down(target["compose_file"], project_name, remove_volumes=remove_volumes)

        if remove_volumes:
            vols = target.get("volumes", {})
            vol_names = set(vols.values()) if isinstance(vols, dict) else set()
            for vol_type in ["pgdata", "icmdata", "filestore", "demomode", "sharedfolder", "jobsdir", "ftpdata", "usecasesdata"]:
                vol_names.add(f"{project_name}_{vol_type}_{env_id}")
                vol_names.add(f"{env_id}_{vol_type}_{env_id}")

            for vname in vol_names:
                DockerService._run_cmd(f"docker volume rm -f {shlex.quote(vname)}")

            # Clean custom host storage subdirectories if applicable
            storage_path = target.get("storage_path")
            if storage_path and storage_path != "docker_default":
                DockerService._run_cmd(
                    f"docker run --rm --security-opt label=disable -v {shlex.quote(storage_path + ':/dir')} alpine "
                    f'sh -c "rm -rf /dir/pgdata /dir/icmdata /dir/filestore /dir/demomode /dir/sharedfolder /dir/jobsdir /dir/ftpdata"',
                    timeout=30
                )

        # Remove env directory
        env_dir = os.path.dirname(target["compose_file"])
        if os.path.exists(env_dir):
            try:
                shutil.rmtree(env_dir)
            except Exception:
                pass

        envs = [e for e in envs if e["id"] != env_id]
        self._save_environments(envs)
        return True, "Ambiente eliminado exitosamente"

    def _ensure_demo_mode_volume(self, target: Dict[str, Any]) -> Tuple[bool, str]:
        """Ensures the demo-mode volume is populated with users and avatar pictures."""
        if not target.get("demo_mode"):
            return True, "Demo mode no habilitado"

        env_id = target["id"]
        project_name = target["project_name"]
        vol_name = f"{project_name}_demomode_{env_id}"

        target_dir = os.path.dirname(target["compose_file"])
        demo_src = os.path.join(target_dir, "demo-mode")
        if not os.path.exists(demo_src):
            demo_src = os.path.join(self.base_dir, "Inspire", "demo-mode")
        if not os.path.exists(demo_src):
            demo_src = os.path.join(self.base_dir, "demo-mode")

        if not os.path.exists(demo_src):
            return False, f"Directorio demo-mode no encontrado en {demo_src}"

        # A folder chosen for the demo mode is the user's to edit: it only gets the sample files it is missing
        # (users.json and the pictures the first time), and nothing in it is overwritten
        demo_dir = target.get("demo_mode_dir")
        if demo_dir:
            _prepare_host_dir(demo_dir, "/demo", "/demo")
            DockerService._run_cmd(
                f"docker volume create --opt type=none --opt o=bind "
                f"--opt {shlex.quote('device=' + demo_dir)} {shlex.quote(vol_name)}"
            )
            seed = (
                'cd /from && find . -type d -exec mkdir -p "/to/{}" \\; && '
                'find . ! -type d -exec sh -c \'for f; do [ -e "/to/$f" ] || cp "$f" "/to/$f"; done\' _ {} + && chmod -R a+rwX /to'
            )
            code, out, err = DockerService._run_cmd(
                f"tar -C {shlex.quote(demo_src)} -cf - . | "
                f"docker run --rm -i --security-opt label=disable -v {shlex.quote(demo_dir + ':/to')} alpine "
                f"sh -c {shlex.quote('mkdir -p /from && tar -C /from -xf - && ' + seed)}",
                timeout=60
            )
            if code != 0:
                return False, f"Error al preparar la carpeta del modo demo '{demo_dir}': {err or out}"
            return True, "Carpeta del modo demo lista"

        # Create Docker volume if not exists
        storage_path = target.get("storage_path")
        demomode_host = (target.get("volume_locations") or {}).get("demomode")
        if demomode_host and storage_path and storage_path != "docker_default":
            _prepare_host_dir(demomode_host, "/dir", "/dir")
            DockerService._run_cmd(
                f"docker volume create --opt type=none --opt o=bind "
                f"--opt {shlex.quote('device=' + demomode_host)} {shlex.quote(vol_name)}"
            )
        else:
            DockerService._run_cmd(f"docker volume create {shlex.quote(vol_name)}")

        # Copy files into volume and ensure read permissions
        copy_cmd = (
            f"tar -C {shlex.quote(demo_src)} -cf - . | "
            f"docker run --rm -i --security-opt label=disable -v {shlex.quote(vol_name + ':/target')} postgres:15-alpine "
            f"sh -c 'tar -C /target -xf - && chmod -R a+rX /target'"
        )
        code, out, err = DockerService._run_cmd(copy_cmd, timeout=30)
        if code != 0:
            return False, f"Error al inicializar volumen de demo-mode: {err or out}"
        return True, "Volumen demo-mode configurado correctamente"

    def get_environment_volumes(self, env_id: str) -> List[Dict[str, Any]]:
        """Returns details of all persistent volumes for this environment including host physical paths."""
        env = self.get_environment(env_id)
        if not env:
            return []

        project_name = env.get("project_name", f"flex-{env_id}")
        vols_dict = env.get("volumes", {})
        results = []

        component_names = {
            "pgdata": "Bases de Datos (PostgreSQL)",
            "icmdata": "Paquetes y Repositorio (Inspire ICM)",
            "filestore": "Almacén de Archivos (Interactive)",
            "demomode": "Usuarios y Avatares (Demo Mode)",
            "sharedfolder": "Carpeta Compartida Host ↔ Scaler (/sharedfolder)",
            "jobsdir": "Directorio de Trabajos Scaler (/opt/scalerSharedFolder)",
            "ftpdata": "Archivos Servidor FTP (/home/vsftpd/system)"
        }

        for key, vol_name in vols_dict.items():
            details = DockerService.get_volume_details(vol_name)
            host_path = details.get("host_path")
            if not details.get("is_custom") and env.get("volume_locations", {}).get(key):
                saved_path = env["volume_locations"][key]
                if saved_path and not saved_path.startswith("/var/lib/docker"):
                    host_path = saved_path
                    details["is_custom"] = True

            results.append({
                "component": component_names.get(key, key.capitalize()),
                "key": key,
                "volume_name": vol_name,
                "host_path": host_path,
                "is_custom": details.get("is_custom", False),
                "driver": details.get("driver", "local")
            })
        return results

    def _scaler_container(self, env_id: str) -> Tuple[Optional[str], str]:
        """Name of the running Scaler container of an environment, or the reason there isn't one."""
        env = self.get_environment(env_id)
        if not env:
            return None, "Ambiente no encontrado"
        if not env.get("enable_scaler", True):
            return None, "Este ambiente no tiene Scaler"
        container = f"{env['project_name']}-scaler"
        code, out, _ = DockerService._run_cmd(f"docker inspect --format='{{{{.State.Running}}}}' {shlex.quote(container)}")
        if code != 0 or out.strip() != "true":
            return None, "Scaler no está en ejecución; activa el ambiente primero"
        return container, ""

    def _scaler_request(self, container: str, method: str, path: str, body: Optional[str] = None) -> Tuple[int, str]:
        """Calls Scaler's REST API from inside its own container (it ships curl), so no port or network has to be
        reachable from the Studio. Returns (HTTP status, body); status 0 when curl itself failed."""
        cmd = (f"docker exec {'-i ' if body is not None else ''}{shlex.quote(container)} curl -s -S "
               f"-u {shlex.quote(SCALER_API_USER + ':' + SCALER_API_PASS)} -X {method} "
               f"-H 'Content-Type: application/json' -w '\n%{{http_code}}' "
               f"{'--data-binary @- ' if body is not None else ''}{shlex.quote(SCALER_API + path)}")
        code, out, err = DockerService._run_cmd(cmd, timeout=120, input_data=body)
        text, _, status = out.rpartition("\n")
        if code != 0 or not status.isdigit():
            return 0, err or out
        return int(status), text

    def export_scaler_config(self, env_id: str) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Scaler's administration settings (GET), as Scaler exports them: secrets stay encrypted."""
        container, reason = self._scaler_container(env_id)
        if not container:
            return False, reason, None
        status, text = self._scaler_request(container, "GET", SCALER_CONFIG_PATH)
        if status != 200:
            return False, f"Scaler no devolvió su configuración ({status or 'sin respuesta'}): {text[:200]}", None
        try:
            return True, "", json.loads(text)
        except ValueError:
            return False, "Scaler devolvió una respuesta que no es JSON", None

    def import_scaler_config(self, env_id: str, config: Any, modules: Any) -> Tuple[bool, str]:
        """Imports settings into Scaler (POST). Only the chosen modules are sent with importEnabled; each one replaces
        the whole module in Scaler. Scaler refuses it while any workflow is deployed."""
        if not isinstance(config, dict) or not isinstance(config.get("internalSettings"), dict):
            return False, "El archivo no es una configuración exportada de Scaler (falta internalSettings)"
        chosen = {str(m) for m in modules} if isinstance(modules, list) else None
        if chosen is not None and not chosen:
            return False, "Elige al menos un módulo para importar"
        container, reason = self._scaler_container(env_id)
        if not container:
            return False, reason
        body = copy.deepcopy(config)
        for name, module in body.items():
            if isinstance(module, dict) and "importEnabled" in module and chosen is not None:
                module["importEnabled"] = name in chosen
        status, text = self._scaler_request(container, "POST", SCALER_CONFIG_PATH, json.dumps(body))
        if 200 <= status < 300:
            count = len(chosen) if chosen is not None else sum(1 for m in body.values() if isinstance(m, dict) and m.get("importEnabled"))
            return True, f"Configuración importada en Scaler ({count} módulos)"
        try:
            detail = json.loads(text).get("detail") or text
        except ValueError:
            detail = text
        if "undeployed" in str(detail).lower():
            return False, "Scaler solo importa configuración con todos los workflows sin desplegar: repliégalos (Undeploy) en Scaler, importa y vuelve a desplegarlos"
        return False, f"Scaler rechazó la importación ({status or 'sin respuesta'}): {str(detail)[:300]}"

    def export_icm_variables(self, env_id: str) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """ICM environment variables (Inspire Environments) through Scaler, in the ICMEnvVars.json format."""
        container, reason = self._scaler_container(env_id)
        if not container:
            return False, reason, None
        status, text = self._scaler_request(container, "GET", ICM_VARIABLES_PATH)
        if status != 200:
            return False, f"Scaler no devolvió las variables de ICM ({status or 'sin respuesta'}): {text[:200]}", None
        try:
            return True, "", json.loads(text)
        except ValueError:
            return False, "Scaler devolvió una respuesta que no es JSON", None

    def import_icm_variables(self, env_id: str, variables: Any, behavior: str) -> Tuple[bool, str]:
        """Imports ICM environment variables (PUT). AppendOnly adds the new ones, AppendOrOverwrite also overwrites the
        existing ones, Replace leaves exactly the file's variables."""
        if not isinstance(variables, dict) or not isinstance(variables.get("Root"), dict):
            return False, "El archivo no es un archivo de variables de entorno de ICM (falta Root)"
        if behavior not in ICM_IMPORT_BEHAVIORS:
            return False, "Modo de importación inválido"
        container, reason = self._scaler_container(env_id)
        if not container:
            return False, reason
        status, text = self._scaler_request(container, "PUT", f"{ICM_VARIABLES_PATH}?importBehavior={behavior}", json.dumps(variables))
        if 200 <= status < 300:
            return True, "Variables de entorno importadas en ICM"
        try:
            detail = json.loads(text).get("title") or text
        except ValueError:
            detail = text
        return False, f"Scaler rechazó las variables ({status or 'sin respuesta'}): {str(detail)[:300]}"

    def get_inspire_versions(self) -> Tuple[bool, str, List[Dict[str, Any]]]:
        """'-latest' versions in Azure Container Registry and which core components each one is published for."""
        creds = ACRService.get_credentials(self.root_env)
        if not (creds.get("ACR_USERNAME") and creds.get("ACR_PASSWORD")):
            return False, "Credenciales de Azure no configuradas", []
        registry = creds.get("ACR_REGISTRY", "quadientdistribution.azurecr.io")
        tags = {repo: set(ACRService.get_tags(registry, creds["ACR_USERNAME"], creds["ACR_PASSWORD"], repo)) for repo in CORE_REPOS}
        if not any(tags.values()):
            return False, "No se pudo consultar Azure Container Registry", []
        latest = {t for repo_tags in tags.values() for t in repo_tags if t.endswith("-latest")}

        def order(tag: str):
            return [int(p) if p.isdigit() else 0 for p in tag.replace("-latest", "").split(".")]
        versions = [{
            "version": tag,
            "missing": [repo.split("/")[-1] for repo in CORE_REPOS if tag not in tags[repo]],
        } for tag in sorted(latest, key=order, reverse=True)]
        return True, "", versions

    def upgrade_version(self, env_id: str, version: str) -> Tuple[bool, str]:
        """Moves an environment to another Inspire version: checks the images exist, downloads them and, when the
        environment is running, recreates its containers with them. Reported like an activation (progress)."""
        with self._progress_lock:
            if env_id in self._progress:
                return False, "Este ambiente ya tiene una operación en curso. Espera a que termine."
            self._progress[env_id] = {"step": 0, "total": 3, "label": "Verificando la versión en Azure"}
        try:
            return self._upgrade_version(env_id, version.strip())
        finally:
            with self._progress_lock:
                self._progress.pop(env_id, None)

    def _upgrade_version(self, env_id: str, version: str) -> Tuple[bool, str]:
        if not VERSION_RE.match(version):
            return False, f"Versión inválida: {version!r}"
        envs = self.list_environments()
        target = next((e for e in envs if e["id"] == env_id), None)
        if not target:
            return False, "Ambiente no encontrado"
        previous = target.get("version", "17.5-latest")
        if version == previous:
            return False, f"El ambiente ya usa la versión {version}"

        creds = ACRService.get_credentials(target.get("env_file", self.root_env))
        if not (creds.get("ACR_USERNAME") and creds.get("ACR_PASSWORD")):
            creds = ACRService.get_credentials(self.root_env)
        if not (creds.get("ACR_USERNAME") and creds.get("ACR_PASSWORD")):
            return False, "Credenciales de Azure no configuradas"
        registry = creds.get("ACR_REGISTRY", "quadientdistribution.azurecr.io")

        # Every image this environment runs must exist in the new version before anything changes
        self._set_progress(env_id, 1, 3, "Verificando la versión en Azure")
        repos = ["flex/icm", "flex/ips"]
        if target.get("enable_interactive", True):
            repos.append("flex/interactive")
        if target.get("enable_scaler", True):
            repos.append("flex/scaler")
        missing = [repo.split("/")[-1] for repo in repos
                   if version not in ACRService.get_tags(registry, creds["ACR_USERNAME"], creds["ACR_PASSWORD"], repo)]
        if missing:
            return False, f"La versión {version} no está publicada para: {', '.join(missing)}"
        ok_login, msg_login = DockerService.login_registry(registry, creds["ACR_USERNAME"], creds["ACR_PASSWORD"])
        if not ok_login:
            return False, f"Fallo al autenticar Docker con Azure Container Registry: {msg_login}"

        def set_version(value: str) -> None:
            target["version"] = value
            if os.path.exists(target["env_file"]):
                env_creds = ACRService.get_credentials(target["env_file"])
                env_creds["INSPIRE_VERSION"] = value
                ACRService.save_credentials(target["env_file"], env_creds)
            self._rewrite_compose(target)

        set_version(version)
        self._set_progress(env_id, 2, 3, f"Descargando las imágenes de Inspire {version} (puede tardar varios minutos)")
        ok_pull, msg_pull = DockerService.compose_pull(target["compose_file"], target["env_file"], target["project_name"])
        if not ok_pull:
            set_version(previous)
            return False, f"No se pudieron descargar las imágenes de {version}; el ambiente sigue en {previous}: {msg_pull}"
        self._save_environments(envs)

        if target.get("status") not in ("running", "partial"):
            return True, f"Ambiente '{target['name']}' actualizado a {version}. Se aplicará al activarlo."
        self._set_progress(env_id, 3, 3, f"Reiniciando los servicios con {version}")
        ok_up, msg_up = DockerService.compose_up(target["compose_file"], target["env_file"], target["project_name"], timeout=900)
        if not ok_up:
            return False, f"Las imágenes de {version} se descargaron, pero los servicios no arrancaron: {msg_up}"
        return True, f"Ambiente '{target['name']}' actualizado a {version}"

    def activate_demo(self, env_id: str, exclusive: bool = True) -> Tuple[bool, str]:
        with self._progress_lock:
            if env_id in self._progress:
                return False, "Este ambiente ya se está activando. Espera a que termine."
            self._progress[env_id] = {"step": 0, "total": 1, "label": "Preparando activación"}
        try:
            return self._activate_demo(env_id, exclusive)
        finally:
            with self._progress_lock:
                self._progress.pop(env_id, None)

    def _activate_demo(self, env_id: str, exclusive: bool) -> Tuple[bool, str]:
        """
        Activates a Demo environment.
        If exclusive=True (RAM-saving mode), stops all other environments first.
        Ensures ICM user 'system' and Scaler permissions are initialized before starting the stack.
        """
        envs = self.list_environments()
        target = None
        for e in envs:
            if e["id"] == env_id:
                target = e
                break
        if not target:
            return False, "Ambiente no encontrado"

        # Check credentials and ensure Docker CLI is logged in to ACR
        creds = ACRService.get_credentials(target.get("env_file", self.root_env))
        if not (creds.get("ACR_USERNAME") and creds.get("ACR_PASSWORD")):
            creds = ACRService.get_credentials(self.root_env)

        if not (creds.get("ACR_USERNAME") and creds.get("ACR_PASSWORD")):
            return False, "Credenciales de Azure no configuradas. Por favor dirígete a la pestaña 'Ajustes' (⚙️) o abre el asistente inicial para configurar tu usuario y contraseña de Azure."

        ok_login, msg_login = DockerService.login_registry(
            creds.get("ACR_REGISTRY", "quadientdistribution.azurecr.io"),
            creds.get("ACR_USERNAME"),
            creds.get("ACR_PASSWORD")
        )
        if not ok_login:
            return False, f"Fallo al autenticar Docker con Azure Container Registry: {msg_login}"

        # An upgraded manager starts the environment with its current template (new mounts, variables, services);
        # rendering also writes use-cases.env, which picks up settings made after the environment was created
        self._rewrite_compose(target)

        # Steps: [download images], stop others, [5 init steps], start services
        needs_init = not target.get("initialized")
        self._set_progress(env_id, 0, 1, "Revisando las imágenes del ambiente")
        missing = self._missing_images(target)
        offset = 1 if missing else 0
        total = 2 + offset + (5 if needs_init else 0)
        if missing:
            # Before stopping the other demos: they keep working while the images download
            self._set_progress(env_id, 1, total, "Descargando imágenes del ambiente ({count})".replace("{count}", str(len(missing))),
                               downloading=True)
            ok_pull, msg_pull = self._pull_images(env_id, target)
            if not ok_pull:
                last = "\n".join(msg_pull.splitlines()[-4:])
                return False, ("No se pudieron descargar las imágenes del ambiente. Revisa tu conexión a internet "
                               "e inténtalo más tarde. Detalle: {detail}").replace("{detail}", last)
        self._set_progress(env_id, 1 + offset, total, "Liberando recursos de otras demos" if exclusive else "Preparando activación")

        stopped_others = []
        if exclusive:
            for other in envs:
                if other["id"] != env_id and other.get("status") in ("running", "partial"):
                    DockerService.compose_stop(other["compose_file"], other["project_name"])
                    stopped_others.append(other["name"])

        # Always ensure demo mode volume is populated before startup if enabled
        if target.get("demo_mode"):
            self._ensure_demo_mode_volume(target)

        # Check if environment needs initialization (new sandbox or uninitialized ICM)
        if not target.get("initialized"):
            ok_init, msg_init = self._initialize_environment(
                target, lambda step, label: self._set_progress(env_id, 1 + offset + step, total, label)
            )
            if not ok_init:
                return False, f"Fallo al inicializar el ambiente: {msg_init}"
            target["initialized"] = True
            self._save_environments(envs)

        # Start target environment (the images are already here, so a timeout no longer means a download)
        self._set_progress(env_id, total, total, "Iniciando servicios")
        ok, msg = self._compose_up_logged(env_id, target)
        if not ok:
            msg = "\n".join(msg.splitlines()[-6:])
        if ok:
            target["last_active"] = datetime.now().isoformat()
            self._save_environments(envs)
            detail = f" Ambiente '{target['name']}' activado."
            if stopped_others:
                detail += f" Se suspendieron para ahorrar RAM: {', '.join(stopped_others)}."
            return True, detail
        return False, f"Fallo al iniciar el ambiente: {msg}"

    def stop_demo(self, env_id: str) -> Tuple[bool, str]:
        env = self.get_environment(env_id)
        if not env:
            return False, "Ambiente no encontrado"
        ok, msg = DockerService.compose_stop(env["compose_file"], env["project_name"])
        return ok, msg

    def _initialize_environment(self, target: Dict[str, Any], report=lambda step, label: None) -> Tuple[bool, str]:
        """
        Initializes an environment for the first time:
        1. Starts PostgreSQL and waits until healthy.
        2. Inserts 'system' administrator user in ICM.
        3. Starts ICM and waits until running.
        4. Grants 'User impersonation' and permissions to 'system'.
        5. Runs 'scaler-prepare' to create database schemas.
        """
        compose_file = target["compose_file"]
        env_file = target["env_file"]
        project_name = target["project_name"]
        version = target.get("version", "17.5-latest")

        # Fast-path: Check if scaler-prepare already succeeded in a prior run
        if target.get("enable_scaler", True):
            scaler_prep_container = f"{project_name}-scaler-prepare"
            code, out, _ = DockerService._run_cmd(f"docker inspect --format='{{{{.State.Status}}}}:{{{{.State.ExitCode}}}}' {scaler_prep_container}")
            if code == 0 and out.strip() == "exited:0":
                return True, "Ambiente ya preparado previamente con éxito."

        creds = ACRService.get_credentials(env_file)
        acr_reg = creds.get("ACR_REGISTRY", "quadientdistribution.azurecr.io")
        lic_server = creds.get("CX_LIC_SERVER", "")

        # 1. Start postgres
        report(1, "Iniciando PostgreSQL")
        ok, msg = DockerService.compose_up(compose_file, env_file, project_name, services=["postgres"])
        if not ok:
            return False, f"Error iniciando PostgreSQL: {msg}"

        # Wait for PostgreSQL to become healthy
        pg_container = f"{project_name}-postgres"
        healthy = False
        for _ in range(30):
            code, out, _ = DockerService._run_cmd(f"docker inspect --format='{{{{.State.Health.Status}}}}' {pg_container}")
            if code == 0 and out.strip() == "healthy":
                healthy = True
                break
            time.sleep(1)

        if not healthy:
            return False, "PostgreSQL no alcanzó estado saludable a tiempo."

        # 1.1 Ensure databases exist in PostgreSQL (idempotently)
        init_sql = (
            "SELECT 'CREATE DATABASE scaler_db' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'scaler_db')\\gexec\n"
            "SELECT 'CREATE DATABASE icm_db' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'icm_db')\\gexec\n"
            "SELECT 'CREATE DATABASE interactive_db' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'interactive_db')\\gexec\n"
            "GRANT ALL PRIVILEGES ON DATABASE scaler_db TO scaler;\n"
            "GRANT ALL PRIVILEGES ON DATABASE icm_db TO scaler;\n"
            "GRANT ALL PRIVILEGES ON DATABASE interactive_db TO scaler;\n"
        )
        DockerService._run_cmd(f"docker exec -i {pg_container} psql -U scaler -d postgres", input_data=init_sql)

        # 1.2 Populate Demo Mode volume if enabled
        if target.get("demo_mode"):
            ok_demo, msg_demo = self._ensure_demo_mode_volume(target)
            if not ok_demo:
                return False, msg_demo

        # 2. Insert admin 'system' into ICM
        report(2, "Creando usuario administrador en ICM")
        net_name = f"{project_name}_default"
        insert_cmd = (
            f"docker run --rm --network {net_name} "
            f"-e CX_LICENSE=cl -e {shlex.quote('CX_LIC_SERVER=' + lic_server)} "
            f"-e DB_TYPE=PostgreSQL -e DB_HOST=postgres -e DB_PORT=5432 "
            f"-e DB_NAME=icm_db -e DB_USER=scaler -e DB_PASS=scalerpassword123 "
            f"-e ADD_PARAMS='-insertadminname system -insertadminpassword Password12345*' "
            f"{shlex.quote(f'{acr_reg}/flex/icm:{version}')} InspireICM"
        )
        DockerService._run_cmd(insert_cmd, timeout=60)

        # 3. Start ICM service
        report(3, "Iniciando ICM")
        ok, msg = DockerService.compose_up(compose_file, env_file, project_name, services=["icm"])
        if not ok:
            return False, f"Error iniciando ICM: {msg}"

        # Wait for ICM container to be in running state
        icm_container = f"{project_name}-icm"
        for _ in range(20):
            code, out, _ = DockerService._run_cmd(f"docker inspect --format='{{{{.State.Running}}}}' {icm_container}")
            if code == 0 and out.strip() == "true":
                break
            time.sleep(1)

        # Give ICM a few seconds to initialize
        time.sleep(6)

        # 4. Grant impersonation permissions via grant_impersonation.java
        report(4, "Asignando permisos en ICM")
        grant_script = os.path.join(self.base_dir, "grant_impersonation.java")
        if os.path.exists(grant_script):
            with open(grant_script, "r", encoding="utf-8") as f:
                java_code = f.read()
            grant_cmd = (
                f"docker run -i --rm --network {net_name} "
                f"--entrypoint /bin/bash {shlex.quote(f'{acr_reg}/flex/scaler:{version}')} "
                f"-c \"cat > /tmp/grant_impersonation.java && java -cp '/opt/InspireScalerInstaller/lib/*:/opt/InspireScalerInstaller/scaler-conductor.jar' "
                f"/tmp/grant_impersonation.java icm 30353 system 'Password12345*'\""
            )
            granted = False
            err_msg = ""
            for attempt in range(5):
                code, out, err = DockerService._run_cmd(grant_cmd, timeout=60, input_data=java_code)
                if code == 0:
                    granted = True
                    break
                err_msg = err or out
                time.sleep(3)
            if not granted:
                return False, f"Error al asignar permisos a usuario 'system' en ICM: {err_msg}"

        # 5. Run scaler-prepare (if scaler is enabled)
        if target.get("enable_scaler", True):
            report(5, "Preparando bases de datos de Scaler (puede tardar varios minutos)")
            ok, msg = DockerService.compose_up(compose_file, env_file, project_name, services=["scaler-prepare"])
            if not ok:
                return False, f"Error iniciando scaler-prepare: {msg}"

            # Wait for scaler-prepare to complete
            scaler_prep_container = f"{project_name}-scaler-prepare"
            prep_success = False
            for _ in range(120):
                code, out, _ = DockerService._run_cmd(f"docker inspect --format='{{{{.State.Status}}}}:{{{{.State.ExitCode}}}}' {scaler_prep_container}")
                if code == 0:
                    parts = out.strip().split(":")
                    status = parts[0]
                    exit_code = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else -1
                    if status == "exited":
                        if exit_code == 0:
                            prep_success = True
                            break
                        else:
                            prep_logs = DockerService.container_logs(scaler_prep_container, tail=50)
                            return False, f"scaler-prepare falló con código {exit_code}: {prep_logs}"
                time.sleep(2)

            if not prep_success:
                return False, "scaler-prepare no completó en el tiempo esperado (timeout)."

        return True, "Ambiente inicializado correctamente"

    def _render_compose_template(
        self,
        env_id: str,
        project_name: str,
        ports: Dict[str, int],
        version: str,
        demo_mode: bool = False,
        target_dir: Optional[str] = None,
        custom_storage_dir: Optional[str] = None,
        enable_interactive: bool = True,
        enable_scaler: bool = True,
        scaler_sharedfolder: str = "",
        scaler_jobs_dir: str = "",
        demo_mode_dir: str = "",
        enable_kafka: bool = False,
        use_cases: Optional[List[str]] = None,
        enable_ftp: bool = False,
        interactive_allowed_dir: str = DEFAULT_INTERACTIVE_ALLOWED_DIR
    ) -> str:
        """Renders isolated docker-compose.yml for an environment sandbox with explicit named volumes."""
        p_inter = ports.get("interactive", 30701)
        p_scaler = ports.get("scaler", 30600)
        p_scaler_ips = ports.get("scaler_ips", 30354)
        p_icm = ports.get("icm", 30353)
        p_pg = ports.get("postgres", 5432)
        p_kafka = ports.get("kafka", 9092)
        p_use_cases = ports.get("use_cases", 3000)
        p_ftp = ports.get("ftp", 2121)
        p_ftp_pasv_min = ports.get("ftp_pasv_min", 21100)
        p_ftp_pasv_max = ports.get("ftp_pasv_max", 21105)

        # Build services section
        services = []

        # 1. PostgreSQL (Mandatory)
        services.append(f"""  postgres:
    image: postgres:15-alpine
    container_name: {project_name}-postgres
    environment:
      POSTGRES_DB: postgres
      POSTGRES_USER: scaler
      POSTGRES_PASSWORD: scalerpassword123
    ports:
      - "{p_pg}:5432"
    volumes:
      - pgdata_{env_id}:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U scaler -d postgres"]
      interval: 3s
      timeout: 3s
      retries: 10""")

        # 2. ICM (Mandatory)
        services.append(f"""  icm:
    image: ${{ACR_REGISTRY:-quadientdistribution.azurecr.io}}/flex/icm:${{INSPIRE_VERSION:-{version}}}
    container_name: {project_name}-icm
    depends_on:
      postgres:
        condition: service_healthy
    env_file:
      - .env
    environment:
      CX_LICENSE: cl
      DB_TYPE: PostgreSQL
      DB_HOST: postgres
      DB_PORT: 5432
      DB_NAME: icm_db
      DB_USER: scaler
      DB_PASS: scalerpassword123
    ports:
      - "{p_icm}:30353"
    volumes:
      - icmdata_{env_id}:/opt/Quadient/Inspire-Designer-data/icm""")

        # 3. Scaler Stack (Optional)
        if enable_scaler:
            services.append(f"""  scaler-prepare:
    image: ${{ACR_REGISTRY:-quadientdistribution.azurecr.io}}/flex/scaler:${{INSPIRE_VERSION:-{version}}}
    container_name: {project_name}-scaler-prepare
    restart: "no"
    depends_on:
      postgres:
        condition: service_healthy
      icm:
        condition: service_started
    env_file:
      - .env
    environment:
      TYPE: prepare
      DB_TYPE: postgresql
      DB_HOST: postgres
      DB_PORT: 5432
      DB_NAME: scaler_db
      DB_USER: scaler
      DB_PASS: scalerpassword123
      ICM_HOST: icm
      ICM_PORT: 30353
      ICM_USER: system
      ICM_PASS: "Password12345*"
      ICM_API_AUTHENTICATION_GROUP: "Administrators"
      CX_LICENSE: cl

  scaler:
    image: ${{ACR_REGISTRY:-quadientdistribution.azurecr.io}}/flex/scaler:${{INSPIRE_VERSION:-{version}}}
    container_name: {project_name}-scaler
    depends_on:
      scaler-prepare:
        condition: service_completed_successfully
      postgres:
        condition: service_healthy
      icm:
        condition: service_started
    env_file:
      - .env
    environment:
      TYPE: run
      DB_TYPE: postgresql
      DB_HOST: postgres
      DB_PORT: 5432
      DB_NAME: scaler_db
      DB_USER: scaler
      DB_PASS: scalerpassword123
      ICM_HOST: icm
      ICM_PORT: 30353
      ICM_USER: system
      ICM_PASS: "Password12345*"
      CX_LICENSE: cl
    ports:
      - "{p_scaler}:30600"
      - "{p_scaler_ips}:30354"
    volumes:
      - sharedfolder_{env_id}:/sharedfolder
      - jobsdir_{env_id}:/opt/scalerSharedFolder

  ips:
    image: ${{ACR_REGISTRY:-quadientdistribution.azurecr.io}}/flex/ips:${{INSPIRE_VERSION:-{version}}}
    container_name: {project_name}-ips
    network_mode: "service:scaler"
    depends_on:
      - scaler
    volumes:
      - sharedfolder_{env_id}:/sharedfolder
      - jobsdir_{env_id}:/opt/scalerSharedFolder
    env_file:
      - .env
    environment:
      CX_LICENSE: cl
      ICM_HOST: icm
      ICM_PORT: 30353
      ICM_USER: system
      ICM_PASS: "Password12345*" """)

        # 4. Interactive Stack (Optional)
        if enable_interactive:
            interactive_volumes = [
                f"filestore_{env_id}:/opt/QuadientInteractive/stores/filestore/workingDirectory"
            ]
            if demo_mode:
                interactive_volumes.append(f"demomode_{env_id}:/opt/QuadientInteractive/config/demo-mode:ro")
            interactive_volumes_block = "    volumes:\n" + "\n".join(f"      - {v}" for v in interactive_volumes)

            scaler_dep_str = "\n      scaler:\n        condition: service_started" if enable_scaler else ""
            scaler_prep_env = '      SCALER_URL: "http://scaler:30600"\n      SCALER_USER: system\n      SCALER_PASS: "Password12345*"' if enable_scaler else '      SCALER_URL: ""'
            scaler_run_env = '      SCALER_URL: "http://scaler:30600"\n      SCALER_USER: system\n      SCALER_PASS: "Password12345*"' if enable_scaler else '      SCALER_URL: ""'

            services.append(f"""  interactive-prepare:
    image: ${{ACR_REGISTRY:-quadientdistribution.azurecr.io}}/flex/interactive:${{INSPIRE_VERSION:-{version}}}
    container_name: {project_name}-interactive-prepare
    restart: "no"
    depends_on:
      postgres:
        condition: service_healthy
      icm:
        condition: service_started{scaler_dep_str}
    env_file:
      - .env
    environment:
      TYPE: setup
      EULA_ACCEPTED: "true"
      PRODUCTION_ENVIRONMENT: "false"
      CX_LICENSE: cl
      USE_HTTP: "true"
      APPLICATION_URL: "http://localhost:{p_inter}/interactive"
      ICM_ROOT: "icm://Interactive/"
      ICM_PORT: 30353
      ICM_HOST: icm
      ICM_HOST_SECOND: icm
      ICM_PORT_SECOND: 30353
      ICM_HOST2: icm
      ICM_PORT2: 30353
      ICM_USER: system
      ICM_PASS: "Password12345*"
      GROO_ICM_USER: system
      GROO_ICM_PASS: "Password12345*"
      IPS_HOST: localhost
      IPS_PORT: 30354
      DB_TYPE: POSTGRESQL
      DB_NAME: interactive_db
      DB_HOST: postgres
      DB_PORT: 5432
      DB_USER: scaler
      DB_PASS: scalerpassword123
{scaler_prep_env}

  interactive:
    image: ${{ACR_REGISTRY:-quadientdistribution.azurecr.io}}/flex/interactive:${{INSPIRE_VERSION:-{version}}}
    container_name: {project_name}-interactive
    hostname: {project_name}-interactive
    extra_hosts:
      - "{project_name}-interactive:127.0.0.1"
    user: "0:0"
    depends_on:
      interactive-prepare:
        condition: service_completed_successfully
      postgres:
        condition: service_healthy
      icm:
        condition: service_started{scaler_dep_str}
    env_file:
      - .env
    environment:
      TYPE: run
      EULA_ACCEPTED: "true"
      CX_LICENSE: cl
      ICM_HOST: icm
      ICM_PORT: 30353
      ICM_HOST_SECOND: icm
      ICM_PORT_SECOND: 30353
      ICM_HOST2: icm
      ICM_PORT2: 30353
      ICM_USER: system
      ICM_PASS: "Password12345*"
      GROO_ICM_USER: system
      GROO_ICM_PASS: "Password12345*"
      ICM_ROOT: "icm://Interactive/"
      DB_TYPE: PostgreSql
      DB_HOST: postgres
      DB_PORT: 5432
      DB_NAME: interactive_db
      DB_USER: scaler
      DB_PASS: scalerpassword123
{scaler_run_env}
      IPS_HOST: localhost
      IPS_PORT: 30354
      ALLOW_DIRECTORIES: "{interactive_allowed_dir}"
      APPLICATION_URL: "http://localhost:{p_inter}/interactive"
    ports:
      - "{p_inter}:30701"
{interactive_volumes_block}

  interactive-ips:
    image: ${{ACR_REGISTRY:-quadientdistribution.azurecr.io}}/flex/ips:${{INSPIRE_VERSION:-{version}}}
    container_name: {project_name}-interactive-ips
    network_mode: "service:interactive"
    user: "0:0"
    depends_on:
      - interactive
    volumes:
      - filestore_{env_id}:/opt/QuadientInteractive/stores/filestore/workingDirectory
    env_file:
      - .env
    environment:
      CX_LICENSE: cl
      ICM_HOST: icm
      ICM_PORT: 30353
      ICM_USER: system
      ICM_PASS: "Password12345*" """)

        # 5. Kafka broker (Optional)
        if enable_kafka:
            services.append(f"""  kafka:
    image: apache/kafka:latest
    container_name: {project_name}-kafka
    environment:
      KAFKA_NODE_ID: 1
      KAFKA_PROCESS_ROLES: broker,controller
      KAFKA_LISTENERS: PLAINTEXT://0.0.0.0:9092,CONTROLLER://0.0.0.0:9093,EXTERNAL://0.0.0.0:29092
      KAFKA_ADVERTISED_LISTENERS: PLAINTEXT://kafka:9092,EXTERNAL://localhost:{p_kafka}
      KAFKA_CONTROLLER_LISTENER_NAMES: CONTROLLER
      KAFKA_LISTENER_SECURITY_PROTOCOL_MAP: CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT,EXTERNAL:PLAINTEXT
      KAFKA_CONTROLLER_QUORUM_VOTERS: 1@localhost:9093
      KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR: 1
      KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR: 1
      KAFKA_TRANSACTION_STATE_LOG_MIN_ISR: 1
      KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS: 0
      KAFKA_NUM_PARTITIONS: 1
    ports:
      - "{p_kafka}:29092" """)

        # 6. Use cases container (Optional): one service, one port, each case under /<id>/
        if use_cases:
            # Secrets travel in a side env file so they never land in the compose file
            if target_dir:
                self._write_use_cases_env(target_dir, use_cases)
            kafka_env = f'\n      KAFKA_BOOTSTRAP_SERVERS: "{project_name}-kafka:9092"' if enable_kafka else ""
            depends = "\n    depends_on:\n      - kafka" if enable_kafka else ""
            # Scaler connectors created before the merge still post to http://push-inbox:3000
            aliases = "\n    networks:\n      default:\n        aliases:\n          - push-inbox" if "push-inbox" in use_cases else ""
            # The AI document wizard leaves its sample data in Scaler's shared folder, where Designer (on this
            # computer or in a VM that shares the folder) reads it; AI_SHARED_HOST_DIR is that folder on the host
            shared = ""
            # /app/data keeps what the cases save (the AI wizard's form library and Scaler endpoint)
            uc_volumes = f"\n    volumes:\n      - usecasesdata_{env_id}:/app/data"
            if enable_scaler:
                shared_host = scaler_sharedfolder or (f"{custom_storage_dir}/sharedfolder" if custom_storage_dir
                                                      else f"/var/lib/docker/volumes/{project_name}_sharedfolder_{env_id}/_data")
                shared = f'\n      AI_SHARED_HOST_DIR: "{shared_host}"'
                uc_volumes += f"\n      - sharedfolder_{env_id}:/sharedfolder"
            # Not published to any registry: built from the sources bundled in the manager image,
            # rebuilt on every start so an upgraded manager never runs stale use cases
            services.append(f"""  use-cases:
    image: inspire-use-cases:latest
    build:
      context: "{self.use_cases_dir}"
    pull_policy: build
    container_name: {project_name}-use-cases{depends}
    env_file:
      - use-cases.env
    environment:
      PORT: 3000
      ENABLED_CASES: "{','.join(use_cases)}"{kafka_env}{shared}{uc_volumes}{aliases}
    extra_hosts:
      # Inspire Designer's MCP server publishes its port on this computer
      - "host.docker.internal:host-gateway"
    ports:
      - "{p_use_cases}:3000" """)

        # 7. FTP Server (Optional)
        if enable_ftp:
            services.append(f"""  ftp:
    image: fauria/vsftpd:latest
    container_name: {project_name}-ftp
    environment:
      FTP_USER: system
      FTP_PASS: "Password12345*"
      PASV_MIN_PORT: {p_ftp_pasv_min}
      PASV_MAX_PORT: {p_ftp_pasv_max}
      PASV_MIN: {p_ftp_pasv_min}
      PASV_MAX: {p_ftp_pasv_max}
      PASV_ENABLE: "YES"
      PASV_ADDRESS: ${{FTP_PASV_ADDRESS:-127.0.0.1}}
      PASV_PROMISCUOUS: "YES"
      PORT_PROMISCUOUS: "YES"
      REVERSE_LOOKUP_ENABLE: "NO"
    ports:
      - "0.0.0.0:{p_ftp}:21"
      - "0.0.0.0:{p_ftp_pasv_min}-{p_ftp_pasv_max}:{p_ftp_pasv_min}-{p_ftp_pasv_max}"
    volumes:
      - ftpdata_{env_id}:/home/vsftpd/system""")

        # Volumes section
        vol_lines = ["volumes:"]
        if custom_storage_dir:
            vol_lines.append(f"""  pgdata_{env_id}:
    name: {project_name}_pgdata_{env_id}
    driver: local
    driver_opts:
      type: none
      o: bind
      device: "{custom_storage_dir}/pgdata"
  icmdata_{env_id}:
    name: {project_name}_icmdata_{env_id}
    driver: local
    driver_opts:
      type: none
      o: bind
      device: "{custom_storage_dir}/icmdata" """)
            if enable_interactive:
                vol_lines.append(f"""  filestore_{env_id}:
    name: {project_name}_filestore_{env_id}
    driver: local
    driver_opts:
      type: none
      o: bind
      device: "{custom_storage_dir}/filestore" """)
                if demo_mode:
                    vol_lines.append(f"""  demomode_{env_id}:
    name: {project_name}_demomode_{env_id}
    driver: local
    driver_opts:
      type: none
      o: bind
      device: "{demo_mode_dir or f'{custom_storage_dir}/demomode'}" """)
            if enable_scaler:
                share_target = scaler_sharedfolder if scaler_sharedfolder else f"{custom_storage_dir}/sharedfolder"
                vol_lines.append(f"""  sharedfolder_{env_id}:
    name: {project_name}_sharedfolder_{env_id}
    driver: local
    driver_opts:
      type: none
      o: bind
      device: "{share_target}" """)
                jobs_target = scaler_jobs_dir if scaler_jobs_dir else f"{custom_storage_dir}/jobsdir"
                vol_lines.append(f"""  jobsdir_{env_id}:
    name: {project_name}_jobsdir_{env_id}
    driver: local
    driver_opts:
      type: none
      o: bind
      device: "{jobs_target}" """)
            if enable_ftp:
                vol_lines.append(f"""  ftpdata_{env_id}:
    name: {project_name}_ftpdata_{env_id}""")
        else:
            vol_lines.append(f"""  pgdata_{env_id}:
    name: {project_name}_pgdata_{env_id}
  icmdata_{env_id}:
    name: {project_name}_icmdata_{env_id}""")
            if enable_interactive:
                vol_lines.append(f"""  filestore_{env_id}:
    name: {project_name}_filestore_{env_id}""")
                if demo_mode and demo_mode_dir:
                    vol_lines.append(f"""  demomode_{env_id}:
    name: {project_name}_demomode_{env_id}
    driver: local
    driver_opts:
      type: none
      o: bind
      device: "{demo_mode_dir}" """)
                elif demo_mode:
                    vol_lines.append(f"""  demomode_{env_id}:
    name: {project_name}_demomode_{env_id}""")
            if enable_scaler:
                if scaler_sharedfolder:
                    vol_lines.append(f"""  sharedfolder_{env_id}:
    name: {project_name}_sharedfolder_{env_id}
    driver: local
    driver_opts:
      type: none
      o: bind
      device: "{scaler_sharedfolder}" """)
                else:
                    vol_lines.append(f"""  sharedfolder_{env_id}:
    name: {project_name}_sharedfolder_{env_id}""")

                if scaler_jobs_dir:
                    vol_lines.append(f"""  jobsdir_{env_id}:
    name: {project_name}_jobsdir_{env_id}
    driver: local
    driver_opts:
      type: none
      o: bind
      device: "{scaler_jobs_dir}" """)
                else:
                    vol_lines.append(f"""  jobsdir_{env_id}:
    name: {project_name}_jobsdir_{env_id}""")
            if enable_ftp:
                vol_lines.append(f"""  ftpdata_{env_id}:
    name: {project_name}_ftpdata_{env_id}""")

        if use_cases:
            vol_lines.append(f"""  usecasesdata_{env_id}:
    name: {project_name}_usecasesdata_{env_id}""")

        # Native Docker on SELinux hosts (Fedora/RHEL) blocks access to bind-mounted
        # host folders; disable labeling like the manager itself does.
        services = [
            re.sub(r"^(    container_name: .*)$", r"\1\n    security_opt:\n      - label=disable", s, flags=re.M)
            for s in services
        ]

        return "services:\n" + "\n\n".join(services) + "\n\n" + "\n".join(vol_lines) + "\n"
