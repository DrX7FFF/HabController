import asyncio
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core import base, datalog
from core.base import Device


class FakeDevice(Device):
    def __init__(self, dev_id, state=None):
        super().__init__()
        self.configure(dev_id)
        self._state = dict(state or {})

    def state(self):
        return dict(self._state)

    def update(self, state):
        if state != self._state:
            self._state = state
            self.changed_at = time.time_ns() // 1_000_000
            self._broadcast()


URL = "https://base.example/"
CONF = {
    "retention": "30d",
    "devices": {
        "prise": {"on": {}, "active_power": {"hysteresis": 5, "retention": "1y"}},
        "fp2": {"zone.Global": {}},
    },
    "purge": {"deshum/dewPoint": "48h"},
}


class DatalogTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.prise = FakeDevice("prise")
        self.fp2 = FakeDevice("fp2")
        self.log = datalog.Datalog(CONF, {"prise": self.prise, "fp2": self.fp2}, URL, mock.Mock())
        self.requests: list[tuple] = []
        self.answers: list = []  # réponses successives du faux Firebase (exception = échec)
        patcher = mock.patch.object(self.log, "_request", self.fake_request)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def fake_request(self, method, path, **kwargs):
        self.requests.append((method, path, kwargs))
        answer = self.answers.pop(0) if self.answers else None
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def idle(self):
        await asyncio.gather(*list(base.tasks))

    def written(self) -> list[dict]:
        return [kw["json"] for method, path, kw in self.requests if method == "PATCH"]


class RecordDevicesTest(DatalogTestCase):
    async def test_changes_recorded_with_device_timestamp(self):
        self.prise.update({"connected": True, "on": True, "active_power": 10.0, "voltage": 230})
        await self.idle()
        at = self.prise.changed_at
        # un seul envoi pour l'événement ; voltage n'est pas dans la table
        self.assertEqual(
            self.written(),
            [{f"devices/prise/on/{at}": True, f"devices/prise/active_power/{at}": 10.0}],
        )

    async def test_unchanged_and_hysteresis(self):
        self.prise.update({"connected": True, "on": True, "active_power": 10.0})
        self.prise.update({"connected": True, "on": True, "active_power": 14.0})  # écart < 5
        self.prise.update({"connected": True, "on": False, "active_power": 15.0})  # écart = 5
        await self.idle()
        at = self.prise.changed_at
        self.assertEqual(
            self.written()[1],
            {f"devices/prise/on/{at}": False, f"devices/prise/active_power/{at}": 15.0},
        )
        self.assertEqual(len(self.written()), 2)

    async def test_subscribers_get_what_is_recorded(self):
        received = []
        self.log.subscribe(received.append)
        self.prise.update({"connected": True, "on": True, "active_power": 10.0})
        first = self.prise.changed_at
        self.prise.update({"connected": True, "on": True, "active_power": 14.0})  # écart < 5
        self.log.record("/deshum/dewPoint/", 12.4, 1000)
        await self.idle()
        self.assertEqual(
            received,
            [
                [["devices/prise/on", first, True], ["devices/prise/active_power", first, 10.0]],
                [["deshum/dewPoint", 1000, 12.4]],
            ],
        )

    async def test_unreachable_records_nothing(self):
        self.prise.update({"connected": True, "on": True})
        self.prise.update({"connected": False})
        self.prise.update({"connected": True, "on": True})  # même valeur au retour : rien
        await self.idle()
        self.assertEqual(len(self.written()), 1)

    async def test_dotted_attribute_becomes_path(self):
        self.fp2.update({"connected": True, "zone.Global": True})
        await self.idle()
        self.assertEqual(self.written(), [{f"devices/fp2/zone/Global/{self.fp2.changed_at}": True}])


