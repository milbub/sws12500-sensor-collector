"""Allow running the collector with ``python -m sws12500_sensor_collector``."""

from .service import main

raise SystemExit(main())
