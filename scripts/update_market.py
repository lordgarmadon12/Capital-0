"""Cierres personales para Capital 0. Python 3.11+, biblioteca estándar."""
import argparse
import datetime as dt
import json
import math
import os
from pathlib import Path
import ssl
import sys
import time
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

TICKERS = "SQM NVDA AAPL MSFT AMZN KO JPM SPY QQQ DIA".split()
CLOSED = set("""2026-01-01 2026-01-19 2026-02-16 2026-04-03 2026-05-25 2026-06-19 2026-07-03 2026-09-07 2026-11-26 2026-12-25
2027-01-01 2027-01-18 2027-02-15 2027-03-26 2027-05-31 2027-06-18 2027-07-05 2027-09-06 2027-11-25 2027-12-24
2028-01-17 2028-02-21 2028-04-14 2028-05-29 2028-06-19 2028-07-04 2028-09-04 2028-11-23 2028-12-25""".split())
DAY = dt.timedelta(days=1)
SOURCE = 'Alpha Vantage'
class Stop(Exception):
    """Only fixed strings and names from our allowlist are safe to log."""

def trading(day):
    if not 2026 <= day.year <= 2028:
        raise Stop('Calendario fuera de vigencia. Revisar NYSE antes de continuar.')
    return day.weekday() < 5 and str(day) not in CLOSED

def prior(day):
    day -= DAY
    while not trading(day):
        day -= DAY
    return day

def number(v):
    if isinstance(v,bool):
        raise Stop('Valor no numérico.')
    try:
        n=float(v)
    except (ValueError, TypeError,OverflowError):
        raise Stop('Falta un importe.') from None
    if not math.isfinite(n) or not 0<n<1e6:
        raise Stop('Importe fuera de rango.')
    return n

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None

class Client:
    def __init__(self,key,limit):
        self.key=key
        self.calls=0
        self.limit=limit
        self.opener=urllib.request.build_opener(NoRedirect,urllib.request.HTTPSHandler(context=ssl.create_default_context()))

    def __call__(self,kind,symbol):
        if self.calls >= self.limit:
            raise Stop('Presupuesto diario agotado.')
        if self.calls:
            time.sleep(13)
        self.calls+=1
        params={'function':kind,'apikey':self.key}
        if kind=='FX_DAILY':
            params.update(from_symbol='USD',to_symbol='CLP',outputsize='compact')
        else:
            params['symbol']=symbol
            if kind=='TIME_SERIES_DAILY':
                params['outputsize']='compact'
        context=kind+' '+symbol
        try:
            url='https://www.alphavantage.co/query?'+urllib.parse.urlencode(params)
            with self.opener.open(url,timeout=22) as r:
                payload=json.loads(r.read(1500000))
        except Exception:
            raise Stop(context+' · No se recibió una respuesta JSON segura. Sin reintentos.') from None
        if not isinstance(payload,dict):
            raise Stop(context+' · Respuesta inesperada.')
        for field in ('Note','Information','Error Message'):
            if field in payload:
                info=str(payload[field]).lower()
                why='revisar permiso, clave y cobertura'
                if 'premium' in info: why='acceso limitado por plan'
                elif 'rate' in info or 'limit' in info: why='límite de solicitudes'
                elif 'invalid' in info: why='símbolo o consulta no admitida'
                raise Stop(context+' · '+why+'. Se detuvo el lote.')
        return payload

def series(raw,symbol):
    fx=symbol=='USDCLP'
    meta=raw.get('Meta Data',{})
    if fx:
        if meta.get('2. From Symbol')!='USD' or meta.get('3. To Symbol')!='CLP':
            raise Stop('El par de monedas no corresponde a USD/CLP.')
    elif meta.get('2. Symbol')!=symbol:
        raise Stop('El proveedor devolvió otro instrumento.')
    rows=raw.get('Time Series FX (Daily)' if fx else 'Time Series (Daily)')
    if not isinstance(rows,dict) or not rows:
        raise Stop('Serie diaria ausente.')
    return {d:number(r.get('4. close')) for d,r in rows.items() if dt.date.fromisoformat(d)}

def splits(raw,k):
    if raw.get('symbol')!=k or not isinstance(raw.get('data'),list):
        raise Stop('No se verificaron las divisiones de '+k+'.')
    out={}
    for e in raw['data']:
        day=str(dt.date.fromisoformat(e['effective_date']))
        if day in out:
            raise Stop('División duplicada. Revisar.')
        out[day]=number(e['split_factor'])
    return out

