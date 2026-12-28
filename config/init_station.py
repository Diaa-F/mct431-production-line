"""Create matching local station credentials before building ESP32 B."""
from pathlib import Path
import secrets

def main():
    config = Path(__file__).resolve().parent
    key = config / "station.local.key"
    header = config.parent / "firmware/esp32_b_inspection/main/mqtt_config_local.h"
    if key.exists() or header.exists():
        raise SystemExit("Station credentials already exist or are incomplete. Check both local files before changing them.")
    token = secrets.token_hex(16)
    with key.open("x", encoding="ascii") as f:
        f.write(token)
    with header.open("x", encoding="ascii") as f:
        f.write(f'#pragma once\n#define STATION_KEY "{token}"\n')
    print("Local station credentials created. Rebuild ESP32 B before connecting.")

if __name__ == "__main__":
    main()
