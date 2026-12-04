# Vaibhav's laptop (`agavaibh`): optional helper (4 Dec 2026)

Optional helper, as `machines/PERFECT_MACHINE.md` says: use it when online, never depend on it.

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

## Job routing
- **PC:** anything that touches the live SQLite stores (they live here and are never shared over the network),
  store builds and rechecks, GPU work (local models through llama-server, embeddings or OCR on DirectML), and
  jobs needing the 1 TB disk.
- **Laptop:** CPU-parallel work that takes small inputs and returns small outputs: OCR of page images (faster
  per page on CPU, and the NPU/iGPU are available through OpenVINO), page parsing, test suites, model-API workers
  (DeepSeek, Gemini) whose speed is set by the internet. Its 32 GB RAM suits jobs that do not fit the PC's 16 GB.
- Move inputs and outputs as files (zstd packs); never open a store across the network.
