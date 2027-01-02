"""Historique des valeurs dans Firebase."""

import asyncio
import logging
import re
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any, TypeIs

import aiohttp
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request
from google.oauth2.service_account import Credentials

from core import CONFIG_DIR, read_toml, secret, settings
from core.base import Device, describe, now_ms, spawn_task

log = logging.getLogger(__name__)
__all__ = ["record"]

SCOPES = [
    "https://www.googleapis.com/auth/firebase.database",
    "https://www.googleapis.com/auth/userinfo.email",
]
UNITS = {"h": 3600, "d": 86400, "y": 365 * 86400}
PURGE_PERIOD = 86400  # s
CONFIG_FILE = CONFIG_DIR / "datalog.toml"  # rechargeable seul, sans toucher aux équipements
TIMEOUT = aiohttp.ClientTimeout(total=10)
# réseau, clé du compte de service (refusée), droits de la base
ERRORS = (aiohttp.ClientError, TimeoutError, OSError, ValueError, GoogleAuthError)
# créé par systemd-timesyncd à la première synchronisation NTP réussie depuis le démarrage
SYNC_FILE = Path("/run/systemd/timesync/synchronized")


# [global] timesyncctrl de habctrl.toml : "ignored" (par défaut) ou "timesyncfile" (rien
# n'est enregistré tant que SYNC_FILE n'a pas été vu : heure fausse au démarrage, sans RTC)
_timesyncctrl = settings("global").get("timesyncctrl", "ignored")
if _timesyncctrl not in ("ignored", "timesyncfile"):
    log.error("habctrl.toml : [global] timesyncctrl %r inconnu, ignored retenu", _timesyncctrl)
_clock_ok = _timesyncctrl != "timesyncfile"
_clock_warned = False


def clock_ok() -> bool:
    """Heure fiable : contrôle désactivé, ou SYNC_FILE vu une fois (la dérive est ignorée)."""
    global _clock_ok, _clock_warned
    if not _clock_ok:
        if SYNC_FILE.exists():
            _clock_ok = True
            log.info("datalog : heure synchronisée, enregistrements activés")
        elif not _clock_warned:
            _clock_warned = True
            log.warning("datalog : heure non synchronisée, enregistrements ignorés")
    return _clock_ok


def duration_ms(text: str) -> int:
    """« 48h », « 30d », « 1y » en millisecondes."""
    match = re.fullmatch(r"(\d+)([hdy])", str(text).strip())
    if not match:
        raise ValueError(f"datalog : durée invalide « {text} » (ex. 48h, 30d, 1y)")
    return int(match[1]) * UNITS[match[2]] * 1000


