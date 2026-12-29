# Legacy

`streamlit_app.py` is the first demo screen, from before the web app in `web/`. Customers use the
web app; nothing in the service, the tests or the Docker image needs this file. It is kept, not
deleted, until the owner decides.

To look at it: `pip install "streamlit>=1.28,<2"` and `streamlit run legacy/streamlit_app.py`.
