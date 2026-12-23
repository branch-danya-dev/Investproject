from datetime import date, timedelta
from decimal import Decimal as D, localcontext

import pytest

from app.bonds.returns import xirr

START = date(2027, 1, 1)


def test_xirr_microsoft_irregular_schedule():
    # https://support.microsoft.com/en-us/excel/functions/xirr-function
    flows = [(date(2008, 3, 1), D(2750)), (date(2008, 10, 30), D(4250)),
             (date(2009, 2, 15), D(3250)), (date(2009, 4, 1), D(2750))]
    start = date(2008, 1, 1)
    actual = xirr(D(10000), start, flows)
    # Excel publishes an iterative approximation. Check the displayed value and
    # independently discount every receipt at the unrounded rate.
    assert (actual * 100).quantize(D("0.01")) == D("37.34")
    with localcontext() as ctx:
        ctx.prec = 50
        pv = sum(cash / (1 + actual) ** (D((d - start).days) / 365) for d, cash in flows)
        assert abs(pv - 10000) < D("1e-20")


@pytest.mark.parametrize("cash, rate", [("1100", "0.1"), ("1000", "0"), ("800", "-0.2"), ("1", "-0.999")])
def test_one_year_can_produce_gain_break_even_or_loss(cash, rate):
    actual = xirr(D(1000), START, [(START + timedelta(days=365), D(cash))])
    assert abs(actual - D(rate)) < D("1e-22")


def test_amortization_timing_and_same_day_coupon():
    first = START + timedelta(days=365)
    end = START + timedelta(days=730)
    flows = [(end, D(500)), (first, D(100)), (end, D(50)), (first, D(500))]
    early = xirr(D(1000), START, flows)
    assert abs(early - D("0.10")) < D("1e-22")
    assert xirr(D(1000), START, [(first, D(600)), (end, D(550))]) == early
    assert xirr(D(1000), START, [(first, D(100)), (end, D(1050))]) < early


@pytest.mark.parametrize("flows", [
    [], [(START, D(100))], [(START - timedelta(days=1), D(10))],
    [(date(2029, 1, 1), D(-2))], [(date(2029, 1, 1), D(0))],
    [(date(2029, 1, 1), D("NaN"))], [(date(2029, 1, 1), None)],
])
def test_never_solve_for_invalid_payments(flows):
    with pytest.raises(ValueError):
        xirr(D(1000), START, flows)
