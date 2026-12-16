"""Read bounded local documents and export new artifacts without launching Office."""

import asyncio
from io import BytesIO
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Lock

from .catalog import office_path
from .local_data import csv_rows, csv_text
from .workspace import PAGE, archive, reject, segment

_PDF_LOCK = Lock()  # PDFium does not allow concurrent calls, even on separate documents.


def workbook(tool, args, files):
    from openpyxl import Workbook, load_workbook
    from openpyxl.utils import range_boundaries

    if tool == "excel.write-range":
        book = Workbook()
        sheet = book.active
        sheet.title = args["sheet"]
        for row in csv_rows(args["csv"]):
            sheet.append(row)
            for cell in sheet[sheet.max_row]:
                cell.data_type = "s"  # Imported CSV is literal, including formula-like text.
    else:
        data = files.read(args["path"], {".xlsx"})
        archive(data)
        book = load_workbook(BytesIO(data), keep_links=False)
    try:
        if tool == "excel.list-sheets":
            return {"sheets": book.sheetnames}
        if tool == "excel.add-sheet":
            if args["sheet"].casefold() in {name.casefold() for name in book.sheetnames}:
                reject("SHEET_ALREADY_EXISTS")
            book.create_sheet(args["sheet"])
        if tool == "excel.read-range":
            left, top, right, bottom = range_boundaries(args["range"])
            if not (1 <= left <= right <= 16384 and 1 <= top <= bottom <= 1048576
                    and (right - left + 1) * (bottom - top + 1) <= 4096):
                reject("CELL_RANGE_INVALID")
            rows = book[args["sheet"]].iter_rows(min_col=left, min_row=top, max_col=right, max_row=bottom, values_only=True)
            return {"csv": csv_text(rows)}
        if tool == "excel.find":
            sheet = book[args["sheet"]]
            if sheet.max_row * sheet.max_column > 100000:
                reject("CELL_RANGE_INVALID")
            cells = [c.coordinate for row in sheet for c in row if c.value is not None and args["query"] in str(c.value)]
            return {"cells": cells[:PAGE], "truncated": len(cells) > PAGE}
        stream = BytesIO()
        book.save(stream)
        check = load_workbook(BytesIO(stream.getvalue()), read_only=True)
        try:
            if args["sheet"] not in check.sheetnames:
                reject("SHEET_WRITE_FAILED")
        finally:
            check.close()
        return files.publish(args["destination"], stream.getvalue(), {".xlsx"})
    finally:
        book.close()


def document(tool, args, files):
    from docx import Document

    if tool == "word.write":
        doc = Document()
    else:
        data = files.read(args["path"], {".docx"})
        archive(data)
        doc = Document(BytesIO(data))
    if tool == "word.read":
        return segment("\n".join(p.text for p in doc.paragraphs), args["offset"])
    if tool == "word.tables":
        rows = doc.tables[args["index"]].rows
        return {"csv": csv_text([cell.text for cell in row.cells] for row in rows)}
    for line in args["text"].split("\n"):
        doc.add_paragraph(line)
    stream = BytesIO()
    doc.save(stream)
    if [p.text for p in Document(BytesIO(stream.getvalue())).paragraphs] != [p.text for p in doc.paragraphs]:
        reject("DOCUMENT_WRITE_FAILED")
    return files.publish(args["destination"], stream.getvalue(), {".docx"})


def _page_text(doc, index):
    page = doc[index]
    try:
        text = page.get_textpage()
        try:
            return text.get_text_bounded()
        finally:
            text.close()
    finally:
        page.close()


def pdf(tool, args, files):
    import pypdfium2 as pdfium

    data = files.read(args["path"], {".pdf"})
    with _PDF_LOCK, pdfium.PdfDocument(data) as doc:
        if tool == "pdf.info":
            width, height = doc.get_page_size(0)
            return {"pages": len(doc), "width_pt": width, "height_pt": height}
        if tool == "pdf.find":
            pages = [i + 1 for i in range(min(len(doc), PAGE)) if args["query"] in _page_text(doc, i)]
            return {"pages": pages, "truncated": len(doc) > PAGE}
        if tool == "pdf.extract-pages":
            start, end = args["first"], args["last"]
            if not 1 <= start <= end <= len(doc) or end - start >= PAGE:
                reject("PAGE_RANGE_INVALID")
            stream = BytesIO()
            with pdfium.PdfDocument.new() as output:
                output.import_pages(doc, list(range(start - 1, end)))
                output.save(stream)
            return files.publish(args["destination"], stream.getvalue(), {".pdf"})
        index = args["page"] - 1
        if index >= len(doc):
            reject("PAGE_RANGE_INVALID")
        if tool == "pdf.read":
            return segment(_page_text(doc, index), args["offset"])
        width, height = doc.get_page_size(index)
        check_size(width * 2, height * 2)
        image = doc[index].render(scale=2).to_pil()
        return png(files, args, image)


