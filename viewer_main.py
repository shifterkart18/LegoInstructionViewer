import logging

from lego_viewer.launcher import main


try:
    raise SystemExit(main())
except Exception:
    logging.getLogger("lego_viewer.fatal").exception("unhandled launcher failure")
    raise
