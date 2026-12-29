"""HoldingsIQ public portfolio demo entrypoint.

Start with: streamlit run demo_app.py

Defaults to synthetic public_demo mode when no mode environment variable is set, and fails
closed if configured with an invalid or non-demo mode (local coursework mode should be
launched via `streamlit run app.py`).
"""
import os

import streamlit as st

from config.demo_mode import (
    BOOL_ENV, MODE_ENV, PUBLIC_DEMO_MODE, DemoConfigError, resolve_mode)


def _enforce_public_demo_mode():
    if not (os.environ.get(MODE_ENV) or "").strip() and not (os.environ.get(BOOL_ENV) or "").strip():
        os.environ[MODE_ENV] = PUBLIC_DEMO_MODE
    mode = resolve_mode()
    if mode != PUBLIC_DEMO_MODE:
        raise DemoConfigError(
            "demo_app.py only runs in 'public_demo' mode. "
            "Use `streamlit run app.py` for local coursework mode."
        )


try:
    _enforce_public_demo_mode()
except DemoConfigError as exc:
    st.set_page_config(page_title="HoldingsIQ")
    st.error(f"HoldingsIQ public demo configuration error (fail-closed): {exc}")
    st.stop()
else:
    import app

    app.main()
