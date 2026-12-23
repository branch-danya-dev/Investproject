export const agencies: Record<string, string> = { acra: 'АКРА', expert: 'Эксперт РА', ncr: 'НКР', nra: 'НРА' };
export const grades = ['AAA', 'AA+', 'AA', 'AA-', 'A+', 'A', 'A-', 'BBB+', 'BBB', 'BBB-',
  'BB+', 'BB', 'BB-', 'B+', 'B', 'B-', 'CCC', 'CC', 'C'];
export function gradeLabel(agency: string, grade: string) {
  return ({ acra: grade + '(RU)', expert: 'ru' + grade, ncr: grade + '.ru', nra: grade + '|ru|' })[agency];
}
export type CorporateInputs = {
  agency: string; grade: string; turnover: string; depth: string; spread: string; cap: string; exclude?: string;
};
export const blankLimits: CorporateInputs = { agency: '', grade: '', turnover: '', depth: '', spread: '', cap: '' };

function corporateLimits(input: CorporateInputs) {
  const money = (s: string) => s.trim().replace(/[ \u00a0\u202f]/g, '').replace(',', '.');
  const cap = money(input.cap), turnover = money(input.turnover), spread = input.spread.trim().replace(',', '.');
  const excluded = [...new Set((input.exclude || '').split(/[,;\s]+/).filter(Boolean))];
  if (excluded.length > 100 || excluded.some(inn => !/^\d{10}$/.test(inn)))
    throw Error('Укажите до 100 ИНН эмитентов по 10 цифр, разделяя их запятой.');
  if (!Object.hasOwn(agencies, input.agency) || !grades.includes(input.grade))
    throw Error('Выберите агентство и минимальный рейтинг выпуска.');
  if (!/^\d{1,15}(\.\d{1,2})?$/.test(cap) || !/[1-9]/.test(cap)) throw Error('Укажите положительный лимит на эмитента.');
  if (!/^\d{1,15}(\.\d{1,2})?$/.test(turnover)) throw Error('Укажите минимальный оборот в рублях.');
  if (!/^[1-9]\d{0,8}$|^1000000000$/.test(input.depth)) throw Error('Объём задаётся целым числом лотов от одного.');
  if (!/^(?:\d{1,2}|1\d\d)(?:\.\d{1,8})?$|^200(?:\.0{1,8})?$/.test(spread) || !/[1-9]/.test(spread))
    throw Error('Укажите положительный спред до 200%.');
  return { agency: input.agency, minimum_rating: input.grade, min_turnover: turnover,
    min_depth: Number(input.depth), max_spread_pct: spread, issuer_cap: cap,
    ...(excluded.length ? { excluded_inns: excluded } : {}) };
}

// Show an upper bound at the precision of the user's filter. A fraction above the limit stays visible.
export function spreadLabel(value: string) {
  const [whole, fraction = ''] = value.split('.');
  const more = /[1-9]/.test(fraction.slice(8));
  const units = BigInt(whole + fraction.padEnd(8, '0').slice(0, 8)) + (more ? 1n : 0n);
  const digits = String(units).padStart(9, '0');
  const tail = digits.slice(-8).replace(/0+$/, '');
  return (more ? '< ' : '') + digits.slice(0, -8) + (tail ? ',' + tail : '') + '%';
}

export type SelectionInputs = {
  budget: string; maturity: string; minimum: string; goal: string; fee: string;
  corporate?: CorporateInputs;
};

export function criteria(input: SelectionInputs, page: number) {
  const num = (s: string) => s.trim().replace(',', '.');
  const budget = num(input.budget).replace(/[ \u00a0\u202f]/g, '');
  const minimum = num(input.minimum), fee = num(input.fee);
  if (!/^\d{1,15}(\.\d{1,2})?$/.test(budget) || !/[1-9]/.test(budget))
    throw Error('Введите положительный бюджет с точностью до копейки.');
  if (!/^\d{4}-\d{2}-\d{2}$/.test(input.maturity)) throw Error('Укажите дату погашения.');
  if (!/^-?\d{1,3}(\.\d{1,8})?$/.test(minimum)) throw Error('Задайте минимальную доходность в процентах.');
  if (fee && !/^\d{1,3}(\.\d{1,8})?$/.test(fee)) throw Error('Проверьте ставку комиссии.');
  if (input.goal !== 'yield' && input.goal !== 'maturity') throw Error('Выберите цель сравнения.');
  return { budget, maturity_by: input.maturity, min_annual_pct: minimum, goal: input.goal, fee_pct: fee || null, page,
    ...(input.corporate ? { corporate: corporateLimits(input.corporate) } : {}) };
}

