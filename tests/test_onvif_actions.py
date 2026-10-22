"""Action URIs are the input actions defined in the ONVIF WSDLs."""


def test_event_actions(component):
    events = component("onvif_events")
    base = "http://www.onvif.org/ver10/events/wsdl"
    assert events._CREATE_ACTION == f"{base}/EventPortType/CreatePullPointSubscriptionRequest"
    assert events._PULL_ACTION == f"{base}/PullPointSubscription/PullMessagesRequest"
    assert events._RENEW_ACTION == "http://docs.oasis-open.org/wsn/bw-2/SubscriptionManager/RenewRequest"


def test_ptz_actions(component):
    ptz = component("onvif_ptz")
    base = "http://www.onvif.org/ver20/ptz/wsdl"
    assert ptz._ACTIONS == {name: f"{base}/{name}" for name in ("ContinuousMove", "Stop", "GotoPreset")}
