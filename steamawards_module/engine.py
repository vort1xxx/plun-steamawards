"""Durable fulfillment and scheduled paid raises; no retry of ambiguous mutations."""
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
from logging import getLogger
from threading import Event, Lock, Thread
from time import time
import asyncio
from playerokapi.enums import ItemDealDirections, ItemDealStatuses, ItemStatuses, PriorityTypes
from core.autobump_groups import worker as core_raise
from core.autobump_groups.logic import active_window, item_sequence, position_requires_bump, money, LOCAL_TZ
from plbot.playerokbot import get_playerok_bot
from tgbot.telegrambot import get_telegram_bot,get_telegram_bot_loop
from settings import Settings as MainSettings
from . import storage as store
from .api import Client, ApiError, extract_target, completed, MAX_AWARDS

log=getLogger('steamawards')
ACTIVE=Event(); STOP=Event(); RUN_LOCK=Lock(); TICK=Lock(); thread=None
PAID=(ItemDealStatuses.PAID,ItemDealStatuses.PENDING)
OPEN={'WAIT_TARGET','READY','SENDING','DELIVERING','FULFILLED','FINISHING','UNCERTAIN','REFUNDING','REFUND_UNCERTAIN'}


def notify(text):
    log.warning('%s',text)
    try:
        bot,loop=get_telegram_bot(),get_telegram_bot_loop()
        for uid in MainSettings.get('config').get('telegram',{}).get('bot',{}).get('signed_users',[]):
            if bot and loop: asyncio.run_coroutine_threadsafe(bot.bot.send_message(chat_id=uid,text=text),loop)
    except Exception: log.warning('Уведомление Telegram не отправлено')


def message(bot,chat,text):
    try: bot.send_message(chat,text,max_attempts=1)
    except Exception: log.warning('Сообщение Playerok не отправлено')


def binding(c,item_id):
    rows=[r for r in c['mappings'] if str(r.get('item_id'))==str(item_id)]
    return rows[0] if len(rows)==1 else None


def eligible(deal,bot):
    return (getattr(deal,'direction',None)==ItemDealDirections.OUT and getattr(deal,'status',None) in PAID
            and getattr(deal,'has_problem',None) is False and bool(getattr(getattr(deal,'user',None),'id',None))
            and str(deal.user.id)!=str(bot.account.id))


def target_from_deal(deal):
    values=[getattr(deal,'comment_from_buyer','')]
    for key in ('obtaining_fields','automation_obtaining_fields'):
        values.extend(getattr(f,'value','') for f in (getattr(deal,key,None) or []))
    matches={extract_target(v) for v in values};matches.discard(None)
    return next(iter(matches)) if len(matches)==1 else None


def state(deal_id, **changes):
    with store.LOCK:
        values=store.orders(); row=values.get(deal_id)
        if row is None:return False
        if row.get('status')=='ROLLED_BACK':
            # Keep supplier order and charge information even if refunded meanwhile.
            if 'order_id' in changes: row['order_id']=changes['order_id'];store.save_orders(values)
            return False
        row.update(changes, updated_at=int(time()));store.save_orders(values);return True


def fresh(bot,deal_id,row):
    d=bot.account.get_deal(deal_id)
    if getattr(d,'status',None)==ItemDealStatuses.ROLLED_BACK:
        state(deal_id,status='ROLLED_BACK');return None
    if (str(getattr(d,'id',''))!=deal_id or not eligible(d,bot) or str(getattr(getattr(d,'item',None),'id',''))!=row['item_id']
            or str(d.user.id)!=row['buyer_id']):return None
    return d


