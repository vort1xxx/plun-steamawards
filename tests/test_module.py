import os,sys,unittest,tempfile,asyncio,importlib.util
from pathlib import Path
from types import ModuleType,SimpleNamespace as NS
from unittest.mock import Mock,AsyncMock,patch
from decimal import Decimal
from datetime import datetime

CORE=Path(os.environ.get('FLOW_ROOT',Path(__file__).resolve().parents[2]/'flow-short-ui')).resolve()
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))

def mod(name,path=None,**attrs):
    m=ModuleType(name);m.__dict__.update(attrs)
    if path:m.__path__=[str(path)]
    sys.modules[name]=m;return m

mod('playerokapi',CORE/'playerokapi');mod('core',CORE/'core');mod('plbot',CORE/'plbot');mod('tgbot',CORE/'tgbot')
settings=Mock();settings.get.return_value={'telegram':{'bot':{'signed_users':[1]}}}
mod('settings',Settings=settings);mod('plbot.playerokbot',get_playerok_bot=lambda:None);mod('tgbot.telegrambot',get_telegram_bot=lambda:None,get_telegram_bot_loop=lambda:None)
from aiogram.filters.callback_data import CallbackData
class MenuNavigation(CallbackData,prefix='mennav'):to:str
mod('tgbot.callback_datas',MenuNavigation=MenuNavigation)
from steamawards_module import api,storage,engine,menu,PLAYEROK_EVENT_HANDLERS,BOT_EVENT_HANDLERS,TELEGRAM_BOT_ROUTERS
from playerokapi.enums import ItemDealDirections as D,ItemDealStatuses as S,ItemStatuses as I,PriorityTypes as P,EventTypes
from core.autobump_groups import storage as cs
from datetime import timezone,timedelta

class ApiTest(unittest.TestCase):
    def test_targets(self):
        for raw in ['76561198000000000','https://steamcommunity.com/id/test','steamcommunity.com/sharedfiles/filedetails/?id=123','https://steamcommunity.com/profiles/76561198000000000/recommended/123']:
            with self.subTest(raw=raw): self.assertIsNotNone(api.normalize_target(raw))
        for raw in ['https://steamcommunity.com.evil/id/test','https://evil.com/steamcommunity.com/id/test','https://steamcommunity.com@evil.com/id/test','https://steamcommunity.com/id/test?token=x','https://steamcommunity.com:443/id/test','http://steamcommunity.com/id/test','https://steamcommunity.com/sharedfiles/filedetails/?id=2&token=x','https://steamcommunity.com/id/test#secret']:
            with self.subTest(raw=raw):self.assertIsNone(api.normalize_target(raw))
        self.assertIsNone(api.extract_target('https://steamcommunity.com/id/a https://steamcommunity.com/id/b'))
    def test_endpoints(self):
        session=Mock();session.request.return_value=NS(status_code=200,json=lambda:{'success':True,'price':.5})
        c=api.Client('test-key',session);self.assertEqual(c.price(),Decimal('0.5'));self.assertEqual(session.request.call_args.args,('GET',api.BASE+'/api/price'));self.assertFalse(session.request.call_args.kwargs['allow_redirects']);self.assertIsNone(session.request.call_args.kwargs['json'])
        session.request.return_value=NS(status_code=200,json=lambda:{'success':True,'balance':30});self.assertEqual(c.balance(),30);self.assertEqual(session.request.call_args.kwargs['json'],{'api_key':'test-key'})
        session.request.return_value=NS(status_code=200,json=lambda:{'success':True,'order_id':11});c.buy(12,'https://steamcommunity.com/id/test');self.assertEqual(session.request.call_args.kwargs['json'],{'api_key':'test-key','awards_count':12,'steam_link':'https://steamcommunity.com/id/test'})
        c.status(11);self.assertEqual(session.request.call_args.kwargs['json'],{'api_key':'test-key','order_id':11})
        session.request.return_value=NS(status_code=302,json=lambda:{});self.assertRaises(api.ApiError,c.buy,12,'https://steamcommunity.com/id/test')
    def test_completion(self):
        p=dict(status='Completed',total_awards=12,delivered_awards=12,remaining_awards=0,refunded_awards=0)
        self.assertTrue(api.completed(p,12))
        for k,v in [('status','delivering'),('delivered_awards',11),('refunded_awards',1),('remaining_awards',1),('total_awards',13),('remaining_awards',False)]:self.assertFalse(api.completed({**p,k:v},12))

class EngineTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.addCleanup(engine.ACTIVE.clear);engine.ACTIVE.set()
        for p in (patch.object(storage,'ROOT',Path(self.tmp.name)/'module'),patch.object(cs,'ROOT',Path(self.tmp.name)/'core'),patch.object(engine,'notify'),patch.object(engine,'message')):p.start();self.addCleanup(p.stop)
        self.b=Mock();self.b.account.id='seller';self.b.account.get_deal.return_value=self.deal()
        self.c=storage.config();self.c['api_key']='test-key';self.r={'uid':'test','item_id':'item','item_name':'12 awards','amount':12,'max_unit':.5,'raise':True,'enabled':True};self.c['mappings']=[self.r];storage.save_config(self.c)
        self.client=Mock();self.client.price.return_value=Decimal('.5');self.client.balance.return_value=Decimal('100');self.client.buy.return_value={'success':True,'order_id':12,'total':6};self.client.status.return_value=dict(status='completed',total_awards=12,delivered_awards=12,remaining_awards=0,refunded_awards=0)
        self.b.account.update_deal.side_effect=lambda did,s:NS(id=did,status=s)
        self.b.account.get_item.return_value=NS(id='item',user=NS(id='seller'),status=I.APPROVED,priority=P.PREMIUM,sequence=30,raw_price=200)
        self.b.account.get_item_priority_statuses.return_value=[NS(id='prem',type=P.PREMIUM,price=5)]
        self.b.account.increase_item_priority_status.return_value=NS(id='item')
    def deal(self,**kw):return NS(**{**dict(id='deal',direction=D.OUT,status=S.PAID,has_problem=False,item=NS(id='item',name='12 awards'),user=NS(id='buyer'),comment_from_buyer='https://steamcommunity.com/id/test'),**kw})
    def event(self,d=None):return NS(deal=d or self.deal(),chat=NS(id='chat'))
    def accept(self):asyncio.run(engine.on_new_deal(self.b,self.event()))
    def fulfill(self):engine.fulfill(self.b,'deal',storage.orders()['deal'],self.client,storage.config())
    def test_paid_flow_exact_once(self):
        self.accept();self.accept();self.assertEqual(len(storage.orders()),1);self.fulfill();self.assertEqual(storage.orders()['deal']['status'],'DELIVERING');self.fulfill();self.assertEqual(storage.orders()['deal']['status'],'FULFILLED');self.fulfill();self.assertEqual(storage.orders()['deal']['status'],'DONE');self.fulfill();self.client.buy.assert_called_once_with(12,'https://steamcommunity.com/id/test');self.b.account.update_deal.assert_called_once_with('deal',S.SENT)
    def test_unknown_purchase(self):
        self.accept();self.client.buy.side_effect=api.ApiError('lost');self.fulfill();self.assertEqual(storage.orders()['deal']['status'],'UNCERTAIN');self.fulfill();self.client.buy.assert_called_once();self.b.account.update_deal.assert_not_called()
    def test_partial_never_complete(self):
        self.accept();self.fulfill();self.client.status.return_value.update(status='partial',delivered_awards=10,remaining_awards=2);self.fulfill();self.assertEqual(storage.orders()['deal']['status'],'MANUAL');self.b.account.update_deal.assert_not_called()
    def test_no_purchase_if_price_changes(self):
        self.accept();self.client.price.return_value=Decimal('.6');self.fulfill();self.client.buy.assert_not_called();self.assertEqual(storage.orders()['deal']['status'],'MANUAL')
    def test_no_purchase_if_low_balance(self):
        self.accept();self.client.balance.return_value=Decimal('1');self.fulfill();self.client.buy.assert_not_called();self.b.account.update_deal.assert_not_called()
    def test_confirmed_refund_only(self):
        self.accept();self.client.balance.return_value=Decimal('1');self.c['auto_refund']=True;storage.save_config(self.c);self.fulfill();self.client.buy.assert_not_called();self.b.account.update_deal.assert_called_once_with('deal',S.ROLLED_BACK);self.assertEqual(storage.orders()['deal']['status'],'ROLLED_BACK')
    def test_incoming_not_fulfilled(self):
        asyncio.run(engine.on_new_deal(self.b,self.event(self.deal(direction=D.IN))));self.assertEqual(storage.orders(),{})
    def test_disabled_not_fulfilled(self):
        self.r['enabled']=False;storage.save_config(self.c);self.accept();self.assertEqual(storage.orders()['deal']['status'],'SKIPPED_DISABLED');self.fulfill();self.client.buy.assert_not_called()
    def test_refund_before_buy(self):
        self.accept();asyncio.run(engine.on_rolled_back(self.b,self.event()));self.fulfill();self.client.buy.assert_not_called()
    def test_wait_for_buyer_not_random_sender(self):
        d=self.deal(comment_from_buyer='');self.b.account.get_deal.return_value=d;asyncio.run(engine.on_new_deal(self.b,self.event(d)));self.assertEqual(storage.orders()['deal']['status'],'WAIT_TARGET')
        for uid,expected in [('stranger','WAIT_TARGET'),('buyer','READY')]:
            asyncio.run(engine.on_new_message(self.b,NS(message=NS(user=NS(id=uid),text='https://steamcommunity.com/id/buyer'),chat=NS(id='chat'))));self.assertEqual(storage.orders()['deal']['status'],expected)
    def schedule(self,**changes):self.c['schedule'].update(enabled=True,**changes);storage.save_config(self.c)
    def tick(self,t='19:10:00'):engine.bump_tick(self.b,self.client,storage.config(),datetime.fromisoformat('2026-12-27T'+t).replace(tzinfo=timezone(timedelta(hours=2))).timestamp())
    def test_raise(self):
        self.schedule();self.tick();self.b.account.increase_item_priority_status.assert_called_once_with('item','prem');self.tick();self.b.account.increase_item_priority_status.assert_called_once();self.assertEqual(engine.raised_status('item'),'Поднят')
    def test_outside_window(self):self.schedule();self.tick('18:59:59');self.b.account.increase_item_priority_status.assert_not_called()
    def test_disabled_raise(self):self.r['enabled']=False;self.schedule();self.tick();self.b.account.increase_item_priority_status.assert_not_called()
    def test_low_balance_raise(self):self.schedule();self.client.balance.return_value=Decimal('1');self.tick();self.b.account.increase_item_priority_status.assert_not_called()
    def test_cap_raise(self):self.schedule(max_fee=4);self.tick();self.b.account.increase_item_priority_status.assert_not_called()
    def test_raise_unknown_no_retry(self):
        self.schedule();self.b.account.increase_item_priority_status.side_effect=RuntimeError();self.tick();self.tick('20:05:00');self.b.account.increase_item_priority_status.assert_called_once();self.assertTrue(cs.get_state()['items']['item']['uncertain'])
    def test_builtin_conflict(self):
        self.schedule();settings.get.return_value={'playerok':{'auto_bump_items':{'enabled':True}}}
        try:self.tick();self.b.account.increase_item_priority_status.assert_not_called()
        finally:settings.get.return_value={'telegram':{'bot':{'signed_users':[1]}}}
    def test_group_conflict(self):
        self.schedule();cs.save_config({'enabled':True,'groups':[{'id':'123456789abc','name':'Steam','enabled':True,'window_start':'19:00','window_end':'22:00','position':20,'check_interval_seconds':60,'items':[{'id':'item','name':'X'}]}]});self.tick();self.b.account.increase_item_priority_status.assert_not_called()
    def test_unknown_position(self):self.schedule();self.b.account.get_item.return_value.sequence=None;self.tick();self.b.account.increase_item_priority_status.assert_not_called()
    def test_menu_short(self):
        text,markup=menu.list_view(storage.config(),0);self.assertIn('Мои привязки',text);self.assertEqual(markup.inline_keyboard[0][0].text,'🟢 12 awards');self.assertIn(EventTypes.NEW_DEAL,PLAYEROK_EVENT_HANDLERS);self.assertIn('ON_MODULE_ENABLED',BOT_EVENT_HANDLERS);self.assertEqual(TELEGRAM_BOT_ROUTERS,[menu.router])

