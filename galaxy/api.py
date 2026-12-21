"""GET-only HTTP transport. Never forwards credentials through redirects."""
import http.client
import json
import ssl
import time
from urllib.error import HTTPError
from urllib.request import build_opener, ProxyHandler, HTTPSHandler, HTTPRedirectHandler, Request


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None


class Client:
    def __init__(self,ca=None):
        self.opener=build_opener(ProxyHandler({}),NoRedirect(),HTTPSHandler(context=ssl.create_default_context(cafile=ca or None)))

    def fetch(self,url,headers=None,timeout=1.5,kind="json",limit=2_000_000):
        """Return (status, body, error). error is None, 'invalid json', 'invalid text', 'too large' or 'transport'."""
        deadline=time.monotonic()+timeout
        try:
            req=Request(url,headers=headers or {},method="GET")
            with self.opener.open(req,timeout=timeout) as response:
                status=response.status
                if kind=="status": return status,None,None
                reader=getattr(response,"read1",None)
                chunks=[]
                total=0
                while True:
                    if time.monotonic()>=deadline: return 0,None,"transport"
                    remaining=min(65536,limit+1-total)
                    chunk=reader(remaining) if reader is not None else response.read(remaining)
                    if not chunk: break
                    total+=len(chunk)
                    if total>limit: return status,None,"too large"
                    chunks.append(chunk)
                body=b"".join(chunks)
                if kind=="text":
                    try: return status,body.decode("utf-8"),None
                    except UnicodeDecodeError: return status,None,"invalid text"
                if not body: return status,None,None
                try: return status,json.loads(body),None
                except (ValueError,RecursionError): return status,None,"invalid json"
        except HTTPError as error:
            error.close()
            return error.code,None,None
        except (OSError,ValueError,http.client.HTTPException):
            return 0,None,"transport"

    def get(self,url,headers=None,timeout=1.5,kind="json",limit=2_000_000):
        status,body,_=self.fetch(url,headers,timeout,kind,limit)
        return status,body
