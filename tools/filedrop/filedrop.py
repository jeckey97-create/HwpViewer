#!/usr/bin/env python3
"""filedrop - 같은 랜(학교 와이파이)에 있는 다른 컴퓨터로 파일을 보내는 작은 도구.

■ 수업용 (학생 화면에 바로 띄우기)
    학생 PC:    python filedrop.py student --code 3학년2반
    선생님 PC:  python filedrop.py push 학습지.hwpx --code 3학년2반
  학생 PC 를 알아서 찾아 파일을 밀어넣고, 학생 쪽에서 자동으로 열립니다.
  (더블클릭 필요 없음)

■ 브라우저용 (받는 쪽에 아무것도 설치 못 할 때)
    python filedrop.py send 보고서.hwpx 사진.png   # 남이 받아가게 함
    python filedrop.py recv                        # 남이 나에게 올리게 함

안전장치: 네트워크로 받은 파일 중 문서·이미지·PDF 같은 열람용만 자동으로 열고,
.exe/.bat/.vbs 같은 실행 파일은 저장만 하고 열지 않습니다.

표준 라이브러리만 사용합니다 (Python 3.8+).
"""

from __future__ import annotations

import argparse
import html
import http.client
import mimetypes
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.parse
import zipfile
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CHUNK = 256 * 1024
DISCOVERY_PORT = 8099
DISCOVERY_ASK = b"FILEDROP?1"
DISCOVERY_REPLY = b"FILEDROP!1"
DEFAULT_CODE = "class"

# 받자마자 자동으로 열어도 되는 확장자 (열람용만).
# 여기에 없는 것은 저장만 하고 열지 않습니다 - 특히 실행 파일.
OPENABLE = {
    ".hwp", ".hwpx", ".hwpml",
    ".pdf", ".txt", ".md", ".rtf", ".csv",
    ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".odt", ".ods", ".odp",
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".heic", ".svg",
    ".mp3", ".wav", ".m4a", ".mp4", ".mov", ".avi", ".mkv",
}

# ---------------------------------------------------------------------------
# 설정 (main 에서 채움)
# ---------------------------------------------------------------------------


class Config:
    def __init__(self) -> None:
        self.files: dict[str, Path] = {}  # 화면에 보일 이름 -> 실제 경로
        self.upload_dir: Path | None = None  # None 이면 업로드 비활성
        self.token: str = ""  # "" 이면 코드 확인 없음
        self.max_upload: int = 0  # 0 이면 제한 없음 (바이트)
        self.auto_open: bool = False  # 받은 파일을 바로 화면에 띄울지


CFG = Config()


# ---------------------------------------------------------------------------
# 유틸
# ---------------------------------------------------------------------------


def human_size(n: int) -> str:
    units = ["B", "KB", "MB", "GB", "TB"]
    size = float(n)
    for unit in units:
        if size < 1024 or unit == units[-1]:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def lan_ips() -> list[str]:
    """이 컴퓨터가 랜에서 갖고 있는 IPv4 주소들. 가장 그럴듯한 것이 앞."""
    ips: list[str] = []

    # 기본 경로로 나가는 인터페이스의 주소 (실제로 패킷을 보내지는 않음)
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("8.8.8.8", 80))
        ips.append(probe.getsockname()[0])
    except OSError:
        pass
    finally:
        probe.close()

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in ips:
                ips.append(ip)
    except socket.gaierror:
        pass

    return [ip for ip in ips if not ip.startswith("127.")]


_BAD_NAME_CHARS = re.compile(r'[\x00-\x1f<>:"/\\|?*]')


def safe_filename(raw: str) -> str:
    """브라우저가 보낸 파일 이름을 저장해도 안전한 이름으로 정리."""
    name = raw.replace("\\", "/").split("/")[-1]
    name = unicodedata.normalize("NFC", name)
    name = _BAD_NAME_CHARS.sub("_", name).strip().strip(".")
    if not name or name in {".", ".."}:
        name = "upload.bin"
    return name[:200]


def unique_path(directory: Path, name: str) -> Path:
    """같은 이름이 있으면 덮어쓰지 않고 (1), (2) … 를 붙임."""
    candidate = directory / name
    if not candidate.exists():
        return candidate
    stem, dot, ext = name.partition(".")
    for i in range(1, 10000):
        alt = directory / (f"{stem} ({i}){dot}{ext}" if dot else f"{stem} ({i})")
        if not alt.exists():
            return alt
    return directory / f"{int(time.time())}-{name}"


def collect_files(paths: list[str]) -> dict[str, Path]:
    """파일/폴더 목록을 '보여줄 이름 -> 경로' 로 펼침. 폴더는 재귀."""
    out: dict[str, Path] = {}

    def add(display: str, path: Path) -> None:
        key = display
        n = 1
        while key in out:
            n += 1
            key = f"{display} ({n})"
        out[key] = path

    for raw in paths:
        p = Path(raw).expanduser()
        if not p.exists():
            print(f"  ! 없는 경로라 건너뜁니다: {p}", file=sys.stderr)
            continue
        if p.is_dir():
            root = p.resolve()
            for sub in sorted(root.rglob("*")):
                if sub.is_file():
                    add(f"{root.name}/{sub.relative_to(root).as_posix()}", sub)
        else:
            add(p.name, p)
    return out


