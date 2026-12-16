import { useId } from 'react';
const paths = {
  sidebar: 'M5 4h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2ZM9 4v16',
  compose: 'M12 4H6a3 3 0 0 0-3 3v11a3 3 0 0 0 3 3h11a3 3 0 0 0 3-3v-6M9 15l1-4 8-8a2.12 2.12 0 0 1 3 3l-8 8-4 1Z',
  search: 'M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0Zm-2 5.5 5 5',
  close: 'M6 6l12 12M18 6 6 18',
  desktop: 'M3 4h18v13H3zM8 21h8m-4-4v4',
  models: 'm12 3 10 5-10 5L2 8l10-5ZM2 12l10 5 10-5M2 16l10 5 10-5',
  history: 'M3 11a9 9 0 1 1 2 7M3 5v6h6m3-4v5l3 2',
  bolt: 'M14 2 4 14h7l-1 8 10-12h-7l1-8Z',
  manual: 'm6 3 13 9-6 1 3 6-3 1.5-3-6L6 19Z',
  settings: 'M10 3h4l.6 2.4 2 .9L19 5l2 3.5-1.8 1.8v3.4l1.8 1.8L19 19l-2.4-1.3-2 .9L14 21h-4l-.6-2.4-2-.9L5 19l-2-3.5 1.8-1.8v-3.4L3 8.5 5 5l2.4 1.3 2-.9L10 3ZM15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0Z',
  arrow: 'M5 12h14m-6-6 6 6-6 6', plus: 'M12 5v14M5 12h14',
  pause: 'M8 5v14M16 5v14',
  chevron: 'M6 9l6 6 6-6',
  check: 'M5 12l4.5 4.5L19 7',
  shield: 'M12 3 4 6v5c0 5 3.4 8 8 10 4.6-2 8-5 8-10V6L12 3ZM9 12l2 2 4-4',
};
export type IconName = keyof typeof paths;
export function Icon({ name, className = '' }: { name: IconName; className?: string }) {
  return <svg className={`icon ${className}`} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={paths[name]} /></svg>;
}
export function BrandMark({ className = '' }: { className?: string }) {
  const id = useId();
  return <svg className={`brand-mark ${className}`} viewBox="0 0 64 64" fill="none" aria-hidden="true">
    <defs>
      <linearGradient id={id} x1="7" y1="51" x2="56" y2="5" gradientUnits="userSpaceOnUse">
        <stop stopColor="#7351ed" /><stop offset=".47" stopColor="#536ff8" /><stop offset="1" stopColor="#45daff" />
      </linearGradient>
      <linearGradient id={id + '-fold'} x1="0" y1="1" x2="1" y2="0">
        <stop stopColor="#5844da" /><stop offset=".6" stopColor="#9676ff" /><stop offset="1" stopColor="#aed3ff" />
      </linearGradient>
    </defs>
    <path className="wing-tail" fill={`url(#${id}-fold)`} d="M6 36C1 23 5 12 19 5c1 13-6 19-13 31Z" />
    <g className="wing-sail">
      <path fill={`url(#${id})`} d="M6 55C9 29 28 20 60 5 57 22 49 29 32 34 20 38 12 44 6 55Z" />
      <path fill="#fff" opacity=".23" d="M6 55C9 29 28 20 60 5 38 23 17 26 6 55Z" />
    </g>
    <path className="wing-fold" fill={`url(#${id}-fold)`} d="M16 51C26 36 39 39 54 30c-5 17-23 15-38 21Z" />
    <path className="wing-tip" fill={`url(#${id})`} d="M21 56c9-6 15-3 26-10-4 10-15 14-26 10Z" />
  </svg>;
}
