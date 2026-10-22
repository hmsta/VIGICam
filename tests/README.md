# Local regression tests

Install `tests/requirements.txt` into a virtual environment and run
`python -m pytest -q` from the repository root.

These tests exercise the actual protocol/client modules with synthetic camera
responses and minimal Home Assistant boundary stubs. They do not require camera
credentials, import private captures, or start Home Assistant. They do not replace
a live Home Assistant and camera compatibility test.

`test_onvif_http.py` runs an aiohttp server on the loopback interface. It exercises
discovery, subscription reference headers, polling, an intentional mid-request
socket closure, synchronization, and unsubscribe through real HTTP connections.

## Camera verification

1. Back up the installed integration, copy the repository's
   `custom_components/vigicam` directory into Home Assistant's
   `custom_components`, and restart Home Assistant.
2. Enable debug logging for `custom_components.vigicam.onvif_events`. Capture the
   camera's port 80 traffic and the subscription ports returned by the camera.
3. Observe at least ten minutes. Check the packet capture for camera-initiated
   closures, even if the integration reconnects successfully. Quiet logs or a
   stable sensor alone do not establish that the original hangup trigger is fixed.
4. Trigger and clear detections. For overlapping zones, clearing one must leave
   the sensor active while another remains active. ONVIF property states must
   survive longer than 15 seconds; stateless event pulses should expire.
5. Run past the advertised lease's renewal point (normally 55 minutes for a
   one-hour lease). Confirm renewal advances the expiration without a request
   storm. Reload the integration and verify that it sends Unsubscribe.
6. On a PTZ model, verify a short jog, overlapping jog commands, Stop, and reload
   during movement. Continuous moves without an explicit duration now stop after
   30 seconds; requested durations must fit the camera's advertised timeout range.

The action-identifier correction is the first local fix commit, so it can still
be tested independently if the combined changes leave the hangup cause unclear.
Packet captures remain local under the ignored `tmp` directory.
