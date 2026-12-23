import test from 'node:test';
import assert from 'node:assert/strict';
import { comparisons, dateLabel, milestone, remaining, windowLabel, windowText } from '../.test-build/eventFormat.js';

test('broker collection and MOEX calendar keep their own labels', () => {
  const entry = { kind: 'offer', window_status: 'open', next_date: '2027-01-04',
    window_end: '2027-01-08', bcs_window: { end: '2027-01-04' } };
  assert.equal(milestone(entry), 'Конец сбора БКС');
  assert.equal(milestone({ ...entry, bcs_window: { end: '2027-01-09' }, next_date: entry.window_end }), 'Конец окна MOEX');
  assert.equal(milestone({ ...entry, kind: 'redemption' }), '');
  assert.match(comparisons.missing, /Нет такой даты/);
  assert.match(comparisons.earlier, /БКС/);
});

test('calendar uses server dates without local timezone shifts', () => {
  assert.equal(dateLabel('2027-01-01'), '01.01.2027');
  assert.equal(remaining(0), 'Сегодня');
  assert.equal(remaining(1), 'Завтра');
  assert.equal(remaining(3), 'Через 3 дня');
  assert.equal(remaining(11), 'Через 11 дней');
  assert.equal(remaining(21), 'Через 21 день');
});

test('missing and conflicting dates do not become confirmed windows', () => {
  assert.equal(windowLabel(null, null, 'unknown'), 'Не опубликовано');
  assert.equal(windowLabel(null, '2027-01-03', 'unknown'), 'Нет даты — 03.01.2027');
  assert.equal(windowLabel(null, null, 'invalid'), 'Даты требуют сверки');
  assert.match(windowText.last_day, /MOEX/);
});
