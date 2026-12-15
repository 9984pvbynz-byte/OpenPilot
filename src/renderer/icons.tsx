import { useId } from 'react';
const paths = {
  sidebar: 'M5 4h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2ZM9 4v16',
  compose: 'M12 4H6a3 3 0 0 0-3 3v11a3 3 0 0 0 3 3h11a3 3 0 0 0 3-3v-6M9 15l1-4 8-8a2.12 2.12 0 0 1 3 3l-8 8-4 1Z',
  search: 'M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0Zm-2 5.5 5 5',
  close: 'M6 6l12 12M18 6 6 18',
  desktop: 'M3 4h18v13H3zM8 21h8m-4-4v4',
  settings: 'M10 3h4l.6 2.4 2 .9L19 5l2 3.5-1.8 1.8v3.4l1.8 1.8L19 19l-2.4-1.3-2 .9L14 21h-4l-.6-2.4-2-.9L5 19l-2-3.5 1.8-1.8v-3.4L3 8.5 5 5l2.4 1.3 2-.9L10 3ZM15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0Z',
  arrow: 'M5 12h14m-6-6 6 6-6 6', plus: 'M12 5v14M5 12h14',
  pause: 'M8 5v14M16 5v14',
};
export type IconName = keyof typeof paths;
export function Icon({ name, className = '' }: { name: IconName; className?: string }) {
  return <svg className={`icon ${className}`} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={paths[name]} /></svg>;
}
export function BrandMark({ className = '' }: { className?: string }) {
  const id = useId();
  return <svg className={`brand-mark ${className}`} viewBox="0 0 64 64" fill="none" aria-hidden="true"><defs><linearGradient id={id} x1="5" y1="55" x2="53" y2="4" gradientUnits="userSpaceOnUse"><stop stopColor="#9a55ff" /><stop offset=".5" stopColor="#b69cff" /><stop offset="1" stopColor="#5de2ff" /></linearGradient></defs><path d="M9 54C14 28 30 21 57 7c-1 15-9 25-24 28-10 2-17 8-24 19Z" fill={`url(#${id})`} /><path d="M21 48c8-12 17-12 31-17-3 11-10 15-20 15-5 0-8 1-11 2Zm-1-32-5-7C5 20 5 29 10 37l10-21Zm4 37c8-7 15-3 23-9-4 11-13 13-23 9Z" fill={`url(#${id})`} opacity=".9" /></svg>;
}
