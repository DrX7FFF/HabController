"""Pilote Aqara FP2 (HomeKit)."""

import asyncio
import logging
from typing import override

from aiohomekit.model import Accessory
from aiohomekit.model.characteristics import CharacteristicPermissions as Perms
from aiohomekit.model.characteristics import CharacteristicsTypes as Types

from core.base import EventBool, EventFloat, EventSource, EventZone, PersistentDevice, State
from drivers.homekit import (
    ERRORS,
    PairingError,
    connect,
    links,
    open_session,
    read_pairing_file,
)

log = logging.getLogger(__name__)

FIND_TIMEOUT = 30  # s, attente de l'accessoire sur le réseau (mDNS)

SENSOR_INDEX = "C8622A33-826A-4DD3-9BE9-D496361F29BB"  # propre à Aqara

Key = tuple[int, int]  # (aid, iid) : une caractéristique HomeKit
Mapping = dict[Key, str | None]  # capteur suivi -> nom de sa zone, None pour la luminosité


def _zone_name(index: int | None, key: Key, aliases: dict[int, str]) -> str:
    if index is None:  # capteur sans « Sensor Index » : repli sur ses identifiants HomeKit
        return f"{key[0]}_{key[1]}"
    return str(aliases.get(index, index))


def build_mapping(accessories: list[dict], aliases: dict[int, str] | None = None) -> Mapping:
    """Un passage par service, comme buildConfig (node-red-contrib-fp2).

    Chaque service porte au plus un capteur suivi (présence ou luminosité, avec événements) et,
    pour la présence, son « Sensor Index » qui donne le nom de la zone.
    """
    aliases = aliases or {}
    mapping: Mapping = {}
    tracked = [Types.OCCUPANCY_DETECTED, Types.LIGHT_LEVEL_CURRENT]
    for accessory in map(Accessory.create_from_dict, accessories):
        for service in accessory.services:
            for char in service.characteristics.filter(tracked):
                if Perms.events not in char.perms:
                    continue
                key = (accessory.aid, char.iid)
                mapping[key] = (
                    None
                    if char.type == Types.LIGHT_LEVEL_CURRENT
                    else _zone_name(service.value(SENSOR_INDEX), key, aliases)
                )
    return mapping


