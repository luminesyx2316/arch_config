"""Allow running with `python -m arch_config`."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
