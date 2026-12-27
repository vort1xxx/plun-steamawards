import asyncio, json, re, secrets
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from urllib.parse import urlsplit
from aiogram import F, Router, types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, BufferedInputFile
from aiogram.exceptions import TelegramBadRequest
from settings import Settings as MainSettings
from tgbot import callback_datas as calls
from core.autobump_groups.logic import parse_window,parse_period,period_label
from playerokapi.enums import ItemStatuses
from plbot.playerokbot import get_playerok_bot
from . import storage as store,engine
from .api import Client,MAX_AWARDS

router=Router(); P='saw:'; PAGE=8
class Input(StatesGroup):value=State()


def authorized(uid):
    return str(uid) in {str(x) for x in MainSettings.get('config').get('telegram',{}).get('bot',{}).get('signed_users',[])}


def kb(rows):return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=t,callback_data=P+v) for t,v in row] for row in rows])
BACK=[('⬅️ Назад','menu')]


def token(c):return sha256(json.dumps(c,sort_keys=True,ensure_ascii=False).encode()).hexdigest()[:20]


def menu_view():return '🎖 Steam Awards',kb([[('➕ Привязать товар','add')],[('📋 Мои привязки','list:0')],[('⬆️ Автоподнятие','raise')],[('⚙️ Настройки','settings')],[('🏠 Главное меню','home')]])


def settings_view(c):
    return '⚙️ Steam Awards',kb([[('🔑 API-ключ: '+('задан' if c['api_key'] else 'не задан'),'key')],[('💰 Цена и баланс','balance')],[('Автовыполнение: '+('вкл' if c['auto_complete'] else 'выкл'),'done')],[('Автовозврат: '+('вкл' if c['auto_refund'] else 'выкл'),'refund')],[('📦 Заказы','orders')],[('⬇️ Экспорт настроек','export')],BACK])


