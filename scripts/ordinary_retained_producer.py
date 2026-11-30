"""Charge-free EODHD account read and bounded private runtime quota policy."""
from http.client import HTTPSConnection
import re
from urllib.parse import urlencode

from scripts import hosted_eodhd_attempt_ledger as Ledger
from scripts import ordinary_retained_handoff as H
from scripts import retained_price_only_slots as S

MAX=Ledger.MAX_DAILY


def _integer(value):
    if type(value) is str and re.fullmatch(r'[0-9]{1,12}',value):
        value=int(value)
    S.need(type(value) is int and 0<=value<10**12)
    return value


def available(meter,utc_day,*,allow_existing_extra=False):
    """Account-wide meter: daily first, existing overflow only if opted in."""
    try:
        S.need(type(allow_existing_extra) is bool and type(meter) is dict)
        observed=S.day(meter['apiRequestsDate'])
        S.need(observed<=S.day(utc_day))
        included=_integer(meter['dailyRateLimit'])
        used=_integer(meter['apiRequests']) if observed==utc_day else 0
        # Even a stale malformed counter invalidates the supplied document.
        _integer(meter['apiRequests'])
        extra=_integer(meter['extraLimit'])
        if extra and not allow_existing_extra:
            return 0
        return min(MAX,max(0,included-used)+(extra if allow_existing_extra else 0))
    except Exception:
        return 0


def account_meter(credential,*,connect=HTTPSConnection):
    """One charge-free official /api/user read; never expose private body/URL."""
    conn=None
    try:
        S.need(type(credential) is str and re.fullmatch(r'[A-Za-z0-9._-]{1,512}',credential))
        conn=connect('eodhd.com',timeout=12)
        conn.request('GET','/api/user?'+urlencode({'api_token':credential,'fmt':'json'}),
                     headers={'Accept':'application/json','Accept-Encoding':'identity','Connection':'close'})
        response=conn.getresponse()
        if response.status!=200:
            return {}
        headers=response.getheaders()
        S.need([v.split(';',1)[0].strip().lower() for k,v in headers if k.lower()=='content-type']==['application/json'])
        S.need([v.strip().lower() for k,v in headers if k.lower()=='content-encoding'] in ([],['identity']))
        raw=response.read(32769)
        S.need(type(raw) is bytes and 0<len(raw)<=32768)
        meter=H._json(raw)
        return {k:meter[k] for k in ('apiRequests','apiRequestsDate','dailyRateLimit','extraLimit')}
    except Exception:
        return {}
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
