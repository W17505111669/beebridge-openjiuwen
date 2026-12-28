"""Interactive, non-persistent DeepSeek preflight using only generated blank forms."""
import asyncio
import getpass
from io import BytesIO
import json
from pathlib import Path
import sys

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from apps.ops_console.backend.vision_broker import MODEL, OFFICIAL, Refusal, VisionBroker


def sample():
    image = Image.new("RGB", (800, 490), "#f5f6f8")
    d = ImageDraw.Draw(image)
    text = ImageFont.load_default(size=25)
    d.text((40, 22), "Practice  /  Shipment", font=text, fill="#264678")
    for y, label in [(90,"Reference *"), (166,"Customer *"), (242,"City *")]:
        d.text((40, y+10), label, fill="#222222", font=text)
        d.rectangle((240, y, 740, y+50), fill="white", outline="#455e7a", width=2)
    d.rectangle((240, 327, 390, 381), fill="#00447f")
    d.text((315,354), "Save", fill="white", font=text, anchor="mm")
    d.text((240,422), "Messages for you", fill="#5e6172", font=text)
    out=BytesIO()
    image.save(out,"PNG")
    return out.getvalue()


def summary(result):
    rows=result.get("fields",[])
    aligned=0
    for y, label in [(90,"reference"),(166,"customer"),(242,"city")]:
        matches=[]
        for row in rows:
            if not isinstance(row,dict) or row.get("role")!="input":
                continue
            box = row.get("box")
            if not isinstance(box,list) or len(box)!=4 or not all(type(n) is int and 0<=n<=1000 for n in box):
                continue
            x0,y0,x1,y1=box
            if label in str(row.get("label")).lower() and 240<(x0+x1)*.4<740 and y<(y0+y1)*.245<y+50:
                matches.append(row)
        aligned+=int(len(matches)==1)
    return {"proposed":len(rows),"correct_input_centers":aligned,
            "input_count":sum(isinstance(r,dict) and r.get("role")=="input" for r in rows)}


async def run():
    if not sys.stdin.isatty():
        raise SystemExit("Interactive private terminal required")
    broker=VisionBroker()
    try:
        print("Only 2 random checks and 1 generated empty form will go to api.deepseek.com.",flush=True)
        result=await broker.probe(OFFICIAL,MODEL,getpass.getpass("Temporary key (hidden): "))
        print(json.dumps(result),flush=True)
        frame=sample()
        token=broker.prepare("synthetic:shipment",frame)
        report=summary(await broker.discover(token,"synthetic:shipment",frame))
        print(json.dumps({**broker.status(),**report}),flush=True)
        return 0 if report["correct_input_centers"]==report["input_count"]==3 else 2
    except Refusal as exc:
        print(json.dumps({**broker.status(),"code":str(exc)}),flush=True)
        return 1
    except Exception as exc:
        print("Stopped:",type(exc).__name__,flush=True)
        return 1
    finally:
        broker.close()


if __name__=="__main__":
    sys.exit(asyncio.run(run()))