class Datalog:
    def __init__(self, conf: dict, devices: dict[str, Device], url: str, credentials: Credentials):
        self.url = url.rstrip("/")
        self.default_retention = duration_ms(conf.get("retention", "30d"))
        self.retention: dict[str, int] = {  # chemin -> rétention (ms)
            path: duration_ms(value) for path, value in conf.get("purge", {}).items()
        }
        self.watched: dict[str, dict[str, dict]] = {}  # équipement -> attribut -> réglages
        for dev_id, attrs in conf.get("devices", {}).items():
            if dev_id not in devices:
                log.error("datalog : équipement inconnu « %s », ignoré", dev_id)
                continue
            self.watched[dev_id] = attrs
            for attr, options in attrs.items():
                retention = options.get("retention")
                self.retention[device_path(dev_id, attr)] = (
                    duration_ms(retention) if retention else self.default_retention
                )
        self.last: dict[str, object] = {}  # chemin -> dernière valeur enregistrée
        self._credentials = credentials
        self._token_lock = asyncio.Lock()
        self._session: aiohttp.ClientSession | None = None
        self._purge_task: asyncio.Task | None = None
        self._failing = False
        self._listeners: list[Callable[[list], None]] = []
        self._sends: set[asyncio.Task] = set()
        self._bindings = [(devices[dev_id], partial(self.on_state, devices[dev_id]))
                          for dev_id in self.watched]
        for device, callback in self._bindings:
            device.subscribe(callback)

    def check(self) -> None:
        """Signale les attributs suivis qui ne seront jamais reçus (voir Device.check_measure)."""
        for device, _ in self._bindings:
            for attr in self.watched[device.id]:
                if reason := device.check_measure(attr):
                    log.warning(
                        "datalog : %s.%s : %s, rien ne sera enregistré", device.id, attr, reason
                    )

    # --- cycle de vie -------------------------------------------------------

    async def start(self) -> None:
        self._session = aiohttp.ClientSession(timeout=TIMEOUT)
        self._purge_task = asyncio.create_task(self._purge_loop())

    async def stop(self) -> None:
        """Se désabonne des équipements, termine les envois en cours puis ferme la connexion."""
        for device, callback in self._bindings:
            device.unsubscribe(callback)
        await asyncio.gather(*self._sends, return_exceptions=True)
        if self._purge_task:
            self._purge_task.cancel()
            await asyncio.gather(self._purge_task, return_exceptions=True)
        if self._session:
            await self._session.close()

    # --- enregistrement -----------------------------------------------------

    def on_state(self, device: Device, state: dict[str, object]) -> None:
        if not clock_ok():  # avant self.last : la valeur sera enregistrée une fois à l'heure
            return
        at = device.changed_at or now_ms()
        data = {}
        for attr, options in self.watched[device.id].items():
            if attr not in state:  # injoignable, ou pas encore lu
                continue
            path, value = device_path(device.id, attr), state[attr]
            if self._should_record(path, value, options.get("hysteresis")):
                self.last[path] = value
                data[f"{path}/{at}"] = value
        if data:
            self.send(data)

    def _should_record(self, path: str, value: object, hysteresis: float | None) -> bool:
        if path not in self.last:
            return True
        last = self.last[path]
        if hysteresis and is_number(value) and is_number(last):
            return abs(value - last) >= hysteresis
        return value != last

    def record(self, path: str, value: object, at: int | None) -> None:
        if not clock_ok():
            return
        path = path.strip("/")
        self.retention.setdefault(path, self.default_retention)
        self.send({f"{path}/{now_ms() if at is None else at}": value})

    def subscribe(self, callback: Callable[[list], None]) -> None:
        """callback([[chemin, ms, valeur], ...]) à chaque enregistrement (graphiques en direct)."""
        self._listeners.append(callback)

    def send(self, data: dict[str, object]) -> None:
        points = [[k.rpartition("/")[0], int(k.rpartition("/")[2]), v] for k, v in data.items()]
        for callback in self._listeners:
            callback(points)
        spawn_task(self._patch(data), "datalog", self._sends)

    # --- Firebase -----------------------------------------------------------

    async def _token(self) -> str:
        async with self._token_lock:
            if not self._credentials.valid:  # jeton valable une heure
                await asyncio.to_thread(self._credentials.refresh, Request())
            return self._credentials.token

    async def _request(
        self, method: str, path: str, params: dict[str, str] | None = None, json: object = None
    ) -> Any:
        """Réponse JSON de Firebase (dict, ou None si le chemin est vide)."""
        assert self._session is not None, "Datalog.start() non appelé"
        headers = {"Authorization": f"Bearer {await self._token()}"}
        url = f"{self.url}/{path}.json"
        async with self._session.request(
            method, url, headers=headers, params=params, json=json
        ) as response:
            response.raise_for_status()
            return await response.json()

    async def _patch(self, data: dict[str, object]) -> None:
        """Écrit plusieurs chemins en une requête (PATCH à la racine)."""
        try:
            await self._request("PATCH", "", json=data)
        except ERRORS as err:  # réseau, clé, droits : on perd la valeur, sans insister
            if not self._failing:
                log.warning("datalog : envoi impossible (%s), valeurs perdues", describe(err))
            self._failing = True
            return
        if self._failing:
            log.info("datalog : envoi rétabli")
            self._failing = False

    async def read(self, path: str, start: int, end: int) -> list[list]:
        """Points [ms, valeur] de path entre start et end (ms), triés. Le premier donne l'état
        au début de la période : la dernière valeur d'avant, ramenée à start."""
        path = path.strip("/")
        key = '"$key"'
        inside, before = await asyncio.gather(
            self._request("GET", path, params={"orderBy": key, "startAt": f'"{start}"',
                                               "endAt": f'"{end}"'}),
            self._request("GET", path, params={"orderBy": key, "endAt": f'"{start - 1}"',
                                               "limitToLast": "1"}),
        )
        points = sorted([int(key), value] for key, value in (inside or {}).items())
        if before and (not points or points[0][0] > start):
            points.insert(0, [start, next(iter(before.values()))])
        return points

    async def purge(self) -> None:
        """Supprime, chemin par chemin, les valeurs plus vieilles que leur rétention."""
        for path, retention in list(self.retention.items()):
            limit = now_ms() - retention
            params = {"orderBy": '"$key"', "endAt": f'"{limit}"'}
            old = await self._request("GET", path, params=params) or {}
            if old:
                await self._request("PATCH", path, json=dict.fromkeys(old))
                log.info("datalog : %s, %d valeurs purgées", path, len(old))

    async def _purge_loop(self) -> None:
        while True:
            if not clock_ok():  # heure fausse : la limite de rétention le serait aussi
                await asyncio.sleep(60)
                continue
            try:
                await self.purge()
            except ERRORS as err:
                log.warning("datalog : purge impossible (%s)", describe(err))
            await asyncio.sleep(PURGE_PERIOD)


def device_path(dev_id: str, attr: str) -> str:
    return f"devices/{dev_id}/{attr.replace('.', '/')}"


def is_number(value: object) -> TypeIs[int | float]:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


_datalog: Datalog | None = None


def setup(devices: dict[str, Device]) -> Datalog | None:
    """Lit datalog.toml et s'abonne aux équipements ; None sans url dans [firebase] de
    habctrl.toml, ou si la clé du compte de service y est illisible."""
    global _datalog
    _datalog = None  # réglages incorrects : pas d'historique plutôt que l'ancien
    firebase = settings("firebase")
    if not firebase.get("url"):
        return None
    try:
        credentials = Credentials.from_service_account_info({
            **firebase,
            "private_key": secret("firebase", "private_key"),
        }, scopes=SCOPES)
    except ValueError as err:
        log.error("DataLog désactivé : %s", err)
        return None
    _datalog = Datalog(read_toml(CONFIG_FILE), devices, firebase["url"], credentials)
    return _datalog


def record(path: str, value: object, *, at: int | None = None) -> None:
    """Enregistre value sous <path>/<at> (ms ; maintenant par défaut). Ne bloque pas."""
    if _datalog is None:
        log.debug("datalog non configuré : %s ignoré", path)
        return
    _datalog.record(path, value, at)
