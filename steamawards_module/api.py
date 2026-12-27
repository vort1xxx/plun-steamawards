"""PointsHUB public OpenAPI v1.0; only the four documented endpoints."""
from decimal import Decimal, InvalidOperation
import re
from urllib.parse import urlsplit, parse_qsl
import requests

BASE = 'https://api.buysteampoints.com'
MAX_AWARDS = 100000

class ApiError(RuntimeError):
    pass


def number(value, *, positive=False):
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise ApiError('Некорректный ответ API')
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise ApiError('Некорректный ответ API') from None
    if not result.is_finite() or result < 0 or (positive and result <= 0):
        raise ApiError('Некорректный ответ API')
    return result


def normalize_target(text):
    raw = str(text or '').strip()
    if re.fullmatch(r'\d{17}', raw):
        return 'https://steamcommunity.com/profiles/' + raw
    if not raw or len(raw)>500 or any(c.isspace() for c in raw):
        return None
    if raw.startswith('steamcommunity.com/'):
        raw = 'https://' + raw
    try:
        url = urlsplit(raw)
        if (url.scheme != 'https' or url.netloc.lower() != 'steamcommunity.com' or url.fragment):
            return None
        path = url.path.rstrip('/')
        if re.fullmatch(r'/(?:profiles/\d{17}|id/[A-Za-z0-9_-]{1,64})(?:/recommended/\d{1,12})?', path) and not url.query:
            return 'https://steamcommunity.com' + path
        if path == '/sharedfiles/filedetails':
            q = parse_qsl(url.query, strict_parsing=True)
            if len(q)==1 and q[0][0]=='id' and re.fullmatch(r'\d{1,20}', q[0][1]):
                return 'https://steamcommunity.com/sharedfiles/filedetails/?id=' + q[0][1]
    except (ValueError, UnicodeError):
        pass
    return None


def extract_target(text):
    # Only the canonical public target. Never forward arbitrary buyer text or credentials.
    raw = str(text or '').strip()
    if normalize_target(raw):
        return normalize_target(raw)
    matches = {normalize_target(m.rstrip('.,;!?)>')) for m in re.findall(r'(?<![\w@./])(?:https://)?steamcommunity\.com/[^\s<>"\']+', raw)}
    matches.discard(None)
    return next(iter(matches)) if len(matches)==1 else None


class Client:
    def __init__(self, key='', session=None):
        self.key = str(key).strip()
        self.session = session or requests.Session()
        if session is None:
            self.session.trust_env = False

    def _call(self, method, path, body=None):
        try:
            r = self.session.request(method, BASE + path, json=body, timeout=(5, 65 if path=='/api/buy' else 12), allow_redirects=False)
            if r.status_code != 200:
                raise ApiError('Ответ API не HTTP 200')
            v = r.json()
        except (requests.RequestException, ValueError):
            raise ApiError('API недоступен или ответ неясен') from None
        if not isinstance(v, dict) or type(v.get('success')) is not bool:
            raise ApiError('Некорректный ответ API')
        return v

    def _auth(self):
        if not self.key:
            raise ApiError('API-ключ не задан')
        return {'api_key':self.key}

    def price(self):
        v = self._call('GET','/api/price')
        if v['success'] is not True: raise ApiError('Цена недоступна')
        return number(v.get('price'), positive=True)

    def balance(self):
        v = self._call('POST','/api/balance',self._auth())
        if v['success'] is not True: raise ApiError('Баланс недоступен')
        return number(v.get('balance'))

    def buy(self, count, target):
        if type(count) is not int or not 1<=count<=MAX_AWARDS or normalize_target(target)!=target:
            raise ApiError('Некорректная покупка')
        # No retry: a lost response may have charged balance.
        return self._call('POST','/api/buy',{**self._auth(),'awards_count':count,'steam_link':target})

    def status(self, order_id):
        if type(order_id) is not int or order_id<1: raise ApiError('Некорректный заказ')
        v=self._call('POST','/api/order-status',{**self._auth(),'order_id':order_id})
        if v['success'] is not True or v.get('order_id')!=order_id:
            raise ApiError('Статус заказа не подтверждён')
        return v


def completed(payload, expected):
    status=str(payload.get('status') or '').lower()
    values=[payload.get(key) for key in ('total_awards','delivered_awards','remaining_awards','refunded_awards')]
    return (status in {'completed','complete','delivered','done','success','succeeded'}
            and all(type(x) is int for x in values) and values == [expected,expected,0,0])
