"""
CLI Application Entrypoint (Phase 1)
Invokes shared application services from core `asta` package.
"""
from asta.cli import cli, main

__all__ = ["cli", "main"]

if __name__ == "__main__":
    main()
