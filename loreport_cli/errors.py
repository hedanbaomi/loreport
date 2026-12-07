class CLIError(Exception):
    """A diagnostic safe to print, with the documented process exit code."""

    def __init__(self, message, code=1, *, retryable=False):
        super().__init__(message)
        self.code = code
        self.retryable = retryable
