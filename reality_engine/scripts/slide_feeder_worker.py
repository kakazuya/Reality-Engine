"""Runs on the Colab T4 for ``slide_feeder.py``: PaddleOCR-VL reads every page of the bundle, then Gemma 4 12B reads the pages
``slide_rows.needs_gemma`` names. Standard library only; paddle is installed when pages wait for it. Adapted from the speed
trial's worker.py (deck_vlm_speed_20261225).

  python worker.py BATCH_DIR --engines slides
  python worker.py --paddle-child JOB.json            (started by the above: PaddleOCR-VL in its own process)

The machine stays up for the whole lease. ``BATCH_DIR/in/<n>.tar`` (n = 0, 1, ...) holds pages.json, settings.json,
slide_rows.py and png/<id>.png; ``<n>.ok`` says the tar is whole (its hash) and how long pages may still be started;
``in/END`` says no bundle follows. One file a page and reader goes to ``BATCH_DIR/parts`` as soon as it is read; a page that
was not read gets ``failed/<id>.json``. A part already there (read before, or uploaded as saved/) is not read again.

The models stay loaded from one bundle to the next. With ``models_together`` false (they do not fit the card together) all
bundles that have arrived are read by Paddle, then by Gemma: one swap a round."""
import base64, glob, hashlib, http.server, json, os, queue, shutil, socket, subprocess, sys, tarfile, threading, time
import urllib.request

ROOT = os.environ.get("T4_ROOT", "/content")
PORT, PROXY, PADDLE_PORT = 8118, 8119, 8120
CHUNK = 8 * 1024 * 1024
FETCH_S = 20 * 60
ASK_S = 30 * 60
IDLE_S = 20 * 60            # no bundle for this long: the PC is gone (watch() calls a lease stalled after 25 minutes)
DEADLINE = [float("inf")]   # no page is started after this


BEAT_S = 30
GPU_INSTALL_S = 10 * 60     # the whole GPU layout install
CHUNK_PAGES = 16            # pages Paddle reads before their files are written (a failed crop is traced within these)
HASHED, FAILS, RUNTIME = {}, {}, {}  # path -> (size, mtime_ns, sha256) verified; path -> failed downloads; llama-server


def late():
    return time.time() >= DEADLINE[0]
PADDLE_GPU = ["paddlepaddle-gpu==3.3.1", "-i", "https://www.paddlepaddle.org.cn/packages/stable/cu126/",
              "--extra-index-url", "https://pypi.org/simple"]


def step(text):
    print("STEP " + text, flush=True)


def write(path, doc):
    tmp = f"{path}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False)
    os.replace(tmp, path)


