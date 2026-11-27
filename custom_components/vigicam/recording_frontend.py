"""Serve and register the bundled recordings card independently of camera access."""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from urllib.parse import urlsplit

from homeassistant.components.http import StaticPathConfig

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)
_STATE = f"{DOMAIN}_frontend"
RESOURCE_PATH = "/vigicam-recordings/vigicam-recordings.js"


async def async_register_static(hass):
    """Share one static route between integration startup and the lab backend."""
    state = hass.data.setdefault(_STATE, {"lock": asyncio.Lock(), "static": False})
    async with state["lock"]:
        if not state["static"]:
            await hass.http.async_register_static_paths([
                StaticPathConfig("/vigicam-recordings", str(Path(__file__).parent / "frontend"), False)
            ])
            state["static"] = True


async def async_register_card(hass):
    """Maintain a versioned resource, preserving manually configured entry IDs."""
    from homeassistant.components.frontend import add_extra_js_url
    from homeassistant.loader import async_get_integration

    await async_register_static(hass)
    integration = await async_get_integration(hass, DOMAIN)
    url = f"{RESOURCE_PATH}?v={integration.version}"
    state = hass.data[_STATE]
    async with state["lock"]:
        lovelace = hass.data.get("lovelace")
        # HA switched from a dictionary to LovelaceData; support both layouts.
        resources = (lovelace.get("resources") if isinstance(lovelace, dict)
                     else getattr(lovelace, "resources", None))
        if resources is None or not hasattr(resources, "async_create_item"):
            # YAML resource lists are user-owned. Load the module through the
            # frontend API without editing YAML or losing it on resource reload.
            add_extra_js_url(hass, url)
            return
        try:
            # This public method loads storage before inspecting existing items.
            await resources.async_get_info()
            matches = [item for item in resources.async_items()
                       if _is_card_resource(item.get("url", ""))]
            if matches:
                keep = matches[0]
                if keep.get("url") != url or keep.get("type") != "module":
                    await resources.async_update_item(keep["id"], {"url": url, "res_type": "module"})
                for duplicate in matches[1:]:
                    await resources.async_delete_item(duplicate["id"])
            else:
                await resources.async_create_item({"url": url, "res_type": "module"})
        except Exception:
            # A resource-store failure must not prevent cameras from starting.
            _LOGGER.exception("Could not save the recordings card resource; loading it through the frontend")
            add_extra_js_url(hass, url)


def _is_card_resource(url):
    """Match only our local entry point, leaving unrelated/remote resources alone."""
    parsed = urlsplit(url)
    return not parsed.scheme and not parsed.netloc and parsed.path == RESOURCE_PATH
