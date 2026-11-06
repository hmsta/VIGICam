from datetime import date
import pytest


@pytest.mark.asyncio
async def test_identity_mismatch_blocks_saved_playback_client_id(component):
    api_module = component('api')
    api = api_module.VIGICamera('camera', 'admin', 'pw')
    api._client_id = 42
    with pytest.raises(api_module.VIGIIdentityError):
        api.check_identity({'mac': 'AA:AA:AA:AA:AA:AA'}, 'BBBBBBBBBBBB')
    with pytest.raises(api_module.VIGIIdentityError):
        await api.get_client_id()
    manager_module = component('recording_manager')
    manager = manager_module.RecordingManager(api)
    with pytest.raises(component('recording_catalog').RecordingError, match='camera_unavailable'):
        await manager.reserve('user', 'viewer', 100, 110)
    with pytest.raises(component('recording_catalog').RecordingError, match='camera_unavailable'):
        await manager.catalog.get(date(2026, 11, 1), 'UTC')
    assert manager.state == 'idle'
    assert not api.sd_lock.locked()
    await manager.close()
