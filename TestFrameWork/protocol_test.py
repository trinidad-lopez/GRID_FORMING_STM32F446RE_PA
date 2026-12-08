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


def readPacket():
    while(True):
        if(ser.is_open):
            while(True):
                s = ser.read(1)
                if(chr(s[0]) == '$'):
                    s = ser.read(1)
                    if(chr(s[0]) != 'S'):
                        s = ser.read(5)
                    else:
                        s = ser.read(3)
                    break
            break
    return s

def readHeartBeat():
    while(True):
        print("Checking if port is open to receive heartbeat\n")
        if(ser.is_open):
            print("Port open")
            ser.reset_input_buffer()
            while(True):
                s = ser.read(1)
                if(chr(s[0]) == '$'):
                    t = ser.read(1)
                    if(chr(t[0]) == 'S'):
                        len = struct.unpack('!b', ser.read(1))[0]
                        s = struct.unpack('!b', ser.read(1))[0]
                        f = struct.unpack('!b', ser.read(1))[0]
                        r = ser.read(2)
                        break
            break
    return len, t, s, f, r

def readTelemetry():
    while(True):
        if(ser.is_open):
            while(True):
                s = ser.read(1)
                if(chr(s[0]) == '$'):
                    t = ser.read(1)
                    if(chr(t[0]) != 'S'):
                        len = struct.unpack('!b', ser.read(1))[0]
                        v = struct.unpack('!f', ser.read(4))
                        break
            break
    return len, t, v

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
            len, t, value = readTelemetry()
            print("Packet: "+str(t)+"Long: "+f"{len}| {value} \n")

def testHeartBeat():
    while(True):
        if(ser.is_open):
            len, t, s, f, r = readHeartBeat()
            print("Status: "+str(t)+" Long: "+f"{len}| Status {s} Frequency {f} \n")


def testThroughput(duration):
    ser.reset_input_buffer()
    byte_count = 0
    telemetry_count = 0
    pending = bytearray()
    start = time.perf_counter()
    deadline = start + duration
    while (remaining := deadline - time.perf_counter()) > 0:
        ser.timeout = min(0.05, remaining)
        received = ser.read(ser.in_waiting or 1)
        byte_count += len(received)
        pending.extend(received)

        # Both telemetry and heartbeat frames have a four-byte body.
        offset = 0
        while (header := pending.find(b'$', offset)) != -1:
            if len(pending) - header < 7:
                offset = header
                break
            kind, length = pending[header + 1:header + 3]
            if not (ord('A') <= kind <= ord('Z') and length == 4):
                offset = header + 1
                continue
            if kind != ord('S'):
                telemetry_count += 1
            offset = header + 7
        else:
            offset = len(pending)
        del pending[:offset]

    elapsed = time.perf_counter() - start
    parity_bits = int(ser.parity != serial.PARITY_NONE)
    bits_per_character = 1 + ser.bytesize + parity_bits + ser.stopbits
    wire_rate = byte_count * bits_per_character / elapsed
    data_capacity = ser.baudrate * ser.bytesize / bits_per_character
    print(f"Received {byte_count:,} bytes and {telemetry_count:,} telemetry frames in {elapsed:.3f} s")
    print(f"Serial data throughput (all received bytes): {byte_count * ser.bytesize / elapsed:,.0f} bit/s")
    print(f"Telemetry payload throughput (four bytes per frame): {telemetry_count * 32 / elapsed:,.0f} bit/s")
    print(f"Estimated UART wire throughput (with framing): {wire_rate:,.0f} bit/s")
    print(f"Theoretical UART line rate: {ser.baudrate:,} bit/s")
    print(f"Theoretical serial data capacity: {data_capacity:,.0f} bit/s")
    print(f"Estimated line utilization: {wire_rate / ser.baudrate:.1%}")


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
                command('01')
                ser.flush()
                testThroughput(args.throughput)
            finally:
                command('02')
                ser.flush()
    finally:
        ser.close()
