import { comparisons, dateLabel, milestone, remaining, windowLabel, windowText,
  type BcsCalendar, type BondEvent, type CalendarData } from './eventFormat';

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

function CalendarLink() {
  return <a href="https://lk.bcs.ru/catalog/calendar" target="_blank" rel="noopener noreferrer">
    Календарь БКС ↗</a>;
}

function CollectionList({ data }: { data: BcsCalendar | null }) {
  if (!data) return <p className="muted"><CalendarLink /> · Выберите «События → Оферты». Сверки за сегодня нет.</p>;
  const earlier = data.events.filter(row => row.comparison === 'earlier').length;
  return <div className="bcs-collection">
    <div className="panel-heading"><CalendarLink />
      <span className="muted">Сверка {dateLabel(data.checked_at.slice(0, 10))} в {data.checked_at.slice(11, 16)} МСК</span>
    </div>
    {!data.fresh && <p className="payment-warning">Сверка устарела. Для напоминаний используются только даты MOEX.</p>}
    <details>
      <summary>{data.fresh ? 'Сбор заявок' : 'Архив сверки'} · оферт в выборке {data.events.length}
        {earlier > 0 && ' · более раннее окончание у БКС — ' + earlier}</summary>
      <p className="muted">Выборка из календаря за день. Бумаги могут отсутствовать в портфеле.
        Для обновления попросите Codex сверить оферты в открытом кабинете БКС.
        Синхронизация счёта эту выборку не обновляет.</p>
      <div className="table-scroll"><table aria-label="Сверка оферт БКС и MOEX">
        <thead><tr><th>ISIN и дата оферты</th><th>Сбор заявок БКС</th><th>Окно MOEX</th><th>Сверка</th></tr></thead>
        <tbody>{data.events.map(row => <tr key={row.isin + row.date}>
          <td>{row.isin}<br/><small>{dateLabel(row.date)}</small></td>
          <td>{dateLabel(row.start)}<br/><strong>по {dateLabel(row.end)}</strong></td>
          <td>{row.moex_start && row.moex_end ? <>{dateLabel(row.moex_start)}<br/>по {dateLabel(row.moex_end)}</> : '—'}</td>
          <td className={row.comparison === 'same' ? '' : 'payment-warning'}>{comparisons[row.comparison]}</td>
        </tr>)}</tbody>
      </table></div>
      <p className="payment-warning">Точное время приёма поручений и участие в оферте календарь не подтверждает.</p>
    </details>
  </div>;
}

function EventRow({ entry, portfolio }: { entry: BondEvent; portfolio: boolean }) {
  const target = milestone(entry);
  return <article className={entry.reminder ? 'bond-event reminder' : 'bond-event'}>
    {portfolio && <p className="muted">{entry.name} · {entry.secid} · {entry.board}</p>}
    <div className="panel-heading">
      <strong>{label[entry.kind]} · {dateLabel(entry.date)}</strong>
      <span>{target && target + ' · '}{remaining(entry.days_left)}</span>
    </div>
    {entry.kind === 'offer' && <>
      <dl>
        <div><dt>Тип по данным MOEX</dt><dd>{entry.offer_type || 'Не указан'}</dd></div>
        <div><dt>Окно подачи по MOEX</dt>
          <dd>{windowLabel(entry.window_start, entry.window_end, entry.window_status)}</dd></div>
        {portfolio && entry.bcs_window && <div><dt>Сбор заявок по календарю БКС</dt>
          <dd>{dateLabel(entry.bcs_window.start)} — {dateLabel(entry.bcs_window.end)}</dd></div>}
        <div><dt>Крайний срок поручения БКС</dt><dd>Не подтверждён</dd></div>
        {portfolio && <div><dt>Участие в оферте</dt><dd>Нет подтверждения БКС</dd></div>}
      </dl>
      {entry.check_bcs && <p className="payment-warning">Окна не удалось сопоставить. Сверьте условия у брокера.</p>}
      <p className="payment-warning">{windowText[entry.window_status]}. {entry.bcs_window ?
        comparisons[entry.bcs_window.comparison] : 'Срок брокера может отличаться'}. Проверьте уведомление БКС.</p>
      {!portfolio && <p className="muted"><CalendarLink /> · События → Оферты</p>}
    </>}
    <p className="muted">MOEX · {source[entry.source]}</p>
  </article>;
}

export function BondEvents({ data, portfolio = false, bcs = null }: {
  data: CalendarData | null; portfolio?: boolean; bcs?: BcsCalendar | null;
}) {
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
    {portfolio && <CollectionList data={bcs} />}
  </section>;
}
