import sys

from .cli import main

if __name__ == "__main__":
    # Pipes must use the same encoding as exported files on Windows as on POSIX.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if not stream.isatty():
            stream.reconfigure(encoding="utf-8", newline=None if stream is sys.stdin else "\n")
    raise SystemExit(main())
