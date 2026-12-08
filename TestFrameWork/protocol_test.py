import argparse
import math
import serial
import time
import struct
from collections import deque

ser = serial.Serial()
adc_calibration = None
sampling_hz = None
telemetry_samples = deque()

def usartConfig(port='COM6'):
    global adc_calibration, sampling_hz
    adc_calibration = None
    sampling_hz = None
    telemetry_samples.clear()
    ser.baudrate = 2200000
    ser.port = port
    ser.timeout = None
    ser.bytesize = serial.EIGHTBITS
    ser.parity = serial.PARITY_NONE
    ser.stopbits = serial.STOPBITS_ONE
    ser.open()


TELEMETRY_VALUES = struct.Struct('!5f')
ADC_SAMPLE_SIZE = 6
TIMESTAMP = struct.Struct('!f')
RAW_TELEMETRY_SIZE = ADC_SAMPLE_SIZE + TIMESTAMP.size
TELEMETRY_SIZES = {b'T': TELEMETRY_VALUES.size, b'R': RAW_TELEMETRY_SIZE}
BATCH_LAYOUTS = {b'B': (0, RAW_TELEMETRY_SIZE), b'Q': (TIMESTAMP.size, ADC_SAMPLE_SIZE)}
TELEMETRY_KINDS = (*TELEMETRY_SIZES, *BATCH_LAYOUTS)
# The firmware's DMA interface accepts at most 255 bytes per transfer.
MAX_BATCH_BYTES = 255
TELEMETRY_FIELDS = ('V', 'C', 'F', 'D', 'Z')
ADC_CALIBRATION = struct.Struct('!8f')


def _decode_telemetry(kind, payload, calibration=None, elapsed_time=None):
    if kind == b'T':
        return TELEMETRY_VALUES.unpack(payload)

    first_pair = int.from_bytes(payload[:3], 'big')
    second_pair = int.from_bytes(payload[3:6], 'big')
    counts = (first_pair >> 12, first_pair & 0xFFF, second_pair >> 12, second_pair & 0xFFF)
    if elapsed_time is None:
        elapsed_time, = TIMESTAMP.unpack_from(payload, ADC_SAMPLE_SIZE)
    values = tuple(count * scale + offset for count, (scale, offset) in zip(counts, calibration))
    return (*values, elapsed_time)


def _telemetry_samples(kind, payload):
    if kind not in BATCH_LAYOUTS:
        yield payload, None
        return

    prefix_size, sample_size = BATCH_LAYOUTS[kind]
    first_time = TIMESTAMP.unpack_from(payload)[0] if prefix_size else None
    for index, offset in enumerate(range(prefix_size, len(payload), sample_size)):
        elapsed_time = first_time
        if first_time is not None and index:
            if sampling_hz is None:
                raise ValueError('No sampling frequency received in the heartbeat')
            elapsed_time += index / sampling_hz
        yield payload[offset:offset + sample_size], elapsed_time


def _record_heartbeat(payload):
    global sampling_hz
    if payload[1]:
        sampling_hz = payload[1] * 100


def _extract_frames(pending):
    offset = 0
    while (header := pending.find(b'$', offset)) != -1:
        if len(pending) - header < 2:
            break
        kind = bytes(pending[header + 1:header + 2])
        if kind in TELEMETRY_SIZES:
            body = header + 2
            size = TELEMETRY_SIZES[kind]
        elif kind in BATCH_LAYOUTS:
            if len(pending) - header < 3:
                break
            count = pending[header + 2]
            prefix_size, sample_size = BATCH_LAYOUTS[kind]
            size = prefix_size + count * sample_size
            if not count or size + 3 > MAX_BATCH_BYTES:
                offset = header + 1
                continue
            body = header + 3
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
            if kind == b'S':
                _record_heartbeat(payload)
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
    status, frequency, reserved = struct.unpack('!bB2s', payload)
    return len(payload), kind, status, frequency, reserved


def readTelemetry():
    if not telemetry_samples:
        kind, payload = _read_frame(TELEMETRY_KINDS)
        if kind == b'Q' and sampling_hz is None:
            previous_timeout = ser.timeout
            ser.timeout = 0.05
            try:
                _read_frame((b'S',), deadline=time.monotonic() + 2)
            finally:
                ser.timeout = previous_timeout
        telemetry_samples.extend((kind, sample, elapsed_time)
                                 for sample, elapsed_time in _telemetry_samples(kind, payload))
    kind, payload, elapsed_time = telemetry_samples.popleft()
    calibration = getADCCalibration() if kind != b'T' else None
    return len(payload), kind, _decode_telemetry(kind, payload, calibration, elapsed_time)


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
            if kind == b'S':
                _record_heartbeat(payload)
            if kind in TELEMETRY_KINDS:
                telemetry_count += 1
                if kind in BATCH_LAYOUTS:
                    prefix_size, sample_size = BATCH_LAYOUTS[kind]
                    sample_count += (len(payload) - prefix_size) // sample_size
                else:
                    sample_count += 1
                payload_bytes += len(payload)
                if first_sample is None:
                    first_sample = kind, payload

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
            samples = _telemetry_samples(kind, payload)
            sample, elapsed_time = next(samples)
            values = _decode_telemetry(kind, sample, adc_calibration, elapsed_time)
            print(f"First decoded sample: {dict(zip(TELEMETRY_FIELDS, values))}")
            if kind == b'Q' and sampling_hz is not None:
                last_time = elapsed_time
                for _, last_time in samples:
                    pass
                print(f"First batch timestamps: {elapsed_time:.9f} to {last_time:.9f} s "
                      f"(heartbeat sampling rate: {sampling_hz:,} Hz)")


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
