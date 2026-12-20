"""List the outlets on your Tapo power strip/plug, so you can set "outlet_name" in config.json.

    TAPO_EMAIL=... TAPO_PASSWORD=... python tools/find_outlets.py
"""
import asyncio, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import config
from kasa import Discover, Credentials

async def main():
    d = await Discover.discover_single(config.PLUG_IP, credentials=Credentials(config.env("TAPO_EMAIL"), config.env("TAPO_PASSWORD")))
    await d.update()
    print("device:", d.alias)
    for c in (d.children or [d]): print("  outlet:", repr(c.alias), "(on)" if c.is_on else "(off)")
asyncio.run(main())
