"""Branch Tree 3D - albero 3D dei commit e dei branch di repository git.

Avvia un piccolo server locale (solo libreria standard di Python) e apre
la pagina nel browser. I repository si aggiungono dalla pagina col
pulsante "+": il server verifica che siano raggiungibili con le
credenziali git di chi lo esegue (pubblici o privati con accesso),
li clona in ./cache in forma leggera (solo cronologia, niente file) e
salva l'elenco in repos.json, cosi' alla riapertura sono gia' disponibili.

Uso:  python branch_viz.py [--port 8765] [--no-browser]
Requisiti: Python 3.9+ e git nel PATH.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

TRUNK_MAX = 250      # commit massimi del tronco
BRANCH_MAX = 80      # commit massimi per ramo
GIT_TIMEOUT = 120    # secondi

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "cache")
REPOS_FILE = os.path.join(HERE, "repos.json")
INDEX = os.path.join(HERE, "index.html")
FMT = "%H%x1f%P%x1f%aI%x1f%an%x1f%s%x1f%b%x1e"
# niente prompt interattivi di git: se servono credenziali non salvate, fallisce subito
GIT_ENV = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")

_lock = threading.Lock()          # serializza le operazioni git e la scrittura di repos.json
_repo_locks: dict[str, threading.Lock] = {}


# ----------------------------------------------------------------------------- git

def run_git(*args, git_dir=None):
    cmd = ["git"] + (["--git-dir", git_dir] if git_dir else []) + list(args)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", env=GIT_ENV, timeout=GIT_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise RuntimeError("git non ha risposto in tempo")
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "errore git")
    return r.stdout.strip()


def normalize_url(url):
    url = (url or "").strip()
    if not url or url.startswith("-") or any(c in url for c in " \t\r\n"):
        raise ValueError("Link non valido")
    m = re.match(r"^(?:https?://)?(github\.com|gitlab\.com|bitbucket\.org)/([^/]+)/([^/#?]+)", url)
    if m and not url.startswith(("http://", "https://")):
        url = "https://" + url
    if not re.match(r"^(https?://|ssh://|git@[\w.-]+:)", url):
        raise ValueError("Usa un link https://… oppure git@…")
    return url.rstrip("/")


def repo_name(url):
    path = re.sub(r"^(https?://|ssh://)?(git@)?[^/:]+[:/]", "", url)
    return path.removesuffix(".git").strip("/") or url


def cache_dir(url):
    slug = re.sub(r"[^\w.-]+", "_", repo_name(url))[-60:]
    return os.path.join(CACHE, f"{slug}-{hashlib.sha1(url.encode()).hexdigest()[:8]}.git")


def sync(url):
    d = cache_dir(url)
    if not os.path.isdir(d):
        print(f"  Clono {repo_name(url)} (solo cronologia)...")
        tmp = d + ".tmp"
        if os.path.isdir(tmp):
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)
        run_git("clone", "--bare", "--filter=blob:none", "-q", "--", url, tmp)
        os.replace(tmp, d)
    print(f"  Aggiorno {repo_name(url)}...")
    run_git("fetch", "-q", "--prune", "origin", "+refs/heads/*:refs/heads/*", git_dir=d)
    try:  # allinea HEAD al branch predefinito del remoto (se e' cambiato)
        head = run_git("ls-remote", "--symref", "origin", "HEAD", git_dir=d)
        m = re.search(r"ref: (refs/heads/\S+)\s+HEAD", head)
        if m:
            run_git("symbolic-ref", "HEAD", m.group(1), git_dir=d)
    except RuntimeError:
        pass
    return d


def log(d, *args):
    out = run_git("log", "--first-parent", "--format=" + FMT, *args, git_dir=d)
    res = []
    for rec in out.split("\x1e"):
        rec = rec.strip("\r\n")
        if not rec:
            continue
        h, p, date, author, subj, body = (rec.split("\x1f") + [""] * 6)[:6]
        res.append(dict(h=h, p=p.split(), date=date, author=author, s=subj, b=body.strip()))
    return res


def merge_base(d, a, b):
    try:
        return run_git("merge-base", a, b, git_dir=d)
    except RuntimeError:
        return None


MERGE_RE = re.compile(r"[Mm]erge (?:remote-tracking )?branch '([^']+)'(?: of \S+)?(?: into (\S+))?")
PR_RE = re.compile(r"Merge pull request #\d+ from [^/\s]+/(\S+)")


def collect(url, d):
    default = run_git("symbolic-ref", "--short", "HEAD", git_dir=d)
    trunk = list(reversed(log(d, "-n", str(TRUNK_MAX), default)))  # dal piu' vecchio
    on_trunk = {c["h"] for c in trunk}
    refs = run_git("for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads", git_dir=d)
    tips = dict(l.split(" ", 1) for l in refs.splitlines() if l)
    rami = []
    # rami gia' fusi: secondo genitore dei merge sul tronco
    for c in trunk:
        if len(c["p"]) < 2:
            continue
        p1, p2 = c["p"][0], c["p"][1]
        commits = list(reversed(log(d, "-n", str(BRANCH_MAX), p2, "^" + p1)))
        if not commits:
            continue
        m, pr = MERGE_RE.search(c["s"]), PR_RE.search(c["s"])
        if pr:
            from_ = pr.group(1)
        elif m and " of " in c["s"] and not m.group(2):
            from_ = m.group(1) + " (remoto)"
        else:
            from_ = m.group(1) if m else None
        label = next((b for b, t in tips.items() if t == p2), None) or from_ or c["s"]
        rami.append(dict(name=label, fork=merge_base(d, p1, p2), merge=c["h"], commits=commits))
    # rami aperti: branch non ancora fusi nel principale
    for br, tip in tips.items():
        if br == default:
            continue
        commits = list(reversed(log(d, "-n", str(BRANCH_MAX), tip, "^" + default)))
        if not commits:
            continue
        rami.append(dict(name=br, fork=merge_base(d, default, tip), merge=None, open=True,
                         commits=commits))
    for r in rami:
        if r["fork"] not in on_trunk:
            r["fork"] = trunk[0]["h"] if trunk else None
    return dict(url=url, repo=repo_name(url), default=default, trunk=trunk, rami=rami,
                generated=datetime.now(timezone.utc).isoformat())


def load_repo(url):
    lk = _repo_locks.setdefault(url, threading.Lock())
    with lk:
        return collect(url, sync(url))


# ----------------------------------------------------------------------------- elenco repo

def read_repos():
    try:
        with open(REPOS_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return [u for u in data.get("repos", []) if isinstance(u, str)]
    except (OSError, ValueError):
        return []


def write_repos(urls):
    tmp = REPOS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"repos": urls}, f, indent=2)
    os.replace(tmp, REPOS_FILE)


# ----------------------------------------------------------------------------- server

class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def send(self, code, body, ctype="application/json; charset=utf-8"):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def local_only(self):
        # accetta solo richieste dalla pagina servita da questo stesso server
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        ok_host = host.split(":")[0] in ("127.0.0.1", "localhost")
        ok_origin = origin is None or urlparse(origin).netloc == host
        if not (ok_host and ok_origin):
            self.send(403, {"error": "richiesta non consentita"})
            return False
        return True

    def body_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        try:
            return json.loads(self.rfile.read(min(n, 10000)) or b"{}")
        except ValueError:
            return {}

    def do_GET(self):
        if not self.local_only():
            return
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            with open(INDEX, "rb") as f:
                return self.send(200, f.read(), "text/html; charset=utf-8")
        if u.path == "/api/repos":
            return self.send(200, [{"url": x, "name": repo_name(x)} for x in read_repos()])
        if u.path == "/api/repo":
            url = parse_qs(u.query).get("url", [""])[0]
            if url not in read_repos():
                return self.send(404, {"error": "Repository non in elenco"})
            try:
                return self.send(200, load_repo(url))
            except Exception as e:
                return self.send(502, {"error": str(e)})
        self.send(404, {"error": "non trovato"})

    def do_POST(self):
        if not self.local_only():
            return
        if urlparse(self.path).path != "/api/repos":
            return self.send(404, {"error": "non trovato"})
        try:
            url = normalize_url(self.body_json().get("url"))
        except ValueError as e:
            return self.send(400, {"error": str(e)})
        if url not in read_repos():
            try:  # verifica accesso: fallisce se il repo non esiste o non si hanno i permessi
                run_git("ls-remote", "--heads", "--", url)
            except Exception as e:
                return self.send(400, {"error": "Repository non trovato o accesso negato.\n" + str(e)[:400]})
        try:
            data = load_repo(url)
        except Exception as e:
            return self.send(502, {"error": str(e)[:400]})
        with _lock:
            urls = read_repos()
            if url not in urls:
                urls.append(url)
                write_repos(urls)
        self.send(200, data)

    def do_DELETE(self):
        if not self.local_only():
            return
        u = urlparse(self.path)
        if u.path != "/api/repos":
            return self.send(404, {"error": "non trovato"})
        url = parse_qs(u.query).get("url", [""])[0]
        with _lock:
            write_repos([x for x in read_repos() if x != url])
        self.send(200, {"ok": True})


def main():
    ap = argparse.ArgumentParser(description="Albero 3D dei branch di repository git")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    os.makedirs(CACHE, exist_ok=True)
    srv = None
    for port in range(a.port, a.port + 20):
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    if not srv:
        sys.exit("Nessuna porta libera trovata")
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    print(f"  Branch Tree 3D attivo su {url}")
    print("  Chiudi questa finestra (o Ctrl+C) per fermarlo.")
    if not a.no_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
