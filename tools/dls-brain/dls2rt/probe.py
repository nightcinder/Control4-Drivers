"""Hold a read-only actuator session and timestamp its protocol transcript."""

import argparse
import asyncio
from dataclasses import replace
from datetime import UTC, datetime
import os

from dls.config import load_config

from .link import ActuatorMonitor


def print_line(message):
    print(f"{datetime.now(UTC).isoformat()} {message}", flush=True)


async def probe(config, host, port, token, hours):
    monitor = ActuatorMonitor(
        host, port, token, watched_light_ids=replace(config, shadow=True).watched_light_ids,
        on_event=lambda event: None,
        log=print_line, trace=lambda direction, line: print_line(f"{direction} {line}"),
    )
    task = asyncio.create_task(monitor.run())
    try:
        await asyncio.wait_for(asyncio.shield(task), hours * 3600)
    except TimeoutError:
        pass
    finally:
        await monitor.stop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hours", type=float, required=True)
    args = parser.parse_args()
    host = os.environ.get("DLS2_ACTUATOR_HOST") or os.environ.get("EA1_HOST")
    token = os.environ.get("DLS2_TOKEN")
    if not host or not token or not args.hours > 0:
        parser.error("set DLS2_ACTUATOR_HOST and DLS2_TOKEN and provide positive --hours")
    config = load_config(os.environ.get("DLS2_CONFIG") or "/config/house.yaml")
    asyncio.run(probe(config, host, int(os.environ.get("DLS2_ACTUATOR_PORT") or "8732"), token, args.hours))


if __name__ == "__main__":
    main()
