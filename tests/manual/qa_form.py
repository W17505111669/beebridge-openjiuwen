from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs
import json

class Form(BaseHTTPRequestHandler):
    def page(self, body, code=200):
        data=('<!DOCTYPE html><meta charset="utf-8">'+body).encode()
        self.send_response(code)
        self.send_header("Content-Type","text/html; charset=utf-8")
        self.send_header("Content-Length",str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u=urlsplit(self.path)
        name=u.path.strip("/")
        if name=="tenant" and not parse_qs(u.query).get("team"):
            self.page("缺少团队标识")
            return
        if name not in {"accept","refuse","error","tenant","money","amount","plain"}:
            self.page("未知页面",404)
            return
        field={"money":"total_cost","amount":"amount"}.get(name)
        extra=(f'<label for="{field}">预算金额</label><input type="number" step="0.01" '
               f'id="{field}" name="{field}" required>') if field else ""
        self.page(f'<form action="/save/{name}" method="post">'
                  '<label for="product">采购物品</label><input id="product" name="product" required>'
                  +extra+'<button id="send" type="submit">提交申请</button></form>')

    def do_POST(self):
        name=urlsplit(self.path).path.split("/")[-1]
        fields=parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
        accepted=name not in {"refuse","error"}
        print(json.dumps(dict(control=name,fields=fields,accepted=accepted),
                         ensure_ascii=False),flush=True)
        if accepted:
            self.page("已接收" if name=="plain" else '<h1 id="ok">已保存</h1>')
        else:
            self.page('<h1 class="error">提交失败，未保存</h1>',500 if name=="error" else 200)

if __name__=="__main__":
    ThreadingHTTPServer(("127.0.0.1",39171),Form).serve_forever()