def list_view(c,page,mode='list'):
    rows=c['mappings']; page=max(0,min(page,max(0,(len(rows)-1)//PAGE))); out=[]
    for r in rows[page*PAGE:(page+1)*PAGE]:
        icon='🟢' if r.get('enabled') else '⏸';icon=('✅' if r.get('raise') else '▫️') if mode=='lots' else icon
        out.append([(icon+' '+str(r.get('item_name',''))[:10],f'card:{r["uid"]}:{mode}:{page}')])
    nav=[]
    if page:nav.append(('◀',f'{mode}:{page-1}'))
    if (page+1)*PAGE<len(rows):nav.append(('▶',f'{mode}:{page+1}'))
    if nav:out.append(nav)
    out.append([('⬅️ Назад','raise' if mode=='lots' else 'menu')]);return ('Лоты для автоподнятия' if mode=='lots' else 'Мои привязки'),kb(out)


def card_view(c,row,mode,page,note=''):
    uid=row['uid'];text=f'{row["item_name"]}\nНаград: {row["amount"]}\nЛимит закупки: {row["max_unit"]} ₽/шт.\nСтатус: '+('включена' if row['enabled'] else 'выключена')
    if mode=='lots':
        txt=engine.raised_status(row['item_id']);text+='\nПоднятие: '+txt
    if note:text+='\n'+note
    rows=[[('Изменить количество',f'amount:{uid}:{mode}:{page}')],[('Лимит закупки',f'limit:{uid}:{mode}:{page}')],[('Отключить' if row['enabled'] else 'Включить',f'toggle:{uid}:{mode}:{page}')],[('Снять автоподнятие' if row['raise'] else 'Выбрать для поднятия',f'select:{uid}:{mode}:{page}')]]
    marker=engine.core_raise.get_state()['items'].get(row['item_id'],{})
    if marker.get('uncertain') and marker.get('group_id')=='steamawards-auto':rows.append([('Списание проверено',f'clearb:{uid}:{mode}:{page}')])
    rows += [[('Удалить',f'del:{uid}:{mode}:{page}')],[('⬅️ Назад',f'{mode}:{page}')]]
    return text,kb(rows)


def raise_view(c):
    s=c['schedule'];n=sum(r.get('enabled') is True and r.get('raise') is True for r in c['mappings'])
    text=f'⬆️ Автоподнятие: {"вкл" if s["enabled"] else "выкл"}\nЛотов: {n}\n{s["window_start"]}–{s["window_end"]} (Калининград)\nПериод: {period_label(s["check_interval_seconds"])}\nПорог позиции: {s["position"]}\nМакс. {s["max_fee"]} ₽ / раз, {s["daily_limit"]} ₽ / день'
    rows=[[('Лоты для автоподнятия','lots:0')]]
    if s['enabled']: rows.append([('Выключить','raiseoff')])
    else:rows += [[('Окно','schedule:window'),('Период','schedule:period')],[('Позиция','schedule:position'),('Лимиты ₽','schedule:fees')],[('Включить','raiseconfirm')]]
    rows.append(BACK);return text,kb(rows)


async def edit(message,view):
    try:await message.edit_text(view[0],reply_markup=view[1],parse_mode=None)
    except TelegramBadRequest as ex:
        if 'message is not modified' not in str(ex).lower():raise


async def prompt(cb,state,kind,text,**data):
    await state.clear();await state.set_state(Input.value);await state.update_data(kind=kind,chat=cb.message.chat.id,mid=cb.message.message_id,uid=cb.from_user.id,**data)
    await edit(cb.message,(text,kb([[('Отмена','cancel')]])))


async def rerender(message,state,view,clear=True):
    data=await state.get_data()
    if clear:await state.clear()
    try:await message.bot.edit_message_text(chat_id=data['chat'],message_id=data['mid'],text=view[0],reply_markup=view[1],parse_mode=None)
    except TelegramBadRequest as ex:
        if 'message is not modified' not in str(ex).lower():await message.answer(view[0],reply_markup=view[1],parse_mode=None)


async def find_item(raw):
    u=urlsplit(raw.strip())
    if u.scheme!='https' or u.netloc.lower()!='playerok.com' or not re.fullmatch(r'/products/[^/]+/?',u.path) or u.username:raise ValueError('Нужна ссылка на товар Playerok')
    account=get_playerok_bot().account; slug=u.path.rstrip('/').split('/')[-1]
    item=await asyncio.to_thread(account.get_item,slug=slug)
    if str(getattr(getattr(item,'user',None),'id',''))!=str(account.id) or item.status!=ItemStatuses.APPROVED:raise ValueError('Нужен ваш опубликованный товар')
    return item


@router.message(Command('steamawards'))
async def open_menu(message:types.Message,state:FSMContext):
    if not authorized(message.from_user.id) or message.chat.type!='private':return
    await state.clear();v=menu_view();await message.answer(v[0],reply_markup=v[1],parse_mode=None)


@router.callback_query(F.data.startswith(P))
async def callback(cb:types.CallbackQuery,state:FSMContext):
    if not authorized(cb.from_user.id) or cb.message.chat.type!='private':return await cb.answer('Нет доступа',show_alert=True)
    a=cb.data[len(P):].split(':');op=a[0]
    try:
        c=store.config()
        if op in {'menu','cancel'}:await state.clear();view=menu_view()
        elif op=='home':
            await state.clear();await cb.answer();await edit(cb.message,('Steam Awards',InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='Главное меню',callback_data=calls.MenuNavigation(to='default').pack())]])));return
        elif op=='settings':await state.clear();view=settings_view(c)
        elif op in {'list','lots'}:await state.clear();view=list_view(c,int(a[1]),op)
        elif op=='raise':await state.clear();view=raise_view(c)
        elif op=='add':await cb.answer();return await prompt(cb,state,'item','Пришлите ссылку на опубликованный товар Playerok.')
        elif op=='key':
            if any(r.get('status') in engine.OPEN for r in store.orders().values()):raise ValueError('Сначала завершите открытые заказы')
            await cb.answer();return await prompt(cb,state,'key','Введите ключ PointsHUB. Он не отображается в меню.')
        elif op=='balance':
            client=Client(c['api_key']);price,balance=await asyncio.gather(asyncio.to_thread(client.price),asyncio.to_thread(client.balance));view=(f'Цена: {price} ₽/награда\nБаланс: {balance} ₽',kb([[('⬅️ Настройки','settings')]]))
        elif op=='done':
            with store.LOCK:c=store.config();c['auto_complete']=not c['auto_complete'];store.save_config(c)
            view=settings_view(c)
        elif op=='refund':
            if c['auto_refund']:
                with store.LOCK:c=store.config();c['auto_refund']=False;store.save_config(c)
                view=settings_view(c)
            else:view=('Включить возврат только при подтверждённой нехватке баланса до заказа?',kb([[('Подтвердить','refundyes:'+token(c))],[('Отмена','settings')]]))
        elif op=='refundyes':
            with store.LOCK:
                c=store.config()
                if token(c)!=a[1]:raise ValueError('Настройки изменились')
                c['auto_refund']=True;store.save_config(c)
            view=settings_view(c)
        elif op=='orders':
            rows=list(store.orders().items())[-12:][::-1];buttons=[[('Проверено '+k[:10],'review:'+sha256(k.encode()).hexdigest()[:20])] for k,v in rows if v.get('status') in {'MANUAL','UNCERTAIN','REFUND_UNCERTAIN'}];buttons.append([('⬅️ Настройки','settings')]);view=('Заказы\n'+'\n'.join(f'{k}: {v["status"]}'+(f' (PointsHUB #{v["order_id"]})' if v.get('order_id') else '') for k,v in rows) if rows else 'Заказов нет',kb(buttons))
        elif op=='review':view=('Закрыть ручную проверку? Нового заказа и возврата не будет.',kb([[('Подтвердить','reviewyes:'+a[1])],[('Отмена','orders')]]))
        elif op=='reviewyes':
            with store.LOCK:
                found=[(k,v) for k,v in store.orders().items() if sha256(k.encode()).hexdigest()[:20]==a[1]]
                if len(found)!=1 or found[0][1].get('status') not in {'MANUAL','UNCERTAIN','REFUND_UNCERTAIN'}:raise ValueError('Заказ изменился')
                engine.state(found[0][0],status='MANUAL_CHECKED')
            view=('Проверка закрыта',kb([[('⬅️ Заказы','orders')]]))
        elif op=='export':
            exported={**c,'api_key':'','schedule':{**c['schedule'],'enabled':False}}
            await cb.answer();await cb.message.answer_document(BufferedInputFile(json.dumps(exported,ensure_ascii=False,indent=2).encode(),filename='steamawards-config.json'));return
        elif op=='raiseoff':
            with store.LOCK:c=store.config();c['schedule']['enabled']=False;store.save_config(c)
            view=raise_view(c)
        elif op=='raiseconfirm':
            selected=[r for r in c['mappings'] if r['enabled'] and r['raise']]
            if not selected or not c['api_key'] or c['schedule']['enabled']:raise ValueError('Выберите лоты и задайте ключ')
            if any(engine.other_schedule(r['item_id']) for r in selected):raise ValueError('Отключите обычное автоподнятие и конфликтующие группы')
            view=(f'Включить платное поднятие?\nЛотов: {len(selected)}. До {c["schedule"]["daily_limit"]} ₽/день.',kb([[('Включить','raiseon:'+token(c))],[('Отмена','raise')]]))
        elif op=='raiseon':
            with store.LOCK:
                c=store.config();selected=[r for r in c['mappings'] if r['enabled'] and r['raise']]
                if token(c)!=a[1] or not selected or any(engine.other_schedule(r['item_id']) for r in selected):raise ValueError('Настройки изменились или есть конфликт')
                c['schedule']['enabled']=True;store.save_config(c)
            view=raise_view(c)
        elif op=='schedule':
            if c['schedule']['enabled']:raise ValueError('Сначала выключите расписание')
            fields={'window':'Введите окно, например 19:00–22:00','period':'Введите период от 30 сек., например 10 мин','position':'Введите порог позиции','fees':'Введите максимум за поднятие и дневной лимит, например 15 100'}
            await cb.answer();return await prompt(cb,state,'schedule',fields[a[1]],field=a[1])
        elif op in {'card','amount','limit','toggle','select','del','delyes','clearb','clearbyes'}:
            uid,mode,page=a[1],a[2],int(a[3]);row=next((x for x in c['mappings'] if x['uid']==uid),None)
            if not row:raise ValueError('Привязка удалена')
            if op in {'amount','limit'}:
                if c['schedule']['enabled']:raise ValueError('Сначала выключите расписание')
                await cb.answer();return await prompt(cb,state,op,'Введите количество наград' if op=='amount' else 'Введите максимальную цену закупки одной награды, ₽',row_id=uid,mode=mode,page=page)
            if op=='del':view=('Удалить привязку? Открытые заказы не удаляются.',kb([[('Удалить',f'delyes:{uid}:{mode}:{page}')],[('Отмена',f'card:{uid}:{mode}:{page}')]]))
            elif op=='clearb':view=('Проверьте списание в Playerok. Снять блокировку будущих поднятий?',kb([[('Проверено',f'clearbyes:{uid}:{mode}:{page}')],[('Отмена',f'card:{uid}:{mode}:{page}')]]))
            elif op=='clearbyes':
                with engine.core_raise.LOCK:
                    marker=engine.core_raise.get_state()['items'].get(row['item_id'],{})
                    if not marker.get('uncertain') or marker.get('group_id')!='steamawards-auto':raise ValueError('Статус изменился')
                    engine.core_raise.record(row['item_id'],uncertain=False,result='manual_checked')
                view=card_view(c,row,mode,page,'Проверка закрыта')
            elif op in {'toggle','select','delyes'}:
                with store.LOCK:
                    c=store.config();row=next((x for x in c['mappings'] if x['uid']==uid),None)
                    if row is None:raise ValueError('Привязка удалена')
                    if op=='toggle':
                        if not row['enabled'] and row['raise'] and c['schedule']['enabled']:raise ValueError('Выключите расписание перед включением')
                        row['enabled']=not row['enabled']
                    elif op=='select':
                        if not row['raise'] and c['schedule']['enabled']:raise ValueError('Выключите расписание перед добавлением')
                        row['raise']=not row['raise']
                    else:c['mappings'].remove(row)
                    store.save_config(c)
                view=list_view(c,page,mode) if op=='delyes' else card_view(c,row,mode,page)
            else:view=card_view(c,row,mode,page)
        else:raise ValueError('Откройте меню заново')
        await cb.answer();await edit(cb.message,view)
    except Exception as ex:
        # Never echo HTTP response bodies or key data.
        await cb.answer(str(ex) if isinstance(ex,ValueError) and not isinstance(ex,UnicodeError) else 'Не удалось выполнить действие',show_alert=True)


