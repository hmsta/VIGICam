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

The startup marker contains `diagnostics=3`, `pull_timeout=60s`,
`http_timeout=90s`, and `http_reuse=enabled`. HTTP entries include a request ID,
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

## Long polling and transport recovery

The event client asks the camera to wait up to 60 seconds for notifications. An
event can complete that request immediately; 60 seconds is the empty-poll wait,
not an event-delivery interval. HTTP allows another 30 seconds for camera and
network overhead. A poll is shortened when subscription renewal is due sooner.

HTTP connections are pooled. A failed pull gets one quiet retry against the same
subscription, without another synchronization request, an availability transition,
or clearing known detector states. The health freshness limit covers both full
HTTP waits, renewal requests, and the retry delay. A successful pull resets the
retry budget. Two consecutive transport failures report an outage, release the
subscription, and wait 15 seconds before subscribing again. Expired subscriptions
and SOAP/protocol errors enter that recovery path immediately. Shutdown cancels
any in-flight wait and unsubscribes.

Local tests against a C340-W running firmware 2.2.3 Build 260616 reproduced TCP
closes with both the VIGICam SOAP transport and onvif-zeep-async 4.3.0 while HA was
disabled. Both continued using the same subscription afterward. The reference
client also experienced a close with 60-second pulls. Longer waits reduce empty
requests; they are not a claim that camera-initiated closes have been eliminated.
The earlier fresh-connection experiment is no longer the production policy.

When verifying this behavior, check that:

- Empty pulls request `PT60S` except near renewal, and HTTP connections are reused.
- A single lost reply is followed by `transition=transport_recovered` on the same
  subscription, without a disconnected/connected signal or a new pull point.
- Known detector properties survive that retry, including when the next reply is
  empty. A real detection can still complete a long poll immediately.
- Repeated failures report unavailable and back off; a real outage must not leave
  stale detector states available indefinitely.
- Reloading or stopping during a long poll or retry releases the subscription.

`test_onvif_http.py` injects a lost reply over real local sockets and checks the
actual sensor state and connection signals. Lifecycle tests cover the timeout
budget, short leases, renewal during recovery, repeated failures, and cancellation.
Camera event delivery remains a separate verification: an empty reply cannot
establish that detection is enabled or that initial property states are supplied.