async def on_new_deal(bot,event):
    d=event.deal; did=str(d.id); item_id=str(getattr(getattr(d,'item',None),'id',''))
    if not ACTIVE.is_set() or not eligible(d,bot):return
    c=store.config(); r=binding(c,item_id)
    if not r:return
    if core_raise.holdboost_claims_item(item_id) or any(str(x.get('item_id'))==item_id for x in core_raise.holdboost_configuration().get('boost_mappings',[])):
        notify(f'Steam Awards: конфликт привязок, сделка {did}');return
    try: full=await asyncio.to_thread(bot.account.get_deal,did)
    except Exception: notify(f'Steam Awards: не удалось проверить сделку {did}');return
    if not eligible(full,bot) or str(getattr(full.item,'id',''))!=item_id or str(full.user.id)!=str(d.user.id):return
    with store.LOCK:
        all_orders=store.orders()
        if did in all_orders:return
        c=store.config(); r=binding(c,item_id)
        if not r:return
        count=r.get('amount')
        if type(count) is not int or not 1<=count<=MAX_AWARDS:return
        target=target_from_deal(full)
        enabled=r.get('enabled') is True
        all_orders[did]={'status':('READY' if target else 'WAIT_TARGET') if enabled else 'SKIPPED_DISABLED','buyer_id':str(full.user.id),'chat_id':str(event.chat.id),'item_id':item_id,'amount':count,'target':target,'max_unit':r.get('max_unit',0.5),'created_at':int(time())}
        store.save_orders(all_orders)
    if not enabled: notify(f'Steam Awards: выключенная привязка, сделка {did}');return
    if not target:message(bot,str(event.chat.id),'Пришлите публичную ссылку Steam или Steam64 ID для выдачи наград. Не отправляйте пароль или коды.')


async def on_new_message(bot,event):
    if not ACTIVE.is_set():return
    uid=str(getattr(getattr(event.message,'user',None),'id',''));cid=str(event.chat.id)
    target=extract_target(getattr(event.message,'text',''))
    if not target:return
    with store.LOCK:
        waiting=[(k,v) for k,v in store.orders().items() if v.get('status')=='WAIT_TARGET' and v.get('buyer_id')==uid and v.get('chat_id')==cid]
    if len(waiting)>1:
        notify('Steam Awards: несколько заказов в одном чате, проверьте ссылку вручную.');return
    if not waiting:return
    did,row=waiting[0]
    try: valid=await asyncio.to_thread(fresh,bot,did,row)
    except Exception:return
    if not valid:return
    with store.LOCK:
        if store.orders().get(did,{}).get('status')=='WAIT_TARGET':state(did,status='READY',target=target)


async def on_rolled_back(bot,event):
    did=str(event.deal.id)
    row=store.orders().get(did)
    if row:
        state(did,status='ROLLED_BACK')
        if row.get('status') in {'SENDING','DELIVERING','FULFILLED','FINISHING','UNCERTAIN'}:
            notify(f'Steam Awards: возврат Playerok после начала выдачи {did}; проверьте расходы')


def key_hash(key):return sha256(str(key).encode()).hexdigest()


def fail(bot,did,row,status,reason):
    if state(did,status=status,reason=reason):
        notify(f'Steam Awards: {did}: {reason}')
        message(bot,row['chat_id'],'Возникла ошибка выдачи. Продавец проверит заказ.')


