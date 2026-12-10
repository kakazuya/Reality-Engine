"""Colab job: key-only SSH into the runtime through a cloudflared quick tunnel (W8, 10 Dec 2026).

Submitted through the Drive job queue (docs/COLAB.md "Drive job queue"), e.g.
  python -m reality_engine.scripts.colab_jobs submit --script colab/ssh_tunnel.py@<sha> --job-id ssh-1 \
      --gpu none --max-hours 60 --env "PUBKEY=ssh-ed25519 AAAA... colab-agent"

What it does: installs openssh-server, writes PUBKEY to /root/.ssh/authorized_keys, runs sshd on
127.0.0.1:22 with password login off, downloads cloudflared and opens a quick tunnel to it, then prints
`SSH_HOST=<name>.trycloudflare.com` to the job log (and to $REALITY_COLAB_DIR/jobs/ssh.json when set).
Connect from Windows: ssh -i ~/.ssh/colab_ed25519 -o ProxyCommand="cloudflared access ssh --hostname %h" root@<host>

Allowed only while the Colab account has a positive compute-unit balance (Colab FAQ); Neo's units
expire 13 Dec 2026, after which this job must not be run. Stops when the job is stopped (STOP file).
"""
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

CLOUDFLARED_URL = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64"
HOST_RE = re.compile(r"https://([a-z0-9-]+\.trycloudflare\.com)")


def sh(cmd):
    print(f"$ {cmd}", flush=True)
    subprocess.run(cmd, shell=True, check=True)


def main():
    pubkey = os.environ.get("PUBKEY", "").strip()
    if not pubkey.startswith(("ssh-ed25519 ", "ssh-rsa ", "ecdsa-")):
        sys.exit("PUBKEY env (an OpenSSH public key) is required")
    sh("apt-get -qq update && DEBIAN_FRONTEND=noninteractive apt-get -qq install -y openssh-server > /dev/null")
    ssh_dir = Path("/root/.ssh")
    ssh_dir.mkdir(mode=0o700, exist_ok=True)
    (ssh_dir / "authorized_keys").write_text(pubkey + "\n")
    os.chmod(ssh_dir / "authorized_keys", 0o600)
    Path("/etc/ssh/sshd_config.d").mkdir(parents=True, exist_ok=True)
    Path("/etc/ssh/sshd_config.d/colab.conf").write_text(
        "ListenAddress 127.0.0.1\nPasswordAuthentication no\nKbdInteractiveAuthentication no\n"
        "PermitRootLogin prohibit-password\nPubkeyAuthentication yes\nClientAliveInterval 30\n")
    Path("/run/sshd").mkdir(exist_ok=True)
    sh("ssh-keygen -A > /dev/null && /usr/sbin/sshd")
    cf = Path("/content/cloudflared")
    if not cf.exists():
        urllib.request.urlretrieve(CLOUDFLARED_URL, cf)
        os.chmod(cf, 0o755)
    proc = subprocess.Popen([str(cf), "tunnel", "--no-autoupdate", "--url", "ssh://localhost:22"],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    host = None
    for line in proc.stdout:
        m = HOST_RE.search(line)
        if m and not host:
            host = m.group(1)
            print(f"SSH_HOST={host}", flush=True)
            out_dir = os.environ.get("REALITY_COLAB_DIR")
            if out_dir:
                p = Path(out_dir) / "jobs" / "ssh.json"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(json.dumps({"host": host, "user": "root", "since_utc": time.strftime(
                    "%Y-%m-%dT%H:%M:%SZ", time.gmtime())}))
        if "ERR" in line or "error" in line.lower():
            print(line.rstrip(), flush=True)
    sys.exit(proc.wait())


if __name__ == "__main__":
    main()
