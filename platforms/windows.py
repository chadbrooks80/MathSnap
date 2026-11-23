"""Windows support is intentionally deferred until the macOS build passes acceptance.

See spec section 13, Phase 8. Nothing here is wired up yet.
"""


class WindowsScreenCapture:  # pragma: no cover - placeholder
    def capture(self, dest):
        raise NotImplementedError("Windows capture is deferred until the Mac version is accepted.")