class FP2(PersistentDevice):
    """Capteur de présence FP2 : une connexion permanente, l'état vient des événements HomeKit."""

    WIDGET = "fp2"
    ERRORS = ERRORS
    FATAL = (PairingError,)
    illuminance = State[float]()  # lx
    present = State[bool]()  # une zone occupée, Global compris (il couvre le passage de zone)
    event_illuminance = EventSource[EventFloat]()
    event_present = EventSource[EventBool]()
    event_zone = EventSource[EventZone]()

    @staticmethod
    def config_args() -> list[str]:
        """Arguments écrits par add_device() dans devices/devices.py."""
        return ['zonemapping={0: "Global"}']

    def __init__(
        self,
        find_timeout: float = FIND_TIMEOUT,
        zonemapping: dict[int, str] | None = None,
    ):
        self._zones: dict[str, bool] = {}  # présence par zone : nom -> occupée
        super().__init__()
        self._find_timeout = find_timeout
        self._aliases = {
            int(index): alias
            for index, alias in (zonemapping or {}).items()
            if str(index).isdigit()
        }
        self._mapping: Mapping = {}

    @property
    def zones(self) -> "Zones":
        return Zones(self)

    # --- cycle de vie -------------------------------------------------------

    @override
    def physical(self) -> str:
        return links().get(self.id, "")

    @override
    def details(self) -> dict:
        try:
            data = read_pairing_file(self.id)
        except (PairingError, ValueError):
            return super().details()
        return {"pairing id": data["hap"]["AccessoryPairingID"]} | data["info"]

    @override
    def check_measure(self, name: str) -> str:
        prefix, _, zone = name.partition(".")
        if prefix != "zone" or not zone:
            return super().check_measure(name)
        # zone sans alias : nommée par son numéro, connu seulement de l'appareil
        if zone.isdigit() or zone in self._aliases.values():
            return ""
        return "zone inconnue (zonemapping)"

    @override
    async def start(self) -> None:
        if self.physical():  # sinon reste injoignable, signalé par devices.yaml
            await super().start()

    @override
    async def _session(self) -> None:
        """Adresse résolue par mDNS à chaque essai."""
        async with open_session() as controller:
            pairing = await connect(controller, self.id, self._find_timeout)
            await self._serve(pairing)

    async def _serve(self, pairing) -> None:
        interval = pairing.poll_interval.total_seconds()
        config_changed = asyncio.Event()  # zones modifiées dans l'appli Aqara
        timer: asyncio.Timeout | None = None  # attente de la prochaine lecture

        def on_event(updates: dict[Key, dict]) -> None:
            self._apply(updates)
            # un événement prouve la connexion vivante : lecture repoussée
            if timer is not None and not timer.expired():
                timer.reschedule(asyncio.get_running_loop().time() + interval)

        stops = [
            pairing.dispatcher_connect(on_event),
            pairing.dispatcher_connect_config_changed(lambda _num: config_changed.set()),
        ]
        try:
            await self._sync(pairing)
            # La bibliothèque se reconnecte seule, mais ne voit pas une connexion morte sans
            # fermeture TCP : lecture après `interval` sans événement, un échec relance tout.
            while True:
                try:
                    async with asyncio.timeout(interval) as timer:
                        await config_changed.wait()
                except TimeoutError:
                    await self._read(pairing)
                    continue
                finally:
                    timer = None
                config_changed.clear()
                await self._sync(pairing)
        finally:
            for stop in stops:
                stop()

    # --- état ---------------------------------------------------------------

    async def _sync(self, pairing) -> None:
        """Relit les accessoires, refait table des capteurs et abonnements, puis lit les valeurs."""
        mapping = build_mapping(await pairing.list_accessories_and_characteristics(), self._aliases)
        if removed := pairing.subscriptions - mapping.keys():
            await pairing.unsubscribe(removed)
        self._mapping = mapping  # après le désabonnement : plus d'événement de capteur retiré
        if added := mapping.keys() - pairing.subscriptions:
            results = await pairing.subscribe(sorted(added)) or {}
            if refused := sorted(key for key, value in results.items() if value["status"] != 0):
                log.warning("%s : abonnement refusé pour %s", self.id, refused)
        values = await pairing.get_characteristics(list(mapping))
        self._zones = {}  # vidées une fois les valeurs reçues : jamais vides pendant l'attente
        self._apply(values)
        self._set_connected(True, synced=True)

    async def _read(self, pairing) -> None:
        self._apply(await pairing.get_characteristics(list(self._mapping)))

    def _apply(self, updates: dict[Key, dict]) -> None:
        """Valeurs reçues (événement ou lecture) : luminosité ou zone, puis présence."""
        for key, result in updates.items():
            if "value" not in result:  # caractéristique en erreur
                continue
            zone = self._mapping[key]
            if zone is None:
                try:
                    FP2.illuminance.update(self, float(result["value"]))
                except (TypeError, ValueError):
                    log.warning(
                        "%s : valeur illisible pour illuminance : %r", self.id, result["value"]
                    )
            else:
                self._set_zone(zone, bool(result["value"]))
        if self._zones:  # après toutes les valeurs reçues : pas d'avis changé en cours de relecture
            FP2.present.update(self, any(self._zones.values()))

    def _set_zone(self, zone: str, present: bool) -> None:
        old = self._zones.get(zone)
        self._zones[zone] = present
        self._updated(
            f"zone.{zone}",
            old,
            present,
            lambda when, old, new: self._fire(
                "zone", EventZone(self, when, zone, None if old is None else bool(old), bool(new))
            ),
        )

    @override
    def state(self) -> dict:
        """Plus la présence de chaque zone, « zone.<nom> » (noms du datalog)."""
        return super().state() | {f"zone.{zone}": present for zone, present in self._zones.items()}

    @override
    def _reset(self) -> None:
        self._zones = {}
        super()._reset()


class Zones:
    """Présence par zone, None tant qu'elle n'est pas connue : `fp2.zones.salon` (alias de
    zonemapping, AttributeError s'il n'y est pas) ou `fp2.zones[1]` (index)."""

    __slots__ = ("_device",)

    def __init__(self, device: FP2):
        self._device = device

    def __getattr__(self, name: str) -> bool | None:
        if name not in self._device._aliases.values():
            raise AttributeError(f"{self._device.id} : zone « {name} » absente de zonemapping")
        return self._device._zones.get(name)

    def __getitem__(self, index: int) -> bool | None:
        return self._device._zones.get(str(self._device._aliases.get(index, index)))
