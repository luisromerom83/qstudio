"""
Connection checks for the AI document wizard: Google Gemini (builds the form and drives Designer) and the
Inspire Designer MCP server (builds the WFD and saves it to ICM); and the OAuth sign-in to the Quadient Cloud MCP
server (the wizard's cloud mode builds Content Author templates there).
"""
import base64
import hashlib
import json
import secrets
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

import requests

GEMINI_API = "https://generativelanguage.googleapis.com/v1beta"
MCP_PROTOCOL_VERSION = "2025-03-26"


class AIService:
    @staticmethod
    def test_gemini(api_key: str, model: str = "") -> Tuple[bool, str, List[str]]:
        """Lists the models the key can use to generate content. Returns (ok, message, model names)."""
        if not api_key:
            return False, "Falta la API key de Gemini", []
        try:
            resp = requests.get(f"{GEMINI_API}/models", params={"pageSize": 1000},
                                headers={"x-goog-api-key": api_key}, timeout=15)
        except requests.RequestException as e:
            return False, f"Error de conexión: {e}", []
        if resp.status_code != 200:
            try:
                detail = resp.json().get("error", {}).get("message") or resp.text
            except ValueError:
                detail = resp.text
            return False, f"Gemini rechazó la API key ({resp.status_code}): {detail[:180]}", []
        models = sorted(
            m["name"].split("/", 1)[-1] for m in resp.json().get("models", [])
            if "generateContent" in (m.get("supportedGenerationMethods") or []) and m.get("name"))
        if model and model not in models:
            return False, f"La API key es válida, pero el modelo {model} no está disponible para ella", models
        return True, (f"Gemini conectado con el modelo {model}" if model
                      else f"Gemini conectado: {len(models)} modelos disponibles"), models

    @staticmethod
    def _mcp_post(url: str, headers: Dict[str, str], payload: Dict[str, Any]) -> Tuple[requests.Response, Optional[Dict[str, Any]]]:
        """Posts one JSON-RPC message over the MCP streamable HTTP transport. The answer comes as plain JSON or
        as a server-sent event stream; returns the response and its JSON-RPC message (None for notifications)."""
        resp = requests.post(url, json=payload, headers=headers, timeout=20)
        if "id" not in payload or resp.status_code >= 400:
            return resp, None
        if resp.headers.get("Content-Type", "").startswith("text/event-stream"):
            for line in resp.text.splitlines():
                if line.startswith("data:"):
                    message = json.loads(line[5:].strip())
                    if message.get("id") == payload["id"]:
                        return resp, message
            return resp, None
        return resp, resp.json()

    @classmethod
    def test_mcp(cls, url: str, token: str = "") -> Tuple[bool, str, Dict[str, Any]]:
        """Opens an MCP session (initialize + tools/list), as Claude Code or the wizard would.
        Returns (ok, message, {server, version, tools})."""
        if not url:
            return False, "Falta la URL del servidor MCP", {}
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            resp, init = cls._mcp_post(url, headers, {
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": MCP_PROTOCOL_VERSION, "capabilities": {},
                           "clientInfo": {"name": "inspire-flex-studio", "version": "1.0"}}})
            if resp.status_code >= 400 or not init or "result" not in init:
                detail = (init or {}).get("error", {}).get("message") if init else resp.text[:180]
                return False, f"El servidor MCP respondió con un error ({resp.status_code}): {detail}", {}
            if resp.headers.get("Mcp-Session-Id"):
                headers["Mcp-Session-Id"] = resp.headers["Mcp-Session-Id"]
            cls._mcp_post(url, headers, {"jsonrpc": "2.0", "method": "notifications/initialized"})
            _, listed = cls._mcp_post(url, headers, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        except requests.ConnectionError:
            return False, f"No hay conexión con {url}: revisa que Designer esté abierto con el servidor MCP activo", {}
        except requests.Timeout:
            return False, f"El servidor MCP en {url} no respondió a tiempo", {}
        except (requests.RequestException, ValueError) as e:
            return False, f"Error de conexión: {e}", {}
        server = init["result"].get("serverInfo") or {}
        tools = [t.get("name") for t in ((listed or {}).get("result") or {}).get("tools", [])]
        info = {"server": server.get("name", ""), "version": server.get("version", ""), "tools": tools}
        if not tools:
            return False, f"Conectado a {info['server']} {info['version']}, pero no expone herramientas", info
        return True, f"Conectado a {info['server']} {info['version']}: {len(tools)} herramientas", info


class CloudAuthError(Exception):
    pass


class CloudAuth:
    """OAuth 2.1 authorization code flow with PKCE against a Quadient Cloud tenant, as an MCP client does: the
    authorization server metadata of <tenant>/.well-known, dynamic client registration (the client_id it returns
    carries the redirect URI, so nothing is kept on the server), then the code for tokens. The refresh token is what
    the Studio keeps; the wizard trades it for access tokens."""

    CLIENT_NAME = "Inspire Flex Studio"

    @staticmethod
    def _post(url: str, **kwargs) -> Dict[str, Any]:
        try:
            resp = requests.post(url, timeout=20, **kwargs)
        except requests.RequestException as e:
            raise CloudAuthError(f"Sin conexión con {url}: {e}")
        try:
            body = resp.json()
        except ValueError:
            body = {"error_description": resp.text[:200]}
        if resp.status_code >= 400:
            detail = body.get("error_description") or body.get("error") or body
            raise CloudAuthError(f"Quadient Cloud respondió {resp.status_code}: {detail}")
        return body

    @staticmethod
    def metadata(cloud_url: str) -> Dict[str, Any]:
        try:
            resp = requests.get(f"{cloud_url}/.well-known/oauth-authorization-server", timeout=15)
            meta = resp.json() if resp.status_code == 200 else None
        except (requests.RequestException, ValueError):
            meta = None
        if not meta or not meta.get("authorization_endpoint") or not meta.get("token_endpoint"):
            raise CloudAuthError(f"{cloud_url} no publica su servidor de OAuth: revisa la URL del tenant")
        return meta

    @classmethod
    def start(cls, cloud_url: str, redirect_uri: str) -> Tuple[str, Dict[str, str]]:
        """Registers the Studio for this redirect URI and returns (URL to send the browser to, state to keep for
        the callback)."""
        meta = cls.metadata(cloud_url)
        if not meta.get("registration_endpoint"):
            raise CloudAuthError("El tenant no permite registrar clientes de OAuth")
        client = cls._post(meta["registration_endpoint"], json={
            "client_name": cls.CLIENT_NAME, "redirect_uris": [redirect_uri],
            "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
            "token_endpoint_auth_method": "none", "scope": "*"})
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        state = secrets.token_urlsafe(24)
        url = meta["authorization_endpoint"] + "?" + urlencode({
            "response_type": "code", "client_id": client["client_id"], "redirect_uri": redirect_uri,
            "code_challenge": challenge, "code_challenge_method": "S256", "state": state, "scope": "*",
            "resource": f"{cloud_url}/mcp"})
        return url, {"state": state, "verifier": verifier, "client_id": client["client_id"],
                     "redirect_uri": redirect_uri, "cloud_url": cloud_url, "token_endpoint": meta["token_endpoint"]}

    @classmethod
    def finish(cls, pending: Dict[str, str], code: str) -> Dict[str, Any]:
        """Trades the code for tokens. Returns {refresh_token, access_token, expires_in}."""
        tokens = cls._post(pending["token_endpoint"], data={
            "grant_type": "authorization_code", "code": code, "redirect_uri": pending["redirect_uri"],
            "client_id": pending["client_id"], "code_verifier": pending["verifier"],
            "resource": f"{pending['cloud_url']}/mcp"})
        if not tokens.get("access_token"):
            raise CloudAuthError("Quadient Cloud no devolvió un token de acceso")
        if not tokens.get("refresh_token"):
            raise CloudAuthError("Quadient Cloud no devolvió un refresh token: el Studio no podría renovar la sesión")
        return tokens

    @staticmethod
    def account(cloud_url: str, access_token: str) -> str:
        """"<company> · <user>" from the MCP server's cloud_current_context tool ("" if it does not answer)."""
        url = f"{cloud_url}/mcp"
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                   "Authorization": f"Bearer {access_token}"}
        try:
            resp, init = AIService._mcp_post(url, headers, {
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": MCP_PROTOCOL_VERSION, "capabilities": {},
                           "clientInfo": {"name": "inspire-flex-studio", "version": "1.0"}}})
            if not init or "result" not in init:
                return ""
            if resp.headers.get("Mcp-Session-Id"):
                headers["Mcp-Session-Id"] = resp.headers["Mcp-Session-Id"]
            AIService._mcp_post(url, headers, {"jsonrpc": "2.0", "method": "notifications/initialized"})
            _, answer = AIService._mcp_post(url, headers, {
                "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {"name": "cloud_current_context", "arguments": {}}})
            text = "".join(c.get("text", "") for c in ((answer or {}).get("result") or {}).get("content", [])
                           if c.get("type") == "text")
            ctx = json.loads(text)
        except (requests.RequestException, ValueError, AttributeError):
            return ""
        return " · ".join(str(v) for v in (ctx.get("companyName"), ctx.get("userName")) if v)