@router.message(Input.value,F.text)
async def input_value(message:types.Message,state:FSMContext):
    if not authorized(message.from_user.id) or message.chat.type!='private':return
    d=await state.get_data();kind=d.get('kind');raw=message.text.strip()
    if d.get('uid')!=message.from_user.id or d.get('chat')!=message.chat.id:return
    try:
        if kind=='key':
            try:await message.delete()
            except Exception:pass
            if not raw or len(raw)>256 or any(ch.isspace() for ch in raw):raise ValueError('Неверный формат ключа')
            await asyncio.to_thread(Client(raw).balance)
            with store.LOCK:
                c=store.config()
                if any(r.get('status') in engine.OPEN for r in store.orders().values()):raise ValueError('Сначала завершите открытые заказы')
                c['api_key']=raw;store.save_config(c)
            return await rerender(message,state,settings_view(c))
        if kind=='item':
            item=await find_item(raw);iid=str(item.id)
            if engine.core_raise.holdboost_claims_item(iid) or any(str(x.get('item_id'))==iid for x in engine.core_raise.holdboost_configuration().get('boost_mappings',[])):raise ValueError('Товар уже связан с HoldBoost')
            await state.update_data(kind='new_amount',item_id=iid,item_name=str(item.name));return await rerender(message,state,(f'{str(item.name)}\nВведите количество наград и лимит ₽/награду (например: 12 0.5).',kb([[('Отмена','cancel')]])),False)
        if kind=='new_amount':
            a=raw.replace(',','.').split()
            if len(a)!=2:raise ValueError('Введите количество и лимит цены')
            count=int(a[0]);limit=Decimal(a[1])
            if not 1<=count<=MAX_AWARDS or not limit.is_finite() or not 0<limit<=100000:raise ValueError('Некорректное количество или лимит')
            with store.LOCK:
                c=store.config()
                if engine.binding(c,d['item_id']):raise ValueError('Привязка уже существует')
                row={'uid':secrets.token_hex(8),'item_id':d['item_id'],'item_name':d['item_name'],'amount':count,'max_unit':float(limit),'enabled':True,'raise':False};c['mappings'].append(row);store.save_config(c)
            return await rerender(message,state,card_view(c,row,'list',0))
        if kind in {'amount','limit'}:
            with store.LOCK:
                c=store.config();row=next((x for x in c['mappings'] if x['uid']==d['row_id']),None)
                if not row or c['schedule']['enabled']:raise ValueError('Сначала выключите расписание')
                if kind=='amount':
                    count=int(raw)
                    if not 1<=count<=MAX_AWARDS:raise ValueError('Количество вне диапазона')
                    row['amount']=count
                else:
                    v=Decimal(raw.replace(',','.'))
                    if not v.is_finite() or not 0<v<=100000:raise ValueError('Некорректный лимит')
                    row['max_unit']=float(v)
                store.save_config(c)
            return await rerender(message,state,card_view(c,row,d['mode'],d['page']))
        if kind=='schedule':
            with store.LOCK:
                c=store.config();s=c['schedule'];field=d['field']
                if s['enabled']:raise ValueError('Сначала выключите расписание')
                if field=='window':s['window_start'],s['window_end']=parse_window(raw)
                elif field=='period':
                    n=parse_period(raw)
                    if n<30:raise ValueError('Минимум 30 секунд')
                    s['check_interval_seconds']=n
                elif field=='position':
                    n=int(raw)
                    if not 1<=n<=100000:raise ValueError('Некорректная позиция')
                    s['position']=n
                else:
                    fee,day=(Decimal(v.replace(',','.')) for v in raw.split())
                    if not fee.is_finite() or not day.is_finite() or not 0<fee<=day<=100000:raise ValueError('Некорректные лимиты')
                    s.update(max_fee=float(fee),daily_limit=float(day))
                store.save_config(c)
            return await rerender(message,state,raise_view(c))
        raise ValueError('Откройте меню заново')
    except Exception:
        return await rerender(message,state,('Не удалось сохранить. Проверьте ввод и повторите.',kb([[('Отмена','cancel')]])),False)
