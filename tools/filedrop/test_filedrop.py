"""filedrop 자체 점검.  실행:  python -m unittest discover tools/filedrop"""

import io
import json
import os
import shutil
import tempfile
import time
import unittest
import urllib.parse
import urllib.request
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
import threading
from threading import Thread

import filedrop as fd


def get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.status, dict(resp.headers), resp.read()


class ServerCase(unittest.TestCase):
    """CFG 를 세팅하고 로컬에 서버를 띄우는 공통 준비."""

    def start_server(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), fd.Handler)
        server.daemon_threads = True
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        fd.CFG.files = {}
        fd.CFG.upload_dir = None
        fd.CFG.token = ""
        fd.CFG.max_upload = 0
        fd.CFG.auto_open = False
        fd.CFG.live = None


class TestHelpers(unittest.TestCase):
    def test_safe_filename_blocks_traversal(self):
        self.assertEqual(fd.safe_filename("../../etc/passwd"), "passwd")
        self.assertEqual(fd.safe_filename(r"C:\Users\a\보고서.hwpx"), "보고서.hwpx")
        self.assertEqual(fd.safe_filename(".."), "upload.bin")
        self.assertEqual(fd.safe_filename(""), "upload.bin")
        self.assertNotIn("/", fd.safe_filename("a/b/c.txt"))

    def test_unique_path_does_not_overwrite(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "a.txt").write_text("first")
        self.assertEqual(fd.unique_path(tmp, "a.txt").name, "a (1).txt")

    def test_openable_excludes_executables(self):
        for ext in (".exe", ".bat", ".cmd", ".vbs", ".ps1", ".js", ".scr", ".msi"):
            self.assertNotIn(ext, fd.OPENABLE)
        self.assertIn(".hwpx", fd.OPENABLE)

    def test_parse_disposition_decodes_utf8(self):
        raw = "form-data; name=\"file\"; filename*=UTF-8''%ED%95%99%EC%8A%B5%EC%A7%80.hwpx"
        self.assertEqual(fd.parse_disposition(raw)["filename"], "학습지.hwpx")


class TestAutoOpenSafety(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_executables_are_never_opened(self):
        for name in ("바이러스.exe", "실행.bat", "script.vbs", "무확장자"):
            path = self.tmp / name
            path.write_bytes(b"x")
            self.assertTrue(
                fd.open_on_screen(path).startswith("열지 않음"),
                f"{name} 이(가) 자동 실행 대상으로 잡혔습니다",
            )

    def test_documents_are_attempted(self):
        path = self.tmp / "학습지.hwpx"
        path.write_bytes(b"x")
        # 이 환경에는 뷰어가 없을 수 있으니 '열지 않음' 이 아니기만 확인
        self.assertFalse(fd.open_on_screen(path).startswith("열지 않음"))


class TestDiscovery(unittest.TestCase):
    def test_finds_only_matching_class_code(self):
        fd.discovery_responder(8123, "3학년2반")
        found = fd.discover("3학년2반", wait=2.0)
        if not found:
            self.skipTest("이 환경에서는 UDP 브로드캐스트가 막혀 있습니다")
        self.assertEqual(found[0][1], 8123)
        self.assertEqual(fd.discover("다른반", wait=1.0), [])


class TestMultipart(unittest.TestCase):
    def test_parses_parts_with_binary_and_korean_name(self):
        boundary = b"XbndY"
        payload = b"\x00\x01--Xbnd not the real one\r\n" * 500
        body = (
            b"--XbndY\r\n"
            b'Content-Disposition: form-data; name="note"\r\n\r\n'
            b"hello\r\n"
            b"--XbndY\r\n"
            b"Content-Disposition: form-data; name=\"file\";"
            b" filename*=UTF-8''%EA%B7%B8%EB%A6%BC.png\r\n"
            b"Content-Type: image/png\r\n\r\n" + payload + b"\r\n"
            b"--XbndY--\r\n"
        )
        reader = fd.MultipartReader(io.BytesIO(body), boundary, len(body))
        seen = []
        for headers, chunks in reader.parts():
            fields = fd.parse_disposition(headers.get("content-disposition", ""))
            seen.append((fields.get("filename"), b"".join(chunks)))

        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0], (None, b"hello"))
        self.assertEqual(seen[1][0], "그림.png")
        self.assertEqual(seen[1][1], payload)