class RecordFunctionTest(DatalogTestCase):
    async def test_record_with_and_without_timestamp(self):
        with mock.patch.object(datalog, "_datalog", self.log):
            datalog.record("/deshum/dewPoint/", 12.4, at=1000)
            datalog.record("system/load", {"avg1": 0.4, "avg5": 0.3})
            await self.idle()
        first, second = self.written()
        self.assertEqual(first, {"deshum/dewPoint/1000": 12.4})
        ((key, value),) = second.items()
        self.assertRegex(key, r"^system/load/\d{13}$")
        self.assertEqual(value, {"avg1": 0.4, "avg5": 0.3})
        self.assertEqual(self.log.retention["system/load"], datalog.duration_ms("30d"))

    async def test_stop_unsubscribes_after_pending_sends(self):
        await self.log.start()
        self.prise.update({"connected": True, "on": True})
        await self.log.stop()  # l'envoi en cours part avant la fermeture
        self.assertEqual(len(self.written()), 1)
        self.prise.update({"on": False})  # plus abonné : rien
        await self.idle()
        self.assertEqual(len(self.written()), 1)

    def test_record_without_configuration_is_ignored(self):
        with mock.patch.object(datalog, "_datalog", None):
            datalog.record("x", 1)  # ne lève rien

    async def test_failure_logged_once_then_recovery(self):
        self.answers = [OSError("réseau"), OSError("réseau"), None]
        with self.assertLogs("core.datalog", "INFO") as logs:
            for value in (1, 2, 3):
                self.log.record("x", value, None)
                await self.idle()
        self.assertEqual(len(logs.output), 2)
        self.assertIn("envoi impossible", logs.output[0])
        self.assertIn("envoi rétabli", logs.output[1])

    async def test_nothing_recorded_before_time_sync(self):
        sync_file = mock.Mock(exists=mock.Mock(return_value=False))
        with (
            mock.patch.object(datalog, "_clock_ok", False),
            mock.patch.object(datalog, "_clock_warned", False),
            mock.patch.object(datalog, "SYNC_FILE", sync_file),
            self.assertLogs("core.datalog", "INFO") as logs,
        ):
            self.prise.update({"on": True})
            self.log.record("x", 1, 1000)
            sync_file.exists.return_value = True
            self.prise.update({"on": True, "active_power": 10.0})  # on : refusé, donc écrit
            await self.idle()
            sync_file.exists.return_value = False  # vu une fois : plus contrôlé
            self.log.record("x", 2, 2000)
            await self.idle()
        at = self.prise.changed_at
        self.assertEqual(self.written(), [
            {f"devices/prise/on/{at}": True, f"devices/prise/active_power/{at}": 10.0},
            {"x/2000": 2},
        ])
        self.assertEqual(len(logs.output), 2)
        self.assertIn("non synchronisée", logs.output[0])
        self.assertIn("heure synchronisée", logs.output[1])


class PurgeTest(DatalogTestCase):
    async def test_old_values_deleted_per_path(self):
        self.answers = [{"1": 5.0, "2": 6.0}]  # premier chemin : deux valeurs trop vieilles
        with mock.patch.object(datalog, "now_ms", return_value=10**12):
            await self.log.purge()
        method, path, kwargs = self.requests[0]
        self.assertEqual((method, path), ("GET", "deshum/dewPoint"))
        limit = 10**12 - 48 * 3600 * 1000
        self.assertEqual(kwargs["params"], {"orderBy": '"$key"', "endAt": f'"{limit}"'})
        self.assertEqual(
            self.requests[1], ("PATCH", "deshum/dewPoint", {"json": {"1": None, "2": None}})
        )
        purged = [path for method, path, kw in self.requests if method == "GET"]
        self.assertEqual(
            purged,
            [
                "deshum/dewPoint",
                "devices/prise/on",
                "devices/prise/active_power",
                "devices/fp2/zone/Global",
            ],
        )


class ReadTest(DatalogTestCase):
    async def test_points_sorted_with_state_at_start(self):
        self.answers = [{"300": 2.0, "200": 1.0}, {"50": 9.0}]
        points = await self.log.read("/devices/prise/active_power/", 100, 400)
        self.assertEqual(points, [[100, 9.0], [200, 1.0], [300, 2.0]])
        (_, path, inside), (_, _, before) = self.requests
        self.assertEqual(path, "devices/prise/active_power")
        self.assertEqual(inside["params"],
                         {"orderBy": '"$key"', "startAt": '"100"', "endAt": '"400"'})
        self.assertEqual(
            before["params"], {"orderBy": '"$key"', "endAt": '"99"', "limitToLast": "1"}
        )

    async def test_empty_or_point_at_start(self):
        self.answers = [None, None]
        self.assertEqual(await self.log.read("devices/prise/on", 100, 400), [])
        self.answers = [{"100": True}, {"50": False}]
        self.assertEqual(await self.log.read("devices/prise/on", 100, 400), [[100, True]])


class ConfigTest(unittest.TestCase):
    def test_durations(self):
        self.assertEqual(datalog.duration_ms("48h"), 48 * 3600 * 1000)
        self.assertEqual(datalog.duration_ms("1y"), 365 * 86400 * 1000)
        with self.assertRaises(ValueError):
            datalog.duration_ms("3 semaines")

    def test_unknown_device_ignored(self):
        conf = {**CONF, "devices": {"fantome": {"on": {}}}}
        with self.assertLogs("core.datalog", "ERROR"):
            log = datalog.Datalog(conf, {}, URL, mock.Mock())
        self.assertEqual(log.watched, {})

    def test_unknown_measure_warned_and_kept(self):
        devices: dict[str, Device] = {"prise": FakeDevice("prise"), "fp2": FakeDevice("fp2")}
        log = datalog.Datalog(CONF, devices, URL, mock.Mock())
        with self.assertLogs("core.datalog", "WARNING") as logs:
            log.check()
        self.assertIn("prise.on : mesure inconnue", logs.output[0])
        self.assertIn("on", log.watched["prise"])

    def test_retention_per_attribute(self):
        devices: dict[str, Device] = {"prise": FakeDevice("prise"), "fp2": FakeDevice("fp2")}
        log = datalog.Datalog(CONF, devices, URL, mock.Mock())
        self.assertEqual(log.retention["devices/prise/active_power"], datalog.duration_ms("1y"))
        self.assertEqual(log.retention["devices/prise/on"], datalog.duration_ms("30d"))


if __name__ == "__main__":
    unittest.main()
