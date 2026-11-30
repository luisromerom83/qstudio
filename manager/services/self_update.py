"""Studio self-update: compares the Studio's own image with the one published on Docker Hub and, on request,
replaces its container with one from the new image, with the same name, ports, volumes, labels and network.

A container can't recreate itself while it runs, so a short-lived helper container (the new image, with the
Docker socket) stops the Studio, starts the new one and, if that fails, brings the previous one back. The helper
writes what it did to the Studio's data volume, so the new Studio can show it."""
import http.client
import json
import os
import socket
import re
import shlex
import threading
import time
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from manager.services.docker_service import DockerService

CHECK_TTL = 15 * 60
LOG_NAME = "studio-update.log"
HELPER_NAME = "studio-updater"
DATA_MOUNT = "/app/manager/data"
MANIFEST_TYPES = ", ".join([
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
])


VERSION_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "VERSION")


def studio_version() -> str:
    """Studio version from the VERSION file at the repository root (copied into the image)."""
    try:
        with open(VERSION_FILE) as f:
            return f.read().strip()
    except OSError:
        return ""


class SelfUpdateService:
    def __init__(self, data_dir: str):
        self.data_dir = data_dir
        self._cache: Optional[Tuple[float, Dict[str, Any]]] = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ own container
    @staticmethod
    def _own_container_id() -> Optional[str]:
        """The id of the container this process runs in (hostname, or the id in the container's mounts)."""
        try:
            with open("/proc/self/mountinfo") as f:
                m = re.search(r"/containers/([0-9a-f]{64})/", f.read())
                if m:
                    return m.group(1)
        except OSError:
            pass
        host = os.environ.get("HOSTNAME", "")
        return host if re.fullmatch(r"[0-9a-f]{12,64}", host) else None

    @staticmethod
    def _inspect(kind: str, ref: str) -> Optional[Dict[str, Any]]:
        code, out, _ = DockerService._run_cmd(f"docker {kind} inspect {shlex.quote(ref)}", timeout=15)
        if code != 0 or not out:
            return None
        try:
            data = json.loads(out)
            return data[0] if data else None
        except (ValueError, IndexError):
            return None

    # ------------------------------------------------------------------ registry
    @staticmethod
    def _parse_ref(ref: str) -> Optional[Tuple[str, str]]:
        """Docker Hub repository and tag of an image reference; None for other registries or digests."""
        if "@" in ref:
            return None
        name, _, tag = ref.rpartition(":")
        if not name or "/" in tag:
            name, tag = ref, "latest"
        first = name.split("/")[0]
        if "." in first or ":" in first or first == "localhost":
            if first not in ("docker.io", "index.docker.io", "registry-1.docker.io"):
                return None
            name = name.split("/", 1)[1]
        if "/" not in name:
            name = f"library/{name}"
        return name, tag

    @staticmethod
    def _remote_digests(repo: str, tag: str) -> Tuple[str, set]:
        """Digest of the published tag and every digest it covers (an index and the manifest of each platform)."""
        token_url = f"https://auth.docker.io/token?service=registry.docker.io&scope=repository:{repo}:pull"
        with urllib.request.urlopen(token_url, timeout=10) as res:
            token = json.load(res)["token"]
        req = urllib.request.Request(
            f"https://registry-1.docker.io/v2/{repo}/manifests/{tag}",
            headers={"Authorization": f"Bearer {token}", "Accept": MANIFEST_TYPES})
        with urllib.request.urlopen(req, timeout=10) as res:
            digest = res.headers.get("Docker-Content-Digest", "")
            body = json.load(res)
        if not digest.startswith("sha256:"):
            raise RuntimeError("Docker Hub no devolvió el digest de la imagen")
        return digest, {digest} | {m.get("digest") for m in body.get("manifests") or [] if m.get("digest")}

    @staticmethod
    def _daemon_digest(repo: str, tag: str) -> str:
        """Published digest asked through the Docker daemon (GET /distribution): it uses Docker's own proxy and
        certificates, so it works behind corporate proxies that inspect HTTPS, where Python's TLS check fails."""
        class UnixConnection(http.client.HTTPConnection):
            def connect(self):
                self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.sock.settimeout(30)
                self.sock.connect("/var/run/docker.sock")
        conn = UnixConnection("localhost")
        try:
            conn.request("GET", f"/distribution/docker.io/{repo}:{tag}/json")
            res = conn.getresponse()
            body = res.read().decode("utf-8", "replace")
        finally:
            conn.close()
        if res.status != 200:
            try:
                body = json.loads(body).get("message", body)
            except ValueError:
                pass
            raise RuntimeError(body.strip() or f"HTTP {res.status}")
        digest = (json.loads(body).get("Descriptor") or {}).get("digest", "")
        if not digest.startswith("sha256:"):
            raise RuntimeError("Docker Hub no devolvió el digest de la imagen")
        return digest

    def _published(self, repo: str, tag: str, container: Dict[str, Any]) -> Tuple[str, set]:
        """Published digest and the local digests that mean "this is it": the index itself and, when that image
        is already here, the manifest of the container's platform (what the containerd store records)."""
        try:
            digest = self._daemon_digest(repo, tag)
        except Exception as daemon_err:
            try:
                return self._remote_digests(repo, tag)
            except Exception:
                raise daemon_err
        covered = {digest}
        platform = (container.get("ImageManifestDescriptor") or {}).get("platform") or {}
        ref = shlex.quote(f"{repo.removeprefix('library/')}@{digest}")
        cmds = [f"docker image inspect --format '{{{{.Id}}}}' {ref}"]
        if platform.get("os") and platform.get("architecture"):
            plat = "/".join(x for x in (platform["os"], platform["architecture"], platform.get("variant")) if x)
            cmds.append(f"docker image inspect --platform {shlex.quote(plat)} --format '{{{{.Id}}}}' {ref}")
        for cmd in cmds:
            code, out, _ = DockerService._run_cmd(cmd, timeout=15)
            if code == 0 and out.strip().startswith("sha256:"):
                covered.add(out.strip())
        return digest, covered

    def _local_digests(self, container: Dict[str, Any]) -> Tuple[set, Dict[str, Any]]:
        """Digests that identify the image the container runs: the registry digests of its image and, with the
        containerd image store (Docker Desktop's default), the manifest of its platform."""
        image = self._inspect("image", container["Image"]) or {}
        digests = {d.split("@", 1)[1] for d in image.get("RepoDigests") or [] if "@" in d}
        desc = container.get("ImageManifestDescriptor") or {}
        if str(desc.get("digest", "")).startswith("sha256:"):
            digests.add(desc["digest"])
        if str(container.get("Image", "")).startswith("sha256:"):
            digests.add(container["Image"])
        return digests, image

    # ------------------------------------------------------------------ status
    def status(self, force: bool = False) -> Dict[str, Any]:
        with self._lock:
            if not force and self._cache and time.time() - self._cache[0] < CHECK_TTL:
                result = dict(self._cache[1])
            else:
                result = self._check()
                self._cache = (time.time(), result)
        result["last_update"] = self._last_log()
        result["version"] = studio_version()
        return result

    def _check(self) -> Dict[str, Any]:
        cid = self._own_container_id()
        container = self._inspect("container", cid) if cid else None
        if not container:
            return {"supported": False, "reason": "not_container"}
        ref = container["Config"]["Image"]
        parsed = self._parse_ref(ref)
        local, image = self._local_digests(container)
        info = {"supported": bool(parsed), "image": ref, "container": container["Name"].lstrip("/"),
                "build": os.environ.get("STUDIO_BUILD", ""),
                "created": image.get("Created", "") or container.get("Created", ""),
                "local_digest": sorted(local)[0] if local else ""}
        if not parsed:
            info["reason"] = "registry"
            return info
        try:
            remote, covered = self._published(*parsed, container)
        except Exception as e:  # network, rate limit, private repo
            info.update(available=None, error=str(e))
            return info
        info["remote_digest"] = remote
        if local & covered:
            info["local_digest"] = remote
            info["available"] = False
        elif local:
            info["available"] = True
        else:
            # An image built on this computer has no registry digest: nothing to compare with
            info.update(available=None, reason="local_build")
        return info

    def _last_log(self) -> Optional[Dict[str, Any]]:
        path = os.path.join(self.data_dir, LOG_NAME)
        try:
            with open(path) as f:
                text = f.read()[-4000:]
            return {"at": os.path.getmtime(path), "ok": "STUDIO_UPDATE_OK" in text, "log": text}
        except OSError:
            return None

    # ------------------------------------------------------------------ update
    @staticmethod
    def _run_args(c: Dict[str, Any], image_cfg: Dict[str, Any]) -> List[str]:
        """docker run arguments that recreate container `c` (its image's own env and labels are left to the image)."""
        hc, cfg = c["HostConfig"], c["Config"]
        args = ["docker", "run", "-d", "--name", c["Name"].lstrip("/")]
        rp = hc.get("RestartPolicy") or {}
        if rp.get("Name") and rp["Name"] != "no":
            args += ["--restart", rp["Name"] + (f":{rp['MaximumRetryCount']}" if rp["Name"] == "on-failure" and rp.get("MaximumRetryCount") else "")]
        for port, binds in (hc.get("PortBindings") or {}).items():
            for b in binds or []:
                ip, hp = b.get("HostIp", ""), b.get("HostPort", "")
                host = f"[{ip}]" if ":" in ip else ip
                if hp:
                    args += ["-p", f"{host}:{hp}:{port}" if host else f"{hp}:{port}"]
                else:
                    args += ["-p", port]
        for m in c.get("Mounts") or []:
            src = m.get("Name") if m.get("Type") == "volume" else m.get("Source")
            if not src or m.get("Type") not in ("volume", "bind"):
                continue
            args += ["-v", f"{src}:{m['Destination']}" + ("" if m.get("RW", True) else ":ro")]
        image_env = set(image_cfg.get("Env") or [])
        for e in cfg.get("Env") or []:
            if e not in image_env:
                args += ["-e", e]
        image_labels = image_cfg.get("Labels") or {}
        for k, v in (cfg.get("Labels") or {}).items():
            if image_labels.get(k) != v:
                args += ["--label", f"{k}={v}"]
        for h in hc.get("ExtraHosts") or []:
            args += ["--add-host", h]
        for s in hc.get("SecurityOpt") or []:
            args += ["--security-opt", s]
        for cap in hc.get("CapAdd") or []:
            args += ["--cap-add", cap]
        if hc.get("Privileged"):
            args.append("--privileged")
        nets = (c.get("NetworkSettings") or {}).get("Networks") or {}
        mode = hc.get("NetworkMode") or ""
        if nets and mode not in ("default", "bridge") and not mode.startswith("container:"):
            name = mode if mode in nets else next(iter(nets))
            args += ["--network", name]
            for alias in nets[name].get("Aliases") or []:
                if not c["Id"].startswith(alias):
                    args += ["--network-alias", alias]
        elif mode == "host":
            args += ["--network", "host"]
        args.append(cfg["Image"])
        return args

    def start_update(self) -> Tuple[bool, str]:
        cid = self._own_container_id()
        c = self._inspect("container", cid) if cid else None
        if not c:
            return False, "El Studio no está corriendo en un contenedor: actualízalo con docker compose pull"
        ref = c["Config"]["Image"]
        data_vol = next((m for m in c.get("Mounts") or [] if m.get("Destination") == DATA_MOUNT), None)
        if not any(m.get("Destination") == "/var/run/docker.sock" for m in c.get("Mounts") or []):
            return False, "El contenedor del Studio no tiene montado /var/run/docker.sock"

        current = self._check()
        if current.get("available") is False:
            with self._lock:
                self._cache = None
            return False, "El Studio ya tiene la versión más reciente"
        code, out, err = DockerService._run_cmd(f"docker pull {shlex.quote(ref)}", timeout=900)
        if code != 0:
            return False, "No se pudo descargar la imagen nueva: " + (err or out)
        new_image = self._inspect("image", ref) or {}
        if new_image.get("Id") == c["Image"]:
            with self._lock:
                self._cache = None
            return False, "El Studio ya tiene la versión más reciente"

        name = c["Name"].lstrip("/")
        prev = f"{name}-prev"
        run = shlex.join(self._run_args(c, new_image.get("Config") or {}))
        q = shlex.quote
        log = f"/data/{LOG_NAME}" if data_vol else "/dev/null"
        script = f"""
exec > {log} 2>&1
echo "Actualizando {name} a {ref} - $(date -u +%FT%TZ)"
sleep 3
docker rm -f {q(prev)} >/dev/null 2>&1
docker stop -t 20 {q(name)} && docker rename {q(name)} {q(prev)} || {{ echo "No se pudo detener el Studio"; docker start {q(name)}; exit 1; }}
if {run}; then
  docker rm {q(prev)} >/dev/null
  docker rmi {q(c['Image'])} >/dev/null 2>&1
  echo STUDIO_UPDATE_OK
else
  echo "No se pudo crear el contenedor nuevo: se restaura el anterior"
  docker rm -f {q(name)} >/dev/null 2>&1
  docker rename {q(prev)} {q(name)} && docker start {q(name)}
  exit 1
fi
"""
        helper = ["docker", "run", "-d", "--rm", "--name", HELPER_NAME,
                  "-v", "/var/run/docker.sock:/var/run/docker.sock", "--entrypoint", "sh"]
        if data_vol:
            src = data_vol.get("Name") if data_vol.get("Type") == "volume" else data_vol.get("Source")
            helper += ["-v", f"{src}:/data"]
        helper += [new_image.get("Id") or ref, "-c", script]
        DockerService._run_cmd(f"docker rm -f {HELPER_NAME}", timeout=15)
        code, out, err = DockerService._run_cmd(shlex.join(helper), timeout=60)
        if code != 0:
            return False, "No se pudo iniciar la actualización: " + (err or out)
        return True, "Actualizando el Studio: se reiniciará en unos segundos"
