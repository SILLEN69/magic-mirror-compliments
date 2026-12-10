import argparse
import struct
import time
from smbus import SMBus

parser = argparse.ArgumentParser(description="Testa LIS3DH-knackningar. Ctrl+C avslutar.")
parser.add_argument("--seconds", type=float, default=0)
parser.add_argument("--threshold", type=int, default=12)
args = parser.parse_args()
if not 1 <= args.threshold <= 127:
    parser.error("threshold ska vara mellan 1 och 127")
bus = SMBus(1)
saved = {}
address = None
try:
    for candidate in (0x18, 0x19):
        try:
            if bus.read_byte_data(candidate, 0x0f) == 0x33:
                address = candidate
                break
        except OSError:
            pass
    if address is None:
        raise SystemExit("LIS3DH hittades inte.")
    settings = {0x20: 0x77, 0x21: 0x34, 0x23: 0x88,
                0x38: 0x15, 0x3a: 0x80 | args.threshold,
                0x3b: 20, 0x3c: 20, 0x3d: 0}
    for register in settings:
        saved[register] = bus.read_byte_data(address, register)
    for register, value in settings.items():
        bus.write_byte_data(address, register, value)
    time.sleep(0.2)
    bus.read_byte_data(address, 0x26)
    bus.read_byte_data(address, 0x39)
    print(f"LIS3DH {address:#04x}. Knacka forsiktigt pa ramen. Ctrl+C avslutar.", flush=True)
    started = time.monotonic()
    last_report = started - 1
    last_knock = started
    count = 0
    while not args.seconds or time.monotonic() - started < args.seconds:
        now = time.monotonic()
        click = bus.read_byte_data(address, 0x39)
        if click & 0x40 and now - last_knock >= 0.15:
            count += 1
            last_knock = now
            print(f"KNACK {count}", flush=True)
        if now - last_report >= 1:
            data = bus.read_i2c_block_data(address, 0xa8, 6)
            values = [(v >> 4) / 1000 for v in struct.unpack("<hhh", bytes(data))]
            print("X={:+.3f}g Y={:+.3f}g Z={:+.3f}g".format(*values), flush=True)
            last_report = now
        time.sleep(0.01)
except KeyboardInterrupt:
    print("Test avslutat.")
finally:
    if address is not None:
        for register, value in saved.items():
            bus.write_byte_data(address, register, value)
    bus.close()
