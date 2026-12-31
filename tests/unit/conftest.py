"""Unit test fixtures."""

import pytest

from samcli.lib.telemetry import metric
from samcli.lib.telemetry.event import EventTracker


@pytest.fixture(autouse=True)
def reset_telemetry_state():
    """Keep telemetry state from leaking from one test into the next.

    EventTracker sends its events in a background thread once enough of them pile up, and that thread reads the
    container runtime info. Both are module globals, so a test could otherwise trigger a send that reads mocks
    another test left behind. Which test that hits depends on the test order, which differs per xdist worker.
    """
    runtime_info = dict(metric._CONTAINER_RUNTIME_INFO)
    EventTracker.clear_trackers()
    yield
    EventTracker.clear_trackers()
    metric._CONTAINER_RUNTIME_INFO.clear()
    metric._CONTAINER_RUNTIME_INFO.update(runtime_info)
