from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import pytest
from boundary_helpers import load_functions


class ServiceError(Exception):
    pass


@pytest.fixture
def actions():
    return load_functions('__init__.py', {'_Outcome', '_iter_targets', 'handle_play_audio', 'handle_ptz'}, {
        'HomeAssistantError': ServiceError, 'ServiceValidationError': ValueError,
        'hass': None, '_DIRECTION_VECTORS': {'left': (-1, 0, 0)},
    })


@pytest.mark.asyncio
async def test_service_tries_other_cameras_then_reports_failure(actions):
    good = SimpleNamespace(play_audio=AsyncMock(), _identity_valid=True)
    bad = SimpleNamespace(play_audio=AsyncMock(side_effect=RuntimeError('rejected')), _identity_valid=True)
    targets = {'camera.good': {'api': good}, 'camera.bad': {'api': bad}}
    actions['_entry_data_for_entity'] = lambda _, eid: targets.get(eid)
    call = SimpleNamespace(data={'entity_id': list(targets), 'slot': 101, 'times': 1, 'pause': 1})
    with pytest.raises(ServiceError, match='camera.bad: rejected'):
        await actions['handle_play_audio'](call)
    good.play_audio.assert_awaited_once()


@pytest.mark.asyncio
async def test_invalid_target_aborts_before_any_camera_command(actions):
    api = SimpleNamespace(play_audio=AsyncMock(), _identity_valid=True)
    actions['_entry_data_for_entity'] = lambda _, eid: {'api': api} if eid == 'camera.good' else None
    call = SimpleNamespace(data={'entity_id': ['camera.good', 'light.other'], 'slot': 101, 'times': 1, 'pause': 1})
    with pytest.raises(ValueError, match='not a VIGICam camera'):
        await actions['handle_play_audio'](call)
    api.play_audio.assert_not_awaited()


@pytest.mark.asyncio
async def test_timed_ptz_keeps_cancellation_safe_jog(actions):
    ptz = SimpleNamespace(jog=AsyncMock(), continuous_move=AsyncMock())
    data = {'api': SimpleNamespace(_identity_valid=True), 'onvif_ptz': ptz,
            'coordinator': SimpleNamespace(async_update_listeners=MagicMock())}
    actions['_entry_data_for_entity'] = lambda *_: data
    call = SimpleNamespace(data={'entity_id': 'camera.good', 'direction': 'left', 'speed': 0.5, 'duration': 2})
    await actions['handle_ptz'](call)
    ptz.jog.assert_awaited_once_with(-0.5, 0, 0, 2)
    ptz.continuous_move.assert_not_awaited()
