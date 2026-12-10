# Vaibhav's laptop (`agavaibh`): main workstation from 5 Dec 2026 (helper from 4 Dec)

**5 Dec 2026 (T-253, Shivam):** this laptop is main until at least 10 Jan 2027 and Perfect_Machine is a helper;
agents (Claude, OpenCode, agy) run only through T3 Code. Repo: `C:/Users/warri/Downloads/Info_Diffusion_Model`; data copy
from the PC: manifest `C:/RealityEngine/move_2026-12-05/`.

Optional helper, as `machines/PERFECT_MACHINE.md` says: use it when online, never depend on it.

## Setup as main (5 Dec 2026, T-253)
- Master copy of the stores. Do not write to the PC's stores. Repo `C:/Users/warri/Downloads/Info_Diffusion_Model`
  (T3 project "Reality-Engine (laptop main)"); the older `C:/Users/agarw/OneDrive/...` checkout is not to be used for
  new work.
- `D:` is a `subst` of `C:/RealityEngine_D`, restored at boot by `C:/RealityEngine/setup_admin.ps1`. User variable
  `REALITY_DATA_ROOT` points at the repo's `reality_engine/data`.
- 5,894 junctions recreated (`C:/RealityEngine/move_2026-12-05/junctions.py`). Copy tools there: `pull.py`,
  `final.py`, `manifest.json`. The PC served files read-only with `rclone` over the direct cable (10.77.0.1).
- Checked 5 Dec: `quick_check` ok on equity_intelligence, results_xbrl, results_notes, concall_facts, ar_facts,
  deck_figures, bse_announcements; `reality-data` (35 tools) and `code-tools` answer. `chunks_v2.db` was on neither
  machine.
- T3 providers: Claude, OpenCode (Go and Kilo), Antigravity SV (Hydrogen), Antigravity Neo. T3 runs as `t3 serve`
  in the background; anyone on the LAN or tailnet can reach its port, with the pairing code as the only lock.
- Tests must not run in the main checkout (T-255: they write to the live stores).
- When the laptop is returned: remove the 51 moved key variables and the copied data (T-253).
- Heartbeat (Shivam, 5 Dec, standing): T3 scheduled task `heartbeat-55m (keep caches warm)` (`scheduled-task:02d4e67c-666f-4c2e-8532-cb5ee00b8ba9`, project "Reality-Engine (laptop main)", every 3,300,000 ms) pings every unsettled or working thread on this laptop and the PC: `steer` for running threads, `auto` for idle ones, finished delegated children skipped. Check it with `list_scheduled_tasks`; keep it enabled.
- Telegram is not signed in here: run Telegram fetching on Perfect_Machine (Shivam, 5 Dec). Battery sleep setting
  updated by Shivam (5 Dec). The move's temporary rclone servers on the PC were stopped 5 Dec 19:15 IST; the key
  bundle files are gone. The stale T3 projects for the two old clones were archived (5 Dec).
- Three clones of the repo sit on this laptop; only the one above is live. `C:/Users/agarw/OneDrive/Documents/T3 Info
  Diffusion/Reality-Engine` (T3 project "Reality-Engine", no stores, old `.mcp.json` naming retired servers) and
  `C:/Users/agarw/Reality-Engine` (old clone at `2eeb693f`) are stale. A session opened there loads old rules, so
  `load_context.py` prints WRONG CHECKOUT (`CANONICAL`); open threads in "Reality-Engine (laptop main)".
- End-to-end check, 5 Dec ~18:50-19:05 IST (Claude): junctions 5,894 of 5,894 resolve; D: subst is in the registry
  (`DOS Devices`), so it survives a reboot; Python 3.14.7 imports `reality_engine`, duckdb, numpy; `gh` logged in;
  rclone `gdrive:` lists; `reality-data` answers (pilot3_sql, price, search_docs, catalog on `truth_2026-12-05`);
  git hooks pre-commit, commit-msg, post-commit installed. The PC's final T-242 outputs (`ar_full.db` 18:53,
  `results_r3.db` 16:40, both REPORT.md) were copied to `C:/RealityEngine/t242/` and pass `quick_check`.
