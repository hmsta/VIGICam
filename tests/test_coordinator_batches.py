import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock
import pytest


@pytest.fixture
def polling(component, monkeypatch):
    class Base:
        def __class_getitem__(cls, _): return cls
        def __init__(self, *args, **kwargs): pass
    mod = ModuleType('homeassistant.helpers.update_coordinator')
    mod.DataUpdateCoordinator = Base
    mod.UpdateFailed = RuntimeError
    monkeypatch.setitem(sys.modules, mod.__name__, mod)
    names = ['device_info', 'motion_detection', 'image_switch', 'image_common', 'alarm', 'led',
             'audio_speaker', 'audio_microphone', 'storage', 'tamper', 'network', 'lens_mask']
    api = SimpleNamespace(**{f'get_{name}': AsyncMock(return_value={'enabled': 'on'}) for name in names})
    batch = {key: {'enabled': 'on'} for key in ['device_info', 'motion', 'image_switch', 'image_common',
        'alarm', 'led', 'speaker', 'microphone', 'storage', 'tamper', 'network', 'lens_mask']}
    api.get_many = AsyncMock(return_value=batch)
    coord = component('coordinator').VIGICoordinator(None, api)
    return coord, api, batch


@pytest.mark.asyncio
async def test_complete_batch_does_not_repeat_individual_requests(polling):
    coord, api, batch = polling
    assert (await coord._fetch_all())['motion'] == {'enabled': 'on'}
    api.get_many.assert_awaited_once()
    api.get_device_info.assert_not_awaited()
    api.get_motion_detection.assert_not_awaited()


@pytest.mark.asyncio
async def test_omitted_supported_field_disables_batching(polling):
    coord, api, batch = polling
    del batch['motion']
    await coord._fetch_all()
    await coord._fetch_all()
    assert not coord._batch_enabled
    assert api.get_many.await_count == 1
    assert api.get_motion_detection.await_count == 2


@pytest.mark.asyncio
async def test_transient_field_failure_is_not_cached_as_unsupported(polling, component):
    coord, api, batch = polling
    del batch['motion']
    api.get_motion_detection.side_effect = [component('api').VIGIError('temporary'), {'enabled': 'on'}]
    await coord._fetch_all()
    assert 'motion' not in coord._unsupported
    assert (await coord._fetch_all())['motion'] == {'enabled': 'on'}


@pytest.mark.asyncio
async def test_repeated_batch_rejection_uses_legacy_reads(polling, component):
    coord, api, batch = polling
    api.get_many.side_effect = component('api').VIGIError('unsupported', code=-40106)
    for _ in range(4):
        await coord._fetch_all()
    assert api.get_many.await_count == 3
    assert api.get_device_info.await_count == 4
    assert not coord._batch_enabled


@pytest.mark.asyncio
@pytest.mark.parametrize('bad', [{}, [], None])
async def test_legacy_empty_device_info_fails_poll(polling, bad):
    coord, api, _ = polling
    coord._batch_enabled = False
    api.get_device_info.return_value = bad
    with pytest.raises(RuntimeError, match='device information'):
        await coord._async_update_data()


@pytest.mark.asyncio
async def test_flat_openapi_replies_are_used(polling):
    coord, api, _ = polling
    coord.has_openapi = True
    coord.openapi = SimpleNamespace(call=AsyncMock(return_value={'errCode': 0, 'enabled': 'on'}))
    data = await coord._fetch_all()
    assert data['openapi_people'] == {'enabled': 'on'}
    assert data['openapi_vehicle'] == {'enabled': 'on'}
