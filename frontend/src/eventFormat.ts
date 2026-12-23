export type OfferWindow = 'upcoming' | 'open' | 'last_day' | 'closed' | 'unknown' | 'invalid';
export const comparisons = {
  earlier: 'БКС заканчивает раньше',
  same: 'Даты совпадают',
  later: 'MOEX заканчивает раньше',
  different_start: 'Разное начало сбора',
  missing: 'Нет такой даты на MOEX',
  ambiguous: 'Требуется сверка выпуска',
  incomplete: 'Нет полного окна MOEX',
};
export type Collection = {
  isin: string; date: string; start: string; end: string;
  moex_start?: string; moex_end?: string; comparison: keyof typeof comparisons;
};
export type BcsCalendar = { checked_at: string; fresh: boolean; events: Collection[] };
export type BondEvent = {
  secid: string; isin: string; name: string; board: string; date: string;
  source: 'offers' | 'OFFERDATE' | 'MATDATE' | 'amortizations';
  next_date: string; days_left: number; reminder: boolean;
} & ({ kind: 'redemption' | 'amortization' } | {
  kind: 'offer'; window_start: string | null; window_end: string | null; window_status: OfferWindow;
  broker_deadline: null; participation: 'unconfirmed'; offer_type: string | null;
  bcs_window?: Collection; check_bcs?: boolean;
});
export type CalendarData = {
  as_of: string; reminder_days: number; events: BondEvent[];
  notices: { secid: string; board: string; codes: string[] }[];
};

export const dateLabel = (iso: string | null) => iso ? iso.split('-').reverse().join('.') : 'Нет даты';

export function milestone(entry: BondEvent) {
  if (entry.kind !== 'offer') return '';
  if (entry.bcs_window?.end === entry.next_date) return 'Конец сбора БКС';
  if (entry.window_status === 'upcoming') return 'Начало окна MOEX';
  if (entry.window_status === 'open' || entry.window_status === 'last_day') return 'Конец окна MOEX';
  if (entry.next_date === entry.date) return 'Дата оферты';
  return entry.next_date === entry.window_start ? 'Начало окна MOEX' : 'Конец окна MOEX';
}

export function remaining(days: number) {
  if (!days) return 'Сегодня';
  if (days === 1) return 'Завтра';
  const unit = days % 100 >= 11 && days % 100 <= 14 ? 'дней' :
    days % 10 === 1 ? 'день' : [2, 3, 4].includes(days % 10) ? 'дня' : 'дней';
  return 'Через ' + days + ' ' + unit;
}

export function windowLabel(start: string | null, end: string | null, status: OfferWindow) {
  if (status === 'invalid') return 'Даты требуют сверки';
  if (!start && !end) return 'Не опубликовано';
  return dateLabel(start) + ' — ' + dateLabel(end);
}

export const windowText: Record<OfferWindow, string> = {
  upcoming: 'Период подачи по данным MOEX ещё не начался',
  open: 'Идёт период по данным MOEX',
  last_day: 'Сегодня последний день по данным MOEX',
  closed: 'Период по данным MOEX завершён',
  unknown: 'Полные даты окна неизвестны',
  invalid: 'Даты в графике противоречат друг другу',
};
