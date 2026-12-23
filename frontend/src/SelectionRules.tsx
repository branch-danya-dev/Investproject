import { useEffect, useState } from 'react';
import { memberIds, namedRule, reasonLabel, restoreRule, type GroupInputs, type SavedRule, type SelectionInputs } from './selection';

export type SelectionRequest = (path: string, method?: string, body?: object, signal?: AbortSignal) => Promise<unknown>;
type Connection = { request: SelectionRequest; onFailure: (error: unknown) => void };
type Library = { revision: string | null; account_revision: string; rules: SavedRule[] };
type LibraryProps = Connection & {
  account: string | null; values: SelectionInputs; index: number;
  change: (input: SelectionInputs) => void;
};

export function RuleLibrary({ request, onFailure, account, values, index, change }: LibraryProps) {
  const [library, setLibrary] = useState<Library | null>(null);
  const [picked, setPicked] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [confirm, setConfirm] = useState<'save' | 'delete' | null>(null);
  const name = values.name?.trim() || '';
  const saved = library?.rules.find(r => r.name === picked);
  const existing = name && library?.rules.some(r => r.name.toLowerCase() === name.toLowerCase());

  useEffect(() => {
    setConfirm(null); setMessage('');
  }, [values]);
  useEffect(() => {
    if (!account) return;
    const controller = new AbortController();
    setLibrary(null); setPicked(''); setMessage(''); setConfirm(null);
    request('/bond-selection/rules', 'GET', undefined, controller.signal).then(result => {
      if (controller.signal.aborted) return;
      const data = result as Library | { error: string };
      if ('error' in data || data.account_revision !== account) setMessage(reasonLabel('account_changed'));
      else setLibrary(data);
    }).catch(e => {
      if (!controller.signal.aborted) { setMessage('Не удалось загрузить правила.'); onFailure(e); }
    });
    return () => controller.abort();
  }, [account, request, onFailure, refresh]);

  async function write(action: 'save' | 'delete') {
    if (!library || library.account_revision !== account || busy) return;
    let payload;
    try {
      if (action === 'save' && !name) throw Error('Для сохранения укажите название сценария.');
      payload = action === 'save' ? namedRule(values, index) : { name: picked };
    } catch (e) { setMessage((e as Error).message); return; }
    if ((action === 'delete' || existing) && confirm !== action) {
      setConfirm(action); setMessage(''); return;
    }
    setConfirm(null); setBusy(true);
    try {
      const data = await request('/bond-selection/rules', 'POST', { action, ...payload,
        account_revision: account, revision: library.revision }) as Library | { error: string };
      if ('error' in data) {
        setMessage(reasonLabel(data.error));
        if (['rules_changed', 'account_changed'].includes(data.error)) setLibrary(null);
        return;
      }
      setLibrary(data);
      window.dispatchEvent(new Event('selection-rules-changed'));
      setPicked(action === 'delete' ? '' : payload.name);
      setMessage(action === 'delete' ? 'Правило удалено. Поля сценария сохранены на экране.' : 'Правило сохранено для этого счёта.');
    } catch (e) { setMessage('Правило не удалось изменить. Обновите список.'); onFailure(e); }
    finally { setBusy(false); }
  }

  return <div className="rule-library">
    <div className="market-form">
      <label>Название сценария<input maxLength={60} value={values.name || ''} placeholder={'Сценарий ' + (index + 1)}
        onChange={e => change({ ...values, name: e.target.value })}/></label>
      <label>Мои правила<select value={picked} disabled={!library?.rules.length || busy}
        onChange={e => { setPicked(e.target.value); setConfirm(null); setMessage(''); }}>
        <option value="">{library?.rules.length ? 'Выберите правило' : 'Нет выбранного правила'}</option>
        {library?.rules.map(r => <option key={r.name} value={r.name}>{r.name}</option>)}
      </select></label>
    </div>
    <div className="selection-nav">
      <button type="button" disabled={!library || busy} onClick={() => void write('save')}>
        {confirm === 'save' ? 'Подтвердить замену' : existing ? 'Обновить правило' : 'Сохранить правило'}</button>
      {saved && <>
        <button type="button" disabled={busy} onClick={() => change(restoreRule(saved))}>Применить правило</button>
        <button type="button" disabled={busy} onClick={() => void write('delete')}>
          {confirm === 'delete' ? 'Подтвердить удаление' : 'Удалить правило'}</button>
      </>}
      {confirm && <button type="button" onClick={() => setConfirm(null)}>Отмена</button>}
      {account && !library && message && <button type="button" onClick={() => setRefresh(n => n + 1)}>Обновить список</button>}
    </div>
    {confirm && <p role="status">{confirm === 'delete' ? 'Удалить правило «' + picked + '»?' :
      'Заменить сохранённое правило «' + name + '» текущими условиями?'}</p>}
    {message && <p role="status">{message}</p>}
    <p className="muted">{account ? 'Сохраняются условия и бюджет. Цены загружаются заново.' :
      'Сохранение правил станет доступно после подтверждения счёта БКС.'}</p>
  </div>;
}

