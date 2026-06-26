"""HTTP API routers — keep the routers thin; logic lives in services.

Two routers:
    * ``/health``  — liveness + readiness with memory probe
    * ``/analyze-ticket`` — the actual investigation endpoint
"""