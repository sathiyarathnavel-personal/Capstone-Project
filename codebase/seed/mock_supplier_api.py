#!/usr/bin/env python3
"""Local, read-only supplier API for integration development; not a live provider.

GET /health; GET /suppliers/S02/capacity; GET /offers?component_id=C01
--fail-first 1 returns one 429 with Retry-After=1 before capacity reads succeed.
It binds only to loopback, has no secrets, does not write, and cannot send messages.
"""
import argparse
import json
import sqlite3
from http.server import BaseHTTPRequestHandler,HTTPServer
from pathlib import Path
from urllib.parse import urlparse,parse_qs

def serve(db,port,fail_first):
    class Handler(BaseHTTPRequestHandler):
        attempts=0
        def send_json(self,status,value,headers=None):
            data=json.dumps(value).encode();self.send_response(status)
            self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(data)))
            for k,v in (headers or {}).items():self.send_header(k,v)
            self.end_headers();self.wfile.write(data)
        def do_GET(self):
            url=urlparse(self.path)
            if url.path=='/health': return self.send_json(200,{'mode':'LOCAL_FIXTURE','writes_enabled':False})
            con=sqlite3.connect(Path(db).resolve().as_uri()+'?mode=ro',uri=True);con.row_factory=sqlite3.Row
            try:
                parts=url.path.strip('/').split('/')
                if len(parts)==3 and parts[0]=='suppliers' and parts[2]=='capacity':
                    Handler.attempts+=1
                    if Handler.attempts<=fail_first: return self.send_json(429,{'error':'simulated_rate_limit','attempt':Handler.attempts},{'Retry-After':'1'})
                    rows=con.execute('SELECT * FROM supplier_capacity WHERE supplier_id=?',(parts[1],)).fetchall()
                elif url.path=='/offers':
                    component=parse_qs(url.query).get('component_id',[''])[0]
                    rows=con.execute('SELECT * FROM supplier_offers WHERE component_id=?',(component,)).fetchall()
                else: return self.send_json(404,{'error':'unknown_endpoint'})
                self.send_json(200,{'mode':'LOCAL_FIXTURE','records':[dict(r) for r in rows]})
            finally: con.close()
    print(f'LOCAL FIXTURE API: http://127.0.0.1:{port}; stop with Ctrl+C',flush=True)
    HTTPServer(('127.0.0.1',port),Handler).serve_forever()

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--db',type=Path,default=Path(__file__).resolve().parents[1]/'data/setuforge_operations.db');p.add_argument('--port',type=int,default=8765);p.add_argument('--fail-first',type=int,default=0)
    a=p.parse_args();serve(a.db,a.port,a.fail_first)
