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
2. Enable the event and SOAP debug loggers as shown below. Capture the camera's
   port 80 traffic and the subscription ports returned by the camera.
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

## Debug logging for the live test

To capture startup and service discovery, merge these entries into the existing
`logger` configuration in Home Assistant's `configuration.yaml` before restarting:

```yaml
logger:
  default: warning
  logs:
    custom_components.vigicam.onvif_events: debug
    custom_components.vigicam.onvif_soap: debug
```

Alternatively, enable them after startup in Developer Tools > Actions:

```yaml
action: logger.set_level
data:
  custom_components.vigicam.onvif_events: debug
  custom_components.vigicam.onvif_soap: debug
```

The startup marker contains `diagnostics=2` and `http_reuse=disabled`. HTTP entries include a request ID,
operation, endpoint, timeout, elapsed time, status, and `connection=new` or
`connection=reused`. Subscription entries include the age, attempted/successful
pull counts, camera timestamps, remaining lease, and creation/release transitions.
Successful empty polls are logged too. Request XML and authentication headers are
not dumped; HTTP diagnostic URLs exclude user information, queries, and fragments.

Keep a packet capture alongside the log. The connection trace identifies reuse,
but does not expose the TCP source port or prove which peer sent FIN. Capture at
least ten minutes, including a real detection, and retain the complete log from
startup through any failure. Restore these two logger levels to `warning` after
the test to stop verbose logging.

## C340 connection-reuse trial

The first live run with corrected SOAP actions still lost four pull responses on
reused HTTP connections, after approximately 82, 91, 123, and 91 seconds of connection
life. Each retry successfully used the original subscription address and expiration.
The subscription had not expired, and failures arrived before the 13-second client
timeout. This narrows the investigation but does not establish why the camera closed
the connections.

The current trial disables HTTP connection reuse for the ONVIF event client using
`aiohttp.TCPConnector(force_close=True)`. The subscription, SOAP actions, 8-second
pull timeout, and sensor-state handling remain the same. One connection is opened
per request and closed after its response; this adds TCP handshakes. PTZ and OpenAPI
sessions are unaffected. See the [aiohttp connector documentation](https://docs.aiohttp.org/en/stable/client_reference.html#aiohttp.BaseConnector).

This test can run unattended; physical motion is not required to reproduce the
connection problem. After copying the updated integration and restarting HA, save
10–15 minutes of raw logs and a new packet capture. Verify:

- Startup includes `diagnostics=2` and `http_reuse=disabled`.
- Requests report `connection=new`, and successful polls continue on the same
  subscription without `ServerDisconnectedError`, request timeouts, or renew storms.
- TCP connections closing **after complete responses** are expected in this mode.
  The failure being investigated is closure **before the response completes**.

If failures stop, that supports a keep-alive compatibility problem; it does not prove
the precise camera-side cause or validate detection delivery. Detection sensors can
still be unknown until a corresponding state notification arrives. The baseline with
connection reuse is commit `740398f`; `test_onvif_http.py` exercises both transport modes
against real local sockets, including recovery from an injected lost reply.