class TestDownload(ServerCase):
    def setUp(self):
        super().setUp()
        self.data = bytes(range(256)) * 400  # 102,400 바이트
        big = self.tmp / "자료.bin"
        big.write_bytes(self.data)
        (self.tmp / "메모.txt").write_text("안녕", encoding="utf-8")
        fd.CFG.files = {"자료.bin": big, "메모.txt": self.tmp / "메모.txt"}
        self.base = self.start_server()

    def test_index_lists_files(self):
        status, _, body = get(self.base + "/")
        self.assertEqual(status, 200)
        self.assertIn("자료.bin", body.decode())

    def test_full_download(self):
        url = self.base + "/f/" + urllib.parse.quote("자료.bin")
        status, headers, body = get(url)
        self.assertEqual(status, 200)
        self.assertEqual(body, self.data)
        self.assertIn("UTF-8''", headers["Content-Disposition"])

    def test_range_resume(self):
        url = self.base + "/f/" + urllib.parse.quote("자료.bin")
        status, headers, body = get(url, {"Range": "bytes=100-199"})
        self.assertEqual(status, 206)
        self.assertEqual(body, self.data[100:200])
        self.assertEqual(headers["Content-Range"], f"bytes 100-199/{len(self.data)}")

    def test_zip_of_everything(self):
        _, _, body = get(self.base + "/all.zip")
        with zipfile.ZipFile(io.BytesIO(body)) as zf:
            self.assertEqual(sorted(zf.namelist()), ["메모.txt", "자료.bin"])
            self.assertEqual(zf.read("자료.bin"), self.data)

    def test_missing_file_is_404(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            get(self.base + "/f/" + urllib.parse.quote("없는파일.txt"))
        self.assertEqual(ctx.exception.code, 404)


class TestPushToStudent(ServerCase):
    """선생님 PC -> 학생 PC 로 밀어넣는 전체 경로."""

    def setUp(self):
        super().setUp()
        self.inbox = self.tmp / "받은파일"
        self.inbox.mkdir()
        fd.CFG.upload_dir = self.inbox
        fd.CFG.token = "3학년2반"  # 한글 코드도 되어야 함
        self.base = self.start_server()
        self.port = int(self.base.rsplit(":", 1)[1])

    def _make(self, name, size):
        path = self.tmp / name
        path.write_bytes(os.urandom(size))
        return path

    def test_push_multiple_files(self):
        a = self._make("학습지.hwpx", 300_000)
        b = self._make("사진.png", 1024)
        result = fd.push_to("127.0.0.1", self.port, "3학년2반", [a, b], timeout=20)
        self.assertEqual(result, "보냄")
        self.assertEqual((self.inbox / "학습지.hwpx").read_bytes(), a.read_bytes())
        self.assertEqual((self.inbox / "사진.png").read_bytes(), b.read_bytes())

    def test_wrong_code_is_rejected(self):
        a = self._make("몰래.txt", 10)
        result = fd.push_to("127.0.0.1", self.port, "다른반", [a], timeout=20)
        self.assertTrue(result.startswith("실패"), result)
        self.assertEqual(list(self.inbox.iterdir()), [])

    def test_second_file_does_not_overwrite(self):
        a = self._make("같은이름.txt", 10)
        fd.push_to("127.0.0.1", self.port, "3학년2반", [a], timeout=20)
        fd.push_to("127.0.0.1", self.port, "3학년2반", [a], timeout=20)
        names = sorted(p.name for p in self.inbox.iterdir())
        self.assertEqual(names, ["같은이름 (1).txt", "같은이름.txt"])

    def test_size_limit_rejects_and_cleans_up(self):
        fd.CFG.max_upload = 1000
        big = self._make("큰파일.bin", 50_000)
        result = fd.push_to("127.0.0.1", self.port, "3학년2반", [big], timeout=20)
        self.assertTrue(result.startswith("실패"), result)
        self.assertEqual(list(self.inbox.iterdir()), [])  # .part 조각도 남지 않아야 함


class TestLiveClassroom(ServerCase):
    """선생님이 올리면 학생 탭에 저절로 뜨는 수업 화면."""

    def setUp(self):
        super().setUp()
        fd.CFG.live = fd.LiveBoard()
        fd.CFG.upload_dir = self.tmp / "수업자료"
        fd.CFG.upload_dir.mkdir()
        self.base = self.start_server()
        self.port = int(self.base.rsplit(":", 1)[1])
        self._old_timeout = fd.POLL_TIMEOUT
        fd.POLL_TIMEOUT = 3.0
        self.addCleanup(setattr, fd, "POLL_TIMEOUT", self._old_timeout)

    def test_teacher_upload_reaches_students_instantly(self):
        # 학생 탭이 먼저 기다리고 있는 상태
        answer = {}

        def student():
            _, _, body = get(self.base + "/events?since=0")
            answer.update(json.loads(body))

        waiting = Thread(target=student)
        waiting.start()
        time.sleep(0.3)

        # 선생님이 자료를 올림 (/add)
        path = self.tmp / "학습지.pdf"
        path.write_bytes(b"%PDF-1.4 fake")
        self.assertEqual(
            fd.push_to("127.0.0.1", self.port, "", [path], timeout=20, route="/add"),
            "보냄",
        )

        waiting.join(timeout=5)
        self.assertFalse(waiting.is_alive(), "학생 탭이 자료를 못 받았습니다")
        self.assertEqual(answer["version"], 1)
        self.assertEqual(answer["items"][0]["name"], "학습지.pdf")
        self.assertEqual(answer["items"][0]["kind"], "pdf")

    def test_events_returns_at_once_when_already_changed(self):
        fd.CFG.live.add("사진.png", self._file("사진.png"))
        started = time.monotonic()
        _, _, body = get(self.base + "/events?since=0")
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertEqual(json.loads(body)["version"], 1)

    def test_events_times_out_without_hanging_forever(self):
        started = time.monotonic()
        _, _, body = get(self.base + "/events?since=0")
        self.assertGreaterEqual(time.monotonic() - started, 2.5)
        self.assertEqual(json.loads(body), {"version": 0, "items": []})

    def test_clear_bumps_version(self):
        fd.CFG.live.add("사진.png", self._file("사진.png"))
        fd.CFG.live.clear()
        version, items = fd.CFG.live.snapshot()
        self.assertEqual((version, items), (2, []))

    def test_viewable_files_are_shown_inline(self):
        fd.CFG.live.add("사진.png", self._file("사진.png"))
        _, headers, _ = get(
            self.base + "/f/" + urllib.parse.quote("사진.png") + "?view=1"
        )
        self.assertTrue(headers["Content-Disposition"].startswith("inline"))

    def test_hwp_is_never_shown_inline(self):
        fd.CFG.live.add("학습지.hwpx", self._file("학습지.hwpx"))
        _, headers, _ = get(
            self.base + "/f/" + urllib.parse.quote("학습지.hwpx") + "?view=1"
        )
        self.assertTrue(headers["Content-Disposition"].startswith("attachment"))
        self.assertEqual(fd.view_kind("학습지.hwpx"), "file")

    def test_html_and_svg_are_never_shown_inline(self):
        for name in ("나쁜.html", "나쁜.svg"):
            self.assertEqual(fd.view_kind(name), "file")

    def test_student_page_is_served_at_root(self):
        _, _, body = get(self.base + "/")
        self.assertIn("수업 자료를 기다리는 중", body.decode())

    def test_teacher_page_lists_materials(self):
        fd.CFG.live.add("학습지.pdf", self._file("학습지.pdf"))
        _, _, body = get(self.base + "/teacher")
        self.assertIn("학습지.pdf", body.decode())

    def test_cp949_text_is_labelled_correctly(self):
        path = self.tmp / "메모.txt"
        path.write_bytes("한글 메모".encode("euc-kr"))
        fd.CFG.live.add("메모.txt", path)
        _, headers, _ = get(
            self.base + "/f/" + urllib.parse.quote("메모.txt") + "?view=1"
        )
        self.assertIn("euc-kr", headers["Content-Type"])

    def _file(self, name):
        path = self.tmp / name
        path.write_bytes(b"data")
        return path


class TestClassCode(unittest.TestCase):
    def test_default_is_open_no_code(self):
        self.assertEqual(fd.class_code(""), "")

    def test_bare_flag_generates_six_digits(self):
        code = fd.class_code(fd.AUTO_CODE)
        self.assertRegex(code, r"^\d{6}$")

    def test_explicit_code_is_kept(self):
        self.assertEqual(fd.class_code("3학년2반"), "3학년2반")


class TestOpenClassroom(ServerCase):
    """코드 없이 열어 둔 수업 화면 (기본값)."""

    def setUp(self):
        super().setUp()
        fd.CFG.live = fd.LiveBoard()
        fd.CFG.upload_dir = self.tmp / "수업자료"
        fd.CFG.upload_dir.mkdir()
        fd.CFG.token = ""
        self.base = self.start_server()

    def test_student_gets_the_board_without_typing_a_code(self):
        _, _, body = get(self.base + "/")
        page = body.decode()
        self.assertIn("수업 자료를 기다리는 중", page)
        self.assertNotIn("코드를 입력하세요", page)

    def test_teacher_page_is_reachable_too(self):
        _, _, body = get(self.base + "/teacher")
        self.assertIn("자료 올리기", body.decode())


class TestManyStudentsAtOnce(ServerCase):
    """한 반이 동시에 붙어 있을 때. 자세한 부하 시험은 load_test.py 참고."""

    STUDENTS = 30

    def setUp(self):
        super().setUp()
        fd.CFG.live = fd.LiveBoard()
        self.material = self.tmp / "학습지.pdf"
        self.material.write_bytes(os.urandom(256 * 1024))
        server = fd.FiledropServer(("127.0.0.1", 0), fd.Handler)
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_address[1]}"

    def test_every_student_is_notified_and_gets_the_file(self):
        seen = []
        downloaded = []
        lock = threading.Lock()
        start = threading.Barrier(self.STUDENTS + 1, timeout=30)

        def student():
            start.wait()
            _, _, body = get(self.base + "/events?since=0")
            item = json.loads(body)["items"][-1]
            _, _, blob = get(
                self.base + "/f/" + urllib.parse.quote(item["name"])
            )
            with lock:
                seen.append(item["name"])
                downloaded.append(blob)

        threads = [Thread(target=student, daemon=True) for _ in range(self.STUDENTS)]
        for t in threads:
            t.start()
        start.wait(timeout=30)
        time.sleep(0.3)  # 모두 대기 상태로 들어갈 시간
        fd.CFG.live.add("학습지.pdf", self.material)

        for t in threads:
            t.join(timeout=30)
            self.assertFalse(t.is_alive(), "알림을 못 받은 학생이 있습니다")

        want = self.material.read_bytes()
        self.assertEqual(len(seen), self.STUDENTS)
        self.assertTrue(all(name == "학습지.pdf" for name in seen))
        self.assertEqual(len(downloaded), self.STUDENTS)
        self.assertTrue(all(blob == want for blob in downloaded))

    def test_backlog_is_large_enough_for_a_whole_class(self):
        self.assertGreaterEqual(fd.FiledropServer.request_queue_size, 64)


