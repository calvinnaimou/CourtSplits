"""Healthchecks.io: the dead man's switch (design doc §2.10). Only a run that
actually wrote outcome "current" pings; a missing ping by noon Eastern is the
alert. A failed ping is logged, never raised -- it must not change the
outcome."""

import logging
import urllib.request

logger = logging.getLogger(__name__)
TIMEOUT_SECONDS = 10


def ping_current(url: str, opener=urllib.request.urlopen) -> bool:
    try:
        with opener(urllib.request.Request(url, headers={"User-Agent": "courtsplits-pipeline/1.0"}),
                    timeout=TIMEOUT_SECONDS) as response:
            return 200 <= response.status < 300
    except Exception as exc:
        logger.warning("Healthchecks.io ping failed (%s)", type(exc).__name__)
        return False
