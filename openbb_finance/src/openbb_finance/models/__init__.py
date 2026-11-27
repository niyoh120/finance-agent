"""Finance Fetchers registered as library commands.

Each module defines one concrete ``Fetcher``; modules whose Fetcher carries
``@command(...)`` are discovered automatically by ``openbb_finance.commands``
(see ``pkgutil`` scan there). Modules prefixed with ``_`` are shared helpers.
"""
