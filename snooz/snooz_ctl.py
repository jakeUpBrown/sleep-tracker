#!/usr/bin/env python3
"""Control the SNOOZ saved by snooz_pair.py.

Usage:
  python snooz_ctl.py on [VOLUME]        turn on, optionally at VOLUME (0-100)
  python snooz_ctl.py off                turn off
  python snooz_ctl.py volume VOLUME      set volume (0-100)
  python snooz_ctl.py fadeout SECONDS    fade volume down and turn off over SECONDS

wake.py runs this for the alarm's fade. It first takes the SNOOZ from snooz_service.py (the web app's SNOOZ tab),
which holds the only Bluetooth connection while the tab is open.
"""
import asyncio
import json
import sys
import time
from datetime import timedelta
from pathlib import Path

from bleak import BleakScanner
from bleak_retry_connector import close_stale_connections_by_address
from pysnooz import (
    SnoozAdvertisementData,
    SnoozCommandResultStatus,
    SnoozDevice,
    SnoozDeviceModel,
    SnoozFirmwareVersion,
    set_volume,
    turn_off,
    turn_on,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from control import mailbox  # noqa: E402

CONFIG = Path.home() / "snooz.json"
CLAIM = mailbox.BASE / mailbox.SNOOZ_CLAIM
CLAIM_SLACK_SECONDS = 180  # on top of the fade: scanning, connecting and pysnooz's own retries
LET_GO_SECONDS = 10


def build_command(args: list[str]):
    if not args:
        sys.exit(__doc__)
    action = args[0]
    if action == "on":
        return turn_on(volume=int(args[1]) if len(args) > 1 else None)
    if action == "off":
        return turn_off()
    if action == "volume" and len(args) > 1:
        return set_volume(int(args[1]))
    if action == "fadeout" and len(args) > 1:
        return turn_off(duration=timedelta(seconds=int(args[1])))
    sys.exit(__doc__)


def service_has_it() -> bool:
    status = mailbox.read_json(mailbox.BASE / mailbox.SNOOZ_STATUS) or {}
    updated = status.get("updated")
    return (mailbox.number(updated) and abs(time.time() - updated) < 60
            and status.get("state") in ("connected", "connecting"))


async def take_over(seconds: float) -> None:
    try:
        mailbox.claim(CLAIM, seconds + CLAIM_SLACK_SECONDS)
    except OSError as e:  # the alarm's fade must still be tried
        print(f"could not claim the SNOOZ: {e}")
        return
    give_up = time.monotonic() + LET_GO_SECONDS
    while service_has_it() and time.monotonic() < give_up:
        await asyncio.sleep(0.2)


async def main() -> None:
    command = build_command(sys.argv[1:])
    if not CONFIG.exists():
        sys.exit(f"{CONFIG} not found. Run snooz_pair.py first.")
    await take_over(command.duration.total_seconds() if command.duration else 0)
    try:
        await run(command)
    finally:
        mailbox.release(CLAIM)


async def drop_stale_connection(address: str) -> None:
    """BlueZ keeps a connection whose program was killed, and a connected SNOOZ can't be found by a scan."""
    try:
        async with asyncio.timeout(LET_GO_SECONDS):
            await close_stale_connections_by_address(address)
    except Exception as e:  # the scan must still be tried
        print(f"could not check for an old connection: {type(e).__name__}: {e}")


async def run(command) -> None:
    saved = json.loads(CONFIG.read_text())

    await drop_stale_connection(saved["address"])
    ble_device = await BleakScanner.find_device_by_address(saved["address"], timeout=15)
    if ble_device is None:
        sys.exit(f"Couldn't find {saved['address']}. Is the SNOOZ on and the phone app closed?")

    adv = SnoozAdvertisementData(
        SnoozDeviceModel(saved["model"]),
        SnoozFirmwareVersion(saved["firmware"]),
        saved["password"],
    )
    device = SnoozDevice(ble_device, adv)
    try:
        result = await device.async_execute_command(command)
        if result.status == SnoozCommandResultStatus.SUCCESSFUL:
            print(f"Done in {result.duration}. State: {device.state}")
        else:
            print(f"Command failed: {result.status.name}")
    finally:
        await device.async_disconnect()


asyncio.run(main())