def read(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ------------------------------------------------------------------ the batch: what is read, by whom, and what failed
def unload(reader):
    getattr(reader, "unload", lambda: None)()


def run_batch(batch, bundles, paddle, gemma, together=True):
    """``paddle(todo, done)`` and ``gemma(todo, done)`` read [(id, png path)] and call ``done(id, result or Exception)``.
    One that raises (a crash, a dead server) marks no page: the pages without a result are asked again."""
    sys.path.insert(0, bundles[0])
    import slide_rows
    pages = {p["id"]: (p, b) for b in bundles for p in read(f"{b}/pages.json")}
    for d in ("parts", "failed", "meta"):
        os.makedirs(f"{batch}/{d}", exist_ok=True)

    def part(i, kind):                          # one read before a cut travels in the bundle and is not sent back
        saved = f"{pages[i][1]}/saved/{i}.{kind}.json"
        return saved if os.path.exists(saved) else f"{batch}/parts/{i}.{kind}.json"

    def valid_part(i, kind):
        path = part(i, kind)
        if not os.path.exists(path):
            return None
        try:
            doc = read(path)
        except (OSError, ValueError):
            return None
        if not isinstance(doc, dict):
            return None
        if kind == "paddle":
            return doc if isinstance(doc.get("blocks"), list) and "needs_gemma" in doc else None
        return doc if isinstance(doc.get("compact"), str) else None

    png = lambda i: f"{pages[i][1]}/png/{i}.png"

    def keep(kind, i, got):
        if isinstance(got, Exception):
            write(f"{batch}/failed/{i}.json", {"reason": f"{kind}: {type(got).__name__}: {str(got)[:200]}", "at": time.time()})
            step(f"{kind} {i} failed: {str(got)[:100]}")
            return
        doc = {"id": i, **got}
        if kind == "paddle":
            doc["needs_gemma"] = slide_rows.needs_gemma(doc["blocks"], pages[i][0]["page"])
        write(f"{batch}/parts/{i}.{kind}.json", doc)
        step(f"{kind} {i} read")

    todo = [(i, png(i)) for i in pages if valid_part(i, "paddle") is None]
    if todo and not late():
        if not together:
            unload(gemma)
        paddle(todo, lambda i, got: keep("paddle", i, got))
    todo = [(i, png(i)) for i in pages
            if (p := valid_part(i, "paddle")) is not None
            and p["needs_gemma"] and valid_part(i, "gemma") is None]
    if todo and not late():
        if not together:
            unload(paddle)
        gemma(todo, lambda i, got: keep("gemma", i, got))


class Worker:
    """Takes bundles as they arrive until END, the deadline or a long silence. ``readers(settings) -> (paddle, gemma)``."""

    def __init__(self, batch, root, readers):
        self.batch, self.root, self.readers = batch, root, readers
        self.paddle = self.gemma = None
        self.next, self.busy_at, self.together = 0, time.time(), True
        self.broken = False
        DEADLINE[0] = float("inf")

    def arrived(self):
        found = []
        while True:
            stem = f"{self.batch}/in/{self.next}"
            try:
                note = read(stem + ".ok")
                with open(stem + ".tar", "rb") as f:
                    if hashlib.sha256(f.read()).hexdigest() != note["sha256"]:
                        return found
            except (OSError, ValueError):
                return found
            folder = f"{self.root}/bundle_{self.next}"
            shutil.rmtree(folder, ignore_errors=True)
            try:
                with tarfile.open(stem + ".tar") as t:
                    t.extractall(folder)
            except tarfile.TarError as err:          # whole by its hash and still unreadable: sending it again will not help
                step(f"bundle {self.next} cannot be unpacked: {type(err).__name__}")
                self.broken = True
                return found
            os.remove(stem + ".tar")
            DEADLINE[0] = min(DEADLINE[0], time.time() + note["stop_in_s"])
            found.append(folder)
            self.next += 1

    def turn(self):
        """-> False when the machine has nothing more to do."""
        bundles = self.arrived()
        if not bundles:
            if self.broken or os.path.exists(f"{self.batch}/in/END") or late() or time.time() - self.busy_at > IDLE_S:
                return False
            time.sleep(5)
            return True
        cfg = read(bundles[0] + "/settings.json")
        if self.paddle is None:
            self.paddle, self.gemma = self.readers(cfg)
        for attempt in (1, 2):
            try:
                run_batch(self.batch, bundles, self.paddle, self.gemma, self.together and bool(cfg.get("models_together")))
                break
            except Exception as err:
                unload(self.paddle)
                unload(self.gemma)
                self.together = False              # the usual cause of a failed load is the two models side by side
                if attempt == 2:
                    raise
                step(f"reader crashed, loading again: {str(err)[:150]}")
        for folder in bundles:
            shutil.rmtree(folder, ignore_errors=True)
        self.busy_at = time.time()
        return not late()


# ------------------------------------------------------------------ the machine
def fetch(item, folder):
    """A file checked once is not hashed again; one that failed twice is not tried again."""
    path = os.path.join(folder, item["name"])
    if os.path.exists(path):
        st = os.stat(path)
        if HASHED.get(path) == (st.st_size, st.st_mtime_ns, item["sha256"]):
            return path
    if FAILS.get(path, 0) >= 2:
        raise RuntimeError(f"download {item['name']}: failed twice in this lease, not tried again")
    try:
        verified(item, path)
    except Exception:
        FAILS[path] = FAILS.get(path, 0) + 1
        raise
    st = os.stat(path)
    HASHED[path] = (st.st_size, st.st_mtime_ns, item["sha256"])
    return path


def verified(item, path):
    if not (os.path.exists(path) and os.path.getsize(path) == item["size"]):
        p = subprocess.Popen(["curl", "-fsSL", "--connect-timeout", "30", "--speed-limit", "1000000", "--speed-time", "60",
                              "--retry", "2", "--retry-max-time", str(FETCH_S), "-o", path, item["url"]])
        end = time.time() + FETCH_S
        while p.poll() is None:
            if time.time() > end:
                p.kill()
                p.wait()
                raise RuntimeError(f"download {item['name']}: not finished in {FETCH_S // 60} minutes")
            time.sleep(10)
            step(f"download {item['name']} {os.path.getsize(path) if os.path.exists(path) else 0}")
        if p.returncode:
            raise RuntimeError(f"download {item['name']}: curl {p.returncode}")
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(CHUNK):
            h.update(block)
    if h.hexdigest() != item["sha256"]:
        os.remove(path)
        raise RuntimeError(f"hash mismatch {item['name']}")


def server_in(folder):
    found = glob.glob(folder + "/**/llama-server", recursive=True)
    if not found:
        return None
    libs = sorted({os.path.dirname(p) for p in glob.glob(folder + "/**/*.so*", recursive=True)})
    env = dict(os.environ, LD_LIBRARY_PATH=":".join(libs + [os.environ.get("LD_LIBRARY_PATH", "")]))
    try:
        ok = subprocess.run([found[0], "--version"], env=env, capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        ok = False
    return (found[0], env) if ok else None


def runtime(cfg):
    """The published CUDA build, unpacked once a machine."""
    llama = ROOT + "/llama"
    if llama not in RUNTIME:
        os.makedirs(llama, exist_ok=True)
        for item in cfg["llama"]["assets"]:
            with tarfile.open(fetch(item, ROOT)) as t:
                t.extractall(llama)
        found = server_in(llama)
        if not found:
            raise RuntimeError("load: the published llama.cpp build does not run")
        RUNTIME[llama] = found
    return RUNTIME[llama]


def pip(args, limit=900):
    p = subprocess.Popen([sys.executable, "-m", "pip", *args], stdout=subprocess.DEVNULL)
    began = time.time()
    while True:
        left = limit - (time.time() - began)
        if left <= 0:
            p.kill()
            p.wait()
            raise RuntimeError(f"pip {args[0]}: not finished in {limit:.0f} s")
        try:
            code = p.wait(timeout=min(BEAT_S, left))
            break
        except subprocess.TimeoutExpired:
            step(f"pip {args[0]} running {int(time.time() - began)} s")
    if code:
        raise RuntimeError(f"pip {args[0]}: exit {code}")


def install(device, spec):
    """``spec`` = [paddlepaddle==x, paddleocr[doc-parser]==y]. The other paddle wheel goes first: both own the same files."""
    kind = "gpu" if device.startswith("gpu") else "cpu"
    end = time.time() + GPU_INSTALL_S
    limit = (lambda other: max(0, end - time.time())) if kind == "gpu" else (lambda other: other)
    pip(["uninstall", "-y", "-q", "paddlepaddle" if kind == "gpu" else "paddlepaddle-gpu"], limit(900))
    pip(["install", "-q", *(PADDLE_GPU if kind == "gpu" else spec[:1])], limit(600))
    pip(["install", "-q", *spec[1:]], limit(900))


def get(url, body=None, timeout=ASK_S):
    data = None if body is None else json.dumps(body).encode()
    with urllib.request.urlopen(urllib.request.Request(url, data, {"Content-Type": "application/json"}), timeout=timeout) as r:
        return r.read()


class Server:
    def __init__(self, cfg, model, args, port, alias):
        exe, env = runtime(cfg)
        folder = f"{ROOT}/models/{model}"
        os.makedirs(folder, exist_ok=True)
        gguf, mmproj = [fetch(f, folder) for f in cfg["models"][model]["files"]]
        self.logfile = f"{ROOT}/server_{model}.log"
        with socket.socket() as s:  # any listener could answer for this model
            s.settimeout(2)
            if s.connect_ex(("127.0.0.1", port)) == 0:
                raise RuntimeError("load: the port is already taken")
        with open(self.logfile, "w") as log:
            self.p = subprocess.Popen([exe, "-m", gguf, "--mmproj", mmproj, *args, "--port", str(port), "--alias", alias,
                                       "--jinja", "--temp", "0"], env=env, stdout=log, stderr=subprocess.STDOUT)
        began = time.time()
        try:
            while True:
                if self.p.poll() is not None:
                    raise RuntimeError("load: " + open(self.logfile, errors="replace").read()[-300:])
                try:
                    get(f"http://127.0.0.1:{port}/health", timeout=5)
                    break
                except OSError:
                    if time.time() - began > 600:
                        raise RuntimeError("load: no answer in 10 minutes")
                    time.sleep(2)
                    step(f"loading {model} {int(time.time() - began)} s")
            try:
                served = json.loads(get(f"http://127.0.0.1:{port}/v1/models", timeout=30))["data"][0]["id"]
            except Exception as err:
                raise RuntimeError(f"load: /v1/models: {type(err).__name__}: {str(err)[:200]}") from None
            if served != alias or self.p.poll() is not None:
                raise RuntimeError(f"load: the server on the port is {served}, not {alias}")
        except BaseException:       # the port must be free for the next load
            self.stop()
            raise

    def dead(self):
        return self.p.poll() is not None

    def stop(self):
        self.p.kill()
        self.p.wait()


# ------------------------------------------------------------------ Gemma
class Gemma:
    """llama-server with Gemma, loaded at the first page and kept until ``unload``."""

    def __init__(self, cfg):
        self.cfg, self.server = cfg, None

    def unload(self):
        if self.server:
            self.server.stop()
            self.server = None

    def __call__(self, todo, done):
        import slide_rows
        cfg = self.cfg
        if not self.server:
            args = ["-ngl", "99", "-c", str(cfg["gemma_slots"] * cfg["gemma_ctx_per_slot"]), "--parallel", str(cfg["gemma_slots"]),
                    *cfg["gemma_args"], "--image-min-tokens", str(cfg["image_tokens"]), "--image-max-tokens",
                    str(cfg["image_tokens"]), "-b", "2048", "-ub", "2048"]
            if draft := cfg["models"]["gemma"].get("draft"):  # guesses tokens ahead; the big model still decides each one
                folder = f"{ROOT}/models/gemma"
                os.makedirs(folder, exist_ok=True)
                args += ["--model-draft", fetch(draft, folder), "--spec-type", "draft-mtp", "--spec-draft-n-max", str(draft["ahead"]),
                         "--spec-draft-ngl", "99"]
            self.server = Server(cfg, "gemma", args, PORT, "gemma")
        server = self.server
        jobs = queue.Queue()
        for item in todo:
            jobs.put(item)

        def one():
            while not server.dead() and not late():
                try:
                    i, path = jobs.get_nowait()
                except queue.Empty:
                    return
                began = time.time()
                try:
                    with open(path, "rb") as f:
                        url = "data:image/png;base64," + base64.b64encode(f.read()).decode()
                    j = json.loads(get(f"http://127.0.0.1:{PORT}/v1/chat/completions", {
                        "messages": [{"role": "system", "content": slide_rows.GEMMA_SYSTEM}, {"role": "user", "content": [
                            {"type": "text", "text": slide_rows.GEMMA_PROMPT + "\n\nslide.png"},
                            {"type": "image_url", "image_url": {"url": url}}]}],
                        "temperature": 0, "max_tokens": cfg["gemma_max_tokens"], "cache_prompt": False,
                        "chat_template_kwargs": {"enable_thinking": False}}))
                    c = j["choices"][0]
                    text = c["message"].get("content") or ""
                    if c.get("finish_reason") != "stop" or not text.strip():
                        raise ValueError(f"reply {'empty' if not text.strip() else 'cut: ' + str(c.get('finish_reason'))}")
                    done(i, {"compact": text, "completion_tokens": j.get("usage", {}).get("completion_tokens"),
                             "seconds": round(time.time() - began, 1)})
                except Exception as err:
                    time.sleep(1)
                    if not server.dead():
                        done(i, err)

        threads = [threading.Thread(target=one, daemon=True) for _ in range(cfg["gemma_slots"])]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        if server.dead():
            self.unload()
            raise RuntimeError("the Gemma server died")


# ------------------------------------------------------------------ Paddle, in a child process
def read_pages(predict, paths, bad, write_page, chunk=CHUNK_PAGES):
    """``predict(paths)`` yields (id, reading); ``bad`` grows with every failed or cut crop. A crop cannot be traced to its page
    while several are in flight, so a chunk with one is read again page by page, and the page that has one is failed."""
    def attempt(some):
        before = len(bad)
        try:
            got = dict(predict(some))
        except Exception as err:
            return None, f"{type(err).__name__}: {str(err)[:150]}"
        return got, f"{len(bad) - before} crop(s) failed or cut: {bad[-1]}" if len(bad) > before else ""

    for at in range(0, len(paths), chunk):
        some = paths[at:at + chunk]
        got, why = attempt(some)
        for path in some:
            i = os.path.splitext(os.path.basename(path))[0]
            if why and len(some) > 1:
                got, one = attempt([path])
            else:
                one = why
            write_page(i, {"error": "crop or page: " + one} if one or i not in (got or {}) else got[i])


def paddle_child(job):
    """The official pipeline behind a proxy that fixes temperature and length, loaded once. Each line on stdin is a list of
    pages: one file a page, then the marker file."""
    bad = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def relay(self, data):
            req = urllib.request.Request(f"http://127.0.0.1:{PADDLE_PORT}{self.path}", data, {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=900) as r:
                reply = r.read()
            if data is not None and json.loads(reply)["choices"][0].get("finish_reason") == "length":
                bad.append("length")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def do_GET(self):
            self.relay(None)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            body.update(temperature=0, max_tokens=job["max_tokens"], stream=False)
            body.pop("max_completion_tokens", None)
            try:
                self.relay(json.dumps(body).encode())
            except Exception as err:
                bad.append(f"{type(err).__name__}: {err}"[:200])
                self.send_error(getattr(err, "code", 502))

    class Proxy(http.server.ThreadingHTTPServer):
        request_queue_size = 256

    threading.Thread(target=Proxy(("127.0.0.1", PROXY), Handler).serve_forever, daemon=True).start()
    from paddleocr import PaddleOCRVL
    pipe = PaddleOCRVL(pipeline_version="v1.8", vl_rec_backend="llama-cpp-server", vl_rec_server_url=f"http://127.0.0.1:{PROXY}/v1",
                       vl_rec_api_model_name=job["alias"], vl_rec_max_concurrency=job["concurrency"], use_chart_recognition=True,
                       use_layout_deform=True, device=job["device"])
    def predict(paths):
        began = time.time()
        for res in pipe.predict(paths):
            doc = res.json.get("res", res.json)
            i = os.path.splitext(os.path.basename(doc["input_path"]))[0]
            now = time.time()
            yield i, {"blocks": [{"label": b.get("block_label"), "content": b.get("block_content")}
                                 for b in doc["parsing_res_list"]], "seconds": round(now - began, 1)}
            began = now
            step(f"paddle layout {i}")

    for line in sys.stdin:
        asked = json.loads(line)
        read_pages(predict, asked["paths"], bad, lambda i, doc: write(f"{job['out']}/{i}.json", doc))
        write(asked["marker"], {})


class Paddle:
    """PaddleOCR-VL's server and pipeline, loaded at the first page and kept until ``unload``."""

    def __init__(self, cfg):
        self.cfg, self.server, self.child, self.installed, self.asked = cfg, None, None, False, 0
        self.out = ROOT + "/paddle_out"

    def load(self):
        cfg = self.cfg
        spec, device = cfg["models"]["paddle"], cfg["layout_device"]

        if not self.installed:
            step("installing paddle")
            install(device, spec["pip"])
            self.installed = True
        args = ["-ngl", "99", "-c", str(cfg["paddle_slots"] * cfg["paddle_ctx_per_slot"]), "--parallel", str(cfg["paddle_slots"]),
                "--fit", "off", "--cache-ram", "0"]
        self.server = Server(cfg, "paddle", args, PADDLE_PORT, spec["alias"])
        os.makedirs(self.out, exist_ok=True)
        write(ROOT + "/paddle_job.json", {"alias": spec["alias"], "max_tokens": spec["max_tokens"], "device": device,
                                          "concurrency": cfg["paddle_concurrency"], "out": self.out})
        env = dict(os.environ, FLAGS_allocator_strategy="auto_growth", FLAGS_fraction_of_gpu_memory_to_use="0.05")
        self.child = subprocess.Popen([sys.executable, "-B", os.path.abspath(__file__), "--paddle-child", ROOT + "/paddle_job.json"],
                                      env=env, stdin=subprocess.PIPE, text=True)

    def unload(self):
        if self.child and self.child.poll() is None:
            self.child.kill()
            self.child.wait()
        if self.server:
            self.server.stop()
        self.child = self.server = None

    def __call__(self, todo, done):
        """A child that ends blames the first page it left and goes on with the rest. Two starts in a row without a page blame
        the first; a third means the reader is broken, not a page."""
        todo, silent = list(todo), 0
        while todo and not late():
            got = self.ask(todo, done)
            if got is None:
                return
            ended, waiting = got
            silent = silent + 1 if len(waiting) == len(todo) else 0
            if silent > 2:
                raise RuntimeError(f"paddle read nothing, ended {ended}")
            if silent != 1:
                done(waiting.pop(0), RuntimeError(f"paddle ended {ended} at this page"))
            todo = [x for x in todo if x[0] in waiting]

    def ask(self, todo, done):
        """One list of pages to the child. -> None, or (exit code, pages left) when it ended."""
        if not self.child:
            self.load()
        self.asked += 1
        marker = f"{self.out}/_done{self.asked}"
        for i, _ in todo:                                  # a page asked again must not take its old output
            if os.path.exists(f"{self.out}/{i}.json"):
                os.remove(f"{self.out}/{i}.json")
        self.child.stdin.write(json.dumps({"paths": [p for _, p in todo], "marker": marker}) + "\n")
        self.child.stdin.flush()
        waiting = [i for i, _ in todo]

        def collect():
            for i in list(waiting):
                if os.path.exists(f"{self.out}/{i}.json"):
                    doc = read(f"{self.out}/{i}.json")
                    done(i, RuntimeError(doc["error"]) if "error" in doc else doc)
                    waiting.remove(i)

        while waiting and self.child.poll() is None and not self.server.dead() and not late() and not os.path.exists(marker):
            time.sleep(2)
            collect()
        collect()
        if late():                                         # pages in flight stay unread, not failed
            self.unload()
            return
        if not waiting:
            return
        ended = self.child.poll()
        self.unload()
        return ended, waiting


def main():
    if sys.argv[1] == "--paddle-child":
        return paddle_child(read(sys.argv[2]))
    worker = Worker(sys.argv[1], ROOT, lambda cfg: (Paddle(cfg), Gemma(cfg)))
    while worker.turn():
        pass


if __name__ == "__main__":
    main()
