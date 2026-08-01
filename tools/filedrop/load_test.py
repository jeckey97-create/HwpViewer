#!/usr/bin/env python3
"""filedrop 부하 시험 - 학생 여러 명이 동시에 붙어도 견디는지 확인합니다.

    python load_test.py                 # 학생 30명으로 시험
    python load_test.py --students 40   # 40명으로
    python load_test.py --url http://10.1.3.7:8000   # 이미 켜 둔 서버에 대고

세 가지를 잽니다.
  1) 붙기      : 학생 30명이 동시에 접속해서 대기 상태로 들어가는가
  2) 알림      : 선생님이 자료를 올린 뒤 몇 초 만에 30명 화면이 바뀌는가
  3) 내려받기  : 30명이 동시에 같은 파일을 받을 때 다 받아지는가 (해시까지 확인)

같은 컴퓨터 안에서 재는 값이라 '전송 속도'는 교실 실제 속도가 아닙니다.
이 시험이 보는 것은 서버가 30명을 동시에 감당하는지, 빠뜨리는 사람이
없는지입니다.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import statistics
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import filedrop as fd  # noqa: E402


class Result:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.notify_latency: list[float] = []
        self.download_time: list[float] = []
        self.bytes_read = 0
        self.errors: list[str] = []
        self.wrong_content = 0

    def fail(self, who: int, message: str) -> None:
        with self.lock:
            self.errors.append(f"학생{who:02d}: {message}")


def student(
    who: int,
    host: str,
    port: int,
    code: str,
    ready: threading.Barrier,
    fired: threading.Event,
    result: Result,
    rounds: int,
    want_sha: str,
    want_size: int,
) -> None:
    """학생 한 명이 하는 일: 대기 -> 자료 알림 받기 -> 내려받기."""
    query = f"?k={urllib.parse.quote(code)}" if code else ""
    version = 0
    try:
        conn = http.client.HTTPConnection(host, port, timeout=60)
        conn.request("GET", f"/{query}")  # 학생 화면 열기
        conn.getresponse().read()
    except OSError as exc:
        result.fail(who, f"접속 실패 ({exc})")
        try:
            ready.wait(timeout=30)
        except threading.BrokenBarrierError:
            pass
        return

    try:
        ready.wait(timeout=30)  # 30명이 다 붙을 때까지 맞춰서 출발
    except threading.BrokenBarrierError:
        result.fail(who, "다른 학생이 못 붙어서 중단")
        return

    for _ in range(rounds):
        # ① 새 자료를 기다린다 (브라우저의 long polling 과 같은 동작)
        try:
            sep = "&" if query else "?"
            conn.request("GET", f"/events{query}{sep}since={version}")
            resp = conn.getresponse()
            body = resp.read()
        except (OSError, http.client.HTTPException) as exc:
            result.fail(who, f"대기 중 끊김 ({exc})")
            return

        fired.wait(timeout=60)
        arrived = time.monotonic()
        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            result.fail(who, "이상한 응답을 받음")
            return

        version = data["version"]
        if not data["items"]:
            result.fail(who, "자료가 비어 있음")
            return

        with result.lock:
            result.notify_latency.append(arrived - FIRED_AT[0])

        # ② 방금 뜬 자료를 내려받는다
        name = data["items"][-1]["name"]
        started = time.monotonic()
        digest = hashlib.sha256()
        size = 0
        try:
            dl = http.client.HTTPConnection(host, port, timeout=120)
            dl.request("GET", f"/f/{urllib.parse.quote(name)}{query}")
            resp = dl.getresponse()
            while True:
                block = resp.read(64 * 1024)
                if not block:
                    break
                digest.update(block)
                size += len(block)
            dl.close()
        except (OSError, http.client.HTTPException) as exc:
            result.fail(who, f"내려받기 실패 ({exc})")
            return

        with result.lock:
            result.download_time.append(time.monotonic() - started)
            result.bytes_read += size
            if size != want_size or digest.hexdigest() != want_sha:
                result.wrong_content += 1

    conn.close()


FIRED_AT = [0.0]  # 선생님이 자료를 올린 시각


def summarise(label: str, values: list[float]) -> str:
    if not values:
        return f"  {label}: (없음)"
    return (
        f"  {label}: 가장 빠름 {min(values):.3f}초 / 중간값 "
        f"{statistics.median(values):.3f}초 / 가장 느림 {max(values):.3f}초"
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="filedrop 동시 접속 시험")
    ap.add_argument("--students", type=int, default=30, help="학생 수 (기본 30)")
    ap.add_argument("--rounds", type=int, default=2, help="자료를 몇 번 올릴지")
    ap.add_argument("--mb", type=int, default=5, help="자료 한 개 크기(MB)")
    ap.add_argument("--url", default="", help="이미 켜 둔 서버 주소 (없으면 직접 띄움)")
    ap.add_argument("--code", default="", help="접속 코드 (있을 때만)")
    args = ap.parse_args()

    fd.Handler.log_message = lambda *a, **k: None  # 시험 결과만 보이게

    tmp = Path(tempfile.mkdtemp())
    material = tmp / "학습지.pdf"
    material.write_bytes(os.urandom(args.mb * 1024 * 1024))
    want_sha = hashlib.sha256(material.read_bytes()).hexdigest()
    want_size = material.stat().st_size

    server = None
    if args.url:
        parts = urllib.parse.urlsplit(args.url)
        host, port = parts.hostname or "127.0.0.1", parts.port or 80
        code = args.code
        board = None
    else:
        fd.CFG.live = fd.LiveBoard()
        fd.CFG.upload_dir = tmp / "수업자료"
        fd.CFG.upload_dir.mkdir()
        fd.CFG.token = args.code
        code = args.code
        server = fd.FiledropServer(("127.0.0.1", 0), fd.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        host, port = "127.0.0.1", server.server_address[1]
        board = fd.CFG.live

    print()
    print("=" * 62)
    print(f"  filedrop 동시 접속 시험 - 학생 {args.students}명")
    print(f"  대상 : http://{host}:{port}")
    print(f"  자료 : {args.mb} MB 짜리를 {args.rounds}번 올림")
    print("=" * 62)

    result = Result()
    ready = threading.Barrier(args.students + 1, timeout=60)
    fired = threading.Event()

    threads = [
        threading.Thread(
            target=student,
            args=(i, host, port, code, ready, fired, result, args.rounds,
                  want_sha, want_size),
            daemon=True,
        )
        for i in range(args.students)
    ]
    connect_started = time.monotonic()
    for t in threads:
        t.start()

    try:
        ready.wait(timeout=60)
    except threading.BrokenBarrierError:
        print("\n  !! 학생들이 다 붙지 못했습니다.")
        for line in result.errors[:10]:
            print("     " + line)
        return 1
    connect_took = time.monotonic() - connect_started
    print(f"\n  ① 붙기: {args.students}명 접속 완료 ({connect_took:.2f}초)")

    for r in range(args.rounds):
        time.sleep(1.0)  # 모두 대기 상태로 들어갈 시간
        fired.clear()
        name = f"학습지{r + 1}.pdf"
        FIRED_AT[0] = time.monotonic()
        if board is not None:
            board.add(name, material)
        else:
            fd.push_to(host, port, code, [material], timeout=60, route="/add")
        fired.set()
        time.sleep(2.0 + args.mb * 0.4)  # 받아갈 시간

    for t in threads:
        t.join(timeout=60)

    print(summarise("② 알림 (올린 순간부터 학생 화면이 바뀌기까지)",
                    result.notify_latency))
    print(summarise(f"③ 내려받기 (한 명이 {args.mb}MB 받는 데 걸린 시간)",
                    result.download_time))

    expected = args.students * args.rounds
    ok = len(result.download_time) - result.wrong_content
    total_mb = result.bytes_read / 1024 / 1024
    print()
    print(f"  받은 사람: {len(result.download_time)}/{expected} 회")
    print(f"  내용 일치: {ok}/{expected} 회 (해시 확인)")
    print(f"  전체 전송: {total_mb:.0f} MB")
    if result.errors:
        print(f"  오류 {len(result.errors)}건:")
        for line in result.errors[:10]:
            print("     " + line)
    print()

    good = (
        not result.errors
        and result.wrong_content == 0
        and len(result.download_time) == expected
    )
    print("  결과: " + ("이상 없음" if good else "문제 있음"))
    print()

    if server is not None:
        server.shutdown()
        server.server_close()
    return 0 if good else 1


if __name__ == "__main__":
    raise SystemExit(main())