def open_on_screen(path: Path) -> str:
    """받은 파일을 학생 화면에 바로 띄웁니다.

    반환값은 화면에 찍을 짧은 설명. 실행 파일 등 위험한 확장자는 열지 않습니다.
    """
    ext = path.suffix.lower()
    if ext not in OPENABLE:
        return f"열지 않음(자동 열기 대상이 아닌 형식 {ext or '없음'})"

    try:
        if sys.platform == "win32":
            os.startfile(str(path))  # type: ignore[attr-defined]  # noqa: S606
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(
                ["xdg-open", str(path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
    except OSError as exc:
        return f"열기 실패({exc})"
    return "화면에 띄움"


# ---------------------------------------------------------------------------
# 학생 PC 찾기 (UDP 브로드캐스트)
# ---------------------------------------------------------------------------


def discovery_responder(http_port: int, code: str) -> threading.Thread:
    """학생 PC 쪽: '거기 누구 있니' 방송에 '나 여기 있다' 로 답합니다."""

    def serve() -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("", DISCOVERY_PORT))
        except OSError as exc:
            print(f"  ! 자동 찾기 기능을 켤 수 없습니다({exc}). IP 를 직접 알려주세요.")
            return
        label = socket.gethostname().encode("utf-8", "replace")
        while True:
            try:
                data, addr = sock.recvfrom(1024)
            except OSError:
                return
            if not data.startswith(DISCOVERY_ASK):
                continue
            asked = data[len(DISCOVERY_ASK) :].strip().decode("utf-8", "replace")
            if code and asked != code:
                continue  # 다른 반 선생님의 방송
            sock.sendto(b"%s %d %s" % (DISCOVERY_REPLY, http_port, label), addr)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return thread


def discover(code: str, wait: float = 1.5) -> list[tuple[str, int, str]]:
    """선생님 PC 쪽: 랜에 방송을 보내 학생 PC 목록 (ip, port, 이름) 을 모읍니다."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.settimeout(0.3)
    message = DISCOVERY_ASK + b" " + code.encode("utf-8")

    targets = {"255.255.255.255"}
    for ip in lan_ips():
        parts = ip.split(".")
        if len(parts) == 4:
            targets.add(".".join(parts[:3] + ["255"]))

    found: dict[str, tuple[str, int, str]] = {}
    deadline = time.monotonic() + wait
    next_send = 0.0
    while time.monotonic() < deadline:
        if time.monotonic() >= next_send:
            for target in targets:
                try:
                    sock.sendto(message, (target, DISCOVERY_PORT))
                except OSError:
                    pass
            next_send = time.monotonic() + 0.5
        try:
            data, addr = sock.recvfrom(1024)
        except socket.timeout:
            continue
        except OSError:
            break
        if not data.startswith(DISCOVERY_REPLY):
            continue
        rest = data[len(DISCOVERY_REPLY) :].split(None, 1)
        if not rest:
            continue
        try:
            port = int(rest[0])
        except ValueError:
            continue
        name = rest[1].decode("utf-8", "replace") if len(rest) > 1 else addr[0]
        found[addr[0]] = (addr[0], port, name)
    sock.close()
    return sorted(found.values(), key=lambda item: item[2].lower())


# ---------------------------------------------------------------------------
# 선생님 PC -> 학생 PC 로 밀어넣기
# ---------------------------------------------------------------------------


def multipart_body(files: list[Path], boundary: str):
    """(길이, 조각을 하나씩 내놓는 이터레이터) 를 만듭니다. 메모리에 다 올리지 않음."""
    dash = f"--{boundary}\r\n".encode()
    tail = f"--{boundary}--\r\n".encode()

    headers: list[bytes] = []
    total = 0
    for path in files:
        name = urllib.parse.quote(path.name)
        head = (
            dash
            + f'Content-Disposition: form-data; name="file"; filename*=UTF-8\'\'{name}'
            "\r\nContent-Type: application/octet-stream\r\n\r\n".encode()
        )
        headers.append(head)
        total += len(head) + path.stat().st_size + 2  # 본문 뒤 CRLF
    total += len(tail)

    def chunks():
        for head, path in zip(headers, files):
            yield head
            with path.open("rb") as fp:
                while True:
                    block = fp.read(CHUNK)
                    if not block:
                        break
                    yield block
            yield b"\r\n"
        yield tail

    return total, chunks()


def push_to(ip: str, port: int, code: str, files: list[Path], timeout: float) -> str:
    boundary = "----filedrop" + secrets.token_hex(8)
    length, body = multipart_body(files, boundary)
    path = "/upload"
    if code:
        path += "?k=" + urllib.parse.quote(code)

    conn = http.client.HTTPConnection(ip, port, timeout=timeout)
    try:
        conn.request(
            "POST",
            path,
            body=body,
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "Content-Length": str(length),
            },
        )
        response = conn.getresponse()
        text = response.read().decode("utf-8", "replace").strip()
        if response.status != 200:
            return f"실패 ({response.status}) {text.splitlines()[0] if text else ''}"
        return "보냄"
    except (OSError, http.client.HTTPException) as exc:
        return f"실패 ({exc})"
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# multipart/form-data 스트리밍 파서
#   업로드 파일을 통째로 메모리에 올리지 않고 조각조각 디스크에 씁니다.
#   (cgi 모듈은 Python 3.13 에서 삭제되어 직접 구현)
# ---------------------------------------------------------------------------


class MultipartError(Exception):
    pass


class MultipartReader:
    def __init__(self, fp, boundary: bytes, length: int) -> None:
        self._fp = fp
        self._remaining = length
        self._delim = b"--" + boundary
        self._buf = b""
        self._eof = False
        self._last_part = False

    # 내부 -----------------------------------------------------------------
    def _pump(self) -> None:
        if self._eof:
            return
        want = min(CHUNK, self._remaining) if self._remaining > 0 else 0
        if want <= 0:
            self._eof = True
            return
        chunk = self._fp.read(want)
        if not chunk:
            self._eof = True
            return
        self._remaining -= len(chunk)
        self._buf += chunk

    def _readline(self) -> bytes:
        while True:
            i = self._buf.find(b"\r\n")
            if i >= 0:
                line, self._buf = self._buf[:i], self._buf[i + 2 :]
                return line
            if self._eof:
                line, self._buf = self._buf, b""
                return line
            self._pump()

    def _iter_part_body(self):
        needle = b"\r\n" + self._delim
        while True:
            i = self._buf.find(needle)
            if i >= 0:
                data, self._buf = self._buf[:i], self._buf[i + len(needle) :]
                if data:
                    yield data
                self._last_part = self._readline().strip() == b"--"
                return
            if self._eof:
                data, self._buf = self._buf, b""
                if data:
                    yield data
                self._last_part = True
                return
            keep = len(needle)
            if len(self._buf) > keep:
                emit, self._buf = self._buf[:-keep], self._buf[-keep:]
                yield emit
            self._pump()

    # 공개 -----------------------------------------------------------------
    def parts(self):
        """(헤더 dict, 본문 조각 이터레이터) 를 차례로 내놓습니다.

        다음 파트로 넘어가기 전에 본문 이터레이터를 끝까지 소비해야 합니다.
        """
        while True:  # 첫 구분선까지 건너뛰기
            line = self._readline()
            stripped = line.strip()
            if stripped == self._delim:
                break
            if stripped == self._delim + b"--" or (self._eof and not self._buf):
                return

        while True:
            headers: dict[str, str] = {}
            while True:
                line = self._readline()
                if not line:
                    break
                key, _, value = line.decode("utf-8", "replace").partition(":")
                headers[key.strip().lower()] = value.strip()

            self._last_part = False
            yield headers, self._iter_part_body()
            if self._last_part:
                return


def parse_disposition(value: str) -> dict[str, str]:
    """Content-Disposition 헤더에서 name / filename 을 뽑음."""
    out: dict[str, str] = {}
    for piece in value.split(";")[1:]:
        key, _, raw = piece.strip().partition("=")
        if not raw:
            continue
        out[key.strip().lower()] = raw.strip().strip('"')
    if "filename*" in out:  # RFC 5987: UTF-8''%ED%95%9C%EA%B8%80.txt
        enc_value = out["filename*"]
        _, _, encoded = enc_value.rpartition("'")
        try:
            out["filename"] = urllib.parse.unquote(encoded, errors="replace")
        except Exception:  # pragma: no cover - 방어용
            pass
    return out


# ---------------------------------------------------------------------------
# 화면 (HTML)
# ---------------------------------------------------------------------------

PAGE_CSS = """
*{box-sizing:border-box}
body{margin:0;padding:24px 16px 64px;font:16px/1.55 -apple-system,"Segoe UI",
  "Malgun Gothic",system-ui,sans-serif;background:#f5f6f8;color:#16181d}
.wrap{max-width:680px;margin:0 auto}
h1{font-size:20px;margin:0 0 4px}
.sub{color:#6b7280;font-size:14px;margin:0 0 24px}
.card{background:#fff;border:1px solid #e3e6ec;border-radius:12px;padding:16px;
  margin-bottom:16px}
.card h2{font-size:15px;margin:0 0 12px;color:#374151}
ul{list-style:none;margin:0;padding:0}
li{display:flex;align-items:center;gap:12px;padding:10px 0;
  border-bottom:1px solid #f0f1f4}
li:last-child{border-bottom:0}
li a{flex:1;min-width:0;color:#1d4ed8;text-decoration:none;font-weight:500;
  word-break:break-all}
li a:hover{text-decoration:underline}
.size{color:#9095a1;font-size:13px;white-space:nowrap}
.zip{display:inline-block;margin-top:12px;font-size:14px;color:#4b5563}
.drop{border:2px dashed #c8ccd6;border-radius:10px;padding:28px 16px;
  text-align:center;color:#6b7280;cursor:pointer;transition:.15s}
.drop.over{border-color:#1d4ed8;background:#eef2ff;color:#1d4ed8}
.drop input{display:none}
button{font:inherit;padding:10px 18px;border-radius:8px;border:0;
  background:#1d4ed8;color:#fff;cursor:pointer;margin-top:12px}
button:disabled{background:#9aa4b8;cursor:default}
.bar{height:8px;border-radius:99px;background:#e5e7eb;overflow:hidden;
  margin-top:12px;display:none}
.bar i{display:block;height:100%;width:0;background:#1d4ed8;transition:width .1s}
.log{font-size:14px;margin-top:10px;color:#15803d;white-space:pre-line}
.log.err{color:#b91c1c}
.empty{color:#9095a1;font-size:14px}
input[type=text]{font:inherit;padding:10px 12px;border:1px solid #cbd0da;
  border-radius:8px;width:160px}
@media (prefers-color-scheme:dark){
  body{background:#12141a;color:#e7e9ee}
  .card{background:#1a1d25;border-color:#2a2f3a}
  .card h2{color:#b8bfcc}
  li{border-color:#252a34}
  li a{color:#7ba2ff}
  .drop{border-color:#39404e;color:#98a0b0}
  .drop.over{background:#1c2542;border-color:#7ba2ff;color:#7ba2ff}
  .bar{background:#2a2f3a}
  input[type=text]{background:#12141a;color:#e7e9ee;border-color:#39404e}
}
"""

UPLOAD_JS = """
const drop = document.getElementById('drop');
const picker = document.getElementById('picker');
const send = document.getElementById('send');
const bar = document.getElementById('bar');
const fill = bar.querySelector('i');
const log = document.getElementById('log');
let chosen = [];

function describe(){
  if(!chosen.length){ drop.dataset.label = ''; return; }
  const names = chosen.map(f => f.name).join(', ');
  drop.querySelector('span').textContent =
    chosen.length + '개 선택됨 — ' + names;
}
drop.addEventListener('click', () => picker.click());
picker.addEventListener('change', () => {
  chosen = Array.from(picker.files); describe();
});
['dragenter','dragover'].forEach(ev =>
  drop.addEventListener(ev, e => {
    e.preventDefault(); drop.classList.add('over');
  }));
['dragleave','drop'].forEach(ev =>
  drop.addEventListener(ev, e => {
    e.preventDefault(); drop.classList.remove('over');
  }));
drop.addEventListener('drop', e => {
  chosen = Array.from(e.dataTransfer.files); describe();
});

send.addEventListener('click', () => {
  if(!chosen.length){ log.className='log err'; log.textContent='먼저 파일을 고르세요.'; return; }
  const data = new FormData();
  chosen.forEach(f => data.append('file', f, f.name));
  const xhr = new XMLHttpRequest();
  xhr.open('POST', 'upload');
  bar.style.display = 'block';
  send.disabled = true;
  log.className = 'log'; log.textContent = '';
  xhr.upload.onprogress = e => {
    if(e.lengthComputable) fill.style.width = (e.loaded / e.total * 100) + '%';
  };
  xhr.onload = () => {
    send.disabled = false;
    if(xhr.status === 200){
      log.className = 'log';
      log.textContent = xhr.responseText;
      chosen = []; picker.value = '';
      drop.querySelector('span').textContent = '여기로 파일을 끌어놓거나 눌러서 고르기';
    } else {
      log.className = 'log err';
      log.textContent = '실패 (' + xhr.status + ') ' + xhr.responseText;
    }
  };
  xhr.onerror = () => {
    send.disabled = false;
    log.className = 'log err';
    log.textContent = '연결이 끊겼습니다. 와이파이를 확인하고 다시 시도하세요.';
  };
  xhr.send(data);
});
"""


def render_index() -> bytes:
    rows = []
    total = 0
    for name, path in CFG.files.items():
        try:
            size = path.stat().st_size
        except OSError:
            continue
        total += size
        link = "f/" + urllib.parse.quote(name)
        rows.append(
            f'<li><a href="{html.escape(link)}" download>{html.escape(name)}</a>'
            f'<span class="size">{human_size(size)}</span></li>'
        )

    if rows:
        zip_line = (
            '<a class="zip" href="all.zip">전부 한 번에 받기 (zip, '
            f"{human_size(total)})</a>"
            if len(rows) > 1
            else ""
        )
        download_card = (
            '<div class="card"><h2>받아갈 파일</h2>'
            f'<ul>{"".join(rows)}</ul>{zip_line}</div>'
        )
    else:
        download_card = ""

    if CFG.upload_dir is not None:
        limit = (
            f"<br>파일 하나당 최대 {human_size(CFG.max_upload)}"
            if CFG.max_upload
            else ""
        )
        upload_card = f"""
<div class="card"><h2>파일 보내기</h2>
  <div class="drop" id="drop">
    <span>여기로 파일을 끌어놓거나 눌러서 고르기</span>
    <input type="file" id="picker" multiple>
  </div>
  <button id="send">보내기</button>
  <div class="bar" id="bar"><i></i></div>
  <div class="log" id="log"></div>
  <p class="empty" style="margin-bottom:0">
    받는 폴더: {html.escape(str(CFG.upload_dir))}{limit}</p>
</div>"""
        script = f"<script>{UPLOAD_JS}</script>"
    else:
        upload_card = ""
        script = ""

    if not download_card and not upload_card:
        download_card = '<div class="card"><p class="empty">공유 중인 파일이 없습니다.</p></div>'

    return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>filedrop</title><style>{PAGE_CSS}</style></head>
<body><div class="wrap">
<h1>filedrop</h1>
<p class="sub">같은 네트워크에 있는 컴퓨터끼리 파일을 주고받습니다.</p>
{download_card}{upload_card}
</div>{script}</body></html>""".encode()


def render_gate(wrong: bool) -> bytes:
    msg = '<p class="log err">코드가 맞지 않습니다.</p>' if wrong else ""
    return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>filedrop</title><style>{PAGE_CSS}</style></head>
<body><div class="wrap">
<h1>filedrop</h1>
<p class="sub">보내는 컴퓨터 화면에 뜬 6자리 코드를 입력하세요.</p>
<div class="card"><form method="get" action="/">
  <input type="text" name="k" inputmode="numeric" autocomplete="off"
         placeholder="000000" autofocus>
  <button type="submit" style="margin-left:8px">확인</button>
  {msg}
</form></div>
</div></body></html>""".encode()


# ---------------------------------------------------------------------------
# HTTP 핸들러
# ---------------------------------------------------------------------------


class Handler(BaseHTTPRequestHandler):
    server_version = "filedrop"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    # 로그를 사람이 읽을 수 있게 --------------------------------------------
    def log_message(self, fmt: str, *args) -> None:  # noqa: A003
        if self.path.startswith(("/f/", "/all.zip", "/upload")):
            print(f"  [{self.address_string()}] {fmt % args}")

    def log_error(self, fmt: str, *args) -> None:
        pass  # 브라우저가 연결을 끊는 건 흔한 일이라 조용히 넘어감

    # 인증 -----------------------------------------------------------------
    def _cookie_token(self) -> str:
        for piece in self.headers.get("Cookie", "").split(";"):
            key, _, value = piece.strip().partition("=")
            if key == "fd":
                return urllib.parse.unquote(value)
        return ""

    def _authorized(self, query: dict) -> bool:
        if not CFG.token:
            return True
        # compare_digest 는 ASCII 가 아닌 str 을 거부하므로 bytes 로 비교 (한글 코드 허용)
        expected = CFG.token.encode("utf-8")
        given = (query.get("k") or [""])[0].encode("utf-8")
        return secrets.compare_digest(given, expected) or secrets.compare_digest(
            self._cookie_token().encode("utf-8"), expected
        )

    # 응답 도우미 ----------------------------------------------------------
    def _send(self, status: HTTPStatus, body: bytes, ctype: str, extra=()) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in extra:
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _text(self, status: HTTPStatus, message: str) -> None:
        self._send(status, message.encode(), "text/plain; charset=utf-8")

    def _reject_upload(self, status: HTTPStatus, message: str) -> None:
        """업로드를 중간에 거절. 남은 본문을 읽지 않으므로 연결을 끊어야
        다음 요청이 엉뚱하게 해석되지 않습니다."""
        self._send(
            status,
            message.encode(),
            "text/plain; charset=utf-8",
            (("Connection", "close"),),
        )
        self.close_connection = True

    # GET ------------------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        route = urllib.parse.unquote(parsed.path)
        query = urllib.parse.parse_qs(parsed.query)

        if not self._authorized(query):
            self._send(
                HTTPStatus.OK,
                render_gate(wrong=bool(query.get("k"))),
                "text/html; charset=utf-8",
            )
            return

        set_cookie = ()
        if CFG.token and query.get("k"):
            cookie = urllib.parse.quote(CFG.token)
            set_cookie = (("Set-Cookie", f"fd={cookie}; Path=/; SameSite=Lax"),)

        if route in ("/", "/index.html"):
            self._send(
                HTTPStatus.OK, render_index(), "text/html; charset=utf-8", set_cookie
            )
        elif route == "/all.zip":
            self._send_zip()
        elif route.startswith("/f/"):
            self._send_file(route[3:])
        elif route == "/favicon.ico":
            self._send(HTTPStatus.NO_CONTENT, b"", "image/x-icon")
        else:
            self._text(HTTPStatus.NOT_FOUND, "없는 주소입니다.")

    do_HEAD = do_GET

    # 파일 하나 내려주기 (이어받기 지원) -----------------------------------
    def _send_file(self, name: str) -> None:
        path = CFG.files.get(name)
        if path is None or not path.is_file():
            self._text(HTTPStatus.NOT_FOUND, "그런 파일이 없습니다.")
            return

        try:
            size = path.stat().st_size
            handle = path.open("rb")
        except OSError as exc:
            self._text(HTTPStatus.INTERNAL_SERVER_ERROR, f"파일을 열 수 없습니다: {exc}")
            return

        start, end = 0, size - 1
        status = HTTPStatus.OK
        rng = self.headers.get("Range", "")
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", rng.strip()) if rng else None
        if match and size:
            first, last = match.group(1), match.group(2)
            if first:
                start = int(first)
                if last:
                    end = min(int(last), size - 1)
            elif last:  # bytes=-500 → 마지막 500 바이트
                start = max(0, size - int(last))
            if start > end or start >= size:
                handle.close()
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            status = HTTPStatus.PARTIAL_CONTENT

        length = end - start + 1
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        base = os.path.basename(name)
        quoted = urllib.parse.quote(base)

        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header(
            "Content-Disposition", f"attachment; filename*=UTF-8''{quoted}"
        )
        if status == HTTPStatus.PARTIAL_CONTENT:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()

        if self.command == "HEAD":
            handle.close()
            return

        try:
            handle.seek(start)
            left = length
            while left > 0:
                block = handle.read(min(CHUNK, left))
                if not block:
                    break
                self.wfile.write(block)
                left -= len(block)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        finally:
            handle.close()

    # 전부 zip 으로 내려주기 (스트리밍) ------------------------------------
    def _send_zip(self) -> None:
        if not CFG.files:
            self._text(HTTPStatus.NOT_FOUND, "공유 중인 파일이 없습니다.")
            return

        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Disposition", "attachment; filename=filedrop.zip")
        self.send_header("Connection", "close")  # 길이를 모르니 EOF 로 끝을 알림
        self.end_headers()
        self.close_connection = True

        if self.command == "HEAD":
            return

        try:
            # 압축하지 않음: 학교 랜에서는 CPU 보다 그냥 흘려보내는 게 빠름
            with zipfile.ZipFile(self.wfile, "w", zipfile.ZIP_STORED) as zf:
                for name, path in CFG.files.items():
                    if path.is_file():
                        zf.write(path, arcname=name)
        except (BrokenPipeError, ConnectionResetError):
            pass

    # POST (업로드) --------------------------------------------------------
    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(parsed.query)

        if not self._authorized(query):
            self._reject_upload(HTTPStatus.FORBIDDEN, "코드가 필요합니다.")
            return
        if urllib.parse.unquote(parsed.path) != "/upload":
            self._reject_upload(HTTPStatus.NOT_FOUND, "없는 주소입니다.")
            return
        if CFG.upload_dir is None:
            self._reject_upload(HTTPStatus.FORBIDDEN, "이 서버는 받기만 합니다 (업로드 꺼짐).")
            return

        ctype = self.headers.get("Content-Type", "")
        match = re.search(r'boundary=(?:"([^"]+)"|([^;]+))', ctype)
        if "multipart/form-data" not in ctype or not match:
            self._reject_upload(HTTPStatus.BAD_REQUEST, "form 형식이 아닙니다.")
            return
        boundary = (match.group(1) or match.group(2)).strip().encode()

        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0:
            self._reject_upload(HTTPStatus.LENGTH_REQUIRED, "Content-Length 가 필요합니다.")
            return

        saved: list[str] = []
        try:
            reader = MultipartReader(self.rfile, boundary, length)
            for headers, body in reader.parts():
                fields = parse_disposition(headers.get("content-disposition", ""))
                filename = fields.get("filename")
                if not filename:
                    for _ in body:  # 파일이 아닌 필드는 버림
                        pass
                    continue
                saved.append(self._store(filename, body))
        except MultipartError as exc:
            self._reject_upload(HTTPStatus.BAD_REQUEST, str(exc))
            return
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
            return

        if not saved:
            self._text(HTTPStatus.BAD_REQUEST, "받은 파일이 없습니다.")
            return

        self._text(HTTPStatus.OK, "받았습니다:\n" + "\n".join(saved))

    def _store(self, raw_name: str, body) -> str:
        assert CFG.upload_dir is not None
        target = unique_path(CFG.upload_dir, safe_filename(raw_name))
        temp = target.with_name(target.name + ".part")
        written = 0
        try:
            with temp.open("wb") as out:
                for block in body:
                    written += len(block)
                    if CFG.max_upload and written > CFG.max_upload:
                        raise MultipartError(
                            f"{target.name} 이(가) 제한({human_size(CFG.max_upload)})보다 큽니다."
                        )
                    out.write(block)
            temp.replace(target)
        except BaseException:
            temp.unlink(missing_ok=True)
            raise

        note = open_on_screen(target) if CFG.auto_open else ""
        stamp = time.strftime("%H:%M:%S")
        print(f"  [{stamp}] ← {target.name} ({human_size(written)}) {note}")
        return f"{target.name} ({human_size(written)})"


# ---------------------------------------------------------------------------
# 실행
# ---------------------------------------------------------------------------


def bind_server(host: str, port: int, auto: bool) -> ThreadingHTTPServer:
    last: OSError | None = None
    for candidate in range(port, port + (20 if auto else 1)):
        try:
            server = ThreadingHTTPServer((host, candidate), Handler)
            server.daemon_threads = True
            return server
        except OSError as exc:
            last = exc
            if candidate == port and not auto:
                break
    raise SystemExit(f"포트 {port} 을(를) 열 수 없습니다: {last}")


def print_student_banner(port: int, code: str) -> None:
    ips = lan_ips()
    print()
    print("=" * 58)
    print("  filedrop - 받는 컴퓨터 (수업 모드)")
    print("-" * 58)
    print(f"  반 코드   : {code or '(없음 - 같은 랜의 누구나 보낼 수 있음)'}")
    print(f"  저장 폴더 : {CFG.upload_dir}")
    print(f"  주소      : {(ips[0] if ips else '?')}:{port}")
    print("  선생님이 파일을 보내면 자동으로 화면에 뜹니다. 이 창은 켜 두세요.")
    print("  (문서·사진·PDF 만 자동으로 열립니다. 실행 파일은 저장만 됩니다.)")
    print("  끝내려면 Ctrl+C")
    print("=" * 58)
    print()


def print_banner(port: int) -> None:
    suffix = f"/?k={CFG.token}" if CFG.token else "/"
    ips = lan_ips()

    print()
    print("=" * 58)
    if CFG.files:
        print(f"  보낼 파일 {len(CFG.files)}개 준비됨")
    if CFG.upload_dir is not None:
        print(f"  받은 파일은 여기에 저장됩니다: {CFG.upload_dir}")
    print("-" * 58)
    print("  다른 컴퓨터의 브라우저에서 아래 주소로 들어가세요:")
    if ips:
        for ip in ips:
            print(f"      http://{ip}:{port}{suffix}")
    else:
        print("      (랜 주소를 찾지 못했습니다. ipconfig 로 IPv4 주소를 확인하세요)")
    if CFG.token:
        print(f"  주소창에 코드만 따로 넣어도 됩니다 →  {CFG.token}")
    print("-" * 58)
    print("  끝내려면 Ctrl+C")
    print("=" * 58)
    print()


MODES = {"send", "recv", "student", "push"}


def run_student(args) -> int:
    CFG.upload_dir = Path(args.dir).expanduser().resolve()
    CFG.max_upload = max(0, args.max_mb) * 1024 * 1024
    CFG.auto_open = not args.no_open
    CFG.token = "" if args.no_code else args.code

    try:
        CFG.upload_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(f"받을 폴더를 만들 수 없습니다: {exc}", file=sys.stderr)
        return 1

    server = bind_server(args.host, args.port, auto=True)
    port = server.server_address[1]
    discovery_responder(port, CFG.token)
    print_student_banner(port, CFG.token)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n종료합니다.")
    finally:
        server.server_close()
    return 0


def run_push(args) -> int:
    files: list[Path] = []
    for raw in args.paths:
        path = Path(raw).expanduser()
        if path.is_dir():
            files.extend(sorted(p for p in path.rglob("*") if p.is_file()))
        elif path.is_file():
            files.append(path)
        else:
            print(f"  ! 없는 경로라 건너뜁니다: {path}", file=sys.stderr)
    if not files:
        print("보낼 파일이 없습니다.", file=sys.stderr)
        return 1

    code = "" if args.no_code else args.code

    targets: list[tuple[str, int, str]] = []
    for spec in args.to or []:
        host, _, port = spec.partition(":")
        targets.append((host, int(port) if port else args.port, host))
    if not targets:
        print(f"학생 컴퓨터를 찾는 중... (반 코드: {code or '전체'})")
        targets = discover(code, wait=args.wait)

    if not targets:
        print(
            "\n찾지 못했습니다. 확인해 보세요:\n"
            "  · 학생 PC 에서 filedrop student 가 켜져 있는지\n"
            "  · 반 코드가 양쪽 다 같은지\n"
            "  · 같은 와이파이/랜에 붙어 있는지 (게스트망 분리 주의)\n"
            "  · 방화벽에서 python 을 '개인 네트워크' 로 허용했는지\n"
            "그래도 안 되면 --to 192.168.0.15 처럼 IP 를 직접 적어 주세요.",
            file=sys.stderr,
        )
        return 1

    total = sum(f.stat().st_size for f in files)
    print(f"\n대상 {len(targets)}대 / 파일 {len(files)}개 ({human_size(total)})\n")

    failures = 0
    for ip, port, name in targets:
        started = time.monotonic()
        result = push_to(ip, port, code, files, timeout=args.timeout)
        elapsed = time.monotonic() - started
        mark = "OK " if result == "보냄" else "!! "
        if result != "보냄":
            failures += 1
        print(f"  {mark}{name} ({ip}) - {result} [{elapsed:.1f}초]")

    print(f"\n완료: 성공 {len(targets) - failures}대, 실패 {failures}대")
    return 1 if failures == len(targets) else 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    # 파일을 .bat 에 끌어놓는 경우처럼 하위 명령 없이 경로만 온 경우
    if argv and argv[0] not in MODES and not argv[0].startswith("-"):
        argv.insert(0, "send")

    parser = argparse.ArgumentParser(
        prog="filedrop",
        description="같은 랜의 다른 컴퓨터로 파일을 보냅니다. "
        "수업 모드(student/push)는 학생 화면에 바로 띄우고, "
        "브라우저 모드(send/recv)는 받는 쪽에 설치가 필요 없습니다.",
    )
    sub = parser.add_subparsers(dest="mode", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--port", type=int, default=8000, help="포트 (기본 8000)")
    common.add_argument(
        "--host", default="0.0.0.0", help="바인딩 주소 (기본 0.0.0.0 = 모든 랜)"
    )
    common.add_argument("--no-code", action="store_true", help="접속 코드를 쓰지 않음")

    p_send = sub.add_parser(
        "send", parents=[common], help="내 파일을 다른 컴퓨터가 받아가게 함"
    )
    p_send.add_argument("paths", nargs="+", help="보낼 파일 또는 폴더")
    p_send.add_argument(
        "--recv",
        nargs="?",
        const="received",
        metavar="폴더",
        help="같은 페이지에서 업로드도 받기 (기본 폴더: received)",
    )

    p_recv = sub.add_parser("recv", parents=[common], help="다른 컴퓨터가 나에게 보내게 함")
    p_recv.add_argument(
        "--dir", default="received", help="받은 파일을 저장할 폴더 (기본 received)"
    )
    p_recv.add_argument(
        "--max-mb", type=int, default=0, help="파일 하나당 최대 크기(MB), 0 = 제한 없음"
    )

    p_student = sub.add_parser(
        "student",
        parents=[common],
        help="[학생 PC] 켜 두면 선생님이 보낸 파일이 자동으로 화면에 뜸",
    )
    p_student.add_argument(
        "--code", default=DEFAULT_CODE, help=f"반 코드 (기본 {DEFAULT_CODE})"
    )
    p_student.add_argument(
        "--dir", default="받은파일", help="받은 파일을 저장할 폴더 (기본 받은파일)"
    )
    p_student.add_argument(
        "--max-mb", type=int, default=0, help="파일 하나당 최대 크기(MB), 0 = 제한 없음"
    )
    p_student.add_argument(
        "--no-open", action="store_true", help="자동으로 열지 않고 저장만 함"
    )

    p_push = sub.add_parser(
        "push", parents=[common], help="[선생님 PC] 학생 PC 들을 찾아 파일을 밀어넣음"
    )
    p_push.add_argument("paths", nargs="+", help="보낼 파일 또는 폴더")
    p_push.add_argument(
        "--code", default=DEFAULT_CODE, help=f"반 코드 (기본 {DEFAULT_CODE})"
    )
    p_push.add_argument(
        "--to",
        action="append",
        metavar="IP[:포트]",
        help="자동 찾기 대신 IP 직접 지정 (여러 번 쓸 수 있음)",
    )
    p_push.add_argument(
        "--wait", type=float, default=1.5, help="학생 PC 를 찾는 시간(초), 기본 1.5"
    )
    p_push.add_argument(
        "--timeout", type=float, default=120.0, help="한 대당 전송 제한 시간(초)"
    )

    args = parser.parse_args(argv)

    if args.mode == "student":
        return run_student(args)
    if args.mode == "push":
        return run_push(args)

    if args.mode == "send":
        CFG.files = collect_files(args.paths)
        if not CFG.files:
            print("보낼 파일이 없습니다.", file=sys.stderr)
            return 1
        if args.recv:
            CFG.upload_dir = Path(args.recv).expanduser().resolve()
    else:
        CFG.upload_dir = Path(args.dir).expanduser().resolve()
        CFG.max_upload = max(0, args.max_mb) * 1024 * 1024

    if CFG.upload_dir is not None:
        try:
            CFG.upload_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            print(f"받을 폴더를 만들 수 없습니다: {exc}", file=sys.stderr)
            return 1

    CFG.token = "" if args.no_code else f"{secrets.randbelow(1000000):06d}"

    server = bind_server(args.host, args.port, auto=True)
    port = server.server_address[1]
    print_banner(port)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n종료합니다.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
