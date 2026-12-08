import argparse
import math
import serial
import time
import struct

ser = serial.Serial()

def usartConfig(port='COM6'):
    ser.baudrate = 2200000
    ser.port = port
    ser.timeout = None
    ser.bytesize = serial.EIGHTBITS
    ser.parity = serial.PARITY_NONE
    ser.stopbits = serial.STOPBITS_ONE
    ser.open()


TELEMETRY_VALUES = struct.Struct('!5f')
RAW_TELEMETRY_SIZE = 10
TELEMETRY_SIZES = {b'T': TELEMETRY_VALUES.size, b'R': RAW_TELEMETRY_SIZE}
TELEMETRY_FIELDS = ('V', 'C', 'F', 'D', 'Z')


def _decode_telemetry(kind, payload):
    if kind == b'T':
        return TELEMETRY_VALUES.unpack(payload)

    first_pair = int.from_bytes(payload[:3], 'big')
    second_pair = int.from_bytes(payload[3:6], 'big')
    grid = first_pair >> 12
    load = first_pair & 0xFFF
    inverter = second_pair >> 12
    dc = second_pair & 0xFFF
    elapsed_time, = struct.unpack_from('!f', payload, 6)

    # Match the sensor calibration in stm32f446xx_control.h.
    return (
        (grid / 4095 - 0.5) * 3.3 * 27.5,
        (load / 4095 - 0.5) * 3.3 * 3.07933,
        (inverter / 4095 - 0.5) * 3.3 * 3.02730,
        dc / 4095 * 26.51,
        elapsed_time,
    )


def _extract_frames(pending):
    offset = 0
    while (header := pending.find(b'$', offset)) != -1:
        if len(pending) - header < 2:
            break
        kind = bytes(pending[header + 1:header + 2])
        if kind in TELEMETRY_SIZES:
            body = header + 2
            size = TELEMETRY_SIZES[kind]
        elif kind == b'S':
            if len(pending) - header < 3:
                break
            if pending[header + 2] != 4:
                offset = header + 1
                continue
            body = header + 3
            size = 4
        else:
            offset = header + 1
            continue

        end = body + size
        if end > len(pending):
            break
        yield kind, bytes(pending[body:end])
        offset = end
    del pending[:header if header != -1 else len(pending)]


def _read_frame(wanted=None):
    pending = bytearray()
    while True:
        received = ser.read(1)
        if not received:
            raise TimeoutError("Timed out waiting for a protocol frame")
        pending.extend(received)
        for kind, payload in _extract_frames(pending):
            if wanted is None or kind in wanted:
                return kind, payload


def readPacket():
    kind, payload = _read_frame()
    if kind == b'S':
        return bytes([len(payload)]) + payload[:2]
    return payload


def readHeartBeat():
    kind, payload = _read_frame((b'S',))
    status, frequency, reserved = struct.unpack('!bb2s', payload)
    return len(payload), kind, status, frequency, reserved


def readTelemetry():
    kind, payload = _read_frame(TELEMETRY_SIZES)
    return len(payload), kind, _decode_telemetry(kind, payload)


def command(command):
    while(True):
        if(ser.is_open):
            print("Testing Command: System " +command+ "\n")
            s = b'$'+b'X'+bytes.fromhex(command)
            ser.write(s)
            break

def testCommands():
    command('01')
    time.sleep(2)
    s = readHeartBeat()
    print("Status: "+str(s)+'\n')
    command('04')
    time.sleep(2)
    s = readHeartBeat()
    print("Status: "+str(s)+'\n')
    command('03')
    time.sleep(2)
    s = readHeartBeat()
    print("Status: "+str(s)+'\n')
    command('02')
    time.sleep(2)
    s = readHeartBeat()
    print("Status: "+str(s)+'\n')

def testTelemetry():
    while(True):
        if(ser.is_open):
            length, kind, values = readTelemetry()
            fields = dict(zip(TELEMETRY_FIELDS, values))
            print(f"Packet {kind!r} ({length} payload bytes): {fields}")

def testHeartBeat():
    while(True):
        if(ser.is_open):
            len, t, s, f, r = readHeartBeat()
            print("Status: "+str(t)+" Long: "+f"{len}| Status {s} Frequency {f} \n")


def testThroughput(duration):
    ser.timeout = min(0.02, duration)
    byte_count = 0
    telemetry_count = 0
    payload_bytes = 0
    first_sample = None
    pending = bytearray()
    start = time.perf_counter()
    deadline = start + duration
    while time.perf_counter() < deadline:
        received = ser.read(ser.in_waiting or 1)
        byte_count += len(received)
        pending.extend(received)

        for kind, payload in _extract_frames(pending):
            if kind in TELEMETRY_SIZES:
                telemetry_count += 1
                payload_bytes += len(payload)
                if first_sample is None:
                    first_sample = kind, payload

    elapsed = time.perf_counter() - start
    parity_bits = int(ser.parity != serial.PARITY_NONE)
    bits_per_character = 1 + ser.bytesize + parity_bits + ser.stopbits
    wire_rate = byte_count * bits_per_character / elapsed
    data_capacity = ser.baudrate * ser.bytesize / bits_per_character
    print(f"Received {byte_count:,} bytes and {telemetry_count:,} telemetry frames in {elapsed:.3f} s")
    print(f"Serial data throughput (all received bytes): {byte_count * ser.bytesize / elapsed:,.0f} bit/s")
    payload_rate = payload_bytes * 8 / elapsed
    print(f"Telemetry payload throughput: {payload_rate:,.0f} bit/s")
    print(f"Telemetry sample rate: {telemetry_count / elapsed:,.1f} samples/s")
    print(f"Estimated UART wire throughput (with framing): {wire_rate:,.0f} bit/s")
    print(f"Theoretical UART line rate: {ser.baudrate:,} bit/s")
    print(f"Theoretical serial data capacity: {data_capacity:,.0f} bit/s")
    print(f"Estimated line utilization: {wire_rate / ser.baudrate:.1%}")
    if first_sample is not None:
        fields = dict(zip(TELEMETRY_FIELDS, _decode_telemetry(*first_sample)))
        print(f"First decoded sample: {fields}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', default='COM6', help='serial port (default: COM6)')
    parser.add_argument('--throughput', type=float, metavar='SECONDS',
                        help='measure receive throughput with telemetry enabled')
    args = parser.parse_args()
    if args.throughput is not None and (not math.isfinite(args.throughput) or args.throughput <= 0):
        parser.error('--throughput must be a finite, positive number of seconds')

    usartConfig(args.port)
    try:
        if args.throughput is None:
            command('01')
            time.sleep(2)
            s = readHeartBeat()
            print("Status: "+str(s)+'\n')
        else:
            try:
                ser.reset_input_buffer()
                command('01')
                ser.flush()
                testThroughput(args.throughput)
            finally:
                command('02')
                ser.flush()
    finally:
        ser.close()
