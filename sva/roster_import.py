"""Bounded spreadsheet import for an explicitly selected set of groups."""

import csv
from contextlib import closing
from io import BytesIO, StringIO
from zipfile import BadZipFile, ZipFile
from xml.etree.ElementTree import ParseError

from openpyxl import Workbook, load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from .app import roster_key

HEADERS = ("姓名", "班級", "座號")
MAX_ROWS = 250
MAX_UPLOAD = 256 * 1024


def template(headers=HEADERS):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "義工名冊"
    sheet.append(headers)
    for column in "ABC":
        sheet.column_dimensions[column].width = 20
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def spreadsheet_rows(blob):
    if len(blob) > MAX_UPLOAD:
        raise ValueError("Excel 檔案不可超過 256 KB")
    try:
        with ZipFile(BytesIO(blob)) as archive:
            entries = archive.infolist()
            if len(entries) > 100 or sum(item.file_size for item in entries) > 4 * 1024 * 1024:
                raise ValueError
        with closing(load_workbook(BytesIO(blob), read_only=True, keep_links=False)) as workbook:
            if len(workbook.worksheets) != 1:
                raise ValueError
            sheet = workbook.active
            if (sheet.max_row or 0) > MAX_ROWS + 1 or (sheet.max_column or 0) > 3:
                raise ValueError
            sheet.reset_dimensions()
            yield from sheet.iter_rows(max_row=MAX_ROWS + 2, max_col=4, values_only=True)
    except (BadZipFile, ParseError, InvalidFileException, ValueError, KeyError, OSError,
            OverflowError, TypeError, IndexError, NotImplementedError):
        raise ValueError("請上傳單一工作表的 Excel 範本（.xlsx）") from None


def read_rows(blob, pasted, headers=HEADERS):
    if bool(blob) == bool(pasted.strip()):
        raise ValueError("請選擇上傳 Excel 或貼上資料其中一種")
    incoming = spreadsheet_rows(blob) if blob else csv.reader(StringIO(pasted), delimiter="\t")
    rows = []
    for index, cells in enumerate(incoming, start=1):
        cells = tuple("" if cell is None else str(cell).strip() for cell in cells)
        if not any(cells):
            continue
        if index == 1 and cells[:3] == headers and not any(cells[3:]):
            continue
        if len(rows) >= MAX_ROWS or index > MAX_ROWS + 1:
            raise ValueError("每次最多匯入 250 筆")
        try:
            if len(cells) < 3 or any(cells[3:]) or any(cell.startswith("=") for cell in cells[:3]):
                raise ValueError
            name, child_class, seat = cells[:3]
            rows.append((index, name, roster_key(name, child_class, seat)))
        except ValueError:
            rows.append((index, "", None))
    if not rows:
        raise ValueError("沒有可預覽的資料")
    return rows


def evaluate(db, rows, groups, primary):
    seen = set()
    results = []
    for number, name, key in rows:
        state = "new"
        if key is None:
            state = "invalid"
        elif key in seen:
            state = "repeat"
        else:
            seen.add(key)
            matches = db.execute("""SELECT id,default_group FROM volunteers WHERE archived=0
                AND (match_name,child_class,child_seat)=(?,?,?) LIMIT 2""", key).fetchall()
            if matches:
                state = "conflict"
                if len(matches) == 1 and matches[0]["default_group"] == primary:
                    current = {r[0] for r in db.execute(
                        "SELECT group_id FROM memberships WHERE volunteer_id=?", (matches[0]["id"],))}
                    if current == set(groups):
                        state = "repeat"
        results.append((number, name, key, state))
    return results
