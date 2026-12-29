"""Read a small visible worksheet without ever running formulas or writing the input."""
from contextlib import closing
from io import BytesIO
from math import isfinite
from zipfile import ZipFile

from openpyxl import load_workbook
from openpyxl.utils import coordinate_to_tuple
from openpyxl.xml.constants import ARC_CONTENT_TYPES, XLSX
from openpyxl.xml.functions import fromstring
from .nocode_rules import need, norm, valid

MAX_SIZE=2*1024*1024


def sheet(raw):
    try:
        need(0<len(raw)<=MAX_SIZE)
        with ZipFile(BytesIO(raw)) as archive:
            names=archive.namelist()
            need(len(names)==len(set(names))<=150 and sum(x.file_size for x in archive.infolist())<=6*MAX_SIZE)
            need(not any(p.lower().endswith(".bin") or "externallinks" in p.lower() for p in names))
            types={e.get("ContentType") for e in fromstring(archive.read(ARC_CONTENT_TYPES))}
            need(XLSX in types and not any("macroenabled" in (t or "").lower() for t in types))
            for p in names:
                if p.endswith((".xml",".rels")):
                    data=archive.read(p)
                    need(b"<!DOCTYPE" not in data and b"<!ENTITY" not in data)
                if p.startswith("xl/worksheets/") and p.endswith(".xml"):
                    for node in fromstring(data).iter():
                        tag=node.tag.rsplit("}",1)[-1]
                        need(tag not in {"mergeCell","f","hyperlink","autoFilter"})
                        if tag=="sheetFormatPr":
                            need(node.get("zeroHeight","0").lower() in ("0","false"))
                        if tag=="c":
                            row,col=coordinate_to_tuple(node.get("r",""))
                            need(1<=row<=101 and 1<=col<=50)
                        if tag in {"row","col"}:
                            need(node.get("hidden","0").lower() in ("0","false")
                                 and float(node.get("ht","1"))>0 and float(node.get("width","1"))>0)
        with closing(load_workbook(BytesIO(raw),read_only=True,keep_links=False,data_only=False)) as wb:
            need(len(wb.sheetnames)==len(wb.worksheets)==1 and wb.active.sheet_state=="visible")
            ws=wb.worksheets[0]
            ws.reset_dimensions()
            rows=[]
            for i,row in enumerate(ws.iter_rows(max_col=51)):
                need(i<=100 and row[50].value is None)
                cells=list(row[:50])
                while cells and cells[-1].value is None:
                    cells.pop()
                need(cells and (not rows or len(cells)==len(rows[0])))
                values=[]
                for cell in cells:
                    v=cell.value
                    need(cell.number_format in ("General","@"))
                    if type(v) in (float,int):
                        need(i>0 and isfinite(v) and cell.number_format=="General" and abs(v)<10**12)
                        v=str(v)
                    need(valid(v) and cell.data_type not in ("e","f"))
                    values.append(v)
                rows.append(values)
            need(len(rows)>=2 and len({norm(h) for h in rows[0]})==len(rows[0]))
            return rows
    except Exception as exc:
        raise ValueError("INVALID_SHEET") from exc
