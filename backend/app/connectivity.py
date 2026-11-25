"""Central-service connectivity monitor: decides ONLINE vs OFFLINE fail-safe mode.

"Central" = the AWS services (DynamoDB gallery/audit, Rekognition, SES). A probe runs every few seconds; a few
consecutive failures trip OFFLINE, and the first success after that restores ONLINE and triggers a sync.
`simulate_offline` forces OFFLINE for demos (the "airplane mode" switch).
"""
import logging
import threading
import time
from typing import Callable

log = logging.getLogger("liveness.net")


class Connectivity:
    def __init__(self, probe: Callable[[], bool] | None, interval_s: float = 5.0, failures_to_trip: int = 2,
                 on_reconnect: Callable[[], None] | None = None):
        self.probe = probe
        self.interval = interval_s
        self.trip = failures_to_trip
        self.on_reconnect = on_reconnect
        self.simulated = False
        self.reachable = True            # real reachability of central
        self.failures = 0
        self.last_ok: float | None = time.time() if probe is None else None
        self.last_change = time.time()
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._loop, daemon=True, name="connectivity")

    def start(self):
        if self.probe is not None and not self._safe_probe():
            self.reachable = False           # unreachable at boot: start in OFFLINE mode right away (fail safe)
            self.failures = self.trip
            log.warning("central unreachable at start: OFFLINE fail-safe mode")
        else:
            self.check_now()
        self._t.start()

    def stop(self):
        self._stop.set()

    @property
    def offline(self) -> bool:
        return self.simulated or not self.reachable

    @property
    def mode(self) -> str:
        return "offline" if self.offline else "online"

    def set_simulated(self, on: bool):
        was = self.offline
        self.simulated = on
        self.last_change = time.time()
        if was and not self.offline:
            self._reconnected()
        log.info("simulated offline = %s", on)

    def check_now(self):
        was = self.offline
        ok = True if self.probe is None else self._safe_probe()
        if ok:
            self.failures = 0
            self.last_ok = time.time()
            if not self.reachable:
                self.reachable = True
                self.last_change = time.time()
                log.info("central reachable again")
                if was and not self.offline:
                    self._reconnected()
        else:
            self.failures += 1
            if self.reachable and self.failures >= self.trip:
                self.reachable = False
                self.last_change = time.time()
                log.warning("central unreachable: switching to OFFLINE fail-safe mode")

    def _safe_probe(self) -> bool:
        try:
            return bool(self.probe())
        except Exception:  # noqa: BLE001
            return False

    def _reconnected(self):
        if self.on_reconnect:
            threading.Thread(target=self.on_reconnect, daemon=True).start()

    def _loop(self):
        while not self._stop.wait(self.interval):
            self.check_now()
