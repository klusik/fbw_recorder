# Coherent debugger protocol evidence

## 0.1.0 live scope

The optional collector performs only a TCP connect to `127.0.0.1:19999` with a
250 ms timeout. A successful connection proves that a local listener accepted
a connection. It does not prove that the listener is MSFS, speaks Chrome
DevTools Protocol, exposes webviews, identifies FBW instruments, or reports
console, exception, network, target lifecycle, or event-loop liveness data.
Each probe closes its socket immediately. The feature is off by default and
never connects to a non-loopback address.

No protocol exchange, target discovery, console subscription, or liveness probe
has been verified against a live MSFS 2024 installation in this environment.
The collector emits endpoint availability only. It never emits
`efb_liveness_timeout`; debugger absence and missing console activity are not
evidence of an EFB freeze. Replay may synthesize a confirmed timeout through
the recorder's explicit replay event contract.

The Microsoft documentation page for the Coherent GT debugger describes the
debugger UI but does not, by itself, establish complete CDP compatibility or a
safe read-only runtime evaluation operation. No JavaScript injection,
`Runtime.evaluate`, breakpoint, pause, or runtime mutation is used.

## Qualification evidence still required

Before enabling protocol features, capture live Windows/MSFS evidence for
endpoint ownership, discovery response schema, target attach/detach behavior,
instrument identifiers, event subscriptions, error delivery, and the effect of
an attached client on frame time. Validate separate behavior for an unavailable
debugger, closed target, inactive instrument, paused simulator, powered-off
aircraft, blocked instrument event loop, and simulator-wide stall. Keep those
states distinct in the protocol adapter and fixtures.
