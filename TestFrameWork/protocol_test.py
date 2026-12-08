import argparse
import math
import serial
import time
import struct
from collections import deque

ser = serial.Serial()
adc_calibration = None
telemetry_samples = deque()

def usartConfig(port='COM6'):
    global adc_calibration
    adc_calibration = None
    telemetry_samples.clear()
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
TELEMETRY_KINDS = (*TELEMETRY_SIZES, b'B')
# The firmware's DMA interface accepts at most 255 bytes per transfer.
MAX_BATCH_SAMPLES = (255 - 3) // RAW_TELEMETRY_SIZE
TELEMETRY_FIELDS = ('V', 'C', 'F', 'D', 'Z')
ADC_CALIBRATION = struct.Struct('!8f')


def _decode_telemetry(kind, payload, calibration=None):
    if kind == b'T':
        return TELEMETRY_VALUES.unpack(payload)

    first_pair = int.from_bytes(payload[:3], 'big')
    second_pair = int.from_bytes(payload[3:6], 'big')
    counts = (first_pair >> 12, first_pair & 0xFFF, second_pair >> 12, second_pair & 0xFFF)
    elapsed_time, = struct.unpack_from('!f', payload, 6)
    values = tuple(count * scale + offset for count, (scale, offset) in zip(counts, calibration))
    return (*values, elapsed_time)


def _extract_frames(pending):
    offset = 0
    while (header := pending.find(b'$', offset)) != -1:
        if len(pending) - header < 2:
            break
        kind = bytes(pending[header + 1:header + 2])
        if kind in TELEMETRY_SIZES:
            body = header + 2
            size = TELEMETRY_SIZES[kind]
        elif kind == b'B':
            if len(pending) - header < 3:
                break
            count = pending[header + 2]
            if not 1 <= count <= MAX_BATCH_SAMPLES:
                offset = header + 1
                continue
            body = header + 3
            size = count * RAW_TELEMETRY_SIZE
        elif kind == b'C':
            body = header + 2
            size = ADC_CALIBRATION.size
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


def _read_frame(wanted=None, deadline=None):
    pending = bytearray()
    while deadline is None or time.monotonic() < deadline:
        received = ser.read(1)
        if not received:
            if deadline is None:
                break
            continue
        pending.extend(received)
        for kind, payload in _extract_frames(pending):
            if wanted is None or kind in wanted:
                return kind, payload
    raise TimeoutError("Timed out waiting for a protocol frame")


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
    if not telemetry_samples:
        kind, payload = _read_frame(TELEMETRY_KINDS)
        if kind == b'B':
            telemetry_samples.extend(
                (kind, payload[offset:offset + RAW_TELEMETRY_SIZE])
                for offset in range(0, len(payload), RAW_TELEMETRY_SIZE)
            )
        else:
            telemetry_samples.append((kind, payload))
    kind, payload = telemetry_samples.popleft()
    calibration = getADCCalibration() if kind != b'T' else None
    return len(payload), kind, _decode_telemetry(kind, payload, calibration)


def getADCCalibration():
    global adc_calibration
    if adc_calibration is not None:
        return adc_calibration

    previous_timeout = ser.timeout
    ser.timeout = 0.05
    try:
        for _ in range(2):
            ser.write(b'$X\x05')
            ser.flush()
            try:
                _, payload = _read_frame((b'C',), deadline=time.monotonic() + 0.5)
                coefficients = ADC_CALIBRATION.unpack(payload)
                if all(math.isfinite(value) for value in coefficients):
                    adc_calibration = tuple(zip(coefficients[::2], coefficients[1::2]))
                    return adc_calibration
            except TimeoutError:
                continue
        raise TimeoutError("No valid ADC calibration response to command 05")
    finally:
        ser.timeout = previous_timeout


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
    sample_count = 0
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
            if kind in TELEMETRY_KINDS:
                telemetry_count += 1
                sample_count += len(payload) // RAW_TELEMETRY_SIZE if kind == b'B' else 1
                payload_bytes += len(payload)
                if first_sample is None:
                    first_sample = kind, payload[:RAW_TELEMETRY_SIZE] if kind == b'B' else payload

    elapsed = time.perf_counter() - start
    parity_bits = int(ser.parity != serial.PARITY_NONE)
    bits_per_character = 1 + ser.bytesize + parity_bits + ser.stopbits
    wire_rate = byte_count * bits_per_character / elapsed
    data_capacity = ser.baudrate * ser.bytesize / bits_per_character
    print(f"Received {byte_count:,} bytes and {sample_count:,} samples "
          f"in {telemetry_count:,} telemetry frames over {elapsed:.3f} s")
    print(f"Serial data throughput (all received bytes): {byte_count * ser.bytesize / elapsed:,.0f} bit/s")
    payload_rate = payload_bytes * 8 / elapsed
    print(f"Telemetry payload throughput: {payload_rate:,.0f} bit/s")
    print(f"Telemetry sample rate: {sample_count / elapsed:,.1f} samples/s")
    print(f"Telemetry frame rate: {telemetry_count / elapsed:,.1f} frames/s")
    print(f"Estimated UART wire throughput (with framing): {wire_rate:,.0f} bit/s")
    print(f"Theoretical UART line rate: {ser.baudrate:,} bit/s")
    print(f"Theoretical serial data capacity: {data_capacity:,.0f} bit/s")
    print(f"Estimated line utilization: {wire_rate / ser.baudrate:.1%}")
    if first_sample is not None:
        kind, payload = first_sample
        if kind != b'T' and adc_calibration is None:
            print("Raw telemetry received, but the board did not supply ADC calibration.")
        else:
            values = _decode_telemetry(kind, payload, adc_calibration)
            print(f"First decoded sample: {dict(zip(TELEMETRY_FIELDS, values))}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', default='COM6', help='serial port (default: COM6)')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--throughput', type=float, metavar='SECONDS',
                      help='measure receive throughput with telemetry enabled')
    mode.add_argument('--adc-calibration', action='store_true',
                      help='request and print the board ADC calibration')
    args = parser.parse_args()
    if args.throughput is not None and (not math.isfinite(args.throughput) or args.throughput <= 0):
        parser.error('--throughput must be a finite, positive number of seconds')

    usartConfig(args.port)
    try:
        if args.adc_calibration:
            try:
                calibration = getADCCalibration()
            except TimeoutError as error:
                parser.exit(1, f"{error}\n")
            for field, (scale, offset) in zip(TELEMETRY_FIELDS, calibration):
                print(f"{field}: value = count * {scale:.9g} + ({offset:.9g})")
        elif args.throughput is None:
            command('01')
            time.sleep(2)
            s = readHeartBeat()
            print("Status: "+str(s)+'\n')
        else:
            try:
                getADCCalibration()
            except TimeoutError:
                pass  # Older firmware can still be measured.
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