def fulfill(bot,did,row,client,cfg):
    status=row['status']
    if status=='READY':
        try:
            if not fresh(bot,did,row):return
            quote=client.price();balance=client.balance();cost=quote*row['amount']
            if quote>Decimal(str(row['max_unit'])):return fail(bot,did,row,'MANUAL','Цена выше лимита закупки')
            if balance<cost:
                if cfg.get('auto_refund') is True and ACTIVE.is_set() and fresh(bot,did,row):
                    # No supplier purchase was attempted; persist refund intent before request.
                    if not state(did,status='REFUNDING'):return
                    if not ACTIVE.is_set() or store.config().get('auto_refund') is not True or store.orders().get(did,{}).get('status')!='REFUNDING':return
                    try:updated=bot.account.update_deal(did,ItemDealStatuses.ROLLED_BACK)
                    except Exception:updated=None
                    if str(getattr(updated,'id',''))!=did or getattr(updated,'status',None)!=ItemDealStatuses.ROLLED_BACK:
                        try:updated=bot.account.get_deal(did)
                        except Exception:updated=None
                    if str(getattr(updated,'id',''))!=did or getattr(updated,'status',None)!=ItemDealStatuses.ROLLED_BACK:return fail(bot,did,row,'REFUND_UNCERTAIN','Возврат: проверьте результат')
                    state(did,status='ROLLED_BACK');message(bot,row['chat_id'],'Средства возвращены: награды временно недоступны.');return
                return fail(bot,did,row,'MANUAL','Недостаточно средств PointsHUB')
            if not ACTIVE.is_set() or not fresh(bot,did,row):return
            if not state(did,status='SENDING',cost=str(cost),key_hash=key_hash(cfg['api_key'])):return
            if not ACTIVE.is_set() or store.orders().get(did,{}).get('status')!='SENDING' or store.config()['api_key']!=cfg['api_key']:return
            v=client.buy(row['amount'],row['target'])
            order_id=v.get('order_id')
            if type(order_id) is int and order_id>0:
                try:actual_cost=Decimal(str(v['total'])); actual_cost=str(actual_cost) if actual_cost.is_finite() and actual_cost>=0 else None
                except Exception:actual_cost=None
                if state(did,status='DELIVERING',order_id=order_id,actual_cost=actual_cost):
                    if actual_cost and Decimal(actual_cost)>cost:notify(f'Steam Awards: цена изменилась в момент заказа {did}; проверьте расходы')
                    message(bot,row['chat_id'],'Заказ наград принят. Ожидайте выдачу.')
            else:fail(bot,did,row,'UNCERTAIN','Нет ID заказа; проверьте списание, повтор запрещён')
        except Exception:
            current=store.orders().get(did,{}).get('status')
            if current=='SENDING':fail(bot,did,row,'UNCERTAIN','Ответ покупки потерян; не повторять')
            elif current=='REFUNDING':fail(bot,did,row,'REFUND_UNCERTAIN','Проверьте возврат')
            elif current=='READY':fail(bot,did,row,'MANUAL','Не удалось проверить оплату, цену или баланс')
    elif status=='DELIVERING':
        if row.get('key_hash')!=key_hash(cfg['api_key']):return fail(bot,did,row,'UNCERTAIN','API-ключ изменён; проверьте заказ')
        try:v=client.status(row['order_id'])
        except ApiError:
            if time()-row.get('created_at',time())>3600:fail(bot,did,row,'UNCERTAIN','Статус недоступен более часа; проверьте заказ')
            return # Safe read may be retried on next tick.
        if completed(v,row['amount']):state(did,status='FULFILLED',delivered=row['amount'])
        elif str(v.get('status','')).lower() in {'failed','cancelled','canceled','refunded','partial','partially_refunded','error'} or (type(v.get('refunded_awards')) is int and v['refunded_awards']>0):
            fail(bot,did,row,'MANUAL','Неполная выдача или возврат поставщика')
        elif time()-row.get('created_at',time())>3600:fail(bot,did,row,'UNCERTAIN','Заказ не завершился за час; проверьте статус')
    elif status=='FULFILLED':
        try:
            if not fresh(bot,did,row):return
            if not state(did,status='FINISHING'):return
            if not ACTIVE.is_set() or store.orders().get(did,{}).get('status')!='FINISHING':return
            if cfg.get('auto_complete') is True:
                updated=bot.account.update_deal(did,ItemDealStatuses.SENT)
                if str(getattr(updated,'id',''))!=did or getattr(updated,'status',None) not in (ItemDealStatuses.SENT,ItemDealStatuses.CONFIRMED,ItemDealStatuses.CONFIRMED_AUTOMATICALLY):
                    return fail(bot,did,row,'UNCERTAIN','Награды выданы; проверьте статус Playerok')
            state(did,status='DONE');message(bot,row['chat_id'],f"Готово! Выдано {row['amount']} наград Steam.")
        except Exception:fail(bot,did,row,'UNCERTAIN','Награды выданы; проверьте статус Playerok')


def other_schedule(item_id):
    # Do not compete with existing global/ordinary/HoldBoost paid schedulers.
    if core_raise.builtin_enabled() or core_raise.holdboost_claims_item(item_id):return True
    cfg=core_raise.get_config()
    return cfg.get('enabled') and any(g.get('enabled') and any(str(x.get('id'))==item_id for x in g.get('items',[])) for g in cfg.get('groups',[]))


def raised_status(item_id):
    row=core_raise.get_state()['items'].get(item_id,{})
    if row.get('uncertain'):return 'Проверьте списание'
    return store.bump_state()['items'].get(item_id,{}).get('result','—')


