"""PDF and DOCX files as Context items: their text is read when indexed, within limits, alone or in a folder."""
import base64
import io
import threading
import unittest
import zipfile

from cloud_agent import context as context_module
from cloud_agent.context import Context
from cloud_agent.fakes import HashEmbedder, LocalSandbox, MemoryIndex
from cloud_agent.service import TaskService
from cloud_agent.web import make_server

from . import test_task_service as base
from . import test_web
from .test_context_items import Seeing

ALICE, BOSS = "alice@example.test", "boss@example.test"
REPO = "me/app"
SENTENCE = "The quarterly release is signed off by the platform team on Thursday"


def make_pdf(text):
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
               b"/Resources << /Font << /F1 5 0 R >> >> >>",
               b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, start)


def make_docx(*paragraphs):
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    xml = ('<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
           f"<w:body>{body}</w:body></w:document>")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(zipfile.ZipInfo("word/document.xml", (2020, 1, 1, 0, 0, 0)), xml,
                   compress_type=zipfile.ZIP_DEFLATED)  # same bytes every time
    return out.getvalue()


class DocumentTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp

    def start(self):
        self.index = MemoryIndex()
        self.context = Context(self.tmp / "events.db", HashEmbedder(), self.index, owner=BOSS)

    def add(self, name, data, **more):
        item = self.context.add(REPO, "", None, ALICE, name=name, data=data, **more)
        self.context.wait()
        return item

    def row(self, item):
        return next(i for i in self.context.items(REPO) if i["id"] == item)

    def test_a_docx_is_searchable_and_readable_and_the_original_is_kept(self):
        self.start()
        item = self.add("release.docx", make_docx(SENTENCE, "A second paragraph about rollbacks."))
        self.assertEqual((self.row(item)["state"], self.row(item)["title"]), ("ready", "release.docx"))
        self.assertIn("platform team", self.context.search("who signs off the release", [REPO], 3)[0]["text"])
        self.assertEqual(self.context.read(item, [REPO])[1], f"{SENTENCE}\nA second paragraph about rollbacks.")
        self.assertEqual(sorted(p.suffix for p in (self.context.files / str(item)).iterdir()), [".docx", ".txt"])

    def test_a_pdf_is_searchable_and_readable(self):
        self.start()
        item = self.add("release.pdf", make_pdf(SENTENCE))
        self.assertEqual(self.row(item)["state"], "ready")
        self.assertIn("platform team", self.context.search("who signs off the release", [REPO], 3)[0]["text"])
        self.assertIn(SENTENCE, self.context.read(item, [REPO])[1])

    def test_a_file_without_text_or_not_of_its_kind_fails_or_is_refused_with_a_reason(self):
        self.start()
        blank = self.row(self.add("scan.pdf", make_pdf("")))
        self.assertEqual(blank["state"], "failed")
        self.assertIn("no text could be read", blank["reason"])
        for name, data, message in (("fake.pdf", b"just text", "not a PDF"), ("fake.docx", b"%PDF-1.4", "not a DOCX"),
                                    ("a.pdf", "x", "could not be read as a file")):
            with self.assertRaisesRegex(ValueError, message):
                self.context.add(REPO, "", None, ALICE, name=name, data=data)
        broken = self.row(self.add("bad.docx", b"PK\x03\x04 not really a zip"))
        self.assertEqual(broken["state"], "failed")
        self.assertIn("could not be read as DOCX", broken["reason"])
        notword = io.BytesIO()
        with zipfile.ZipFile(notword, "w") as z:
            z.writestr("other.txt", "x")
        self.assertIn("not a Word document", self.row(self.add("zip.docx", notword.getvalue()))["reason"])

    def test_a_document_that_takes_too_long_or_holds_too_much_text_fails(self):
        self.start()
        context_module.EXTRACT_SECONDS = 0.001  # no process starts that fast
        self.addCleanup(setattr, context_module, "EXTRACT_SECONDS", 60)
        self.assertIn("took more than", self.row(self.add("slow.docx", make_docx("x")))["reason"])
        context_module.EXTRACT_SECONDS = 60
        self.context.set_caps({"file_bytes": 10_000}, BOSS)
        big = make_docx("a" * 200_000)  # a few hundred bytes zipped
        self.assertLess(len(big), 10_000)
        self.assertIn("more text than a file may", self.row(self.add("big.docx", big))["reason"])

    def test_a_replacement_that_cannot_be_read_keeps_the_old_version_in_use(self):
        self.start()
        item = self.add("release.docx", make_docx(SENTENCE))
        self.context.replace(item, "", None, ALICE, name="release.docx", data=b"PK\x03\x04 broken")
        self.context.wait()
        self.assertEqual(self.row(item)["state"], "ready")
        self.assertIn("earlier version is still used", self.row(item)["reason"])
        self.assertIn(SENTENCE, self.context.read(item, [REPO])[1])
        self.assertEqual(len(list((self.context.files / str(item)).glob("*.docx"))), 1)

    def test_documents_inside_a_folder_are_read_too(self):
        self.start()
        b64 = lambda data: base64.b64encode(data).decode()
        done = self.context.add_folder(REPO, "specs", [
            {"path": "notes.md", "text": "Plain notes about the build."},
            {"path": "plan/release.docx", "data": b64(make_docx(SENTENCE))},
            {"path": "plan/release.pdf", "data": b64(make_pdf(SENTENCE))},
            {"path": "plan/bad.pdf", "data": "!!not base64!!"}], ALICE)
        self.context.wait()
        self.assertEqual((done["added"], done["skipped"]), (3, [("plan/bad.pdf", "could not be read as a file")]))
        self.assertEqual({i["state"] for i in self.context.items(REPO)}, {"ready"})
        self.assertEqual(sum("platform team" in p["text"] for p in self.context.search("signs off release", [REPO], 5)), 2)
        again = self.context.add_folder(REPO, "specs", [
            {"path": "plan/release.docx", "data": b64(make_docx(SENTENCE))}], ALICE)
        self.assertEqual((again["unchanged"], again["removed"]), (1, 2))

    def test_a_task_can_be_given_a_document_with_the_request(self):
        self.start()
        provider = Seeing([base.NO_TESTS, base.say("done")])
        service = TaskService(self.tmp / "events.db", provider, LocalSandbox, self.github, context=self.context)
        task_id = service.submit(str(self.repo), "Who signs off the release?", creator=ALICE,
                                 items=[{"name": "release.docx", "data": make_docx(SENTENCE)}])
        [event] = [e for e in service.events(task_id) if e["type"] == "context"]
        self.assertIn("platform team", event["passages"][0]["text"])


class DocumentWebTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    ask = test_web.WebTest.ask

    def test_documents_are_sent_as_base64(self):
        store = Context(self.tmp / "events.db", HashEmbedder(), MemoryIndex())
        service = TaskService(self.tmp / "events.db", Seeing([]), LocalSandbox, self.github, context=store)
        self.server = make_server(service, "127.0.0.1", 0, repo_ok=lambda repo, person=None: repo == REPO)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        data = base64.b64encode(make_docx(SENTENCE)).decode()
        status, items, _ = self.ask("POST", "/api/context", {"repo": REPO, "name": "release.docx", "data": data}, ALICE)
        self.assertEqual((status, items[0]["title"]), (201, "release.docx"))
        store.wait()
        self.assertEqual(self.ask("POST", "/api/context", {"repo": REPO, "name": "a.docx", "data": "!!"}, ALICE)[0], 400)
        self.assertEqual(self.ask("POST", "/api/context", {"repo": REPO, "name": "a.pdf", "data": data}, ALICE)[0], 400)
        self.assertEqual(self.ask("POST", f"/api/context/{items[0]['id']}/replace",
                                  {"name": "release.docx", "data": data}, ALICE)[0], 200)
        usage = self.ask("GET", f"/api/context/usage?repo={REPO}", user=ALICE)[1]
        self.assertEqual(usage["rules"]["binary"], [".docx", ".pdf"])


if __name__ == "__main__":
    unittest.main()
