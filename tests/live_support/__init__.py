"""Reusable, non-collectable support code for live tests.

Helpers here are imported both by the live test bodies under ``tests/live/`` and by
the offline guard tests under ``tests/unit/`` so that refactoring a live test body
does not break the offline suite (and vice versa). This package contains no test
functions and is not collected by pytest.
"""
