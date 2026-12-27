from pathlib import Path
from threading import RLock
from tempfile import NamedTemporaryFile
from copy import deepcopy
import os, json

ROOT=Path(__file__).resolve().parent
LOCK=RLock()
DEFAULT={'api_key':'','auto_complete':True,'auto_refund':False,'mappings':[], 'schedule':{'enabled':False,'window_start':'19:00','window_end':'22:00','check_interval_seconds':600,'position':20,'max_fee':15,'daily_limit':100}}


def read(path, default):
    with LOCK:
        if not path.exists(): return deepcopy(default)
        with path.open(encoding='utf-8-sig') as f: value=json.load(f)
        if not isinstance(value,dict): raise ValueError('Повреждены данные модуля')
        return value


def write(path,value):
    with LOCK:
        path.parent.mkdir(parents=True,exist_ok=True)
        tmp=None
        try:
            with NamedTemporaryFile('w',encoding='utf-8',dir=path.parent,delete=False) as f:
                tmp=f.name;json.dump(value,f,ensure_ascii=False,indent=2);f.flush();os.fsync(f.fileno())
            os.replace(tmp,path)
        finally:
            if tmp and os.path.exists(tmp): os.unlink(tmp)


def config():
    c=read(ROOT/'module_settings/config.json',DEFAULT)
    return {**deepcopy(DEFAULT),**c,'schedule':{**DEFAULT['schedule'],**c.get('schedule',{})}}


def save_config(c):write(ROOT/'module_settings/config.json',c)

def orders():return read(ROOT/'module_data/orders.json',{})

def save_orders(c):write(ROOT/'module_data/orders.json',c)

def bump_state():return read(ROOT/'module_data/bump.json',{'items':{},'days':{}})

def save_bump(c):write(ROOT/'module_data/bump.json',c)
