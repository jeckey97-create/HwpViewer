"""filedrop 자체 점검.  실행:  python -m unittest discover tools/filedrop"""

import io
import os
import shutil
import tempfile
import unittest
import urllib.parse
import urllib.request
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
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
