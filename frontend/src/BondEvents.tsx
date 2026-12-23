import { dateLabel, remaining, windowLabel, windowText, type BondEvent, type CalendarData } from './eventFormat';

const notice: Record<string, string> = {
  refresh_spec: 'Нужно обновить характеристики выпуска.',
  refresh_schedule: 'Обновите график. Старые события исключены.',
  empty_offers: 'Список оферт MOEX пуст или не подтверждён.',
  empty_principal: 'Нет подтверждённого графика возврата номинала.',
  unknown_maturity: 'Дата погашения неизвестна.',
  undated: 'В графике есть события без даты. Напоминания по ним недоступны.',
  identity: 'В графике указан другой ISIN. Строка пропущена.',
  offer_conflict: 'Даты оферты расходятся. Сверьте сообщение эмитента и уведомление БКС.',
  maturity_conflict: 'Даты возврата номинала расходятся. Проверьте условия выпуска.',
  duplicate_offer: 'На одну дату приходится несколько оферт. Окно требует сверки.',
  duplicate_principal: 'Несколько выплат номинала в один день объединены в напоминании.',
  unknown_issue: 'Выпуск не найден в справочнике.',
  unknown_units: 'Остаток бумаг не подтверждён.',
};
const label = { offer: 'Оферта', redemption: 'Погашение', amortization: 'Амортизация' };
const source = { offers: 'график оферт', OFFERDATE: 'карточка выпуска', MATDATE: 'карточка выпуска',
  amortizations: 'график погашений' };

function EventRow({ entry, portfolio }: { entry: BondEvent; portfolio: boolean }) {
  const milestone = entry.kind !== 'offer' ? '' : entry.window_status === 'upcoming' ? 'Начало окна' :
    ['open', 'last_day'].includes(entry.window_status) ? 'Конец окна' :
    entry.next_date === entry.date ? 'Дата оферты' : entry.next_date === entry.window_start ? 'Начало окна' : 'Конец окна';
  return <article className={entry.reminder ? 'bond-event reminder' : 'bond-event'}>
    {portfolio && <p className="muted">{entry.name} · {entry.secid} · {entry.board}</p>}
    <div className="panel-heading">
      <strong>{label[entry.kind]} · {dateLabel(entry.date)}</strong>
      <span>{milestone && milestone + ' · '}{remaining(entry.days_left)}</span>
    </div>
    {entry.kind === 'offer' && <>
      <dl>
        <div><dt>Тип по данным MOEX</dt><dd>{entry.offer_type || 'Не указан'}</dd></div>
        <div><dt>Окно подачи по MOEX</dt>
          <dd>{windowLabel(entry.window_start, entry.window_end, entry.window_status)}</dd></div>
        <div><dt>Крайний срок БКС</dt><dd>Не подтверждён</dd></div>
        {portfolio && <div><dt>Участие в оферте</dt><dd>Нет подтверждения БКС</dd></div>}
      </dl>
      <p className="payment-warning">{windowText[entry.window_status]}. Срок брокера может отличаться. Проверьте уведомление БКС.</p>
    </>}
    <p className="muted">MOEX · {source[entry.source]}</p>
  </article>;
}

export function BondEvents({ data, portfolio = false }: { data: CalendarData | null; portfolio?: boolean }) {
  const entries = data?.events ?? [];
  const count = entries.filter(row => row.reminder).length;
  const row = (entry: BondEvent) => <EventRow entry={entry} portfolio={portfolio}
    key={[entry.secid, entry.board, entry.kind, entry.date].join('-')} />;
  return <section className="bond-events">
    <div className="panel-heading"><h3>Оферты и погашения</h3>
      {count > 0 && <span className="event-count">Напоминания · {count}</span>}</div>
    {!data ? <p>Дождитесь обновления позиций БКС.</p> : <>
      {!entries.length ? <p>{data.notices.length || !portfolio ? 'Нет подтверждённых ближайших дат.' :
        'Открытых облигаций нет. Сроки можно посмотреть в карточке выпуска.'}</p> : <>
        <p className="muted">На {dateLabel(data.as_of)} по Москве · напоминания за {data.reminder_days} дней и во время окна</p>
        {entries.slice(0, 3).map(row)}
        {entries.length > 3 && <details><summary>Остальные события · {entries.length - 3}</summary>
          {entries.slice(3).map(row)}</details>}
        <p className="muted">Даты плановые. Приложение не подаёт поручений. Напоминания видны здесь при открытии кабинета.</p>
      </>}
      {data.notices.map(n => <p key={n.secid + ':' + n.board} className="muted">
        {portfolio && n.secid + ' · ' + n.board + ' · '}{n.codes.map(c => notice[c] || c).join(' ')}</p>)}
    </>}
  </section>;
}
