import { useCallback, useEffect, useRef, useState } from 'react';
import { ArrowLeftIcon, ArrowRightIcon } from '@phosphor-icons/react';

export default function TabScroller({ activeTab, children }) {
  const strip = useRef(null);
  const tabs = useRef(null);
  const [pos, setPos] = useState({ overflow: false, left: false, right: false });

  const measure = useCallback(() => {
    const w = strip.current;
    const s = tabs.current;
    if (!w || !s) return;
    const overflow = s.scrollWidth > w.clientWidth + 1;
    const left = overflow && s.scrollLeft > 1;
    const right = overflow && s.scrollLeft + s.clientWidth < s.scrollWidth - 1;
    setPos(p => (p.overflow === overflow && p.left === left && p.right === right ? p : { overflow, left, right }));
  }, []);

  const keepActive = useCallback(() => {
    const s = tabs.current;
    const el = s?.querySelector('[aria-selected="true"]');
    if (!s || !el) return;
    const a = el.getBoundingClientRect();
    const v = s.getBoundingClientRect();
    if (a.left < v.left) s.scrollLeft += a.left - v.left - 8;
    else if (a.right > v.right) s.scrollLeft += a.right - v.right + 8;
    measure();
  }, [measure]);

  useEffect(() => {
    const w = strip.current;
    const s = tabs.current;
    if (!w || !s) return;
    let alive = true;
    const sync = () => {
      keepActive();
      measure();
    };
    const obs = new ResizeObserver(sync);
    obs.observe(w);
    obs.observe(s);
    s.addEventListener('scroll', measure, { passive: true });
    sync();
    document.fonts?.ready.then(() => {
      if (alive) sync();
    });
    return () => {
      alive = false;
      obs.disconnect();
      s.removeEventListener('scroll', measure);
    };
  }, [keepActive, measure]);

  useEffect(() => {
    measure();
  }, [children, measure]);
  useEffect(() => {
    keepActive();
  }, [activeTab, keepActive]);

  const scroll = dir => tabs.current?.scrollBy({
    left: dir * Math.max(140, tabs.current.clientWidth * 0.72),
    behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth',
  });

  function onKeyDown(e) {
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(e.key)) return;
    const items = [...(tabs.current?.querySelectorAll('[role="tab"]') || [])];
    const cur = items.indexOf(document.activeElement);
    if (cur < 0) return;
    e.preventDefault();
    const next = e.key === 'Home'
      ? 0
      : e.key === 'End'
        ? items.length - 1
        : (cur + (e.key === 'ArrowRight' ? 1 : -1) + items.length) % items.length;
    items[next].focus();
    items[next].click();
  }

  return <div ref={strip} className={`tab-strip ${pos.overflow ? 'has-overflow' : ''}`}>
    <button type="button" className="tab-scroll-control" aria-label="Scroll workspace tabs left" disabled={!pos.left} onClick={() => scroll(-1)}><ArrowLeftIcon size={16}/></button>
    <nav ref={tabs} className="tabs" role="tablist" aria-label="Workspace tabs" onKeyDown={onKeyDown}>{children}</nav>
    <button type="button" className="tab-scroll-control" aria-label="Scroll workspace tabs right" disabled={!pos.right} onClick={() => scroll(1)}><ArrowRightIcon size={16}/></button>
  </div>;
}
