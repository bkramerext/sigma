import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode, type KeyboardEvent } from 'react';
import './sigma-select.css';
import { useProjectDisclosureReset } from './project-disclosure-reset';

type Option = { value: string; label: string; disabled?: boolean; icon?: ReactNode };
type Props = { id?: string; ariaLabel: string; describedBy?: string; value: string; options: Option[]; onChange: (value: string) => void; disabled?: boolean; className?: string; pill?: { className?: string; content: ReactNode; tooltip?: string; accessibleLabel: string; triggerRef?: (element: HTMLElement | null) => void } };

/** Dark copper dropdown shared across SIGMA, including clipped dialogs. */
export default function SigmaSelect({ id, ariaLabel, describedBy, value, options, onChange, disabled = false, className = '', pill }: Props) {
  const listId = 'sigma-pick-options-' + useId().replace(/:/g, '');
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  useProjectDisclosureReset(() => setOpen(false));
  const root = useRef<HTMLElement>(null);
  const trigger = useRef<HTMLElement>(null);
  const popup = useRef<HTMLDivElement>(null);
  const items = useRef<(HTMLButtonElement | null)[]>([]);
  const [rectStyle, setRectStyle] = useState({ top: -10000, left: -10000, width: 0, maxHeight: 256 });
  const firstEnabled = options.findIndex(item => !item.disabled);
  const lastEnabled = options.reduce((last, item, index) => item.disabled ? last : index, -1);
  const selectedIndex = options.findIndex(item => item.value === value && !item.disabled);
  const initialIndex = selectedIndex < 0 ? firstEnabled : selectedIndex;
  const selected = options.find(item => item.value === value);
  useEffect(() => { if (disabled || firstEnabled < 0) setOpen(false); }, [disabled, firstEnabled]);
  useEffect(() => { if (open) items.current[active]?.focus(); }, [open, active]);
  useEffect(() => {
    if (!open) return;
    const outside = (event: PointerEvent) => {
      const target = event.target as Node;
      if (!root.current?.contains(target) && !popup.current?.contains(target)) setOpen(false);
    };
    document.addEventListener('pointerdown', outside);
    return () => document.removeEventListener('pointerdown', outside);
  }, [open]);
  useLayoutEffect(() => {
    if (!open || !popup.current) return;
    const menu = popup.current;
    menu.showPopover();
    const position = () => {
      const rect = trigger.current?.getBoundingClientRect();
      if (!rect) return;
      const below = Math.max(0, window.innerHeight - rect.bottom - 12);
      const above = Math.max(0, rect.top - 12);
      const desired = Math.min(256, options.length * 35 + 10);
      const useAbove = below < desired && above > below;
      const height = Math.max(32, Math.min(desired, useAbove ? above : below));
      const width = Math.min(pill ? Math.max(rect.width, 238) : rect.width, window.innerWidth - 16);
      setRectStyle({
        top: useAbove ? Math.max(8, rect.top - height - 4) : rect.bottom + 4,
        left: Math.max(8, Math.min(rect.left, window.innerWidth - width - 8)),
        width, maxHeight: height,
      });
    };
    position();
    window.addEventListener('resize', position);
    window.addEventListener('scroll', position, true);
    return () => {
      window.removeEventListener('resize', position);
      window.removeEventListener('scroll', position, true);
      if (menu.matches(':popover-open')) menu.hidePopover();
    };
  }, [open, options.length, !!pill]);
  const closeToTrigger = () => {
    const element = trigger.current;
    setOpen(false);
    // Restore focus after the popover and details have closed.
    requestAnimationFrame(() => {
      if (element?.isConnected && trigger.current === element) element.focus();
    });
  };
  const choose = (next: string) => {
    if (!options.some(item => item.value === next && !item.disabled)) return;
    onChange(next); setOpen(false);
    requestAnimationFrame(() => trigger.current?.focus());
  };
  const move = (next: number, direction: 1 | -1) => {
    for (let offset = 0; offset < options.length; offset += 1) {
      const index = (next + direction * offset + options.length * 2) % options.length;
      if (!options[index].disabled) { setActive(index); return; }
    }
  };
  const unavailable = disabled || firstEnabled < 0;
  const toggle = () => {
    if (unavailable) return;
    setActive(initialIndex); setOpen(current => !current);
  };
  const triggerKeys = (event: KeyboardEvent<HTMLElement>) => {
    if (unavailable) return;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault(); setActive(event.key === 'ArrowDown' ? initialIndex : lastEnabled); setOpen(true);
    } else if (event.key === 'Escape' && open) {
      event.preventDefault(); event.stopPropagation(); closeToTrigger();
    } else if (pill && (event.key === 'Enter' || event.key === ' ')) {
      event.preventDefault(); toggle();
    }
  };
  const popupContent = (
    open && <div ref={popup} popover="manual" style={rectStyle} className="sigma-select-options" id={listId} role="listbox" aria-label={ariaLabel}>
      {options.map((item, index) => <button key={item.value} ref={element => { items.current[index] = element; }}
        type="button" role="option" data-value={item.value} aria-selected={item.value === value} disabled={item.disabled} aria-disabled={item.disabled || undefined}
        tabIndex={active === index ? 0 : -1} onFocus={() => setActive(index)}
        onClick={() => choose(item.value)} onKeyDown={event => {
          if (event.key === 'ArrowDown') { event.preventDefault(); move(index + 1, 1); }
          else if (event.key === 'ArrowUp') { event.preventDefault(); move(index - 1, -1); }
          else if (event.key === 'Home') { event.preventDefault(); setActive(firstEnabled); }
          else if (event.key === 'End') { event.preventDefault(); setActive(lastEnabled); }
          else if (event.key === 'Escape') {
            event.preventDefault(); event.stopPropagation(); closeToTrigger();
          } else if (event.key === 'Enter' || event.key === ' ') {
            event.preventDefault(); choose(item.value);
          }
        }}>{item.icon}<span>{item.label}</span></button>)}
    </div>
  );
  const triggerProps = {
    id, role: 'combobox', 'data-value': value, 'aria-describedby': describedBy,
    'aria-haspopup': 'listbox' as const, 'aria-expanded': open, 'aria-controls': listId,
    onKeyDown: triggerKeys,
  };
  if (pill) return <details className={className} open={open}
    ref={element => { root.current = element; }}
    onBlur={event => { if (open && !event.currentTarget.contains(event.relatedTarget)) setOpen(false); }}>
    <summary {...triggerProps} ref={element => { trigger.current = element; pill.triggerRef?.(element); }}
      className={pill.className} aria-label={pill.accessibleLabel} aria-disabled={unavailable}
      data-tooltip={pill.tooltip} onClick={event => { event.preventDefault(); toggle(); }}>
      {pill.content}
    </summary>
    {popupContent}
  </details>;
  return <div ref={element => { root.current = element; }} className={'sigma-select ' + className}
    onBlur={event => { if (open && !event.currentTarget.contains(event.relatedTarget)) setOpen(false); }}>
    {className.split(' ').includes('sigma-select-compact') && <span className="sigma-select-size" aria-hidden="true">{options.map(item => <span key={item.value}>{item.label}</span>)}</span>}
    <button {...triggerProps} ref={element => { trigger.current = element; }} type="button" className="sigma-select-trigger"
      aria-label={ariaLabel} disabled={unavailable} onClick={toggle}>
      <span>{selected?.label ?? value}</span>
      <svg className="sigma-select-chevron" viewBox="0 0 12 12" aria-hidden="true"><path d="m2 4 4 4 4-4"/></svg>
    </button>
    {popupContent}
  </div>;
}