def previous(path):
    if not path.exists():
        return []
    x=json.loads(path.read_text(encoding='utf-8-sig'))
    if x.get('status')=='disabled' and x.get('bars')==[]:
        return []
    if x.get('source')!=SOURCE or x.get('schema')!=1 or not x.get('bars'):
        raise Stop('Historial previo incompatible. No se sobrescribe.')
    bars=x['bars']
    validate(bars)
    return bars

def validate(bars):
    last=None
    for b in bars:
        date=dt.date.fromisoformat(b['date'])
        if not trading(date) or (last and str(prior(date))!=last['date']):
            raise Stop('Hay sesiones omitidas o repetidas.')
        if set(b)!=set(['date','fx','p','s']) or set(b['p'])!=set(TICKERS) or not set(b['s']).issubset(TICKERS):
            raise Stop('Lote incompleto o universo incompatible.')
        rate=number(b['fx'])
        if last and abs(rate/last['fx']-1)>.25:
            raise Stop('Salto de divisa atípico. Revisar manualmente.')
        for k in TICKERS:
            adjusted=number(b['p'][k])*number(b['s'].get(k,1))
            if last and abs(adjusted/last['p'][k]-1)>.45:
                raise Stop('Variación atípica de '+k+'. Revisar divisiones o correcciones.')
        last=b

def assemble(client,old,target,check=False):
    dates=[target]
    if old:
        last=dt.date.fromisoformat(old[-1]['date'])
        if target<=last:
            raise Stop('El historial ya incorpora esa fecha o una posterior.')
        while dates[-1]>last and len(dates)<85:
            dates.append(prior(dates[-1]))
        if dates[-1]!=last:
            raise Stop('Demasiadas jornadas ausentes. Recupera el archivo anterior.')
    else:
        while len(dates)<(1 if check else 45) and dates[-1]>dt.date(2026,1,2):
            dates.append(prior(dates[-1]))
    days=[str(d) for d in reversed(dates)]
    def load(k):
        raw=client('FX_DAILY' if k=='USDCLP' else 'TIME_SERIES_DAILY',k)
        out=series(raw,k)
        if any(d not in out for d in days):
            raise Stop(k+' · Cierre faltante o atrasado. Esperar al siguiente proceso.')
        return out
    prices,actions={},{}
    for k in TICKERS[:1] if check else TICKERS:
        prices[k]=load(k)
        actions[k]=splits(client('SPLITS',k),k)
        if any(days[0]<d<=days[-1] and d not in days for d in actions[k]):
            raise Stop('División fuera del calendario. Revisar.')
    fx=load('USDCLP')
    if check:
        return []
    new=[dict(date=d,fx=fx[d],p={k:prices[k][d] for k in TICKERS},
              s={k:actions[k][d] for k in TICKERS if d in actions[k]}) for d in days]
    if old and old[-1]!=new[0]:
        raise Stop('Cambió el último registro guardado. Revisión manual necesaria.')
    result=old+new[1:] if old else new
    validate(result)
    return result

def write_atomic(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix('.part')
    tmp.write_text(json.dumps(data,ensure_ascii=False,separators=(',',':'),allow_nan=False)+'\n',encoding='utf8')
    os.replace(tmp,path)

def run():
    parser=argparse.ArgumentParser()
    parser.add_argument('--check',action='store_true')
    parser.add_argument('--output',default='private/history.json')
    parser.add_argument('--scheduled',action='store_true')
    args=parser.parse_args()
    now=dt.datetime.now(dt.timezone.utc)
    today=now.astimezone(ZoneInfo('America/New_York')).date()
    if args.scheduled and not trading(today-DAY):
        print('Ayer no hubo sesión. Se conserva el último archivo.')
        return
    target=prior(today)
    path=Path(args.output)
    old=[] if args.check else previous(path)
    if old and old[-1]['date']>=str(target):
        print('Sin sesión nueva. Cero consultas.')
        return
    key=os.environ.get('ALPHA_VANTAGE_API_KEY','').strip()
    if not key:
        raise Stop('Falta el secreto ALPHA_VANTAGE_API_KEY.')
    client=Client(key,3 if args.check else 21)
    bars=assemble(client,old,target,args.check)
    if args.check:
        print('Diagnóstico correcto. SQM, divisiones y USD/CLP verificados. Sin archivos ni precios en registros.')
    else:
        write_atomic(path,dict(schema=1,source=SOURCE,asOf=now.isoformat(timespec='seconds'),bars=bars))
        print('Lote completo verificado. No se muestran precios ni respuestas del proveedor.')

if __name__=='__main__':
    try:
        run()
    except Stop as err:
        print('Proceso detenido:',str(err),file=sys.stderr)
        sys.exit(1)
    except Exception:
        print('Error de formato, reloj o archivo. Se conserva el estado anterior.',file=sys.stderr)
        sys.exit(1)

