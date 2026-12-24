import { useEffect, useRef, useState } from 'react';
import { accessActive, tradeMessage, type TradeAccess } from './orderReviews';
import type { SelectionRequest } from './SelectionRules';

type Props = {
  account: string; request: SelectionRequest; access: TradeAccess | null; time: number;
  update: (next: TradeAccess | null) => void; onFailure: (error: unknown) => void;
};
type Response = (TradeAccess & { account_revision?: string }) | { error: string };
type Mode = 'setup' | 'unlock' | 'change';
const titles = { setup: 'Задать пароль', unlock: 'Открыть доступ', change: 'Сменить пароль' };

export function TradeAccessPanel({ account, request, access, time, update, onFailure }: Props) {
  const [mode, setMode] = useState<Mode | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [visible, setVisible] = useState(false);
  const pending = useRef<AbortController | null>(null);
  const form = useRef<HTMLFormElement | null>(null);
  const active = accessActive(access, time);

  function edit(next: Mode | null) {
    form.current?.reset();
    setVisible(false); setMode(next); setError('');
  }
  async function send(body?: object, lock = false) {
    pending.current?.abort();
    const controller = new AbortController();
    pending.current = controller;
    setBusy(true); setError('');
    try {
      if (lock) {
        update(null);
        await request('/trade/lock', 'POST', undefined, controller.signal);
      }
      const result = await request('/trade/access', body ? 'POST' : 'GET', body, controller.signal) as Response;
      if (controller.signal.aborted) return;
      if ('error' in result || (result.account_revision && result.account_revision !== account)) {
        const code = 'error' in result ? result.error : 'account_changed';
        if (['access_changed', 'account_changed', 'access_limited'].includes(code)) {
          update(null); setMode(null);
        }
        setError(tradeMessage(code) || 'Не удалось проверить доступ. Дождитесь синхронизации и обновите статус.');
        return;
      }
      update(result);
      edit(null);
    } catch (e) {
      if (!controller.signal.aborted) {
        update(null); setMode(null);
        setError('Не удалось проверить состояние доступа. Обновите статус.');
        onFailure(e);
      }
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  useEffect(() => {
    void send();
    function hide() {
      if (document.visibilityState === 'hidden') edit(null);
    }
    document.addEventListener('visibilitychange', hide);
    return () => { pending.current?.abort(); document.removeEventListener('visibilitychange', hide); };
  }, [account]);

  function submit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (busy || !mode) return;
    const values = new FormData(e.currentTarget);
    const password = values.get('current');
    const next = values.get('new');
    if (mode !== 'unlock' && (!next || next !== values.get('repeat') || String(next).trim() === '')) {
      setError(tradeMessage('password_length')); return;
    }
    e.currentTarget.reset(); setVisible(false);
    void send({ action: mode, account_revision: account, ...(mode !== 'setup' && { password }),
      ...(mode !== 'unlock' && { new_password: next, repeat: values.get('repeat') }) });
  }

  const inputType = visible ? 'text' : 'password';
  return <section className="trade-access" aria-label="Доступ к подтверждению">
    <div className="panel-heading">
      <b>Подтверждение покупок</b>
      <span>{active && access?.expires_at ? 'Открыто до ' +
        new Date(access.expires_at).toLocaleTimeString('ru-RU', {timeZone: 'Europe/Moscow'}) + ' МСК' :
        busy ? 'Проверка…' : access ? 'Закрыто' : 'Статус недоступен'}</span>
    </div>
    {!active && <p>Отдельный пароль открывает подтверждение на 5 минут. Просмотр портфеля останется доступен как раньше.</p>}
    {!mode && <div className="selection-nav">
      {!access ? <button disabled={busy} onClick={() => void send()}>Обновить статус доступа</button> :
        active ? <button disabled={busy} onClick={() => void send(undefined, true)}>Закрыть доступ</button> :
        <button disabled={busy} onClick={() => edit(access.configured ? 'unlock' : 'setup')}>
          {access.configured ? 'Открыть доступ на 5 минут' : 'Задать пароль подтверждения'}
        </button>}
      {access?.configured && <button disabled={busy} onClick={() => edit('change')}>Сменить пароль</button>}
    </div>}
    {mode && <form key={mode} ref={form} method="post" onSubmit={submit} autoComplete="off">
      <p>Используйте отдельный пароль для этого приложения. Не вводите пароль или токен БКС.</p>
      <div className="market-form">
        {mode !== 'setup' && <label>Пароль подтверждения<input name="current" type={inputType} maxLength={256}
          required autoComplete="off" disabled={busy}/></label>}
        {mode !== 'unlock' && <>
          <label>Новый пароль, от 12 символов<input name="new" type={inputType} required minLength={12}
            maxLength={256} autoComplete="new-password" disabled={busy}/></label>
          <label>Повторите пароль<input name="repeat" type={inputType} required minLength={12}
            maxLength={256} autoComplete="new-password" disabled={busy}/></label>
        </>}
      </div>
      <div className="selection-nav">
        <button type="button" disabled={busy} onClick={() => setVisible(v => !v)}>{visible ? 'Скрыть пароль' : 'Показать пароль'}</button>
        <button type="submit" className="compare" disabled={busy}>{titles[mode]}{mode !== 'unlock' && ' и открыть доступ'}</button>
        <button type="button" disabled={busy} onClick={() => edit(null)}>Отмена</button>
      </div>
    </form>}
    {error && <p className="simulation-note" role="alert">{error}</p>}
  </section>;
}
