import { useId } from 'react';
export type IconName = 'home' | 'tasks' | 'desktop' | 'automation' | 'settings' | 'arrow' | 'plus' | 'spark' | 'check' | 'shield' | 'pause' | 'stop' | 'hand' | 'folder' | 'chart' | 'file' | 'chevron';
const paths: Record<IconName, string> = {
  home: 'm3 10 9-7 9 7M5 9v12h5v-7h4v7h5V9',
  tasks: 'M8 5H4v5m12-5h4v5M4 14v5h4m8 0h4v-5M8 12l3 3 5-6',
  desktop: 'M3 4h18v13H3zM8 21h8m-4-4v4',
  automation: 'M9 4h6v6H9zM3 16h6v6H3zm12 0h6v6h-6zM12 10v3m-6 3v-3h12v3',
  settings: 'm10 3-1 3-3 1-3 3 2 2-1 4 3 2 3-1 3 1 3-2-1-4 2-2-3-3-3-1-1-3zm2 6a3 3 0 1 0 0 6 3 3 0 0 0 0-6',
  arrow: 'M5 12h14m-6-6 6 6-6 6', plus: 'M12 5v14M5 12h14',
  spark: 'm12 2 2.5 7.5L22 12l-7.5 2.5L12 22l-2.5-7.5L2 12l7.5-2.5z',
  check: 'm5 12 4 4L19 6', shield: 'm12 2 9 4v6c0 5-9 10-9 10S3 17 3 12V6zm-5 10 3 3 6-6',
  pause: 'M8 5v14M16 5v14', stop: 'M5 5h14v14H5z', hand: 'M7 12V7a1.5 1.5 0 0 1 3 0v5-8a1.5 1.5 0 0 1 3 0v8-6a1.5 1.5 0 0 1 3 0v6-3a1.5 1.5 0 0 1 3 0v7l-3 5H9l-5-7a1.5 1.5 0 0 1 2-2l2 2',
  folder: 'M3 6h7l2 3h9v11H3z', chart: 'M4 20V9h3v11m4 0V4h3v16m4 0V12h3v8',
  file: 'M5 3h9l5 5v13H5zm9 0v6h5M8 13h8m-8 4h6', chevron: 'm9 5 7 7-7 7',
};
export function Icon({ name, className = '' }: { name: IconName; className?: string }) {
  return <svg className={`icon ${className}`} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={paths[name]} /></svg>;
}
export function BrandMark({ className = '' }: { className?: string }) {
  const id = useId();
  return <svg className={`brand-mark ${className}`} viewBox="0 0 64 64" fill="none" aria-hidden="true"><defs><linearGradient id={id} x1="5" y1="55" x2="53" y2="4" gradientUnits="userSpaceOnUse"><stop stopColor="#9a55ff" /><stop offset=".5" stopColor="#b69cff" /><stop offset="1" stopColor="#5de2ff" /></linearGradient></defs><path d="M9 54C14 28 30 21 57 7c-1 15-9 25-24 28-10 2-17 8-24 19Z" fill={`url(#${id})`} /><path d="M21 48c8-12 17-12 31-17-3 11-10 15-20 15-5 0-8 1-11 2Zm-1-32-5-7C5 20 5 29 10 37l10-21Zm4 37c8-7 15-3 23-9-4 11-13 13-23 9Z" fill={`url(#${id})`} opacity=".9" /></svg>;
}
