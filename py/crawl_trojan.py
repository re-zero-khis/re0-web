"""Run the crawler with an isolated SOCKS5 proxy on the GitHub runner."""

import hashlib
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
import time
from urllib.parse import parse_qs, unquote, urlsplit
from urllib.request import urlopen


SING_BOX_VERSION = "1.14.9"
SING_BOX_SHA256 = "24cadd90f6907ea0c5786a7dd61a3bfc1aa6b6fd0c4455fcf8737b57f6018f33"
SOCKS_HOST = "127.0.0.1"
SOCKS_PORT = 10808


def trojan_config(uri):
    try:
        url = urlsplit(uri)
        port = url.port if url.port is not None else 443
        host = url.hostname
    except ValueError:
        raise ValueError("CRAWLER_TROJAN_URL 的主机或端口无效。") from None
    if url.scheme != "trojan" or not host or not url.username or not 1 <= port <= 65535:
        raise ValueError("CRAWLER_TROJAN_URL 必须是含密码和服务器地址的 trojan:// 连接串。")

    query = {key: values[-1] for key, values in parse_qs(url.query).items()}
    if query.get("security", "tls") != "tls":
        raise ValueError("CRAWLER_TROJAN_URL 必须使用 TLS。")
    if any(query.get(key, "").lower() in ("1", "true", "yes") for key in ("allowInsecure", "skip-cert-verify")):
        raise ValueError("CRAWLER_TROJAN_URL 要求关闭证书校验，请使用证书有效的节点。")
    tls = {"enabled": True, "server_name": query.get("sni") or query.get("peer") or host}
    if "alpn" in query:
        tls["alpn"] = query["alpn"].split(",")
    outbound = {
        "type": "trojan",
        "tag": "crawler",
        "server": host,
        "server_port": port,
        "password": unquote(url.netloc.rsplit("@", 1)[0]),
        "domain_resolver": "local",
        "tls": tls,
    }
    transport = query.get("type", "tcp")
    if transport == "ws":
        outbound["transport"] = {"type": "ws", "path": query.get("path", "/")}
        if "host" in query:
            outbound["transport"]["headers"] = {"Host": query["host"]}
    elif transport == "grpc":
        outbound["transport"] = {"type": "grpc", "service_name": query.get("serviceName", "")}
    elif transport not in ("tcp", "raw") or query.get("headerType", "none") != "none":
        raise ValueError("CRAWLER_TROJAN_URL 目前支持普通 TCP、WebSocket 和 gRPC。")

    return {
        "log": {"disabled": True},
        "dns": {"servers": [{"type": "local", "tag": "local"}]},
        "inbounds": [{"type": "socks", "listen": SOCKS_HOST, "listen_port": SOCKS_PORT}],
        "outbounds": [outbound],
        "route": {"final": "crawler"},
    }


def install_client(directory):
    archive_name = f"sing-box-{SING_BOX_VERSION}-linux-amd64"
    url = f"https://github.com/SagerNet/sing-box/releases/download/v{SING_BOX_VERSION}/{archive_name}.tar.gz"
    with urlopen(url, timeout=30) as response:
        archive = response.read()
    if hashlib.sha256(archive).hexdigest() != SING_BOX_SHA256:
        raise RuntimeError("sing-box 下载文件的 SHA-256 校验失败。")

    client = directory / "sing-box"
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as contents:
        binary = contents.extractfile(f"{archive_name}/sing-box")
        with binary:
            client.write_bytes(binary.read())
    client.chmod(0o700)
    return client


def wait_for_socks(process):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline and process.poll() is None:
        try:
            with socket.create_connection((SOCKS_HOST, SOCKS_PORT), timeout=0.5):
                return
        except OSError:
            time.sleep(0.2)
    raise RuntimeError("sing-box 未能在 runner 上启动本地 SOCKS5 端口。")


def run(command):
    env = os.environ.copy()
    uri = env.pop("CRAWLER_TROJAN_URL", "").strip()
    if not uri:
        return subprocess.call(command, env=env)

    config = trojan_config(uri)
    with TemporaryDirectory(prefix="re0-crawler-proxy-") as temp:
        directory = Path(temp)
        client = install_client(directory)
        settings = directory / "config.json"
        settings.write_text(json.dumps(config), encoding="utf-8")
        process = subprocess.Popen(
            [client, "run", "-c", settings], env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            wait_for_socks(process)
            print("爬虫的本地 SOCKS5 客户端已启动。", flush=True)
            env["CRAWLER_PROXY_URL"] = f"socks5h://{SOCKS_HOST}:{SOCKS_PORT}"
            return subprocess.call(command, env=env)
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
