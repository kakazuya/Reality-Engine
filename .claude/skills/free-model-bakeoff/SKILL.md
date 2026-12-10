---
name: free-model-bakeoff
description: Test, benchmark, and judge free models across ANY gateway (Kilo Gateway, OpenRouter, OpenCode Go, OpenCode Zen, Google AI Studio, or any new OpenAI-compatible endpoint) on quality, precision, speed, and rate-limit caps without ever spending paid tokens. Use when a free model/key changes, a new gateway or free model appears, or a job needs a free reader/coder chosen.
---

# Free-Model Bake-Off (Any Gateway)

Goal: pick the best **free** model (and runner-up fallback) for a job (page reading, OCR of slide images, text extraction, grading, or coding) by **measured quality first, then speed and rate-limit headroom**, with **zero paid spend**.

**Free week override (Shivam, 9-10 Dec 2026): until 15 Dec the pick is already made — free Muse Ember 1.1 (`opencode-go/muse-ember-1.1-free` first, then `opencode/muse-ember-1.1-free`, Meta lane per `harness_quota` `task_chain`), max effort, for coding, reading, grading and vision work too. Do not run a bake-off to pick MiMo, Gemini, Gemma, LongCat, muse-spark, DeepSeek or any other free model, and never a paid Go model, without asking Shivam. This skill applies again from 16 Dec.**

Inputs: target gateway(s) + key env var(s), job type (`image` | `text`), N items/pages (default `>= 15` across `>= 8` companies, or the frozen `reader_bakeoff` golden + 60-page text set), and candidate list.

---

## 1. Discover & Verify Free Candidates (Per Gateway)
- **OpenAI-compatible gateways** (Kilo `https://api.kilo.ai/api/gateway`, OpenRouter `https://openrouter.ai/api/v1`, any new gateway `<BASE>`):
  - Query `GET <BASE>/models` and filter entries where `isFree == true`, `(pricing.prompt == 0 and pricing.completion == 0)`, or model ID ends `:free`. Record `architecture.input_modalities` (`image` vs `text-only`) and `context_length`.
- **OpenCode CLI (`opencode`)**:
  - Run `opencode models` and inspect `:free`, `-free`, or `/free` routes (`opencode/*`, `opencode-go/*`, `kilo/*`, `openrouter/*`).
- **Zen / Go pricing table check (mandatory)**:
  - Run `python -m reality_engine.scripts.free_model_check` (add any new Zen/Go ID to `WATCHED` first). Never trust a `-free` suffix by name alone: e.g. `opencode/mimo-v2.6-flash-free` and `opencode/hy4-flash-free` are billed on Zen, while `hy4` is free only on Go when that subscription is active.
- **OpenRouter quota check**:
  - Query `GET https://openrouter.ai/api/v1/key` and inspect `is_free_tier` / daily limits (`50` req/day on free accounts vs `1,000`/day with `>= 10` credits).
- **Secrets rule**: never print or copy keys; read them from `HKCU\Environment` / `resource_watchdog.user_env()` (`KILO_API_KEY`, `KILO_API_KEY_2`, `OPENROUTER_API_KEY`, `GEMINI_API_KEY`, etc.) or `~\.local\share\opencode\auth.json`.

---

## 2. Single-Call Live Gate (Never Trust `/models` Alone)
Before running a batch, send **ONE** chat completion (`POST <BASE>/chat/completions` or `opencode run --standalone` — never share sockets on parallel `opencode` runs) per candidate:
- **Why**: some gateways (e.g. Kilo `/models`) return `HTTP 200` even when API keys are revoked (`401` on `/chat/completions`).
- **Payload defaults for extraction/OCR**: `temperature: 0`, `max_tokens: 32000` (16k truncates dense filing pages), and `reasoning: {"enabled": False}` unless the endpoint mandates reasoning (e.g. `baidu/ernie-5.5-flash-preview:free`).
- **Drop immediately if**:
  - `HTTP 401/403` (revoked key or lapsed subscription),
  - model refuses `image_url` on an image/OCR job (or returns audio-only output like `lyria-3`),
  - errors 3 consecutive times, or
  - response `usage.cost > 0` (stop immediately and flag as paid).
- Record exact failure reason for every dropped candidate.

---

## 3. Ground Truth First
- **Page-reading / OCR in Reality-Engine**: use `reality_engine/tests/golden/observations.jsonl` + `reality_engine.scripts.reader_bakeoff` (`pages` -> `run` -> `score` -> `report`) and the 60-page `AR` text set (`seed=234`).
- **New task or new gateway**: sample N items deterministically (`random.Random(<seed>)`, render PDFs at 150 DPI if images are needed) and write ground truth **before** inspecting any model output (every printed figure with label, unit, and period).

---

## 4. Benchmark Speed, Quality & Concurrency Caps
Run the **exact same prompt and parameters** across all surviving candidates:
- **Quality**:
  - Fact/figure recall (`right figure + right label / truth`)
  - Precision (`output figures on page / total output figures`)
  - Invented / hallucinated numbers (`count` separately — must be `0`)
  - Disagreements vs incumbent baseline (`hy4`): export `disagree_<slug>.jsonl` for an independent hand-read (author never grades own model output).
- **Speed & Headroom**:
  - Median seconds/item (`sec`) and output throughput (`completion_tokens / sec`).
  - **Concurrent burst test** (e.g. 4-6 parallel requests split across available free keys like `KILO_API_KEY` + `KILO_API_KEY_2`) to observe sustained `pages/min` and any shared-IP `429` / `502` throttling ceiling.
- Operational safety: never kill stuck runs by process image name (`python.exe`); stop only by explicit PID.

---

## 5. Judge, Decide & Log
- **Winner rule**: highest recall among models with **precision >= 0.95** and **0 invented numbers**; median speed / sustained `pages/min` breaks ties. Always name a **runner-up** for automatic `429` fallback.
- Write `bakeoff.csv` + `results.md` / `bakeoff.md` (or HTML report in `D:\RealityEngine\reports\`) with full counts, sample sizes, latency, and observed daily/RPM caps.
- Log the run in the run ledger (`docs/DEVELOPER_GUIDE.md` §7).
- Before enabling bulk runs on live stores, run an independent **60-row maker-checker-verifier grade** (see skill `checkpoint-grade`).

---

## 6. Carried over from the PC's version (merged 5 Dec)
- OpenCode Go keys (Shivam, 5 Dec): use whichever key is answering; the subscription moves between keys month to month.
- Run tips (25 Nov bake-off): use `opencode run --standalone` per call (parallel calls through the shared service drop sockets); pick figure-dense pages (that sample had 3 of 15 with figures); never stop a stuck run by process name, only by its PID; fetch raw PDFs via `raw_store`, never scan the disk.
- Last result (25 Nov, OCR of image-only deck slides, 15 pages / 52 figures): Nemotron 3.5 Super VL (opencode `-free` = kilo `:free`) recall 49/52, precision 55/56, 58 s/page; DeepSeek V4.1 Flash Free 45/49, 41 s/page. No image input: kilo-auto, big-pickle, flint-40b, iceman, tidepool-alpha, nemotron-3.5-lightning. Gemma 4 31B on OpenRouter: 429 shared pool. Results: `C:/RealityEngine/t242/ocr_bakeoff/results.md`.
