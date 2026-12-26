"""Client for the CrossPoint Reader web server (File Transfer mode).

Endpoints: docs/webserver-endpoints.md in crosspoint-reader/crosspoint-reader.
"""
from __future__ import annotations

from dataclasses import dataclass

import requests


class CrossPointError(Exception):
    pass


class ReaderNotFound(CrossPointError):
    """The reader does not answer: it is off, asleep, away, or not in File Transfer."""


@dataclass
class DeviceStatus:
    version: str
    device: str
    ip: str
    mode: str


class CrossPointClient:
    def __init__(self, host: str = "crosspoint.local", timeout: float = 15.0):
        host = host.strip().rstrip("/")
        if not host.startswith(("http://", "https://")):
            host = "http://" + host
        self.base = host
        self.timeout = timeout
        self.http = requests.Session()

    def _url(self, path: str) -> str:
        return f"{self.base}{path}"

    def status(self) -> DeviceStatus:
        try:
            r = self.http.get(self._url("/api/status"), timeout=self.timeout)
            r.raise_for_status()
            data = r.json()
        except (requests.RequestException, ValueError) as e:
            raise ReaderNotFound(
                f"Cannot reach the reader at {self.base}. "
                "Open File Transfer on the reader and check the address."
            ) from e
        return DeviceStatus(
            version=str(data.get("version", "?")),
            device=str(data.get("device", "?")),
            ip=str(data.get("ip", "")),
            mode=str(data.get("mode", "")),
        )

    def list_dir(self, path: str = "/") -> list[dict]:
        r = self.http.get(self._url("/api/files"), params={"path": path}, timeout=self.timeout)
        if r.status_code == 404:
            return []
        r.raise_for_status()
        return r.json()

    def ensure_dir(self, path: str) -> None:
        """Create every missing folder in `path` (for example /Books/AO3)."""
        parts = [p for p in path.strip("/").split("/") if p]
        parent = "/"
        for part in parts:
            names = {e["name"] for e in self.list_dir(parent) if e.get("isDirectory")}
            if part not in names:
                r = self.http.post(
                    self._url("/mkdir"), data={"name": part, "path": parent}, timeout=self.timeout
                )
                if r.status_code >= 400:
                    raise CrossPointError(f"Cannot create folder {part} in {parent}: {r.text.strip()}")
            parent = parent.rstrip("/") + "/" + part

    def upload(self, folder: str, filename: str, data: bytes, overwrite: bool = True) -> None:
        params = {"path": folder}
        if overwrite:
            params["overwrite"] = "1"
        r = self.http.post(
            self._url("/upload"),
            params=params,
            files={"file": (filename, data, "application/epub+zip")},
            timeout=max(self.timeout, 120),
        )
        if r.status_code >= 400:
            raise CrossPointError(f"Upload of {filename} failed ({r.status_code}): {r.text.strip()}")
