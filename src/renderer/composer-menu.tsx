import { useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { Icon } from './icons';

type MenuProps = {
  name: 'task-access' | 'task-model' | `pref-${string}`;
  label: string;
  title: string;
  trigger: ReactNode;
  disabled: boolean;
  children: ReactNode;
  onOpen?: () => void;
  'data-access'?: string;
  'data-channel-id'?: string;
  'data-model-id'?: string;
};

export function ComposerMenu({ name, label, title, trigger, disabled, children, onOpen, ...data }: MenuProps) {
  const [open, setOpen] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const id = name + '-menu';

  function show() {
    if (open) return;
    setOpen(true);
    onOpen?.();
  }
  function close() {
    setOpen(false);
    button.current?.focus({ preventScroll: true });
  }
  useLayoutEffect(() => {
    if (!open) return;
    if (disabled) { setOpen(false); return; }
    const anchor = button.current!, panel = menu.current!;
    const container = anchor.closest('main');
    const composer = anchor.closest('.composer');
    function position() {
      const { top, bottom } = anchor.getBoundingClientRect();
      const bounds = container?.getBoundingClientRect();
      const edge = composer?.getBoundingClientRect().bottom ?? bottom;
      const below = (bounds?.bottom ?? window.innerHeight) - edge;
      const roomAbove = top - (bounds?.top ?? 0);
      // Prefer the space below the draft. Long lists scroll rather than covering the text.
      const above = below < Math.min(panel.scrollHeight + 22, 230) && roomAbove > below;
      panel.dataset.above = String(above);
      panel.style.setProperty('--inset', (edge - bottom) + 'px');
      panel.style.maxHeight = Math.min(320, (above ? roomAbove : below) - 20) + 'px';
    }
    function outside(event: Event) {
      if (!anchor.parentElement?.contains(event.target as Node)) setOpen(false);
    }
    position();
    const current = panel.querySelector<HTMLButtonElement>('[aria-checked=true]') ?? panel.querySelector('button');
    current?.focus();
    document.addEventListener('click', outside, true);
    document.addEventListener('focusin', outside);
    window.addEventListener('resize', position);
    container?.addEventListener('scroll', position);
    return () => {
      document.removeEventListener('click', outside, true);
      document.removeEventListener('focusin', outside);
      window.removeEventListener('resize', position);
      container?.removeEventListener('scroll', position);
    };
  }, [open, disabled]);

  return <div className={'composer-picker ' + name}>
    <button type="button" ref={button} className="picker-trigger" data-testid={name} {...data}
      title={title} disabled={disabled} aria-label={label + '：' + title}
      aria-haspopup="menu" aria-expanded={open} aria-controls={open ? id : undefined}
      onKeyDown={event => {
        if (event.key === 'ArrowDown' || event.key === 'ArrowUp') { event.preventDefault(); show(); }
      }}
      onClick={() => open ? close() : show()}>
      {trigger}<Icon name="chevron" className="picker-chevron" />
    </button>
    <div id={id} data-testid={id} className="picker-menu" hidden={!open} inert={!open} ref={menu} role="menu" aria-label={label}
      onClick={event => { if ((event.target as Element).closest('button')) close(); }}
      onKeyDown={event => {
        if (event.key === 'Escape') { event.stopPropagation(); close(); return; }
        if (event.key === 'Tab') { close(); return; }
        if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return;
        event.preventDefault();
        const items = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('button:enabled'));
        const index = items.findIndex(item => item === document.activeElement);
        const next = event.key === 'Home' ? 0 : event.key === 'End' ? items.length - 1 :
          (index + (event.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
        items[next]?.focus();
      }}>{children}</div>
  </div>;
}