export function remainingSeconds(expires: string, time: number) {
  return Math.max(0, Math.floor((Date.parse(expires) - time) / 1000)) || 0;
}

const messages: Record<string, string> = {
  turnover_unavailable: 'Нет актуальных данных об обороте TQCB за сегодня. Проверьте время торгов.',
  market_terms: 'Нет подтверждённых торгов, стандартного лота или условий до погашения без оферт и опционов.',
  turnover: 'Оборот за день ниже порога.',
  issuer_unknown: 'По позициям нельзя надёжно оценить вложения в эмитента. Проверьте режимы расчётов, блокировки и котировки.',
  issuer_limit: 'На один лот не хватает лимита на эмитента.',
  issuer_excluded: 'Эмитент исключён по вашему списку ИНН.',
  rating_no_result: 'ЦБ вернул ошибку поиска по этому ISIN. Наличие рейтинга не установлено.',
  rating_missing: 'В базе ЦБ нет рейтинга выпуска от выбранного агентства.',
  rating_unavailable: 'База рейтингов ЦБ недоступна или формат ответа изменился.',
  rating_manual: 'ЦБ ограничил запросы. Автоматический поиск приостановлен на 15 минут.',
  rating_identity: 'Не подтверждены ISIN, эмитент или вид ценной бумаги.',
  rating_incomplete: 'Не удалось проверить всю историю рейтинга выпуска.',
  rating_unverified: 'Действие агентства или шкала рейтинга неоднозначны.',
  rating_old: 'Рейтинговое действие опубликовано более 365 дней назад.',
  rating_withdrawn: 'Последнее действие агентства — отзыв рейтинга.',
  below_rating: 'Рейтинг выпуска ниже порога.',
  spread: 'Спред превышает заданный предел.',
  depth: 'Недостаточно лотов на лучшей цене покупки или продажи.',
  no_bid: 'В стакане БКС нет подтверждённой цены покупателя.',
  invalid_limits: 'Проверьте будущую дату погашения, бюджет, доходность и комиссию.',
  registry: 'Дождитесь обновления реестра MOEX. При сбое обновите реестр в справочнике.',
  positions: 'Дождитесь подтверждения позиций в БКС и повторите подбор.',
  page_changed: 'Состав выпусков изменился. Запустите сравнение с первой группы.',
  unknown_fee: 'Подтвердите тариф в портфеле или задайте ставку комиссии для расчёта.',
  held: 'Есть позиция, блокировка или неподтверждённый остаток по выпуску.',
  missing_maturity: 'Биржа не указала дату погашения.',
  maturity_conflict: 'Не удалось сверить дату погашения с реестром.',
  identity: 'В графике платежей указан другой ISIN.',
  offer: 'Есть оферта, её условия требуют проверки.',
  inactive_instrument: 'Активность выпуска не подтверждена.',
  over_budget: 'На один лот с НКД и комиссией не хватает бюджета.',
  below_minimum: 'Доходность ниже заданного минимума.',
  broker_disabled: 'Подключение БКС отключено.',
  stale_book: 'Стакан БКС устарел.',
  empty_book: 'Нет предложений продавцов.',
  invalid_book: 'В стакане противоречивые цены.',
  book_unavailable: 'Не удалось получить стакан БКС.',
  book_units_unverified: 'Единицы объёма для такого лота не проверены.',
  trading_unconfirmed: 'Торги или свежесть котировки не подтверждены.',
  stale_spec: 'Характеристики выпуска устарели.',
  stale_settlement: 'Нет актуальной даты расчётов.',
  unsupported_currency: 'Нужны рублёвый номинал и расчёты в рублях.',
  missing_terms: 'Нет всех параметров для расчёта покупки.',
  incomplete_schedule: 'График выплат неполный.',
  unknown_amount: 'Суммы будущих выплат известны не полностью.',
  invalid_principal: 'Не удалось сверить возврат номинала.',
  coupon_gap: 'В графике купонов есть пропуски.',
  expired: 'Цены устарели. Запустите сравнение ещё раз.',
};

export const reasonLabel = (reason: string) => messages[reason] || 'Недостаточно проверенных данных для расчёта.';
