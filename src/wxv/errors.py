class WxvError(RuntimeError):
    """Expected user-facing error."""


class ExternalCommandError(WxvError):
    """The external wx-cli command failed."""
