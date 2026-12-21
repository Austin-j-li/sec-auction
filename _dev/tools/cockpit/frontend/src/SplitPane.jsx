import React, { useEffect, useRef, useState } from 'react';

const HANDLE = 8;
const STEP = 10;
const STACK_WIDTH = 680;
const storeKey = k => `cockpit.layout.${k}`;

function savedSize(k) {
  try {
    const v = Number(localStorage.getItem(storeKey(k)));
    return Number.isFinite(v) && v > 0 ? v : null;
  } catch {
    return null;
  }
}

function persistSize(k, v) {
  try {
    if (v == null) localStorage.removeItem(storeKey(k));
    else localStorage.setItem(storeKey(k), String(Math.round(v)));
  } catch {
    // Ignore storage errors in private/restricted browsing modes.
  }
}

const clamp = (v, total, lo, hi) => Math.min(Math.max(lo, total - hi - HANDLE), Math.max(lo, v));

export default function SplitPane({
  className, name, storageKey, defaultSize, minStart, minEnd,
  mobileDefaultSize = 160, mobileStack = false, collapsible = false, children,
}) {
  const root = useRef(null);
  const drag = useRef(null);
  const [vw, setVw] = useState(() => window.innerWidth);
  const [bounds, setBounds] = useState({ width: 0, height: 0 });
  const [sizes, setSizes] = useState({});
  const compact = mobileStack && (vw <= 560 || (bounds.width > 0 && bounds.width <= STACK_WIDTH));
  const hidden = collapsible && vw <= 820;
  const key = `${storageKey}.${compact ? 'mobile' : 'desktop'}`;
  const total = compact ? bounds.height : bounds.width;
  const effTotal = total || (collapsible ? vw : 0);
  const lo = compact ? 96 : minStart;
  const hi = compact ? 160 : minEnd;
  const stored = sizes[key] === undefined ? savedSize(key) : sizes[key];
  const preferred = stored ?? (compact ? mobileDefaultSize : typeof defaultSize === 'function' ? defaultSize(total || vw) : defaultSize);
  const size = effTotal ? clamp(preferred, effTotal, lo, hi) : preferred;
  const max = effTotal ? Math.max(lo, effTotal - hi - HANDLE) : Math.max(lo, size);

  useEffect(() => {
    const onResize = () => setVw(window.innerWidth);
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, []);
  useEffect(() => {
    const obs = new ResizeObserver(([e]) => {
      const { width, height } = e.contentRect;
      setBounds(p => (p.width === width && p.height === height ? p : { width, height }));
    });
    if (root.current) obs.observe(root.current);
    return () => obs.disconnect();
  }, []);

  const coord = e => (compact ? e.clientY : e.clientX);
  function update(next, save = false) {
    const adj = clamp(next, effTotal, lo, hi);
    setSizes(p => ({ ...p, [key]: adj }));
    if (save) persistSize(key, adj);
  }
  function onPointerDown(e) {
    if (e.button !== 0 || hidden) return;
    drag.current = { c: coord(e), size };
    e.currentTarget.setPointerCapture(e.pointerId);
    e.preventDefault();
  }
  function onPointerMove(e) {
    if (drag.current) update(drag.current.size + coord(e) - drag.current.c);
  }
  function onPointerUp(e) {
    if (!drag.current) return;
    const final = drag.current.size + coord(e) - drag.current.c;
    drag.current = null;
    update(final, true);
    if (e.currentTarget.hasPointerCapture(e.pointerId)) e.currentTarget.releasePointerCapture(e.pointerId);
  }
  function onKeyDown(e) {
    const back = compact ? e.key === 'ArrowUp' : e.key === 'ArrowLeft';
    const fwd = compact ? e.key === 'ArrowDown' : e.key === 'ArrowRight';
    if (!back && !fwd && e.key !== 'Home' && e.key !== 'End') return;
    e.preventDefault();
    e.stopPropagation();
    const step = e.shiftKey ? STEP * 4 : STEP;
    const next = e.key === 'Home' ? lo : e.key === 'End' ? max : size + (fwd ? step : -step);
    update(next, true);
  }

  const [first, second] = React.Children.toArray(children);
  return <div ref={root} className={`${className} resizable-split ${compact ? 'split-horizontal' : 'split-vertical'}`} style={{ '--split-size': `${size}px` }}>
    {first}
    <div
      className="split-handle"
      role="separator"
      tabIndex={hidden ? -1 : 0}
      aria-label={`Resize ${name}`}
      aria-orientation={compact ? 'horizontal' : 'vertical'}
      aria-valuemin={Math.round(lo)}
      aria-valuemax={Math.round(max)}
      aria-valuenow={Math.round(size)}
      title={`Drag to resize ${name}. Double-click to reset. Use arrow keys, Home, or End.`}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onLostPointerCapture={() => { drag.current = null; }}
      onKeyDown={onKeyDown}
      onDoubleClick={() => {
        setSizes(p => ({ ...p, [key]: null }));
        persistSize(key, null);
      }}
    />
    {second}
  </div>;
}
