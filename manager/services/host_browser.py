"""
Folder picker for the fields that take a folder of this computer (custom volumes, Scaler and demo mode folders).

The Studio runs in a container and does not see the computer's disks: it lists a folder through a throwaway alpine
container that mounts it read-only. The paths are the ones Docker itself sees, which is what those fields need:
Docker binds the environment's volumes to them. On Linux that is the computer's own file system; on Docker Desktop it
is its VM, where the Windows drives are under /mnt/<letter> (seen with Docker Desktop 4.x on WSL 2; Docker refuses
C:/... sources) and macOS shares /Users.

--mount (never -v) so a folder that does not exist is an error instead of being created by Docker.
"""
import re
import shlex
import time
from typing import Any, Dict, List, Optional, Tuple

from .docker_service import DockerService

WINDOWS_DRIVES = "/mnt"
# Characters --mount cannot take unquoted (it is a comma-separated list) or that do not belong in a folder path
_BAD_PATH = re.compile(r"[,\"'\n\r\x00$`\\]")
_FOLDER_NAME = re.compile(r"^[^/\\:*?\"<>|\x00-\x1f]{1,100}$")

_LIST_SCRIPT = 'cd /d && for f in * .[!.]* ..?*; do [ -d "$f" ] && printf "%s\\n" "$f"; done; exit 0'


class HostBrowser:
    def __init__(self):
        self._platform: Tuple[float, str] = (0.0, "")

    def platform(self) -> str:
        """linux (Docker on this computer), windows or mac (Docker Desktop's VM)."""
        cached_at, value = self._platform
        if value and time.time() - cached_at < 600:
            return value
        code, out, _ = DockerService._run_cmd("docker info --format '{{.OperatingSystem}}|{{.KernelVersion}}'", timeout=15)
        value = "linux"
        if code == 0 and "docker desktop" in out.lower():
            value = "windows" if re.search(r"microsoft|wsl", out, re.I) else "mac"
        self._platform = (time.time(), value)
        return value

    @staticmethod
    def _clean(path: str) -> Optional[str]:
        """An absolute path without . or .. segments, or None when it cannot be used."""
        path = (path or "").strip()
        if not path.startswith("/") or _BAD_PATH.search(path):
            return None
        parts = [p for p in path.split("/") if p and p != "."]
        if ".." in parts:
            return None
        return "/" + "/".join(parts)

    @staticmethod
    def _parent(path: str) -> Optional[str]:
        if path == "/":
            return None
        return path.rsplit("/", 1)[0] or "/"

    def _ls(self, path: str) -> Tuple[bool, List[str], str]:
        code, out, err = DockerService._run_cmd(
            f"docker run --rm --security-opt label=disable "
            f"--mount {shlex.quote(f'type=bind,src={path},dst=/d,readonly')} alpine sh -c {shlex.quote(_LIST_SCRIPT)}",
            timeout=40)
        if code != 0:
            return False, [], err or out
        return True, sorted((l for l in out.splitlines() if l), key=str.lower), ""

    def roots(self) -> List[Dict[str, str]]:
        """Shortcuts: the drives on Windows, the usual places elsewhere."""
        plat = self.platform()
        if plat == "windows":
            ok, drives, _ = self._ls(WINDOWS_DRIVES)
            letters = [d for d in drives if re.fullmatch(r"[a-zA-Z]", d)] if ok else []
            return [{"label": f"{d.upper()}:", "path": f"{WINDOWS_DRIVES}/{d}"} for d in letters] or \
                [{"label": "C:", "path": f"{WINDOWS_DRIVES}/c"}]
        if plat == "mac":
            return [{"label": "/Users", "path": "/Users"}, {"label": "/Volumes", "path": "/Volumes"}]
        return [{"label": "/home", "path": "/home"}, {"label": "/mnt", "path": "/mnt"},
                {"label": "/media", "path": "/media"}, {"label": "/opt", "path": "/opt"}, {"label": "/", "path": "/"}]

    def default_path(self) -> str:
        plat = self.platform()
        if plat == "windows":
            return f"{WINDOWS_DRIVES}/c/Users"
        return "/Users" if plat == "mac" else "/home"

    def display(self, path: str) -> str:
        """How people know the folder: C:\\Users\\ana for a Windows drive, the path itself elsewhere."""
        m = re.match(rf"^{re.escape(WINDOWS_DRIVES)}/([a-zA-Z])(/.*)?$", path)
        if not m or self.platform() != "windows":
            return path
        return f"{m.group(1).upper()}:" + (m.group(2) or "/").replace("/", "\\")

    def list_dir(self, path: str = "") -> Tuple[bool, str, Dict[str, Any]]:
        """The subfolders of path (default: the user folders). A folder that does not exist falls back to its nearest
        existing parent, so a field with a folder still to be created opens next to it."""
        path = (path or "").strip()
        # A field may hold a Windows path (C:\Inspire): on Docker Desktop that drive is under WINDOWS_DRIVES
        drive = re.match(r"^([a-zA-Z]):[\\/]?(.*)$", path)
        if drive:
            path = f"{WINDOWS_DRIVES}/{drive.group(1).lower()}/" + drive.group(2).replace("\\", "/")
        wanted = self._clean(path) if path else self.default_path()
        if not wanted:
            return False, "Ruta no válida: escribe una ruta absoluta, como /home/usuario/demos.", {}
        current: Optional[str] = wanted
        while current:
            ok, dirs, err = self._ls(current)
            if ok:
                return True, "", {"path": current, "display": self.display(current), "parent": self._parent(current),
                                  "dirs": dirs, "requested": wanted, "roots": self.roots(), "platform": self.platform()}
            if "no such file" not in err.lower() and "not exist" not in err.lower() and "not a directory" not in err.lower():
                return False, f"No se pudo leer la carpeta {current}: {err[:200]}", {}
            current = self._parent(current)
        return False, f"No se pudo leer la carpeta {wanted}", {}

    def make_dir(self, parent: str, name: str) -> Tuple[bool, str, Optional[str]]:
        """Creates parent/name, owned like its parent (the container runs as root)."""
        parent_path = self._clean(parent)
        name = (name or "").strip()
        if not parent_path:
            return False, "Ruta no válida", None
        if not _FOLDER_NAME.match(name) or name in (".", "..") or _BAD_PATH.search(name):
            return False, "Nombre de carpeta no válido", None
        script = f'mkdir /d/{shlex.quote(name)} && chown "$(stat -c %u:%g /d)" /d/{shlex.quote(name)}'
        code, out, err = DockerService._run_cmd(
            f"docker run --rm --security-opt label=disable "
            f"--mount {shlex.quote(f'type=bind,src={parent_path},dst=/d')} alpine sh -c {shlex.quote(script)}",
            timeout=40)
        if code != 0:
            detail = err or out
            if "exists" in detail.lower():
                return False, f"Ya existe la carpeta {name}", None
            return False, f"No se pudo crear la carpeta: {detail[:200]}", None
        return True, "Carpeta creada", (parent_path.rstrip("/") + "/" + name)