type Issuer = { name: string; inn: string };
type GroupProps = Connection & { groups: GroupInputs[]; change: (groups: GroupInputs[]) => void };

function Members({ group, directory, update }: { group: GroupInputs; directory: Issuer[]; update: (value: string) => void }) {
  const [search, setSearch] = useState('');
  const members = memberIds(group.members);
  const q = search.trim().toLowerCase();
  const suggestions = q.length < 2 ? [] : directory.filter(i => !members.includes(i.inn) &&
    (i.inn.includes(q) || i.name.toLowerCase().includes(q))).slice(0, 6);
  return <div className="issuer-members">
    <label>ИНН участников через запятую<input value={group.members} placeholder="Минимум два ИНН по 10 цифр"
      onChange={e => update(e.target.value)}/></label>
    {members.map((inn, i) => <p key={i}>{inn} · {directory.find(r => r.inn === inn)?.name || 'нет в локальном реестре'}</p>)}
    <label>Добавить из реестра MOEX<input value={search} placeholder="Название компании или ИНН"
      onChange={e => setSearch(e.target.value)}/></label>
    {q.length >= 2 && !suggestions.length && <p className="muted">Совпадений среди остальных эмитентов нет.</p>}
    {suggestions.map(i => <button type="button" key={i.inn + i.name} onClick={() => {
      update([...members, i.inn].join(', ')); setSearch('');
    }}>{i.name} · {i.inn}</button>)}
  </div>;
}

export function IssuerGroups({ groups, change, request, onFailure }: GroupProps) {
  const [directory, setDirectory] = useState<Issuer[]>([]);
  const enabled = groups.length > 0;
  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    request('/bond-selection/issuers', 'GET', undefined, controller.signal).then(data => {
      if (!controller.signal.aborted) setDirectory(data as Issuer[]);
    }).catch(e => { if (!controller.signal.aborted) onFailure(e); });
    return () => controller.abort();
  }, [enabled, request, onFailure]);
  function edit(index: number, patch: Partial<GroupInputs>) {
    change(groups.map((g, i) => i === index ? { ...g, ...patch } : g));
  }
  return <div className="issuer-groups">
    <div className="panel-heading"><b>Группы связанных эмитентов</b>
      <button type="button" disabled={groups.length >= 20} onClick={() => change([...groups,
        { name: '', members: '', cap: '' }])}>Добавить группу</button>
    </div>
    <p className="muted">Вы задаёте связи по ИНН. Для каждой группы учитываются позиции всех участников, в том числе исключённых из подбора. Действуют все заданные лимиты.</p>
    {groups.map((g, i) => <fieldset key={i}>
      <legend>Группа {i + 1}</legend>
      <label>Название группы<input required maxLength={60} value={g.name} onChange={e => edit(i, { name: e.target.value })}/></label>
      <label>Лимит группы, ₽<input required inputMode="decimal" value={g.cap} onChange={e => edit(i, { cap: e.target.value })}/></label>
      <Members group={g} directory={directory} update={members => edit(i, { members })}/>
      <button type="button" onClick={() => change(groups.filter((_, n) => n !== i))}>Убрать группу</button>
    </fieldset>)}
  </div>;
}