def check_size(width, height):
    if not (0 < width <= 8192 and 0 < height <= 8192 and width * height <= 12000000):
        reject("IMAGE_SIZE_INVALID")


def png(files, args, image):
    stream = BytesIO()
    image.save(stream, format="PNG")
    return files.publish(args["destination"], stream.getvalue(), {".png"})


def export_pdf(args, files):
    data = files.read(args["path"], {".docx", ".xlsx"})
    if any(name.lower().endswith("vbaproject.bin") for name in archive(data)):
        reject("WORKSPACE_TYPE_INVALID")
    with TemporaryDirectory(prefix="openpilot-convert-") as temp:
        root = Path(temp)
        source = root / ("input" + Path(args["path"]).suffix.lower())
        source.write_bytes(data)
        files.guard()
        subprocess.run([str(office_path()), "-env:UserInstallation=" + (root / "profile").as_uri(),
                        "--headless", "--norestore", "--nologo", "--nodefault", "--nofirststartwizard",
                        "--convert-to", "pdf", "--outdir", temp, str(source)],
                       check=True, timeout=13, creationflags=subprocess.CREATE_NO_WINDOW,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        output = source.with_suffix(".pdf").read_bytes()
        if not output.startswith(b"%PDF-") or not output.rstrip().endswith(b"%%EOF"):
            reject("PDF_EXPORT_FAILED")
        return files.publish(args["destination"], output, {".pdf"})


async def _ocr(image, language):
    from winrt.windows.globalization import Language
    from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter

    engine = (OcrEngine.try_create_from_user_profile_languages() if language == "auto"
              else OcrEngine.try_create_from_language(Language(language)))
    if engine is None:
        reject("OCR_LANGUAGE_UNAVAILABLE")
    writer = DataWriter()
    writer.write_bytes(image.tobytes("raw", "BGRA"))
    bitmap = SoftwareBitmap.create_copy_from_buffer(writer.detach_buffer(), BitmapPixelFormat.BGRA8, *image.size)
    try:
        return {"text": (await engine.recognize_async(bitmap)).text}
    finally:
        bitmap.close()
        writer.close()


def vision(tool, args, files):
    from PIL import Image, ImageChops, ImageGrab

    def read(name):
        with Image.open(BytesIO(files.read(args[name], {".jpg", ".jpeg", ".png"})), formats=["JPEG", "PNG"]) as original:
            check_size(*original.size)
            return original.convert("RGBA")

    if tool == "vision.ocr":
        return asyncio.run(_ocr(read("path"), args["language"]))
    if tool == "vision.compare":
        left, right = read("left"), read("right")
        if left.size != right.size:
            reject("IMAGE_SIZE_MISMATCH")
        diff = ImageChops.difference(left, right)
        red, green, blue, alpha = diff.split()
        changed = ImageChops.lighter(ImageChops.lighter(red, green), ImageChops.lighter(blue, alpha))
        count = left.width * left.height - changed.histogram()[0]
        return {"equal": count == 0, "differences": count}
    if tool == "vision.locate":
        image, target = read("path"), read("template")
        pixels = image.tobytes()
        needle = target.crop((0, 0, target.width, 1)).tobytes()
        offset, attempts = 0, 0
        while (hit := pixels.find(needle, offset)) >= 0:
            offset = hit + 1
            y, x = divmod(hit // 4, image.width)
            if hit % 4 or x + target.width > image.width or y + target.height > image.height:
                continue
            attempts += target.width * target.height
            if attempts > 24000000:
                reject("IMAGE_SEARCH_LIMIT")
            if image.crop((x, y, x + target.width, y + target.height)) == target:
                return {"x": x, "y": y}
        reject("IMAGE_NOT_FOUND")
    x, y = args["x"], args["y"]
    if tool == "vision.pixel":
        return {"rgb": "#%02x%02x%02x" % read("path").getpixel((x, y))[:3]}
    width, height = args["width"], args["height"]
    check_size(width, height)
    box = x, y, x + width, y + height
    if tool == "desktop.screen.capture":
        from ..windows_uia import _Win32Windows
        _Win32Windows().require_default_desktop()
        files.guard()
        image = ImageGrab.grab(bbox=box, all_screens=True)
    else:
        original = read("path")
        if box[2] > original.width or box[3] > original.height:
            reject("IMAGE_SIZE_INVALID")
        image = original.crop(box)
    return png(files, args, image)
