export const agencies: Record<string, string> = { acra: 'АКРА', expert: 'Эксперт РА', ncr: 'НКР', nra: 'НРА' };
export const grades = ['AAA', 'AA+', 'AA', 'AA-', 'A+', 'A', 'A-', 'BBB+', 'BBB', 'BBB-',
  'BB+', 'BB', 'BB-', 'B+', 'B', 'B-', 'CCC', 'CC', 'C'];
export function gradeLabel(agency: string, grade: string) {
  return ({ acra: grade + '(RU)', expert: 'ru' + grade, ncr: grade + '.ru', nra: grade + '|ru|' })[agency];
}
export type GroupInputs = { name: string; members: string; cap: string };
export type CorporateInputs = {
  agency: string; grade: string; turnover: string; depth: string; spread: string; cap: string; exclude?: string;
  groups?: GroupInputs[];
};
export const blankLimits: CorporateInputs = { agency: '', grade: '', turnover: '', depth: '', spread: '', cap: '' };

export function memberIds(text: string) {
  return text.split(/[,;\s]+/).filter(Boolean);
}

function corporateLimits(input: CorporateInputs) {
  const money = (s: string) => s.trim().replace(/[ \u00a0\u202f]/g, '').replace(',', '.');
  const cap = money(input.cap), turnover = money(input.turnover), spread = input.spread.trim().replace(',', '.');
  const excluded = [...new Set(memberIds(input.exclude || ''))];
  const groups = (input.groups || []).map(group => {
    const name = group.name.trim(), inns = memberIds(group.members), amount = money(group.cap);
    if (!name || name.length > 60) throw Error('Укажите название каждой группы эмитентов.');
    if (inns.length < 2 || inns.length > 100 || new Set(inns).size !== inns.length || inns.some(i => !/^\d{10}$/.test(i)))
      throw Error('Группа «' + name + '» должна содержать от 2 до 100 разных ИНН по 10 цифр.');
    if (!/^\d{1,15}(\.\d{1,2})?$/.test(amount) || !/[1-9]/.test(amount))
      throw Error('Введите положительный лимит для группы «' + name + '».');
    return { name, inns, cap: amount };
  });
  if (groups.length > 20 || new Set(groups.map(g => g.name.toLowerCase())).size !== groups.length)
    throw Error('Задайте до 20 групп с разными названиями.');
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
    ...(excluded.length ? { excluded_inns: excluded } : {}), ...(groups.length ? { groups } : {}) };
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
  corporate?: CorporateInputs; name?: string;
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

export type SavedRule = { name: string; criteria: Omit<ReturnType<typeof criteria>, 'page'> };

export function namedRule(input: SelectionInputs, index: number): SavedRule {
  const name = input.name?.trim() || 'Сценарий ' + (index + 1);
  if (name.length > 60) throw Error('Сократите название сценария до 60 символов.');
  try {
    const { page: _page, ...params } = criteria(input, 0);
    return { name, criteria: params };
  } catch (e) {
    throw Error('«' + name + '» — ' + (e as Error).message);
  }
}

export function restoreRule({ name, criteria: c }: SavedRule): SelectionInputs {
  const v = c.corporate;
  return { name, budget: c.budget, maturity: c.maturity_by, minimum: c.min_annual_pct, goal: c.goal, fee: c.fee_pct ?? '',
    corporate: v ? { agency: v.agency, grade: v.minimum_rating, turnover: v.min_turnover, depth: String(v.min_depth),
      spread: v.max_spread_pct, cap: v.issuer_cap, exclude: v.excluded_inns?.join(', ') || '',
      groups: v.groups?.map(g => ({ name: g.name, cap: g.cap, members: g.inns.join(', ') })) } : undefined };
}

export function compareInput(inputs: SelectionInputs[], page: number, account: string | null) {
  const scenarios = inputs.map(namedRule);
  if (!scenarios.length || scenarios.length > 4 || new Set(scenarios.map(s => s.name.toLowerCase())).size !== scenarios.length)
    throw Error('Для сравнения нужны от одного до четырёх сценариев с разными названиями.');
  if (scenarios.some(s => !!s.criteria.corporate !== !!scenarios[0].criteria.corporate))
    throw Error('Выберите один тип облигаций для всех сценариев.');
  return { scenarios, page, account_revision: account };
}

export function remainingSeconds(expires: string, time: number) {
  return Math.max(0, Math.floor((Date.parse(expires) - time) / 1000)) || 0;
}

const messages: Record<string, string> = {
  group_limit: 'На новый лот не хватает лимита группы.',
  group_unknown: 'По группе нет полной оценки или различаются режимы расчётов.',
  all_filtered: 'Выпуск не проходит начальные фильтры ни одного сценария.',
  horizon: 'Дата погашения выходит за срок сценария.',
  account_changed: 'Счёт пока не подтверждён или изменился. Обновите портфель.',
  rules_changed: 'Правила изменились в другой вкладке. Загрузите список заново.',
  rules_full: 'Сохранено 20 правил. Для нового правила удалите одно из прежних.',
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