if __name__=='__main__':unittest.main()

# Exercise real aiogram registration and dispatch without Telegram network.
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.methods import AnswerCallbackQuery, DeleteMessage
from aiogram.types import Message,Update,Chat,User,CallbackQuery,MessageEntity
class FakeSession(BaseSession):
    def __init__(self):super().__init__();self.calls=[]
    async def close(self):pass
    async def make_request(self,bot,method,timeout=None):
        self.calls.append(method)
        if isinstance(method,(AnswerCallbackQuery,DeleteMessage)):return True
        return Message(message_id=getattr(method,'message_id',None) or 100,date=1,chat=Chat(id=1,type='private'),from_user=User(id=bot.id,first_name='Testbot',is_bot=True),text=getattr(method,'text',None),reply_markup=getattr(method,'reply_markup',None))
    async def stream_content(self,*a,**kw):yield b''

class RouterTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.patches=[patch.object(storage,'ROOT',Path(self.temp.name)/'module'),patch.object(cs,'ROOT',Path(self.temp.name)/'core')]
        for p in self.patches:p.start();self.addCleanup(p.stop)
        self.session=FakeSession();self.bot=Bot(token='123456:fake',session=self.session);self.dp=Dispatcher();self.dp.include_router(menu.router)
        self.addAsyncCleanup(self.bot.session.close)
    async def asyncTearDown(self):self.dp.sub_routers.remove(menu.router);menu.router._parent_router=None
    async def command(self,uid):
        msg=Message(message_id=1,date=1,chat=Chat(id=1,type='private'),from_user=User(id=uid,first_name='User',is_bot=False),text='/steamawards',entities=[MessageEntity(type='bot_command',offset=0,length=12)])
        await self.dp.feed_update(self.bot,Update(update_id=1,message=msg))
    async def click(self,data,uid=1):
        msg=Message(message_id=100,date=1,chat=Chat(id=1,type='private'),from_user=User(id=self.bot.id,first_name='Bot',is_bot=True))
        cb=CallbackQuery(id='1',from_user=User(id=uid,first_name='U',is_bot=False),chat_instance='1',message=msg,data=data)
        await self.dp.feed_update(self.bot,Update(update_id=2,callback_query=cb))
    async def test_admin_command_and_callbacks(self):
        await self.command(1);self.assertEqual(self.session.calls[-1].text,'🎖 Steam Awards')
        await self.click('saw:raise');self.assertIn('Автоподнятие',self.session.calls[-1].text)
        await self.click('saw:raiseconfirm');self.assertTrue(self.session.calls[-1].show_alert);self.assertFalse(storage.config()['schedule']['enabled'])
    async def test_unauthorized_callback(self):
        await self.click('saw:done',uid=2);self.assertEqual(self.session.calls[-1].text,'Нет доступа');self.assertTrue(storage.config()['auto_complete'])
