const glyphs = {
  home: 'M3 10 12 3l9 7v10H15v-7H9v7H3z',
  assets: 'M4 6h16a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1ZM8 6V3h8v3M3 11l9 2 9-2M12 12v3',
  forecast: 'M3 3v17h18M7 15l4-5 4 2 6-7m-5 0h5v5',
  ideas: 'M12 2c0 5-5 10-10 10 5 0 10 5 10 10 0-5 5-10 10-10-5 0-10-5-10-10ZM19 2v4m-2-2h4',
  settings: 'M3 6h4m4 0h10M3 18h10m4 0h4M3 12h10m4 0h4M11 6a2 2 0 1 1-4 0 2 2 0 0 1 4 0ZM17 12a2 2 0 1 1-4 0 2 2 0 0 1 4 0ZM17 18a2 2 0 1 1-4 0 2 2 0 0 1 4 0Z',
  sync: 'M20 5v5h-5m5 0a8 8 0 1 0-1 7',
  next: 'M4 12h16m-6-6 6 6-6 6',
  calendar: 'M3 5h18v16H3zM7 3v4m10-4v4M3 10h18M8 15h2m4 0h2',
  wallet: 'M20 9V7H5a2 2 0 0 1 0-4h12v4M3 5v14a2 2 0 0 0 2 2h15v-5m1-5h-6a2 2 0 0 0 0 5h6ZM16 13.5h.3',
  lock: 'M5 10h14v11H5zM8 10V7a4 4 0 1 1 8 0v3M12 14v3',
  search: 'M16 16l5 5M18 10.5A7.5 7.5 0 1 1 3 10.5a7.5 7.5 0 0 1 15 0Z',
  hide: 'M3 3l18 18M10 5c5-1 9 3 12 7l-3 4m-3 2c-5 3-10 0-14-6l4-5m3 2a4 4 0 0 0 6 6',
  bond: 'M4 3h16v13H4zM8 7h8M8 11h3M9 16v6l3-2 3 2v-6',
};
export function Icon({ name, size = 19 }: { name: keyof typeof glyphs; size?: number }) {
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75"
    strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={glyphs[name]}/></svg>;
}

export function Brand() {
  return <div className="brand"><svg width="35" height="35" viewBox="0 0 36 36" aria-hidden="true">
    <rect width="36" height="36" rx="11" fill="#087965"/>
    <path d="M8 26V16l5-3v13zm8 0V10l5-3v19z" fill="#fff"/><path d="M24 26V14l5-3v15z" fill="#a2ecd4"/>
  </svg>Investproject</div>;
}
