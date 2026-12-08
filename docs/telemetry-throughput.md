# Telemetry throughput on the NUCLEO-F446RE

Batching eight ADC samples per transfer increased the received sample rate from about 2,438 to 9,743 samples/s and halved the telemetry DMA transfer rate. The batched stream used 46% of the configured UART line rate.

## Measured results

Each capture ran for about five seconds over the ST-LINK virtual COM port at 2,200,000 baud, 8N1. A sample contains four sensor readings and an elapsed timestamp. The estimated wire rate includes UART start and stop bits, protocol headers, and any heartbeats received during capture.

| Version and source | Bytes per DMA transfer | Samples per transfer | Evidence from capture | Samples/s | Estimated wire rate | Line use |
|---|---:|---:|---|---:|---:|---:|
| Separate float frames, `745869a` | 35 | 1 | 426,575 bytes, 60,931 individual value frames | ~2,437 | 853.1 kbit/s | 38.8% |
| Packed floats `$T`, `4018845` | 22 | 1 | 268,135 bytes, 12,186 frames | 2,437.2 | 536.3 kbit/s | 24.4% |
| Packed ADC `$R`, ring-buffer build based on `39733c7` | 12 | 1 | 146,316 bytes, 12,190 frames | 2,437.7 | 292.6 kbit/s | 13.3% |
| Batched ADC `$B`, working tree based on `39733c7` | 83 | 8 | 505,524 bytes, 48,720 samples in 6,090 batches | 9,743.2 | 1,011.0 kbit/s | 46.0% |

- The original format sends five frames per sample in one transfer. Divide its decoded frame rate by five to estimate the sample rate. The baseline uses the receive-timeout fix in `745869a`. Earlier captures that changed the serial timeout on every read undercounted throughput.
- Commit `9021d0a` introduced the packed ADC format. Commit `39733c7` added on-demand calibration. The measured `$R` row uses the later ring-buffer scheduler. Those commits can reproduce the wire format, while the exact scheduler used for the capture had no commit ID at report time.
- The `$B` header carries the sample count. Eight 10-byte samples and a three-byte header make 83 bytes. The firmware copies the batch out of the ring and keeps the DMA transmit buffer reserved until completion. A live check verified timestamp continuity across 100 consecutive batches (800 samples) and a system-off heartbeat after stopping.

## Reproduce a capture

Use the same NUCLEO-F446RE and ST-LINK connection. Put GNU Make, ARM GCC, and STM32CubeProgrammer on `PATH`, and install `pyserial` in the Python environment. Replace `COM3` if Windows assigned a different port. From the checkout being measured, run:

```powershell
New-Item -ItemType Directory -Force GRID_FORMING/build | Out-Null
make -C GRID_FORMING flash
if ($LASTEXITCODE -ne 0) { throw 'Firmware build or flash failed' }
python -B TestFrameWork/protocol_test.py --port COM3 --throughput 5 |
    Tee-Object -FilePath telemetry-capture.txt
```

Build the firmware and run the Python test from the same revision. To keep the active checkout intact, create a separate checkout for each historical capture with `git worktree add --detach <path> <commit>`. Use `745869a` for the original format, `4018845` for packed floats, and `39733c7` for the committed packed ADC format with calibration. For an uncommitted batched build based on `39733c7`, preserve the exact firmware and decoder diff with `git diff --binary --output=telemetry-batch.patch 39733c7 -- GRID_FORMING TestFrameWork`.

Record the revision, serial port, capture duration, received bytes, and decoded frame and sample counts. For calibration-capable builds, run `python -B TestFrameWork/protocol_test.py --port COM3 --adc-calibration` to record the coefficients the board returns. The throughput command fetches those coefficients before the timed capture and sends the stop command afterward.

## Baud rate sweep

For each protocol version, the sweep captured a three-second reference at 2.2 Mbaud, screened lower baud rates for two seconds each, then retested the lowest passing candidate for ten seconds. A rate passed when the receiver saw an idle heartbeat, decoded at least 99% of the reference sample rate, and recognized frame boundaries for at least 99% of received bytes. Frame coverage measures framing only.

| Version | Lowest tested baud that passed | Samples/s in 10-second confirmation | Next lower rate tested | Samples/s at lower rate |
|---|---:|---:|---:|---:|
| Separate floats (`745869a`) | 850,000 | 2,435.4 | 825,000 | 1,217.5 |
| Packed floats (`4018845`) | 535,000 | 2,435.8 | 525,000 | 2,212.5 |
| Packed ADC (`9021d0a`) | 290,000 | 2,437.3 | 285,000 | 2,298.9 |
| Batched ADC (working tree based on `39733c7`) | 1,000,000 | 9,741.2 | 980,000 | 9,547.2 |

These are the lowest passing settings in the tested increments on this board and ST-LINK connection. The batched format requires more bandwidth because it delivers nearly four times as many samples. [Capture results for every setting](telemetry-baud-sweep.csv)

To repeat the sweep, set `USARTxHandle.USARTConfig.USART_Baud` in the firmware and the host serial baud rate to the same candidate value. Rebuild and flash at each step. Confirm the idle heartbeat, send `$X\x01`, allow 0.3 seconds for the stream to settle, capture for the specified interval, and send `$X\x02` afterward. Count complete `VCFDZ` sequences as samples for the original format and count eight samples per `$B` frame.
