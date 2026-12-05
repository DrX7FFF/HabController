"""Pilote détecteur de présence Zigbee."""

from zhaquirks.xiaomi import OccupancyCluster

from core.base import EventBool, EventInt, EventSource, State
from drivers.zigbee.sensor import Sensor, SensorReports

# quirk Xiaomi : « personne » 20 s après la dernière détection (600 s par défaut) ;
# chaque détection (60 s minimum entre deux) donne un événement
OccupancyCluster.reset_s = 20


class MotionReports(SensorReports, total=False):
    presence: bool | None
    illuminance: float | None  # % (écart relatif)


DEFAULTS: MotionReports = {"presence": True, "illuminance": 2, "battery": 1}


class Motion(Sensor):
    DEFAULTS = DEFAULTS
    presence = State[bool]()
    illuminance = State[int]()  # lx
    event_presence = EventSource[EventBool]()
    event_illuminance = EventSource[EventInt]()

    def __init__(self, ieee: str, reports: MotionReports | None = None):
        super().__init__(ieee, reports)
