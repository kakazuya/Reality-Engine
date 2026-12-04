"""OCR device bench (T-251, Shivam 4 Dec 2026): does RapidOCR lose words when it runs on an iGPU or NPU instead of the CPU?

Three steps, three machines' worth of roles:

  pack     (PC)     pick N pages that need OCR (``needs_ocr`` pages of the tg_build stores: decks, results, annual
                    reports), fixed seed, at most 2 per company; render each at the pipeline's setting (300 DPI,
                    grayscale, ``pilot3/ocr.py render_gray``) to PNG; copy RapidOCR's ONNX models; write manifest.json.
  serve    (PC)     a small HTTP server on the cable address: GET serves the pack, PUT stores result files in
                    ``<dir>/inbox`` (the laptop firewall blocks inbound, so the laptop pulls and pushes).
  run      (laptop) run every device config over the pack, one subprocess per config (clean peak-RAM figures), and
                    write ``result_<config>.json``: seconds per page, line boxes, texts, scores, CPU load, RAM.
  compare  (any)    word-level agreement of every config against the CPU baseline -> ``compare.json``.

Device configs (``--configs``):
  cpu_ort        RapidOCR 3.9.2 as the pipeline runs it: onnxruntime CPU (the baseline).
  dml            onnxruntime-directml on the iGPU (rapidocr ``use_dml``).
  ov_cpu         OpenVINO CPU plugin, dynamic shapes.
  ov_gpu         OpenVINO GPU plugin (iGPU), dynamic shapes, default precision (FP16 on GPU).
  ov_gpu_f32     the same with ``INFERENCE_PRECISION_HINT=f32``.
  ov_gpu_f32_static  the GPU in f32 with the NPU's static shapes and padding: a control that separates padding
                 effects from FP16 effects.
  ov_npu         OpenVINO NPU plugin for det, cls and rec, static shapes (below).
  ov_gpu_npu     det on the OpenVINO GPU, cls and rec on the NPU (static), in case det does not fit the NPU.
  cpu_ort_end    the baseline again at the end, to show thermal drift on a 15 W chip.

Static shapes for the NPU (the only change to the models; pre- and post-processing stay RapidOCR's own):
  det  input [1,3,H,W]: padded at the bottom/right with normalised white (1.0) to the smallest bucket of
       DET_BUCKETS that holds it; the probability map is cut back to H x W before post-processing.
  cls  input [N,3,48,192]: batch padded with zeros to 6 (cls_batch_num); outputs cut back to N.
  rec  input [N,3,48,W]: batch padded with zeros to 6 (rec_batch_num); width padded with zeros (RapidOCR itself pads
       a batch with zeros to its widest line) to the smallest of REC_WIDTHS, or the next multiple of 1280;
       the CTC output [N,T,C] is cut back to N and to T * W / W_padded time steps.
  Each new shape is compiled once (OpenVINO cache dir) and its compile time is recorded.

The ``run`` step needs only numpy, opencv, rapidocr 3.9.2, onnxruntime(-directml) and openvino: it imports nothing
from this repo, so the file is copied to the laptop alone.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import random
import shutil
import subprocess
import sys
import threading
import time
from collections import Counter
from pathlib import Path

SEED = 20261204
DPI = 300
MAX_SIDE = 2400                     # pilot3/ocr.py default (--max-side 2400)
DET_BUCKETS = [(2400, 1728), (1728, 2400), (2400, 2400)]   # portrait A4, landscape slide, square fallback
REC_WIDTHS = [320, 480, 640, 960, 1280, 1920, 2560, 3840]
THREADS = int(os.environ.get("OCRB_THREADS", "0") or 0)   # 0 = the engine's default (all cores)
CONFIGS = ["cpu_ort", "dml", "ov_cpu", "ov_gpu", "ov_gpu_f32", "ov_gpu_f32_static", "ov_npu", "ov_gpu_npu", "cpu_ort_end"]


# --------------------------------------------------------------------------------------------------- pack (PC)
def pack(out: Path, n: int, stores_glob: str, quotas: dict[str, int], per_company: int = 2) -> None:
    import glob

    import pymupdf as fitz

    from reality_engine import raw_store
    from reality_engine.db.readonly import connect_ro

    rows = []
    for p in sorted(glob.glob(stores_glob)):
        con = connect_ro(p)
        try:
            rows += con.execute(
                "SELECT d.symbol, d.doc_type, p.doc_key, p.page, d.source_path FROM doc_page p JOIN doc d "
                "ON d.doc_key=p.doc_key WHERE p.method='needs_ocr' AND d.doc_type IN ('deck','results','annual_report') "
                "ORDER BY d.symbol, p.doc_key, p.page").fetchall()
        finally:
            con.close()
    rng = random.Random(SEED)
    rng.shuffle(rows)
    store = raw_store.default_store()
    out.mkdir(parents=True, exist_ok=True)
    (out / "pages").mkdir(exist_ok=True)
    picked, per_sym, per_type, skipped = [], Counter(), Counter(), []
    # Pre-select with 20% spare (blank or missing pages are skipped below), then fetch every Drive-only PDF in one
    # rclone batch (raw_store.prefetch) instead of one download per page.
    pre_sel, ps, pt = [], Counter(), Counter()
    for r in rows:
        if len(pre_sel) >= int(n * 1.2) + 2:
            break
        if pt[r[1]] >= int(quotas.get(r[1], 0) * 1.2) + 1 or ps[r[0]] >= per_company + 1:
            continue
        pre_sel.append(r)
        ps[r[0]] += 1
        pt[r[1]] += 1
    n_candidates, rows = len(rows), pre_sel
    with store.prefetch(sorted({r[4] for r in rows})):
        for sym, doc_type, doc_key, page, src in rows:
            if len(picked) >= n:
                break
            if per_type[doc_type] >= quotas.get(doc_type, 0) or per_sym[sym] >= per_company:
                continue
            try:
                with store.local(src) as local:
                    with fitz.open(str(local)) as pdf:
                        pg = pdf[page - 1]
                        layer = len(pg.get_text("text").strip())
                        pix = pg.get_pixmap(dpi=DPI, colorspace=fitz.csGRAY, alpha=False)
                        import numpy as np
                        a = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
                        if float(a.std()) < 8.0:          # a blank page tests nothing
                            skipped.append([sym, doc_key, page, "blank"])
                            continue
                        name = f"p{len(picked) + 1:02d}_{sym}_{doc_type}_{page}.png"
                        pix.save(str(out / "pages" / name))
            except Exception as ex:  # raw file missing on this machine and on Drive: skip, record
                skipped.append([sym, doc_key, page, f"{type(ex).__name__}: {ex}"[:120]])
                continue
            picked.append({"file": name, "symbol": sym, "doc_type": doc_type, "doc_key": doc_key, "page": page,
                           "width": pix.width, "height": pix.height, "text_layer_chars": layer})
            per_sym[sym] += 1
            per_type[doc_type] += 1
    import rapidocr
    mdir = Path(rapidocr.__file__).parent / "models"
    (out / "models").mkdir(exist_ok=True)
    for f in mdir.glob("*.onnx"):
        shutil.copy2(f, out / "models" / f.name)
    man = {"seed": SEED, "dpi": DPI, "max_side": MAX_SIDE, "rapidocr": rapidocr.__version__ if hasattr(rapidocr, "__version__") else "",
           "candidates": n_candidates, "preselected": len(rows), "pages": picked, "skipped": skipped,
           "companies": len(per_sym), "by_type": dict(per_type), "models": sorted(f.name for f in mdir.glob("*.onnx"))}
    (out / "manifest.json").write_text(json.dumps(man, indent=1), encoding="utf-8")
    print(f"pack: {len(picked)} pages, {len(per_sym)} companies, {dict(per_type)}, skipped {len(skipped)} -> {out}")


# --------------------------------------------------------------------------------------------------- serve (PC)
def serve(directory: Path, bind: str, port: int) -> None:
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

    inbox = directory / "inbox"
    inbox.mkdir(exist_ok=True)

    class H(SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=str(directory), **k)

        def do_PUT(self):  # noqa: N802
            name = Path(self.path).name
            if not name or name.startswith("."):
                self.send_error(400)
                return
            n = int(self.headers.get("Content-Length", "0"))
            data = self.rfile.read(n)
            (inbox / name).write_bytes(data)
            self.send_response(201)
            self.end_headers()
            self.wfile.write(f"stored {len(data)} bytes\n".encode())

    print(f"serving {directory} on {bind}:{port}; PUT -> {inbox}", flush=True)
    ThreadingHTTPServer((bind, port), H).serve_forever()


# --------------------------------------------------------------------------------------------------- monitors
class _FT(ctypes.Structure):
    _fields_ = [("lo", ctypes.c_uint32), ("hi", ctypes.c_uint32)]


def _ft(x: _FT) -> int:
    return (x.hi << 32) | x.lo


class _PMC(ctypes.Structure):
    _fields_ = [("cb", ctypes.c_uint32), ("PageFaultCount", ctypes.c_uint32), ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t), ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t), ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t), ("PrivateUsage", ctypes.c_size_t)]


class _MSX(ctypes.Structure):
    _fields_ = [("dwLength", ctypes.c_uint32), ("dwMemoryLoad", ctypes.c_uint32), ("ullTotalPhys", ctypes.c_uint64),
                ("ullAvailPhys", ctypes.c_uint64), ("a", ctypes.c_uint64), ("b", ctypes.c_uint64),
                ("c", ctypes.c_uint64), ("d", ctypes.c_uint64), ("e", ctypes.c_uint64)]


def _sys_times() -> tuple[int, int]:
    i, k, u = _FT(), _FT(), _FT()
    ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(i), ctypes.byref(k), ctypes.byref(u))
    return _ft(i), _ft(k) + _ft(u)          # idle, total (kernel time includes idle)


def _proc_mem() -> tuple[int, int, int]:
    pmc = _PMC()
    pmc.cb = ctypes.sizeof(_PMC)
    k32 = ctypes.windll.kernel32
    k32.GetCurrentProcess.restype = ctypes.c_void_p          # pseudo-handle -1: must stay 64-bit
    k32.K32GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PMC), ctypes.c_uint32]
    k32.K32GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb)
    return pmc.WorkingSetSize, pmc.PeakWorkingSetSize, pmc.PrivateUsage


def _sys_mem() -> tuple[float, float]:
    m = _MSX()
    m.dwLength = ctypes.sizeof(_MSX)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    return m.dwMemoryLoad, (m.ullTotalPhys - m.ullAvailPhys) / 2**30


class Monitor:
    """System-wide CPU % (GetSystemTimes) and RAM sampled every 0.5 s while ``active``."""

    def __init__(self):
        self.cpu: list[float] = []
        self.ram_pct: list[float] = []
        self.active = False
        self._stop = False
        self._t = threading.Thread(target=self._loop, daemon=True)
        self._t.start()

    def _loop(self):
        last = _sys_times()
        while not self._stop:
            time.sleep(0.5)
            cur = _sys_times()
            idle, tot = cur[0] - last[0], cur[1] - last[1]
            last = cur
            if self.active and tot > 0:
                self.cpu.append(100.0 * (1 - idle / tot))
                self.ram_pct.append(_sys_mem()[0])

    def stop(self):
        self._stop = True


# --------------------------------------------------------------------------------------------------- engines (laptop)
class _Proxy:
    """Stands in for a RapidOCR InferSession: same attributes, ``__call__`` runs another backend."""

    def __init__(self, orig, fn):
        self._orig, self._fn = orig, fn

    def __getattr__(self, k):
        return getattr(self._orig, k)

    def __call__(self, x):
        return self._fn(x)


class OVRunner:
    """One ONNX model on one OpenVINO device; dynamic, or static with padding (see module docstring)."""

    def __init__(self, core, path: Path, device: str, kind: str, static: bool, props: dict, log: dict):
        self.core, self.path, self.device, self.kind, self.static, self.props = core, path, device, kind, static, props
        self.log = log
        self.model = core.read_model(str(path))
        self.compiled: dict = {}
        self.pad_stats = Counter()
        if not static:
            t = time.time()
            self.req = core.compile_model(self.model, device, props).create_infer_request()
            log.setdefault("compile_s", {})[f"{kind}:dynamic"] = round(time.time() - t, 2)

    def _get(self, shape):
        key = tuple(shape)
        if key not in self.compiled:
            m = self.model.clone()
            m.reshape({m.inputs[0].any_name: list(shape)})
            t = time.time()
            self.compiled[key] = self.core.compile_model(m, self.device, self.props).create_infer_request()
            self.log.setdefault("compile_s", {})[f"{self.kind}:{'x'.join(map(str, shape))}"] = round(time.time() - t, 2)
        return self.compiled[key]

    def __call__(self, x):
        import numpy as np
        if not self.static:
            self.req.infer([x])
            return np.array(self.req.get_output_tensor(0).data)
        n, c, h, w = x.shape
        if self.kind == "det":
            H, W = next(((bh, bw) for bh, bw in DET_BUCKETS if h <= bh and w <= bw), (-(-h // 32) * 32, -(-w // 32) * 32))
            pad = np.full((1, c, H, W), 1.0, dtype=np.float32)     # normalised white
            pad[:, :, :h, :w] = x
            self.pad_stats[f"{H}x{W}"] += 1
            req = self._get((1, c, H, W))
            req.infer([pad])
            return np.array(req.get_output_tensor(0).data)[:, :, :h, :w]
        B = 6
        if self.kind == "cls":
            outs = []
            for s in range(0, n, B):
                part = x[s:s + B]
                pad = np.zeros((B, c, h, w), dtype=np.float32)
                pad[:len(part)] = part
                req = self._get((B, c, h, w))
                req.infer([pad])
                outs.append(np.array(req.get_output_tensor(0).data)[:len(part)])
            return np.concatenate(outs)
        # rec
        W = next((rw for rw in REC_WIDTHS if w <= rw), -(-w // 1280) * 1280)
        self.pad_stats[str(W)] += 1
        outs = []
        for s in range(0, n, B):
            part = x[s:s + B]
            pad = np.zeros((B, c, h, W), dtype=np.float32)
            pad[:len(part), :, :, :w] = part
            req = self._get((B, c, h, W))
            req.infer([pad])
            y = np.array(req.get_output_tensor(0).data)[:len(part)]
            t_keep = max(1, round(y.shape[1] * w / W))
            outs.append(y[:, :t_keep])
        return np.concatenate(outs)


def build_engine(config: str, models: Path, cache: Path, log: dict):
    from rapidocr import RapidOCR

    det = next(models.glob("*det*.onnx"))
    rec = next(models.glob("*rec*.onnx"))
    cls = next(models.glob("*cls*.onnx"))
    params = {"Global.log_level": "ERROR", "Global.max_side_len": MAX_SIDE,
              "Det.model_path": str(det), "Rec.model_path": str(rec), "Cls.model_path": str(cls)}
    if config == "dml":
        params["EngineConfig.onnxruntime.use_dml"] = True
    if THREADS:
        params["EngineConfig.onnxruntime.intra_op_num_threads"] = THREADS
    eng = RapidOCR(params=params)
    if config == "dml":
        log["providers"] = {k: getattr(getattr(eng, k).session, "session").get_providers()
                            for k in ("text_det", "text_cls", "text_rec")}
    if not config.startswith("ov_"):
        return eng
    import openvino as ov
    core = ov.Core()
    cache.mkdir(parents=True, exist_ok=True)
    core.set_property({"CACHE_DIR": str(cache)})
    plan = {"ov_cpu": {"det": ("CPU", False), "cls": ("CPU", False), "rec": ("CPU", False)},
            "ov_gpu": {"det": ("GPU", False), "cls": ("GPU", False), "rec": ("GPU", False)},
            "ov_gpu_f32": {"det": ("GPU", False), "cls": ("GPU", False), "rec": ("GPU", False)},
            "ov_gpu_f32_static": {"det": ("GPU", True), "cls": ("GPU", True), "rec": ("GPU", True)},
            "ov_npu": {"det": ("NPU", True), "cls": ("NPU", True), "rec": ("NPU", True)},
            "ov_gpu_npu": {"det": ("GPU", False), "cls": ("NPU", True), "rec": ("NPU", True)}}[config]
    props = {"INFERENCE_PRECISION_HINT": "f32"} if config.startswith("ov_gpu_f32") else {}
    log["plan"] = {k: list(v) for k, v in plan.items()}
    log["props"] = props
    runners = {}
    for kind, path, attr in (("det", det, "text_det"), ("cls", cls, "text_cls"), ("rec", rec, "text_rec")):
        dev, static = plan[kind]
        dprops = props if dev == "GPU" else ({"INFERENCE_NUM_THREADS": THREADS} if dev == "CPU" and THREADS else {})
        r = OVRunner(core, path, dev, kind, static, dprops, log)
        runners[kind] = r
        obj = getattr(eng, attr)
        obj.session = _Proxy(obj.session, r)
    log["_runners"] = runners
    try:
        log["precision"] = {d: str(core.get_property(d, "INFERENCE_PRECISION_HINT")) for d in ("GPU", "NPU", "CPU")
                            if d in core.available_devices}
    except Exception as ex:  # noqa: BLE001
        log["precision"] = f"unreadable: {ex}"
    log["devices"] = {d: core.get_property(d, "FULL_DEVICE_NAME") for d in core.available_devices}
    return eng


def run_one(config: str, pack_dir: Path, out: Path, cache: Path, repeat: int, duration: float = 0,
            shard: tuple[int, int] = (0, 1)) -> dict:
    """``duration`` > 0: loop over the pages until that many seconds have passed (sustained-rate test); texts are kept
    for the first pass only, later passes keep their time stamps.  ``shard`` (i, n): this process reads pages i::n."""
    import cv2
    import numpy as np

    man = json.loads((pack_dir / "manifest.json").read_text(encoding="utf-8"))
    log: dict = {"config": config, "host": os.environ.get("COMPUTERNAME", ""), "threads": THREADS,
                 "duration": duration, "shard": list(shard)}
    plist = man["pages"][shard[0]::shard[1]]
    mon = Monitor()
    t0 = time.time()
    p0 = time.process_time()
    try:
        eng = build_engine(config, pack_dir / "models", cache, log)
    except Exception as ex:  # noqa: BLE001
        log["error"] = f"build: {type(ex).__name__}: {ex}"[:2000]
        return log
    log["build_s"] = round(time.time() - t0, 2)
    def load(p):      # read per page: 300 decoded pages would not fit in RAM
        a = cv2.imread(str(pack_dir / "pages" / p["file"]), cv2.IMREAD_GRAYSCALE)
        return np.repeat(a[:, :, None], 3, axis=2)

    # warm-up on page 1 (first-call costs, NPU/GPU compiles of the shapes page 1 needs), timed apart
    t = time.time()
    try:
        eng(load(plist[0]))
    except Exception as ex:  # noqa: BLE001
        log["error"] = f"warmup: {type(ex).__name__}: {ex}"[:2000]
        return log
    log["warmup_s"] = round(time.time() - t, 2)
    pages = []
    mon.active = True
    w0, c0 = time.time(), time.process_time()
    rep = 0
    while True:
        if duration <= 0 and rep >= repeat:
            break
        if duration > 0 and time.time() - w0 >= duration:
            break
        for p in plist:
            if duration > 0 and time.time() - w0 >= duration:
                break
            img = load(p)
            t = time.time()
            try:
                res = eng(img)
            except Exception as ex:  # noqa: BLE001
                pages.append({"file": p["file"], "rep": rep, "error": f"{type(ex).__name__}: {ex}"[:500]})
                continue
            dt = time.time() - t
            if rep > 0 and duration > 0:
                pages.append({"file": p["file"], "rep": rep, "seconds": round(dt, 3), "t": round(t - w0, 1),
                              "n": len(res.txts or ())})
                continue
            boxes = [] if res.boxes is None else [[[round(float(v), 1) for v in pt] for pt in b] for b in res.boxes]
            pages.append({"file": p["file"], "rep": rep, "seconds": round(dt, 3), "t": round(t - w0, 1), "boxes": boxes,
                          "txts": list(res.txts or ()), "scores": [round(float(s), 4) for s in (res.scores or ())]})
        rep += 1
    wall, cpu = time.time() - w0, time.process_time() - c0
    mon.active = False
    mon.stop()
    ws, peak, priv = _proc_mem()
    runners = log.pop("_runners", {})
    log["pad_stats"] = {k: dict(r.pad_stats) for k, r in runners.items() if r.pad_stats}
    log["pages"] = pages
    log["timed_wall_s"] = round(wall, 2)
    log["proc_cpu_s"] = round(cpu, 2)
    log["proc_cores_used"] = round(cpu / wall, 2) if wall else 0
    log["sys_cpu_mean"] = round(sum(mon.cpu) / len(mon.cpu), 1) if mon.cpu else None
    log["sys_cpu_p90"] = round(sorted(mon.cpu)[int(0.9 * (len(mon.cpu) - 1))], 1) if mon.cpu else None
    log["sys_ram_pct_max"] = max(mon.ram_pct) if mon.ram_pct else None
    log["cpu_timeline"] = [round(sum(mon.cpu[i:i + 120]) / len(mon.cpu[i:i + 120]), 1) for i in range(0, len(mon.cpu), 120)]
    log["pages_done"] = sum(1 for q in pages if "seconds" in q)
    log["proc_peak_ws_gb"] = round(peak / 2**30, 2)
    log["proc_private_gb"] = round(priv / 2**30, 2)
    log["total_s"] = round(time.time() - t0, 2)
    log["proc_cpu_total_s"] = round(time.process_time() - p0, 2)
    return log


def run(pack_dir: Path, out: Path, configs: list[str], cache: Path, repeat: int, duration: float = 0,
        procs: int = 1, tag: str = "") -> None:
    out.mkdir(parents=True, exist_ok=True)
    for cfg in configs:
        t = time.time()
        if procs > 1:      # N processes in parallel, each on pages i::N; results result_<cfg><tag>_p<i>.json
            ps = [subprocess.Popen([sys.executable, __file__, "_one", "--pack", str(pack_dir),
                                    "--out", str(out / f"result_{cfg}{tag}_p{i}.json"), "--config", cfg, "--cache", str(cache),
                                    "--repeat", str(repeat), "--duration", str(duration), "--shard", f"{i}/{procs}"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True) for i in range(procs)]
            errs = [pp.communicate()[1] for pp in ps]
            done = 0
            for i in range(procs):
                f = out / f"result_{cfg}{tag}_p{i}.json"
                if f.is_file():
                    done += json.loads(f.read_text(encoding="utf-8")).get("pages_done", 0)
            el = time.time() - t
            print(f"{cfg}{tag} x{procs}: {round(el)}s, {done} pages, {3600 * done / el:.0f} pages/hour "
                  f"{[e[-300:] for e in errs if e]}", flush=True)
            continue
        dest = out / f"result_{cfg}{tag}.json"
        cp = subprocess.run([sys.executable, __file__, "_one", "--pack", str(pack_dir), "--out", str(dest),
                             "--config", cfg, "--cache", str(cache), "--repeat", str(repeat), "--duration", str(duration)],
                            capture_output=True, text=True)
        ok = dest.is_file()
        summ = ""
        if ok:
            r = json.loads(dest.read_text(encoding="utf-8"))
            secs = sorted(p["seconds"] for p in r.get("pages", []) if "seconds" in p)
            summ = (f"median {secs[len(secs) // 2]:.2f}s/page" if secs else "") + (f" ERROR {r['error'][:200]}" if r.get("error") else "")
        print(f"{cfg}: {round(time.time() - t)}s rc={cp.returncode} {summ} {cp.stderr[-400:] if cp.returncode else ''}", flush=True)


# --------------------------------------------------------------------------------------------------- compare
def _tokens(txts: list[str]) -> list[str]:
    return [w for t in txts for w in t.split()]


def _is_num(w: str) -> bool:
    return any(ch.isdigit() for ch in w)


def compare(results: Path, base: str = "cpu_ort") -> dict:
    files = {p.stem[len("result_"):]: json.loads(p.read_text(encoding="utf-8")) for p in sorted(results.glob("result_*.json"))}
    b = files[base]
    bpages = {p["file"]: p for p in b["pages"] if p.get("rep", 0) == 0 and "txts" in p}
    out = {}
    for cfg, r in files.items():
        if r.get("error"):
            out[cfg] = {"error": r["error"]}
            continue
        pages = [p for p in r["pages"] if p.get("rep", 0) == 0]
        secs = sorted(p["seconds"] for p in r["pages"] if "seconds" in p)
        tot = Counter()
        examples = []
        per_page = []
        for p in pages:
            bp = bpages.get(p["file"])
            if bp is None or "txts" not in p:
                tot["page_errors"] += 1
                continue
            bt, dt = Counter(_tokens(bp["txts"])), Counter(_tokens(p["txts"]))
            lost, extra = bt - dt, dt - bt
            nb = sum(v for k, v in bt.items() if _is_num(k))
            nl = sum(v for k, v in lost.items() if _is_num(k))
            ne = sum(v for k, v in extra.items() if _is_num(k))
            tot.update(base_words=sum(bt.values()), words=sum(dt.values()), lost=sum(lost.values()),
                       extra=sum(extra.values()), base_nums=nb, nums_lost=nl, nums_extra=ne)
            per_page.append({"file": p["file"], "base_words": sum(bt.values()), "words": sum(dt.values()),
                             "lost": sum(lost.values()), "extra": sum(extra.values()), "nums_lost": nl, "nums_extra": ne})
            if (lost or extra) and len(examples) < 40:
                examples.append({"file": p["file"], "lost": sorted(lost.elements())[:12], "extra": sorted(extra.elements())[:12]})
        bw = tot["base_words"] or 1
        out[cfg] = {
            "pages": len(pages), "median_s": secs[len(secs) // 2] if secs else None,
            "p90_s": secs[int(0.9 * (len(secs) - 1))] if secs else None, "mean_s": round(sum(secs) / len(secs), 3) if secs else None,
            "words": tot["words"], "base_words": tot["base_words"], "lost": tot["lost"], "extra": tot["extra"],
            "agree_pct": round(100 * (tot["base_words"] - tot["lost"]) / bw, 3),
            "base_nums": tot["base_nums"], "nums_lost": tot["nums_lost"], "nums_extra": tot["nums_extra"],
            "page_errors": tot["page_errors"],
            "sys_cpu_mean": r.get("sys_cpu_mean"), "sys_cpu_p90": r.get("sys_cpu_p90"),
            "proc_cores_used": r.get("proc_cores_used"), "proc_peak_ws_gb": r.get("proc_peak_ws_gb"),
            "sys_ram_pct_max": r.get("sys_ram_pct_max"), "build_s": r.get("build_s"), "warmup_s": r.get("warmup_s"),
            "compile_s": r.get("compile_s"), "pad_stats": r.get("pad_stats"), "precision": r.get("precision"),
            "providers": r.get("providers"), "examples": examples, "per_page": per_page,
        }
        timed = [q for q in r["pages"] if "seconds" in q and "t" in q]
        if r.get("timed_wall_s"):
            out[cfg]["pages_done"] = len(timed)
            out[cfg]["pages_per_hour"] = round(3600 * len(timed) / r["timed_wall_s"])
        if r.get("duration"):          # sustained run: rate and median per 10-minute window
            win = {}
            for q in timed:
                win.setdefault(int(q["t"] // 600), []).append(q["seconds"])
            out[cfg]["windows_10min"] = [{"from_min": 10 * k, "pages": len(v), "median_s": sorted(v)[len(v) // 2]}
                                         for k, v in sorted(win.items())]
            out[cfg]["cpu_timeline_per_min"] = r.get("cpu_timeline")
    (results / "compare.json").write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    for cfg, s in out.items():
        if "error" in s:
            print(f"{cfg:12s} ERROR {s['error'][:160]}")
        else:
            print(f"{cfg:12s} median {s['median_s']}s p90 {s['p90_s']}s words {s['words']}/{s['base_words']} "
                  f"lost {s['lost']} extra {s['extra']} nums lost {s['nums_lost']}/{s['base_nums']} extra {s['nums_extra']} "
                  f"cpu {s['sys_cpu_mean']}% cores {s['proc_cores_used']} peakWS {s['proc_peak_ws_gb']}GB")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("pack")
    a.add_argument("--out", required=True)
    a.add_argument("--n", type=int, default=20)
    a.add_argument("--stores", default="C:/RealityEngine/tg_build/measure10/c*/pages.db")
    a.add_argument("--quotas", default="deck=7,results=7,annual_report=6")
    a.add_argument("--per-company", type=int, default=2)
    a = sub.add_parser("serve")
    a.add_argument("--dir", required=True)
    a.add_argument("--bind", default="10.77.0.1")
    a.add_argument("--port", type=int, default=1234)
    a = sub.add_parser("run")
    a.add_argument("--pack", required=True)
    a.add_argument("--out", required=True)
    a.add_argument("--configs", default=",".join(CONFIGS))
    a.add_argument("--cache", default="")
    a.add_argument("--repeat", type=int, default=1)
    a.add_argument("--duration", type=float, default=0, help="seconds: loop over the pages until then (sustained rate)")
    a.add_argument("--procs", type=int, default=1, help="processes in parallel, each on its own share of the pages")
    a.add_argument("--tag", default="", help="suffix for result file names")
    a = sub.add_parser("_one")
    a.add_argument("--pack", required=True)
    a.add_argument("--out", required=True)
    a.add_argument("--config", required=True)
    a.add_argument("--cache", required=True)
    a.add_argument("--repeat", type=int, default=1)
    a.add_argument("--duration", type=float, default=0)
    a.add_argument("--shard", default="0/1")
    a = sub.add_parser("compare")
    a.add_argument("--results", required=True)
    a.add_argument("--base", default="cpu_ort")
    x = ap.parse_args()
    if x.cmd == "pack":
        q = {k: int(v) for k, v in (kv.split("=") for kv in x.quotas.split(","))}
        pack(Path(x.out), x.n, x.stores, q, x.per_company)
    elif x.cmd == "serve":
        serve(Path(x.dir), x.bind, x.port)
    elif x.cmd == "run":
        cache = Path(x.cache) if x.cache else Path(x.out) / "ov_cache"
        run(Path(x.pack), Path(x.out), [c for c in x.configs.split(",") if c], cache, x.repeat, x.duration, x.procs, x.tag)
    elif x.cmd == "_one":
        cfg = "cpu_ort" if x.config == "cpu_ort_end" else x.config
        i, n = (int(v) for v in x.shard.split("/"))
        r = run_one(cfg, Path(x.pack), Path(x.out), Path(x.cache), x.repeat, x.duration, (i, n))
        r["config"] = x.config
        Path(x.out).write_text(json.dumps(r, ensure_ascii=False), encoding="utf-8")
    elif x.cmd == "compare":
        compare(Path(x.results), x.base)


if __name__ == "__main__":
    main()
