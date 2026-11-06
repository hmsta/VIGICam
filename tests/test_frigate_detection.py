from types import SimpleNamespace
import pytest


@pytest.mark.parametrize('address,expected', [('192.168.1.1', True), ('192.168.1.10', False), ('192.168.1.11', False)])
def test_frigate_ip_match_does_not_link_neighbour_camera(component, address, expected):
    module = component('frigate')
    entry = SimpleNamespace(entry_id='frigate', options={}, data={'cameras': {'gate': {'ffmpeg': {
        'inputs': [{'path': f'rtsp://admin:password@{address}:554/stream1'}]}}}})
    hass = SimpleNamespace(config_entries=SimpleNamespace(async_entries=lambda _: [entry]))
    assert (module.detect_frigate_camera(hass, '192.168.1.1') is not None) is expected