def bump_tick(bot,client,cfg,now=None):
    clock=time if now is None else lambda:now
    sch=cfg['schedule'];window=active_window(clock(),sch) if sch.get('enabled') is True else None
    if not window or not ACTIVE.is_set():return
    if not core_raise._tick_lock.acquire(blocking=False):return
    try:
        planned=Decimal(0)
        for row in cfg['mappings']:
            iid=str(row['item_id']); count=row.get('amount')
            if row.get('enabled') is not True or row.get('raise') is not True or type(count) is not int or not 1<=count<=MAX_AWARDS:continue
            if other_schedule(iid):continue
            def result(v):
                b=store.bump_state();b['items'].setdefault(iid,{}).update(result=v);store.save_bump(b)
            with core_raise.LOCK,store.LOCK:
                b=store.bump_state(); info=b['items'].setdefault(iid,{})
                if info.get('next_at',0)>clock() or core_raise.get_state()['items'].get(iid,{}).get('uncertain'):continue
                info.update(next_at=clock()+max(30,int(sch['check_interval_seconds'])),result='Проверка');store.save_bump(b)
            try:
                item=bot.account.get_item(id=iid)
                if str(getattr(item,'id',''))!=iid or str(getattr(getattr(item,'user',None),'id',''))!=str(bot.account.id) or item.status!=ItemStatuses.APPROVED or item.priority!=PriorityTypes.PREMIUM:result('Неактивный или не Premium');continue
                if position_requires_bump(item_sequence(item),sch['position']) is not True:result('Позиция подходит или неизвестна');continue
                price=client.price();balance=client.balance()
                if price>Decimal(str(row['max_unit'])) or balance-planned<price*count:result('Недостаточно средств или цена выше лимита');continue
                statuses=bot.account.get_item_priority_statuses(iid,item.raw_price)
                priority=next((x for x in statuses if x.type==PriorityTypes.PREMIUM and money(x.price)>0),None)
                if not priority:result('Нет платного поднятия');continue
                fee=money(priority.price)
                day=datetime.fromtimestamp(clock(),LOCAL_TZ).date().isoformat()
                with core_raise.LOCK,store.LOCK:
                    latest=store.config(); latest_row=binding(latest,iid); b=store.bump_state()
                    if not ACTIVE.is_set() or latest['schedule']!=sch or latest_row!=row or other_schedule(iid) or active_window(clock(),sch)!=window:continue
                    spent=Decimal(str(b['days'].get(day,0)))
                    if fee>Decimal(str(sch['max_fee'])) or spent+fee>Decimal(str(sch['daily_limit'])):result('Лимит расходов');continue
                    if core_raise.get_state()['items'].get(iid,{}).get('uncertain'):continue
                    # Core uncertainty marker prevents other group paid attempts after a crash.
                    core_raise.record(iid,uncertain=True,result='attempting',group_id='steamawards-auto',quoted_price=str(fee),attempted_at=clock())
                    b['days'][day]=str(spent+fee);store.save_bump(b)
                    if not ACTIVE.is_set() or binding(store.config(),iid)!=row or store.config()['schedule']!=sch or other_schedule(iid) or active_window(clock(),sch)!=window:
                        core_raise.record(iid,uncertain=False,result='settings_changed');b['days'][day]=str(spent);store.save_bump(b);continue
                planned+=price*count
                try:
                    updated=bot.account.increase_item_priority_status(iid,priority.id)
                    if str(getattr(updated,'id',''))!=iid:raise RuntimeError('Поднятие не подтверждено')
                except Exception:
                    core_raise.record(iid,uncertain=True,result='uncertain');result('Проверьте списание');notify('Steam Awards: неясный результат поднятия. Проверьте списание.');continue
                core_raise.record(iid,uncertain=False,result='raised',last_success=clock());result('Поднят')
            except Exception:result('Ошибка проверки')
    finally:core_raise._tick_lock.release()


def tick(bot):
    if not ACTIVE.is_set() or not TICK.acquire(blocking=False):return
    try:
        cfg=store.config();client=Client(cfg['api_key'])
        for did,row in store.orders().items():
            if not ACTIVE.is_set():return
            if row.get('status') in {'READY','DELIVERING','FULFILLED'}:fulfill(bot,did,row,client,cfg)
        if ACTIVE.is_set():bump_tick(bot,client,store.config())
    finally:TICK.release()


async def start(module):
    global thread
    with RUN_LOCK:
        ACTIVE.set();STOP.clear()
        if thread and thread.is_alive():return
        for did,row in store.orders().items():
            if row.get('status') in {'SENDING','FINISHING','REFUNDING'}:
                state(did,status='UNCERTAIN',reason='Прерванная платная операция');notify(f'Steam Awards: проверьте прерванную операцию {did}')
        def run():
            while not STOP.wait(5):
                try:
                    bot=get_playerok_bot()
                    if bot and getattr(bot,'account',None):tick(bot)
                except Exception:log.warning('Ошибка цикла Steam Awards')
        thread=Thread(target=run,daemon=True,name='steamawards');thread.start()


async def stop(module):
    ACTIVE.clear();STOP.set()
