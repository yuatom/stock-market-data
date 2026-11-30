import pytest
from scripts import ordinary_retained_producer as O

NOW='2026-11-30'
METER=dict(apiRequests='19',apiRequestsDate=NOW,dailyRateLimit='20',extraLimit='0')

@pytest.mark.parametrize('changes,extra,expected', [
    ({},False,1),
    ({'extraLimit':'500'},False,0),
    ({'extraLimit':'500'},True,4),
    ({'apiRequests':'20','extraLimit':'500'},True,4),
    ({'apiRequests':'9','apiRequestsDate':'2026-11-29'},False,4),
    ({'apiRequestsDate':'2026-12-01'},True,0),
    ({'apiRequests':'20'},False,0),
    ({'extraLimit':True},True,0),
    ({'apiRequests':20.0},True,0),
    ({'dailyRateLimit':'1e2'},True,0),
])
def test_meter(changes,extra,expected):
    assert O.available(METER|changes,NOW,allow_existing_extra=extra)==expected


def test_meter_transport_only_keeps_four_quota_fields_and_rejects_duplicate():
    import json
    requests=[]
    class Response:
        status=200
        def getheaders(self):
            return [('Content-Type','application/json; charset=utf-8')]
        def read(self,n):
            assert n==32769
            return Response.body
    class Transport:
        def __init__(self, host, *, timeout):
            assert (host,timeout)==('eodhd.com',12)
        def request(self,verb,path,*,headers):
            assert verb=='GET' and path=='/api/user?api_token=inert&fmt=json'
            requests.append(path)
        def getresponse(self):
            return Response()
        def close(self):
            pass
    Response.body=json.dumps(METER|{'email':'never-return-email@example.invalid'}).encode()
    assert O.account_meter('inert',connect=Transport)==METER
    Response.body=Response.body[:-1]+b',"extraLimit":"500"}'
    assert O.account_meter('inert',connect=Transport)=={}
    assert len(requests)==2