class TestLinkExtraction(unittest.TestCase):
    """문서 안에 걸린 링크를 뽑아내는 부분."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_hwpx_hyperlink(self):
        path = self.tmp / "학습지.hwpx"
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("mimetype", "application/hwp+zip")
            zf.writestr(
                "Contents/section0.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<hs:sec xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph">'
                '<hp:ctrl><hp:fieldBegin type="HYPERLINK">'
                "<hp:parameters><hp:stringParam name=\"Command\">"
                "https://forms.gle/abc123;1;0;0</hp:stringParam>"
                "</hp:parameters></hp:fieldBegin></hp:ctrl>"
                "<hp:t>여기를 누르세요</hp:t></hs:sec>",
            )
        self.assertEqual(fd.extract_links(path), ["https://forms.gle/abc123"])

    def test_docx_hyperlink(self):
        path = self.tmp / "안내문.docx"
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr(
                "word/_rels/document.xml.rels",
                '<?xml version="1.0"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/'
                'package/2006/relationships">'
                '<Relationship Id="rId4" Type="http://schemas.openxmlformats.org/'
                'officeDocument/2006/relationships/hyperlink"'
                ' Target="https://school.example.kr/notice?id=7"'
                ' TargetMode="External"/></Relationships>',
            )
            zf.writestr("word/document.xml", "<w:document/>")
        self.assertEqual(
            fd.extract_links(path), ["https://school.example.kr/notice?id=7"]
        )

    def test_schema_urls_are_not_treated_as_links(self):
        path = self.tmp / "빈문서.docx"
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr(
                "word/document.xml",
                '<w:document xmlns:w="http://schemas.openxmlformats.org/'
                'wordprocessingml/2006/main" xmlns:r="http://www.w3.org/1999/xlink"/>',
            )
        self.assertEqual(fd.extract_links(path), [])

    def test_plain_text_links(self):
        path = self.tmp / "메모.txt"
        path.write_text(
            "과제 제출은 https://forms.gle/xyz 에서.\n"
            "참고: http://example.kr/자료 (꼭 보세요)",
            encoding="utf-8",
        )
        self.assertEqual(
            fd.extract_links(path),
            ["https://forms.gle/xyz", "http://example.kr/자료"],
        )

    def test_utf16_document_is_scanned_too(self):
        path = self.tmp / "옛날문서.hwp"
        path.write_bytes(
            b"\xd0\xcf\x11\xe0" + "링크: https://example.kr/공지".encode("utf-16-le")
        )
        self.assertIn("https://example.kr/", " ".join(fd.extract_links(path)))

    def test_duplicates_collapse_and_limit_applies(self):
        path = self.tmp / "많은링크.txt"
        path.write_text(
            " ".join(f"https://example.kr/{i}" for i in range(40))
            + " https://example.kr/1",
            encoding="utf-8",
        )
        links = fd.extract_links(path)
        self.assertEqual(len(links), 20)
        self.assertEqual(len(set(links)), 20)

    def test_media_files_are_not_scanned(self):
        path = self.tmp / "영상.mp4"
        path.write_bytes(b"binary https://example.kr/hidden")
        self.assertEqual(fd.extract_links(path), [])


class TestLinkDelivery(ServerCase):
    """링크가 학생 화면까지 실제로 전달되는지."""

    def setUp(self):
        super().setUp()
        fd.CFG.live = fd.LiveBoard()
        fd.CFG.upload_dir = self.tmp / "수업자료"
        fd.CFG.upload_dir.mkdir()
        self.base = self.start_server()
        self.port = int(self.base.rsplit(":", 1)[1])

    def test_uploaded_document_carries_its_links_to_students(self):
        path = self.tmp / "학습지.hwpx"
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr(
                "Contents/section0.xml",
                "<hp:t>https://forms.gle/quiz7 에 답을 적으세요</hp:t>",
            )
        fd.push_to("127.0.0.1", self.port, "", [path], timeout=20, route="/add")

        _, _, body = get(self.base + "/events?since=0")
        item = json.loads(body)["items"][0]
        self.assertEqual(item["name"], "학습지.hwpx")
        self.assertEqual(item["kind"], "file")  # 브라우저는 hwpx 를 못 그림
        self.assertEqual(item["links"], ["https://forms.gle/quiz7"])

    def test_teacher_can_send_a_bare_link(self):
        body = urllib.parse.urlencode(
            {"url": "forms.gle/직접보낸링크", "label": "설문 조사"}
        ).encode()
        req = urllib.request.Request(self.base + "/link", data=body)
        with urllib.request.urlopen(req, timeout=10) as resp:
            self.assertIn(resp.status, (200, 303))

        _, items = fd.CFG.live.snapshot()
        self.assertEqual(items[0]["kind"], "link")
        self.assertEqual(items[0]["name"], "설문 조사")
        self.assertTrue(items[0]["url"].startswith("https://forms.gle/"))

    def test_non_http_link_is_refused(self):
        body = urllib.parse.urlencode({"url": "javascript:alert(1)"}).encode()
        req = urllib.request.Request(self.base + "/link", data=body)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(ctx.exception.code, 400)
        self.assertEqual(fd.CFG.live.snapshot()[1], [])

    def test_teacher_page_shows_link_count(self):
        path = self.tmp / "안내.txt"
        path.write_text("https://example.kr/a 와 https://example.kr/b", "utf-8")
        fd.CFG.live.add("안내.txt", path)
        _, _, page = get(self.base + "/teacher")
        self.assertIn("링크 2개", page.decode())


class TestUploadDisabled(ServerCase):
    def test_send_mode_refuses_uploads(self):
        (self.tmp / "x.txt").write_text("x")
        fd.CFG.files = {"x.txt": self.tmp / "x.txt"}
        base = self.start_server()
        port = int(base.rsplit(":", 1)[1])
        result = fd.push_to("127.0.0.1", port, "", [self.tmp / "x.txt"], timeout=10)
        self.assertTrue(result.startswith("실패"), result)


if __name__ == "__main__":
    unittest.main()
