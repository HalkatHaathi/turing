"""Reads the text of a PDF or DOCX. Run as its own process by context.py, with a time limit: both kinds of file can
expand enormously, and a damaged one can hang a parser. Prints the text; on a problem prints the reason to stderr
and exits with 1. Uses nothing but the standard library and pypdf, so that it runs isolated (`python -I`)."""
import sys
import zipfile
import xml.etree.ElementTree as ET

MAX_CHARS = 20_000_000  # what comes out; context.py cuts it to a file's cap
MAX_PAGES = 2_000
MAX_XML = 100_000_000  # bytes of document.xml once unzipped
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def pdf(path):
    from pypdf import PdfReader
    reader = PdfReader(path)
    if reader.is_encrypted and not reader.decrypt(""):
        raise ValueError("the PDF is password protected")
    if len(reader.pages) > MAX_PAGES:
        raise ValueError(f"the PDF has {len(reader.pages)} pages; at most {MAX_PAGES} are read")
    out, size = [], 0
    for page in reader.pages:
        out.append(page.extract_text() or "")
        size += len(out[-1])
        if size > MAX_CHARS:
            raise ValueError("the PDF holds more text than can be read")
    return "\n\n".join(out)


def docx(path):
    with zipfile.ZipFile(path) as z:
        try:
            info = z.getinfo("word/document.xml")
        except KeyError:
            raise ValueError("this is not a Word document") from None
        if info.file_size > MAX_XML:
            raise ValueError("the document expands to more than can be read")
        lines, line, size = [], [], 0
        with z.open(info) as xml:
            for _, element in ET.iterparse(xml):
                if element.tag == W + "t":
                    line.append(element.text or "")
                elif element.tag == W + "tab":
                    line.append("\t")
                elif element.tag in (W + "br", W + "cr"):
                    line.append("\n")
                elif element.tag == W + "p":
                    lines.append("".join(line))
                    size += len(lines[-1])
                    line = []
                    if size > MAX_CHARS:
                        raise ValueError("the document holds more text than can be read")
                element.clear()
    return "\n".join(lines)


if __name__ == "__main__":
    try:
        text = {"pdf": pdf, "docx": docx}[sys.argv[1]](sys.argv[2])
        if not text.strip():
            raise ValueError("no text could be read from it (a scan or pictures only?)")
        sys.stdout.buffer.write(text.encode("utf-8", "replace"))
    except Exception as error:  # any parser failure is a reason, not a crash
        reason = str(error) if isinstance(error, ValueError) else f"could not be read as {sys.argv[1].upper()} ({type(error).__name__})"
        sys.stderr.write(reason[:300])
        sys.exit(1)