- The Access notes below were written for the helper period (4 Dec) and have not been re-checked.

- Laptop to PC T3 link (re-paired 8 Dec 2026, full access, expires 6 Jan 2027): T3 saves the PC's advertised
  addresses (`https://perfect-machine.taild2c843.ts.net`, then a `t3coderelay.com` address), not the address typed in
  the link card. Pairing with `http://10.77.0.1:3773` filled in still saved those, so the link runs over Tailscale
  (direct over home Wi-Fi), not the cable. Do not unlink and retry for this. For large copies address `10.77.0.1`
  directly (cable up and the PC's port 3773 answering on 8 Dec). Saved address: table `peer_environment_links` in
  `%USERPROFILE%/.t3/userdata/statev2.sqlite` (read only).

## Access
- Tailscale `agavaibh` (100.107.119.117). T3 environment link `agavaibh` (full access, expires 2 Jan 2027):
  start work there with `delegate_task` (`target.environmentId` + projectId of `delegation-scratch`,
  `C:\Users\agarw\delegation-scratch`); only the Claude provider is installed there (no OpenCode, no agy).
- The T3 background service (port 3773) holds the default T3 home and starts at boot; the desktop app uses
  `T3CODE_HOME=%USERPROFILE%\.t3-app`. Do not run `t3 service uninstall`: that cuts the link.
- The two homes keep separate project lists. The link (and so this PC) sees only the service's projects:
  `delegation-scratch` and, from 4 Dec, `Reality-Engine` (id `mcp:6a2124cb-e0a1-4251-8688-046a8defb808`, the same
  folder the desktop app uses: `C:\Users\agarw\OneDrive\Documents\T3 Info Diffusion\Reality-Engine`). Start a native
  laptop thread from the PC with `t3_thread_launch` (environmentId + that projectId). The PC app's project picker
  lists only this PC's projects.
- Not an administrator session: firewall rules cannot be added from a delegate. The PC accepts inbound TCP 1234
  (rule `llama-server`, all profiles); use that port for PC-side listeners.
- Power on AC (set 4 Dec): lid close = do nothing, sleep/hibernate never, power mode Best performance.

## Hardware
- Dell Pro 14 Plus PB14250: Intel Core Ultra 7 265U (12 cores, 14 threads, 15 W class), 32 GB RAM at 5600 MT/s,
  Intel Graphics (iGPU), Intel AI Boost NPU, Samsung PM9C1b 512 GB NVMe, Wi-Fi 6E AX211, 1 GbE port (I219-LM).
- Python 3.14 at `C:\Python314\python.exe`; user packages (4 Dec): numpy 2.5.5, onnx, onnxruntime-directml 1.24.4,
  openvino 2026.5 (devices CPU, GPU, NPU), opencv-python-headless, rapidocr_onnxruntime 1.2.3. rapidocr pulls plain
  `onnxruntime`, which hides DirectML: reinstall `onnxruntime-directml` after any rapidocr install.

## Benchmark, 4 Dec 2026 (same read-only script on both, short bursts, on AC)
| Test | PC (i5-12400F) | Laptop (Ultra 7 265U) |
|---|---|---|
| Python loop, 20M iterations (s, lower is better) | 0.98 | 1.22 |
| zlib compress, 1 core (MB/s) | 1,019 | 1,129 |
| zlib compress, all cores (MB/s) | 6,341 | 10,074 |
| NumPy float32 matmul (GFLOPS) | 598 | 407 |
| RAM copy (GB/s) | 15.6 (single channel) | 26.1 |
| SQLite in memory: 1M inserts + index (s) | 0.84 | 1.09 |
| SQLite: 20k indexed queries (s) | 0.99 | 1.31 |
| RapidOCR on CPU (s per synthetic page) | 4.85 | 3.73 |
| GPU matmul, DirectML (GFLOPS) | 1,397 | 1,158 |
| OpenVINO GPU / NPU (GFLOPS) | not installed | 1,241 / 1,064 |
| SSD sequential read (MB/s) | 1,061 (3 GB of store files, uncached) | 2,343 (1.75 GB, likely cached) |
| SSD random 4K read, QD1 (IOPS) | 6,230 (uncached) | 124,418 (cache, not the disk) |

Caveats: the GPU figures are a 2048x2048 matmul that pays host-to-GPU copies each call, so they understate the
RX 6700 XT (12 GB VRAM, about 10x the iGPU on paper). The laptop's figures are short bursts; a 15 W chip slows
under hours of load, so time a real job before planning on the burst numbers. The laptop SSD reads hit the OS cache.

Network between the two: home Wi-Fi 1-4 MB/s (the router is slow between clients, even with both on 5 GHz);
phone hotspot 18-22 MB/s; direct Cat6 cable (4 Dec 2026): 1 Gbps link, 108-112 MB/s measured (1 GB TCP twice,
laptop to PC). Fixed cable addresses (4 Dec, no gateway, no DNS): PC 10.77.0.1, laptop 10.77.0.2 (adapter
"Ethernet" on both). Address the cable IP directly:
Tailscale names may still route over Wi-Fi. Ping is blocked by the laptop's firewall; TCP works.
Home Wi-Fi split by band (10 Dec 2026, router Airtel AOT5222ZY, Zyxel): `Airtel_vaib_8320_5G` = 5 GHz only, channel
36 fixed; `Airtel_vaib_8320` = 2.4 GHz only, channel 1. Laptop and PC both join `_5G`; the PC has forgotten the
2.4 GHz name, because its Intel 7265 card shares one radio with Bluetooth, and 2.4 GHz Wi-Fi made the earbud audio
crackle. Wi-Fi fallback between the machines works (laptop to PC TCP 445/3389, PC at 192.168.1.7 by DHCP, which can
change). The Wi-Fi and cable network profiles are Private on both machines. The router refuses the label admin
password, so the current one is kept, written on a note by the router.

## OCR by device, 4 Dec 2026 (T-251)
Report: `D:/RealityEngine/reports/2026-12-04_laptop_ocr_devices.html`. Harness `reality_engine/scripts/ocr_device_bench.py`
(`pack` on the PC from the tg_build `needs_ocr` pages, `serve` on 10.77.0.1:1234, `run` + `compare` on the laptop; the run
step imports nothing from the repo). Sample: 20 pages (7 deck, 7 results, 6 AR) from 18 companies, seed 20261204, 300 DPI
grayscale, max side 2,400, RapidOCR 3.9.2 with PP-OCRv6 small models; the CPU baseline found 2,301 words, 306 with digits.
Clean run, two passes each:

| Device | Median s/page (mean) | Words lost / numbers lost vs CPU | Cores used | Peak RAM |
|---|---|---|---|---|
| onnxruntime CPU (today's pipeline) | 3.32 (3.60) | baseline | 10.5 | 1.4 GB |
| **OpenVINO CPU** | **0.83 (1.22)** | **0 / 0** | 5.8 | 3.4 GB |
| OpenVINO iGPU FP32 (`INFERENCE_PRECISION_HINT=f32`) | 1.64 (1.96) | 0 / 0 | 1.8 | 6.2 GB |
| DirectML iGPU | 2.96 (3.74) | 0 / 0 | 0.7 | 4.9 GB |
| OpenVINO iGPU FP16 (default) | 1.04 (1.37) | 12 / 2, e.g. (9965) read as (965) | 1.8 | 4.6 GB |
| NPU, static padded shapes | 0.68 (1.11) | 81 / 6 | 0.6 | 5.3 GB |
| iGPU FP32 on the NPU's padded shapes (control) | 1.21 (2.40) | 80 / 7 | 1.6 | 9.6 GB |

- Bulk OCR here: OpenVINO on the CPU (identical output, about 3x faster). Never the iGPU in FP16.
- NPU: the loss comes from the static padded shapes (the FP32 control loses the same words), not from FP16. It drops
  spaces inside lines and misreads some digits. Shapes used: det padded with white to 2400x1728 / 1728x2400 / 2400x2400,
  cls/rec batch padded to 6, rec width padded to 320..3840 and the CTC output cut back. 12 shapes took 134 s to
  compile once (cached after that). Not worth using until finer buckets reach zero lost numbers.
- Output is identical run to run; only speed varies. The first CPU run on a cool chip was about 24% faster than later
  runs, so time a long job before planning on burst figures.
- Packages added 4 Dec: rapidocr 3.9.2 (user install). onnxruntime-directml 1.24.4 was reinstalled after it.

## Sustained OCR, 4 Dec 2026 (T-252)
291 pages (100 deck, 100 results, 91 AR; 81 companies; 48,360 words, 7,498 with digits), same harness with `--duration`
and `--procs`. Another session's Whisper jobs used about one core throughout, so these are slightly low.
- onnxruntime CPU, one pass: 5.50 s/page median, **539 pages/hour**.
- OpenVINO CPU, one process for one hour: 1.31 s/page median, **1,456 pages/hour** (2.7x). The rate rose from 180 pages in
  the first 10 minutes to a steady 260-270 per 10 minutes (about 1,600/hour) from minute 20; no thermal fall-off.
  CPU 47% of the machine, peak RAM 5.0 GB. Words: 1 of 48,360 differed ("Marshalls." lost its full stop); 0 numbers.
- Two OpenVINO processes with 6 threads each (`OCRB_THREADS=6`), 10 minutes: **1,828 pages/hour** (+25%), 0 numbers lost.
- Pipeline: `python -m reality_engine.pilot3.ocr --device ov` (`reality_engine/pilot3/ocr.py`; test
  `reality_engine/tests/test_pilot3_ocr_engine.py`). Laptop needs `pip install --user openvino` beside rapidocr.
- rclone is **not installed** on the laptop (4 Dec): raw PDFs reach it only as packs from the PC.

## Speech to text, 4 Dec 2026 (T-250)
Report: `D:/RealityEngine/reports/2026-12-04_laptop_stt_models.html`; scripts and results archived in
`D:/RealityEngine/stt_t250/` (`run_stt.py`, `eval/score.py`, `eval/run_hinglish.py`, results JSON, transcripts).
Models (int8 OpenVINO, `C:\Users\agarw\delegation-scratch\stt\models`, 4.2 GB; Python 3.14, openvino-genai 2026.5,
`WhisperPipeline`, which supports `initial_prompt`): Whisper large-v3-turbo, Trelis whisper-hinglish, Shunya zero-stt-hinglish, Whisper small.
- English calls: turbo on the iGPU, language auto: 18.2% word errors, 96% of numbers, no loops, 0.14 of real time, 2.1 GB.
- Hindi/Hinglish: Trelis on the iGPU, language auto (forcing `hi` loses numbers on mixed speech), then
  `reality_engine/processing/roman_hinglish.py` (no model writes Roman script, even with a Roman prompt). 0.47 of real
  time, 3.7 GB; numbers come out as words. English speech inside a Hindi recording defeats every model (loops, or
  phonetic Devanagari): route by per-piece language next.
- NPU: 3-5 min compile, 2-3 s with a cache dir; slower than the iGPU and turbo crashed it (device lost) on a 10-min clip. Use the iGPU.
- Whisper small loops on silence/music ("hello" x103). Hugging Face cache and sources deleted after the test (16.2 GB freed).

## Job routing
- **PC:** anything that touches the live SQLite stores (they live here and are never shared over the network),
  store builds and rechecks, GPU work (local models through llama-server, embeddings or OCR on DirectML), and
  jobs needing the 1 TB disk.
- **Laptop:** CPU-parallel work that takes small inputs and returns small outputs: OCR of page images (OpenVINO on
  the CPU: 0.83 s/page, lossless; the NPU loses words, see the OCR section), speech to text (iGPU, see above), page parsing, test suites, model-API workers
  (DeepSeek, Gemini) whose speed is set by the internet. Its 32 GB RAM suits jobs that do not fit the PC's 16 GB.
- Move inputs and outputs as files (zstd packs); never open a store across the network.
