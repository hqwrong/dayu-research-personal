"""Allow `python -m src.model_eval ...` execution."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
