import sys
from types import ModuleType
from unittest.mock import AsyncMock, MagicMock
import pytest
from boundary_helpers import load_functions


@pytest.mark.asyncio
async def test_tts_public_media_source_supports_legacy_provider(component, monkeypatch):
    parent = ModuleType('homeassistant.components')
    tts = ModuleType('homeassistant.components.tts')
    parent.tts = tts
    monkeypatch.setitem(sys.modules, parent.__name__, parent)
    monkeypatch.setitem(sys.modules, tts.__name__, tts)
    tts.generate_media_source_id = MagicMock(side_effect=[ValueError('no entity'), 'media-source://tts/cloud'])
    tts.async_get_media_source_audio = AsyncMock(return_value=('mp3', b'speech'))
    convert = AsyncMock(return_value=b'wav')
    ns = load_functions('__init__.py', {'_tts_to_camera_wav'}, {'hass': None,
        'VIGIError': component('api').VIGIError, '_audio_to_camera_wav': convert})
    assert await ns['_tts_to_camera_wav']('tts.cloud', 'hello', '') == b'wav'
    assert tts.generate_media_source_id.call_args.kwargs == {'engine': 'cloud', 'language': None}
    convert.assert_awaited_once_with(b'speech', source_label='cloud')
    tts.async_get_media_source_audio.side_effect = RuntimeError('engine offline')
    tts.generate_media_source_id.side_effect = None
    with pytest.raises(component('api').VIGIError, match='no audio'):
        await ns['_tts_to_camera_wav']('cloud', 'hello', 'en')
