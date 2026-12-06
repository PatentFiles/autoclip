"""AutoClip's hosted lightweight scheduler (deploy as a separate, single replica).

This does not run in the Bolt browser. Use a supervised, always-on worker so
the queue advances even after users close their browsers.
"""

import argparse
import logging
import os
import time

from . import monitoring, publishing, thumbnails
from .operations import configure_logging, require_deployment_configuration

log = logging.getLogger("autoclip.automation")


def main():
    require_deployment_configuration()
    if os.getenv("AUTOCLIP_ENV") in ("production", "staging"):
        configure_logging("autoclip-automation")
    parser = argparse.ArgumentParser(description="AutoClip social publisher and channel monitor")
    parser.add_argument("--once", action="store_true", help="Process one scheduled cycle and exit")
    parser.add_argument("--interval", type=int, default=60, help="Loop interval in seconds")
    args = parser.parse_args()
    if os.getenv("AUTOCLIP_ENV") not in ("production", "staging"):
        logging.basicConfig(
            level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
        )
    if not os.getenv("DATABASE_URL"):
        raise SystemExit("DATABASE_URL is not configured for the monitoring worker.")
    while True:
        try:
            # A crashed upload could already exist on YouTube. Mark stale
            # claims for review instead of risking an automatic duplicate.
            recovered = publishing.reconcile_stale()
            if recovered:
                log.warning("%s interrupted uploads require manual YouTube review.", recovered)
            # Publishing is intentionally serialized by default to control traffic.
            published = publishing.run_once()
            if published:
                log.info("Processed a scheduled YouTube queue item.")
        except Exception as exc:
            log.warning(
                "Publishing cycle failed (%s); no automatic duplicate upload started.",
                type(exc).__name__,
            )
        try:
            if os.getenv("YOUTUBE_DATA_API_KEY"):
                result = monitoring.poll_once(limit=20)
                if result["checked"] or result["errors"]:
                    log.info(
                        "Monitoring checked %s channels and found %s new videos (%s errors)",
                        result["checked"],
                        result["new_videos"],
                        result["errors"],
                    )
        except Exception as exc:
            log.warning("Channel monitoring cycle failed (%s).", type(exc).__name__)
        try:
            count = thumbnails.poll_pending(limit=4)
            if count:
                log.info("Attached %s completed AI thumbnails to projects", count)
        except Exception as exc:
            log.warning("Thumbnail reconciliation failed (%s).", type(exc).__name__)
        if args.once:
            return
        time.sleep(max(30, min(3600, args.interval)))


if __name__ == "__main__":
    main()
