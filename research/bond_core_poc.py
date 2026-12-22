"""Offline bond-engine proof of concept. Synthetic inputs only; no broker calls.
Run: python bond_core_poc.py
"""
from dataclasses import dataclass
from decimal import Decimal as D, ROUND_FLOOR, ROUND_CEILING
from datetime import date
import unittest

CENT = D('0.01')
def ceil_money(x): return x.quantize(CENT, rounding=ROUND_CEILING)
def floor_tick(x, tick): return (x/tick).to_integral_value(rounding=ROUND_FLOOR)*tick

@dataclass(frozen=True)
class Bond:
    isin: str
    issuer: str
    nominal: D
    accrued: D
    lot: int = 1
    tick: D = D('0.01')

@dataclass(frozen=True)
class Book:
    bid: D
    ask: D
    age_seconds: int = 0
    open: bool = True

def clean(bond, quote_pct): return bond.nominal * quote_pct / 100

def cost(bond, quote_pct, lots, fee_rate):
    if lots < 0 or fee_rate < 0 or quote_pct <= 0 or bond.nominal <= 0 or bond.accrued < 0 or bond.lot < 1:
        raise ValueError('invalid inputs')
    # Synthetic conservative fee on dirty consideration; actual tariff must be plugged in.
    if not lots: return D(0)
    amount = ceil_money((clean(bond, quote_pct) + bond.accrued)*bond.lot*lots)
    return amount + ceil_money(amount*fee_rate)

def max_lots(bond, price, budget, fee_rate):
    if budget <= 0: return 0
    one = cost(bond, price, 1, fee_rate)
    # Use exact gross cost rather than multiplying a rounded per-lot fee.
    lo, hi = 0, int(budget / ((clean(bond,price)+bond.accrued)*bond.lot)) + 1
    while hi-lo>1:
        mid=(lo+hi)//2
        if cost(bond,price,mid,fee_rate)<=budget: lo=mid
        else: hi=mid
    return lo

def limit_price(book, tick, cap, max_age=30, max_spread=D('0.02')):
    if not book.open or book.age_seconds<0 or book.age_seconds>max_age or not 0<book.bid<book.ask or tick<=0:
        return None
    if (book.ask-book.bid)/((book.ask+book.bid)/2)>max_spread: return None
    price = floor_tick(min(book.bid+tick, cap, book.ask-tick),tick)
    return price if book.bid < price < book.ask else None

def xirr(cost_today, settlement, flows):
    # ACT/365 scenario, one outflow and known positive future flows; not exchange replication.
    if cost_today<=0 or not flows or any(d<=settlement or v<=0 for d,v in flows): raise ValueError('unknown or invalid future flows')
    def npv(r): return sum(float(v)/(1+r)**((d-settlement).days/365) for d,v in flows)-float(cost_today)
    lo,hi=-0.99,10.0
    if npv(lo)<0 or npv(hi)>0: raise ValueError('root out of bounds')
    for _ in range(100):
        mid=(lo+hi)/2
        if npv(mid)>0: lo=mid
        else: hi=mid
    return (lo+hi)/2

def budget_for_buy(settled_cash, unreflected_locks, reserve, issuer_room, deficit):
    # Locks only if not already deducted by broker; no margin/unsettled receipts.
    return max(D(0), min(settled_cash-unreflected_locks-reserve,issuer_room,deficit))

def offer_state(today, start, broker_deadline, confirmed=False):
    if confirmed: return 'CONFIRMED'
    if broker_deadline is None: return 'VERIFY_DEADLINE'
    if today>broker_deadline: return 'MISSED_OR_VERIFY'
    if start is not None and today>=start: return 'ACTION_REQUIRED'
    if (broker_deadline-today).days<=14: return 'URGENT'
    return 'MONITOR'

class MockLedger:
    def __init__(self): self.events=set(); self.orders={}
    def credit(self,event_id,amount):
        if event_id in self.events: return D(0)
        self.events.add(event_id); return amount
    def submit(self,key):
        if key in self.orders: return False
        self.orders[key]='UNKNOWN'; return True
    def can_replace(self,key): return self.orders.get(key) in ('CANCELLED','REJECTED','FILLED')

class Proof(unittest.TestCase):
    def setUp(self): self.b=Bond('SYNTH','A',D(700),D(8))
    def test_amortized_nominal(self): self.assertEqual(clean(self.b,D('98.4')),D('688.8'))
    def test_dirty_and_fee(self): self.assertEqual(cost(self.b,D('98.4'),7,D('.001')),D('4882.48'))
    def test_budget(self): self.assertEqual(max_lots(self.b,D('98.4'),D(5000),D('.001')),7)
    def test_thousand_not_enough(self): self.assertEqual(max_lots(Bond('X','A',D(1000),D(25)),D(100),D(1000),D('.001')),0)
    def test_multiunit_lot(self): self.assertEqual(max_lots(Bond('X','A',D(1000),D(0),10),D(100),D(9999),D(0)),0)
    def test_passive_price(self): self.assertEqual(limit_price(Book(D('98.4'),D('99.1')),D('.01'),D(99)),D('98.41'))
    def test_wide_spread(self): self.assertIsNone(limit_price(Book(D(95),D(100)),D('.01'),D(100)))
    def test_stale(self): self.assertIsNone(limit_price(Book(D(98),D(99),31),D('.01'),D(100)))
    def test_one_tick(self): self.assertIsNone(limit_price(Book(D(98),D('98.01')),D('.01'),D(100)))
    def test_closed(self): self.assertIsNone(limit_price(Book(D(98),D(99),open=False),D('.01'),D(100)))
    def test_issuer_limit(self): self.assertEqual(budget_for_buy(D(5000),D(500),D(1000),D(2500),D(4000)),D(2500))
    def test_reserved_cash(self): self.assertEqual(budget_for_buy(D(5000),D(4000),D(2000),D(5000),D(5000)),D(0))
    def test_yield(self): self.assertAlmostEqual(xirr(D(1000),date(2027,1,1),[(date(2028,1,1),D(1100))]),.1,places=9)
    def test_amortizing_yield(self): self.assertAlmostEqual(xirr(D(1000),date(2027,1,1),[(date(2028,1,1),D(600)),(date(2028,12,31),D(550))]),.1,places=9)
    def test_unknown_yield(self):
        with self.assertRaises(ValueError): xirr(D(1000),date(2027,1,1),[])
    def test_offer(self): self.assertEqual(offer_state(date(2027,1,5),date(2027,1,3),date(2027,1,8)),'ACTION_REQUIRED')
    def test_unknown_deadline(self): self.assertEqual(offer_state(date(2027,1,5),None,None),'VERIFY_DEADLINE')
    def test_duplicate_credit(self):
        l=MockLedger(); self.assertEqual(l.credit('C1',D(500)),D(500)); self.assertEqual(l.credit('C1',D(500)),D(0))
    def test_unknown_order(self):
        l=MockLedger(); self.assertTrue(l.submit('K')); self.assertFalse(l.submit('K')); self.assertFalse(l.can_replace('K'))

if __name__=='__main__': unittest.main(verbosity=2)
